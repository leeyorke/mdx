"""复习系统 v2 的数据层（列表制 + 单词级毕业制）

与 v1（:mod:`app.review.store`，全局单队列 ``review_schedule``）**完全隔离**：
v2 用三张独立新表，共用同一个 SQLite 文件（``user.db``，路径从
:mod:`app.vocabulary` 取，便于测试覆盖）：

- ``review_lists``        —— 复习列表（一个列表 = 一批要啃下的词）
- ``review_list_items``   —— 列表里的每个词（star 毕业进度 + stage 排期游标）
- ``review_annotations``  —— 收藏的释义/例句/语法解释（按词累积、Markdown）

v2 配置沿用 ``review_settings`` 表，键名区分（``v2_config`` / ``v2_seq``）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator, Mapping, Optional

from app.review.constants import (
    DEFAULT_LIST_SIZE_V2,
    DEFAULT_QUIET_HOURS_END,
    DEFAULT_QUIET_HOURS_START,
    STATS_TTL_DAYS,
    GRADUATION_STAR,
    MAX_STAGE_V2,
)
from app.review.example import normalize_collocations
from app.review.schedule import get_day_key
from app.vocabulary import DB_FILE  # noqa: F401  —— 兼容 ``mock.patch.object(store_v2, "DB_FILE", ...)``


def _db_file():
    """取当前可写库路径。

    每次**现场读** :data:`app.vocabulary.DB_FILE`，而不是在模块导入时把值拷走：
    起隔离测试实例时（``MDX_USER_DB`` / 测试里改 ``vocabulary.DB_FILE``）只需覆盖
    一处，v2 三张表的写路径就跟着切过去（与 v1 ``review/store.py`` 同一取值口径）。
    """
    from app.vocabulary import DB_FILE as _current

    return _current

# ── Schema ──────────────────────────────────────────────────────────

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS review_lists (
    id             TEXT PRIMARY KEY,
    seq            INTEGER NOT NULL,               -- 列表序号，单调递增
    status         TEXT NOT NULL DEFAULT 'active', -- active | archived
    size           INTEGER NOT NULL DEFAULT 20,    -- 目标收词数
    created_at     INTEGER NOT NULL,
    archived_at    INTEGER                         -- 全词毕业时写入
);
CREATE INDEX IF NOT EXISTS idx_rl_status ON review_lists(status);

CREATE TABLE IF NOT EXISTS review_list_items (
    list_id         TEXT NOT NULL,
    word_id         TEXT NOT NULL,
    word            TEXT NOT NULL,
    translation     TEXT NOT NULL,
    star            INTEGER NOT NULL DEFAULT 1,    -- 1..15，毕业进度（15=毕业）
    stage           INTEGER NOT NULL DEFAULT 0,    -- 轮内排期游标（0..MAX_STAGE_V2）
    graduated       INTEGER NOT NULL DEFAULT 0,    -- 1=已毕业（不再排期/不进复习）
    graduated_at    INTEGER,
    next_due_at     INTEGER,                       -- 下次到期时间（毕业词为空）
    last_notified_at INTEGER,
    last_rated_at   INTEGER,
    review_count    INTEGER NOT NULL DEFAULT 0,
    push_count      INTEGER NOT NULL DEFAULT 0,
    pending_review  INTEGER NOT NULL DEFAULT 0,
    last_example            TEXT,
    last_sentence_chinese   TEXT,
    last_collocations       TEXT,                  -- JSON [{"text","chinese"}]
    last_angle              TEXT,
    PRIMARY KEY (list_id, word_id)
);
CREATE INDEX IF NOT EXISTS idx_rli_due ON review_list_items(list_id, next_due_at);
CREATE INDEX IF NOT EXISTS idx_rli_word ON review_list_items(word_id);

-- 注释：收藏的释义/例句/搭配/语法解释，按词累积多条、全展示（Markdown 正文）
CREATE TABLE IF NOT EXISTS review_annotations (
    id          TEXT PRIMARY KEY,
    word_id     TEXT NOT NULL,
    word        TEXT NOT NULL,
    kind        TEXT NOT NULL,                     -- definition | example | grammar
    content     TEXT NOT NULL,                     -- Markdown 正文
    source_list TEXT,                              -- 收藏时所在列表 id（可空）
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rann_word ON review_annotations(word_id, created_at DESC);

-- v2 配置沿用 v1 的 ``review_settings`` 表（键 ``v2_config`` / ``v2_seq``）。
-- 这里 ``IF NOT EXISTS`` 兜一份：v2 的表能独立存在，不要求 v1 先跑过建表。
CREATE TABLE IF NOT EXISTS review_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- v2 自己的每日推送统计（驱动「一天最多提醒一次」与剩余额度）。与 v1 的
-- ``review_stats`` 完全独立：v2 是独立分支，不借用也不写 v1 的统计表，
-- 两边各有各的「今天提醒过没」额度。
CREATE TABLE IF NOT EXISTS review_v2_stats (
    day      TEXT PRIMARY KEY,
    total    INTEGER NOT NULL DEFAULT 0,
    per_word TEXT NOT NULL DEFAULT '{}'
);
"""

