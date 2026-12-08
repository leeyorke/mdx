"""MDX 词典库 paraphrase 字段编解码（zlib 透明压缩）

字典库 `mdx` 表的 paraphrase 字段存的是词条 HTML 原文。LDOCE6 这类大库未压缩时
能到 1 GB+，zlib 压缩后约 200 MB（HTML 压缩比 5–7×）。

对外两个函数：
- compress_html(html) -> bytes：写入端调用，把 HTML 压成 zlib bytes 存进 BLOB 列。
- decode_value(value) -> str：读取端调用，自适应解压。旧明文库（TEXT 列 → str）
  原样返回，新压缩库（BLOB 列 → bytes）先试 zlib 解压，失败则按 utf-8 解码。

同一套读代码可以同时访问旧明文库（oaldpe.db / oxford.db / CALD4.db）和新压缩库
（LDOCE6EnEn.db），不需要改表结构、不影响其他字典逻辑。
"""

import zlib


def compress_html(html: str, level: int = 6) -> bytes:
    """把 HTML 文本压成 zlib bytes。

    level 6 是 zlib 默认，对 HTML 压缩比约 5–7×；换 level 9 略好但导入慢 3–4 倍，
    对一次性导入脚本不值。
    """
    return zlib.compress(html.encode("utf-8"), level)


def decode_value(value) -> str:
    """把数据库读出的 paraphrase 字段还原成 HTML 字符串。

    sqlite3 对 TEXT 列返回 str、对 BLOB 列返回 bytes，所以：
    - None     → 空串
    - str      → 旧明文库，原样返回（oaldpe.db / oxford.db / CALD4.db）
    - bytes    → 新压缩库，先试 zlib 解压；不是有效 zlib 流就按 utf-8 解码（兜底）
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return zlib.decompress(value).decode("utf-8", "replace")
    except zlib.error:
        return bytes(value).decode("utf-8", "replace")
