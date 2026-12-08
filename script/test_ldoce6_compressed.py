"""对比压缩版 LDOCE6EnEn.db 与备份明文版的查询结果是否完全一致。

用法：
    uv run python -X utf8 script/test_ldoce6_compressed.py

测试项：
1. 普通词条（run / China / hello）
2. 大词条（do — LDOCE 里最大的，2.6 MB HTML，验证大 BLOB 解压正确）
3. @@@LINK= 重定向（Run → run）
4. 未命中（返回 None）
5. 前缀搜索 search_words_en
6. 压缩库文件体积对比
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app.ldoce6 as l6
from app.mdx_codec import decode_value

COMPRESSED_DB = "LDOCE6EnEn.db"
BACKUP_DB = "LDOCE6EnEn.db.bak"


def query_from(db_path: str, word: str, full: bool = False):
    """临时切换 _get_db_path 到指定库，查一次，返回结构化 dict。"""
    orig = l6._get_db_path
    l6._get_db_path = lambda: db_path
    try:
        return l6.query_word_en(word, full=full)
    finally:
        l6._get_db_path = orig


def search_from(db_path: str, prefix: str, limit: int = 20):
    orig = l6._get_db_path
    l6._get_db_path = lambda: db_path
    try:
        return l6.search_words_en(prefix, limit=limit)
    finally:
        l6._get_db_path = orig


def compare(name: str, word: str, full: bool = False) -> bool:
    a = query_from(COMPRESSED_DB, word, full=full)
    b = query_from(BACKUP_DB, word, full=full)
    ok = a == b
    status = "OK" if ok else "MISMATCH"
    a_summary = _summarize(a)
    b_summary = _summarize(b)
    print(f"  [{status}] {name:30s} comp={a_summary}  plain={b_summary}")
    return ok


def _summarize(r) -> str:
    if r is None:
        return "None"
    parts = []
    if "headword" in r:
        parts.append(f"hw={r['headword']!r}")
    if "pos" in r:
        parts.append(f"pos={r['pos']!r}")
    if "senses" in r:
        parts.append(f"senses={len(r['senses'])}")
    if "phonetics" in r:
        parts.append(f"phon={list(r['phonetics'].keys())}")
    return "{" + ", ".join(parts) + "}"


def compare_search(name: str, prefix: str, limit: int = 10) -> bool:
    a = search_from(COMPRESSED_DB, prefix, limit)
    b = search_from(BACKUP_DB, prefix, limit)
    ok = a == b
    status = "OK" if ok else "MISMATCH"
    print(f"  [{status}] search {name:25s} comp={len(a)} hits  plain={len(b)} hits  same={a == b}")
    if not ok:
        print(f"         comp : {a[:5]}")
        print(f"         plain: {b[:5]}")
    return ok


def main() -> None:
    if not os.path.exists(COMPRESSED_DB):
        print(f"找不到 {COMPRESSED_DB}，请先跑 import_mdx_compressed.py", file=sys.stderr)
        sys.exit(1)
    if not os.path.exists(BACKUP_DB):
        print(f"找不到备份 {BACKUP_DB}", file=sys.stderr)
        sys.exit(1)

    c_size = os.path.getsize(COMPRESSED_DB)
    b_size = os.path.getsize(BACKUP_DB)
    print(f"压缩版  : {c_size / 1024 / 1024:.1f} MB  ({COMPRESSED_DB})")
    print(f"明文版  : {b_size / 1024 / 1024:.1f} MB  ({BACKUP_DB})")
    print(f"压缩比  : ×{b_size / c_size:.2f}")
    print()

    results = []

    print("── 普通词条 ──")
    for w in ["run", "China", "hello", "book", "take"]:
        results.append(compare(f"query '{w}'", w))

    print()
    print("── 大词条（最大 HTML） ──")
    results.append(compare("query 'do' (2.6 MB HTML)", "do"))
    results.append(compare("query 'on' (1.9 MB HTML)", "on"))

    print()
    print("── @@@LINK= 重定向 ──")
    results.append(compare("query 'Run' (LINK→run)", "Run"))
    results.append(compare("query 'ran' (可能 LINK)", "ran"))

    print()
    print("── 未命中 ──")
    results.append(compare("query 'zzzqqqxxx'", "zzzqqqxxx"))
    results.append(compare("query '' (空串)", ""))

    print()
    print("── full=true（弹层大块） ──")
    results.append(compare("query 'run' full=true", "run", full=True))

    print()
    print("── 前缀搜索 ──")
    for p in ["run", "chi", "a", "zzz"]:
        results.append(compare_search(f"'{p}%'", p))

    print()
    passed = sum(results)
    total = len(results)
    print(f"═══ 结果：{passed}/{total} 项通过 ═══")
    if passed < total:
        sys.exit(1)


if __name__ == "__main__":
    main()