#: 列表词条的列顺序，与 :func:`_row_to_item` / :func:`_item_to_row` 一一对应。
_ITEM_COLUMNS = (
    "list_id",
    "word_id",
    "word",
    "translation",
    "star",
    "stage",
    "graduated",
    "graduated_at",
    "next_due_at",
    "last_notified_at",
    "last_rated_at",
    "review_count",
    "push_count",
    "pending_review",
    "last_example",
    "last_sentence_chinese",
    "last_collocations",
    "last_angle",
)

_ANNOTATION_KINDS = ("definition", "example", "grammar")


@contextmanager
def _get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(_db_file())
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_CREATE_SQL)
        conn.commit()
        yield conn
    finally:
        conn.close()


# ── 配置 ────────────────────────────────────────────────────────────


def default_config() -> dict[str, Any]:
    """v2 默认配置。

    v2 是独立分支，自带一整套提醒/例句配置（不再复用 v1 的 ``config``）：
    ``enabled`` / ``quiet_hours`` 是提醒闸门，``generate_example`` 与 ``llm``
    是例句生成，``list_size`` 是 v2 列表制专属。
    """
    return {
        "list_size": DEFAULT_LIST_SIZE_V2,
        "enabled": False,
        "quiet_hours": {
            "enabled": True,
            "start": DEFAULT_QUIET_HOURS_START,
            "end": DEFAULT_QUIET_HOURS_END,
        },
        "generate_example": True,
        "llm": {"base_url": "", "api_key": "", "model": ""},
    }


def _clamp_list_size(value: Any) -> int:
    """把列表容量夹到 ``[1, 200]``；非法值回落默认 20。"""
    try:
        size = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LIST_SIZE_V2
    return max(1, min(200, size))


def _merge_config(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """把用户配置合并到默认配置上；``quiet_hours`` / ``llm`` 嵌套字典逐键合并。"""
    merged = dict(base)
    for key, value in override.items():
        if key in ("quiet_hours", "llm") and isinstance(value, dict):
            nested = dict(merged.get(key, {}))
            nested.update(value)
            merged[key] = nested
        else:
            merged[key] = value
    return merged


def load_config() -> dict[str, Any]:
    """读取 v2 配置；从未配置过时返回默认配置。"""
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT value FROM review_settings WHERE key = ?", ("v2_config",)
        ).fetchone()

    if not row:
        return default_config()

    try:
        stored = json.loads(row["value"])
    except (TypeError, ValueError):
        return default_config()

    if not isinstance(stored, dict):
        return default_config()

    merged = _merge_config(default_config(), stored)
    merged.pop("v2_enabled", None)  # 已废弃的旧「启用 v2 调度」总闸，清掉
    merged.pop("max_per_day", None)  # 已废弃的旧「每天复习词数」配额，清掉
    merged["list_size"] = _clamp_list_size(merged.get("list_size"))
    return merged


