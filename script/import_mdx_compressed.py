"""把 MDX 词典文件导入为 zlib 压缩的 SQLite 词典库。

用法：
    uv run python -X utf8 script/import_mdx_compressed.py <mdx_file> <db_file> [--level N]

与 `script/import_mdx.py`（保留，未修改）的区别：
- paraphrase 存 zlib 压缩 bytes（BLOB），读侧 `app/mdx_codec.py:decode_value` 自适应解压；
- LDOCE6 从 1.1 GB 降到约 200 MB（HTML zlib 压缩比 5–7×）；
- 与旧明文库完全兼容：旧库读出 str、新库读出 bytes，decode_value 都能处理；
- 依赖 mdict-utils（`uv pip install mdict-utils`）而非 readmdict，Windows 上无需编译 python-lzo。

例：
    # 重新生成压缩版朗文英英
    uv run python -X utf8 script/import_mdx_compressed.py LDOCE6EnEn.mdx LDOCE6EnEn.db
"""

import argparse
import sqlite3
import sys
import time
from pathlib import Path

# 让脚本从项目根目录跑也能找到 app 包
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.mdx_codec import compress_html  # noqa: E402

try:
    from mdict_utils.reader import MDX
except ImportError:
    print("缺少依赖：请先 `uv pip install mdict-utils`", file=sys.stderr)
    sys.exit(1)


def create_db(conn: sqlite3.Connection) -> None:
    """建表。paraphrase 列声明 TEXT 只是类型亲和性——插入 bytes 会存成 BLOB，
    插入 str 会存成 TEXT，两者在 SQLite 里可以共存，读侧用 decode_value 自适应。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS mdx (
            entry TEXT NOT NULL,
            paraphrase TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS mdx_entry_index ON mdx(entry)")
    conn.commit()


def import_mdx_compressed(mdx_file: str, db_file: str, level: int = 6) -> None:
    mdx_path = Path(mdx_file)
    db_path = Path(db_file)
    if not mdx_path.exists():
        print(f"找不到 MDX 文件：{mdx_path}", file=sys.stderr)
        sys.exit(1)

    print(f"MDX 源文件：{mdx_path}  ({mdx_path.stat().st_size / 1024 / 1024:.1f} MB)")
    print(f"目标数据库：{db_path}")
    print(f"zlib 压缩级别：{level}")
    print()

    mdx = MDX(str(mdx_path))
    conn = sqlite3.connect(str(db_path))
    create_db(conn)

    cur = conn.cursor()
    count = 0
    raw_total = 0
    compressed_total = 0
    start = time.time()

    for key, value in mdx.items():
        try:
            word = key.decode("utf-8").strip()
        except UnicodeDecodeError:
            word = key.decode("utf-8", "ignore").strip()
        if not word:
            continue

        try:
            html = value.decode("utf-8")
        except UnicodeDecodeError:
            html = value.decode("utf-8", "ignore")

        blob = compress_html(html, level=level)
        raw_total += len(html)
        compressed_total += len(blob)

        cur.execute(
            "INSERT OR REPLACE INTO mdx(entry, paraphrase) VALUES (?, ?)",
            (word, blob),
        )
        count += 1

        if count % 5000 == 0:
            conn.commit()
            elapsed = time.time() - start
            ratio = raw_total / compressed_total if compressed_total else 0
            print(
                f"  已导入 {count:>7,} 条 | "
                f"原文 {raw_total / 1024 / 1024:>7.1f} MB → "
                f"压缩 {compressed_total / 1024 / 1024:>6.1f} MB "
                f"(×{ratio:.1f}) | {elapsed:.0f}s"
            )

    conn.commit()

    # 收尾统计
    db_size = db_path.stat().st_size
    mdx_size = mdx_path.stat().st_size
    elapsed = time.time() - start
    print()
    print(f"导入完成：{count:,} 条词条，耗时 {elapsed:.1f}s")
    print(f"原文合计：{raw_total / 1024 / 1024:.1f} MB")
    print(f"压缩后列数据：{compressed_total / 1024 / 1024:.1f} MB "
          f"(压缩比 ×{raw_total / compressed_total:.1f})")
    print(f".mdx 源文件：{mdx_size / 1024 / 1024:.1f} MB")
    print(f".db  数据库：{db_size / 1024 / 1024:.1f} MB")

    conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="导入 MDX 词典为 zlib 压缩 SQLite 库"
    )
    parser.add_argument("mdx_file", help="源 .mdx 文件路径")
    parser.add_argument("db_file", help="目标 .db 文件路径（会覆盖同名表）")
    parser.add_argument(
        "--level", type=int, default=6, choices=range(1, 10),
        help="zlib 压缩级别（默认 6，越高越慢但越小）",
    )
    args = parser.parse_args()
    import_mdx_compressed(args.mdx_file, args.db_file, level=args.level)


if __name__ == "__main__":
    main()