def save_config(updates: Mapping[str, Any]) -> dict[str, Any]:
    """合并并保存 v2 配置，返回保存后的完整配置。"""
    config = _merge_config(load_config(), dict(updates))
    config["list_size"] = _clamp_list_size(config.get("list_size"))

    with _get_conn() as conn:
        conn.execute(
            """
            INSERT INTO review_settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            ("v2_config", json.dumps(config, ensure_ascii=False)),
        )
        conn.commit()

    return config


# ── 每日推送统计（v2 自己的额度，独立于 v1 review_stats）────────────


def load_stats() -> dict[str, dict[str, Any]]:
    """读取 v2 每日推送统计（``review_v2_stats`` 表）。"""
    with _get_conn() as conn:
        rows = conn.execute("SELECT * FROM review_v2_stats").fetchall()

    stats: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            per_word = json.loads(row["per_word"])
        except (TypeError, ValueError):
            per_word = {}
        if not isinstance(per_word, dict):
            per_word = {}
        stats[row["day"]] = {
            "total": int(row["total"] or 0),
            "per_word": {str(k): int(v) for k, v in per_word.items()},
        }
    return stats


def save_stats(stats: dict[str, dict[str, Any]]) -> None:
    """覆盖写入 v2 每日统计。"""
    with _get_conn() as conn:
        conn.execute("DELETE FROM review_v2_stats")
        conn.executemany(
            "INSERT INTO review_v2_stats (day, total, per_word) VALUES (?, ?, ?)",
            [
                (
                    day,
                    int(value.get("total", 0)),
                    json.dumps(value.get("per_word", {}), ensure_ascii=False),
                )
                for day, value in stats.items()
            ],
        )
        conn.commit()


def prune_stats(
    days: dict[str, dict[str, Any]], now: datetime
) -> dict[str, dict[str, Any]]:
    """只保留最近若干天的 v2 配额统计。"""
    cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
        days=STATS_TTL_DAYS - 1
    )
    cutoff_key = get_day_key(cutoff)
    return {
        day: value
        for day, value in days.items()
        if day >= cutoff_key and isinstance(value, dict)
    }


def _read_seq(conn: sqlite3.Connection) -> int:
    """读当前列表序号（单调递增），没有则 0。"""
    row = conn.execute(
        "SELECT value FROM review_settings WHERE key = ?", ("v2_seq",)
    ).fetchone()
    if not row:
        return 0
    try:
        return int(row["value"])
    except (TypeError, ValueError):
        return 0


def _write_seq(conn: sqlite3.Connection, seq: int) -> None:
    conn.execute(
        """
        INSERT INTO review_settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        ("v2_seq", str(seq)),
    )


# ── 列表 ────────────────────────────────────────────────────────────


def _row_to_list(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "seq": int(row["seq"]),
        "status": row["status"],
        "size": int(row["size"]),
        "created_at": int(row["created_at"]),
        "archived_at": int(row["archived_at"]) if row["archived_at"] else None,
    }


def get_list(list_id: str) -> Optional[dict[str, Any]]:
    """按 ID 读取单个列表。"""
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM review_lists WHERE id = ?", (list_id,)
        ).fetchone()
    return _row_to_list(row) if row else None


def get_active_list() -> Optional[dict[str, Any]]:
    """取当前唯一的活跃列表（没有则 ``None``）。"""
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM review_lists WHERE status = 'active' ORDER BY seq DESC LIMIT 1"
        ).fetchone()
    return _row_to_list(row) if row else None


def list_lists(limit: int = 100) -> list[dict[str, Any]]:
    """列出列表（活跃置顶在前，其余按归档时间倒序）——侧边栏用。"""
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM review_lists
            ORDER BY
                CASE WHEN status = 'active' THEN 0 ELSE 1 END,
                CASE WHEN status = 'active' THEN -seq ELSE -archived_at END
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
    return [_row_to_list(row) for row in rows]


def create_list(size: int, now: int) -> tuple[dict[str, Any], int]:
    """新建一个活跃列表，返回 ``(列表, 序号)``。

    序号取 ``v2_seq + 1`` 并回写，保证单调递增。调用方（service 层）负责
    先确认当前没有活跃列表，再取词、再建列表 + 批量插入词条。
    """
    list_id = str(uuid.uuid4())
    with _get_conn() as conn:
        seq = _read_seq(conn) + 1
        conn.execute(
            """
            INSERT INTO review_lists (id, seq, status, size, created_at)
            VALUES (?, ?, 'active', ?, ?)
            """,
            (list_id, seq, int(size), int(now)),
        )
        _write_seq(conn, seq)
        conn.commit()
    return {
        "id": list_id,
        "seq": seq,
        "status": "active",
        "size": int(size),
        "created_at": int(now),
        "archived_at": None,
    }, seq


def archive_list(list_id: str, now: int) -> None:
    """把列表标记为已归档（全词毕业时调用）。"""
    with _get_conn() as conn:
        conn.execute(
            "UPDATE review_lists SET status = 'archived', archived_at = ? WHERE id = ?",
            (int(now), list_id),
        )
        conn.commit()


def count_lists() -> int:
    """列表总数。"""
    with _get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) FROM review_lists").fetchone()
    return int(row[0]) if row else 0


# ── 列表词条 ────────────────────────────────────────────────────────


def _parse_json_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    item = {key: row[key] for key in _ITEM_COLUMNS}
    item["star"] = int(item["star"] or 1)
    item["stage"] = int(item["stage"] or 0)
    item["graduated"] = bool(item["graduated"])
    item["graduated_at"] = int(item["graduated_at"]) if item["graduated_at"] else None
    item["next_due_at"] = int(item["next_due_at"]) if item["next_due_at"] else None
    item["last_notified_at"] = (
        int(item["last_notified_at"]) if item["last_notified_at"] else None
    )
    item["last_rated_at"] = int(item["last_rated_at"]) if item["last_rated_at"] else None
    item["review_count"] = int(item["review_count"] or 0)
    item["push_count"] = int(item["push_count"] or 0)
    item["pending_review"] = bool(item["pending_review"])
    item["last_collocations"] = normalize_collocations(
        _parse_json_list(item.get("last_collocations"))
    )
    return item


def _item_to_row(item: Mapping[str, Any]) -> tuple:
    return (
        item["list_id"],
        item["word_id"],
        item.get("word", ""),
        item.get("translation", ""),
        int(item.get("star", 1) or 1),
        int(item.get("stage", 0) or 0),
        1 if item.get("graduated") else 0,
        item.get("graduated_at"),
        item.get("next_due_at"),
        item.get("last_notified_at"),
        item.get("last_rated_at"),
        int(item.get("review_count", 0) or 0),
        int(item.get("push_count", 0) or 0),
        1 if item.get("pending_review") else 0,
        item.get("last_example"),
        item.get("last_sentence_chinese"),
        json.dumps(item.get("last_collocations") or [], ensure_ascii=False),
        item.get("last_angle"),
    )


def insert_items(items: list[dict[str, Any]]) -> None:
    """批量插入列表词条（新列表收词时用）。"""
    if not items:
        return
    placeholders = ", ".join("?" for _ in _ITEM_COLUMNS)
    columns = ", ".join(_ITEM_COLUMNS)
    with _get_conn() as conn:
        conn.executemany(
            f"INSERT INTO review_list_items ({columns}) VALUES ({placeholders})",
            [_item_to_row(item) for item in items],
        )
        conn.commit()


def upsert_items(items: list[dict[str, Any]]) -> None:
    """批量写入词条（评分/毕业/例句缓存后落库，保留未列出字段）。"""
    if not items:
        return
    placeholders = ", ".join("?" for _ in _ITEM_COLUMNS)
    columns = ", ".join(_ITEM_COLUMNS)
    updates = ", ".join(
        f"{col} = excluded.{col}" for col in _ITEM_COLUMNS if col not in ("list_id", "word_id")
    )
    with _get_conn() as conn:
        conn.executemany(
            f"""
            INSERT INTO review_list_items ({columns}) VALUES ({placeholders})
            ON CONFLICT(list_id, word_id) DO UPDATE SET {updates}
            """,
            [_item_to_row(item) for item in items],
        )
        conn.commit()


def get_item(list_id: str, word_id: str) -> Optional[dict[str, Any]]:
    """按 ``(list_id, word_id)`` 读取单个词条。"""
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM review_list_items WHERE list_id = ? AND word_id = ?",
            (list_id, word_id),
        ).fetchone()
    return _row_to_item(row) if row else None


def get_item_by_word(word_id: str) -> Optional[dict[str, Any]]:
    """按 ``word_id`` 取词条（跨列表）——优先活跃列表，其次最近创建的列表。

    评分/卡片接口只拿得到 ``word_id``（前端会话队列里存的是词 ID），
    这里负责定位它属于哪个列表。
    """
    with _get_conn() as conn:
        row = conn.execute(
            """
            SELECT item.* FROM review_list_items AS item
            JOIN review_lists AS lst ON lst.id = item.list_id
            WHERE item.word_id = ?
            ORDER BY
                CASE WHEN lst.status = 'active' THEN 0 ELSE 1 END,
                lst.seq DESC
            LIMIT 1
            """,
            (word_id,),
        ).fetchone()
    return _row_to_item(row) if row else None


def list_items(list_id: str) -> list[dict[str, Any]]:
    """列出某列表的全部词条（按到期时间、星级排序）。"""
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM review_list_items WHERE list_id = ?
            ORDER BY graduated ASC, next_due_at ASC, star ASC
            """,
            (list_id,),
        ).fetchall()
    return [_row_to_item(row) for row in rows]


def list_due_items(
    list_id: str, now: int, *, limit: int = 50
) -> list[dict[str, Any]]:
    """取活跃列表里此刻到期、未毕业、未在待评分中的词（调度/会话用）。"""
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM review_list_items
            WHERE list_id = ? AND graduated = 0
              AND pending_review = 0
              AND (last_rated_at IS NULL OR last_rated_at < ?)
              AND next_due_at IS NOT NULL AND next_due_at <= ?
            ORDER BY next_due_at ASC, star ASC, word_id ASC
            LIMIT ?
            """,
            (list_id, now, now, max(1, int(limit))),
        ).fetchall()
    return [_row_to_item(row) for row in rows]


def list_pending_items(list_id: str) -> list[dict[str, Any]]:
    """取活跃列表里「已推送但还没评分」的词（按提醒时间排序）。"""
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM review_list_items
            WHERE list_id = ? AND graduated = 0 AND pending_review = 1
            ORDER BY last_notified_at ASC, word_id ASC
            """,
            (list_id,),
        ).fetchall()
    return [_row_to_item(row) for row in rows]


def count_items(list_id: str) -> dict[str, int]:
    """统计某列表的词条数：总数 / 已毕业 / 未毕业。"""
    with _get_conn() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(graduated), 0) AS graduated
            FROM review_list_items WHERE list_id = ?
            """,
            (list_id,),
        ).fetchone()
    total = int(row["total"]) if row else 0
    graduated = int(row["graduated"]) if row else 0
    return {"total": total, "graduated": graduated, "remaining": total - graduated}


def prune_orphan_items(list_id: str) -> list[str]:
    """删掉某列表里指向已不存在生词的孤儿词条，返回被删的词 ID。

    生词本里的词被删掉后，v2 列表会留下「指向空词」的孤儿词条：它们组不出
    卡片（:func:`build_card` 返回 None），若留在会话队列里会让前端一路跳空、
    整场空转到「本组复习完成」。组装会话/调度前调一次，把它们清出去。
    """
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT i.word_id FROM review_list_items AS i
            LEFT JOIN vocabulary_words AS v ON v.id = i.word_id
            WHERE i.list_id = ? AND v.id IS NULL
            """,
            (list_id,),
        ).fetchall()
        orphan_ids = [row["word_id"] for row in rows]
        if not orphan_ids:
            return []
        placeholders = ", ".join("?" for _ in orphan_ids)
        conn.execute(
            f"DELETE FROM review_list_items WHERE list_id = ? AND word_id IN ({placeholders})",
            [list_id, *orphan_ids],
        )
        conn.commit()
    return orphan_ids


def active_list_word_ids() -> set[str]:
    """当前活跃列表里所有词的 ``word_id``（生成新列表时排除用）。"""
    active = get_active_list()
    if not active:
        return set()
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT word_id FROM review_list_items WHERE list_id = ?",
            (active["id"],),
        ).fetchall()
    return {row["word_id"] for row in rows}


# ── 注释（收藏的释义/例句/语法）─────────────────────────────────────


def add_annotation(
    *,
    word_id: str,
    word: str,
    kind: str,
    content: str,
    source_list: Optional[str],
    now: int,
) -> dict[str, Any]:
    """新增一条注释（累积多条，不覆盖）。``kind`` 非法时归到 ``definition``。"""
    if kind not in _ANNOTATION_KINDS:
        kind = "definition"
    record = {
        "id": str(uuid.uuid4()),
        "word_id": word_id,
        "word": word,
        "kind": kind,
        "content": content,
        "source_list": source_list,
        "created_at": int(now),
    }
    with _get_conn() as conn:
        conn.execute(
            """
            INSERT INTO review_annotations
                (id, word_id, word, kind, content, source_list, created_at)
            VALUES (:id, :word_id, :word, :kind, :content, :source_list, :created_at)
            """,
            record,
        )
        conn.commit()
    return record


def list_annotations(word_id: str) -> list[dict[str, Any]]:
    """按时间倒序返回某词的全部注释。"""
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM review_annotations WHERE word_id = ?
            ORDER BY created_at DESC, id DESC
            """,
            (word_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def delete_annotation(annotation_id: str) -> bool:
    """删除一条注释，返回是否删到。"""
    with _get_conn() as conn:
        cursor = conn.execute(
            "DELETE FROM review_annotations WHERE id = ?", (annotation_id,)
        )
        conn.commit()
        return cursor.rowcount > 0


def clear_all() -> None:
    """清空全部 v2 数据（测试/调试用）。"""
    with _get_conn() as conn:
        conn.execute("DELETE FROM review_list_items")
        conn.execute("DELETE FROM review_lists")
        conn.execute("DELETE FROM review_annotations")
        conn.commit()


__all__ = [
    "GRADUATION_STAR",
    "MAX_STAGE_V2",
    "active_list_word_ids",
    "add_annotation",
    "archive_list",
    "clear_all",
    "count_items",
    "count_lists",
    "create_list",
    "default_config",
    "delete_annotation",
    "get_active_list",
    "get_item",
    "get_item_by_word",
    "get_list",
    "insert_items",
    "list_annotations",
    "list_due_items",
    "list_items",
    "list_lists",
    "list_pending_items",
    "load_config",
    "prune_orphan_items",
    "save_config",
    "upsert_items",
]