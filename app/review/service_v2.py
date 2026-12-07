"""复习系统 v2 的业务编排（列表制 + 单词级毕业制）

职责与 :mod:`app.review.service`（v1 全局队列）平行，但**只碰 v2 的三张表**
（``review_lists`` / ``review_list_items`` / ``review_annotations``）与生词本的
记账/掌握标记，绝不读写 ``review_schedule``——v1、v2 数据层隔离。

- 列表：生成（随机抽词、排除活跃/已毕业）、详情、自动归档、侧边栏列表；
- 会话：活跃列表今日到期词（或归档列表纯练习重刷）；
- 评分：记得 +1 星 / 忘了 −1 星（下限 1），到 15 星毕业；
- 毕业：star=15 或点「已掌握」→ 从列表移除 + 生词本记「已掌握」；
- 调度：把活跃列表到期词合成**一条** Windows 通知（沿用 v1 的一天一次/免打扰/配额闸门）；
- 卡片：词典全部释义 + 缓存例句（常用义）+ 该词注释；
- 注释：收藏释义/例句/语法解释，累积多条、倒序、Markdown 正文。
"""

from __future__ import annotations

import logging
import random
from datetime import datetime
from typing import Any, Mapping, Optional

from app.dictionary import query_word
from app.review import store_v2
from app.review.constants import (
    GRADUATION_STAR,
    MAX_STAGE_V2,
    SRS_INTERVALS_MINUTES_V2,
    V2_MASTERED_NOTE,
    V2_REVIEW_PAGE_URL,
)
from app.review.example import build_example, format_common_senses
from app.review.notifier import is_available, send_batch_notification
from app.review.schedule import (
    get_day_key,
    get_end_of_day_ms,
    get_next_allowed_timestamp,
    get_start_of_day_ms,
    is_within_quiet_hours,
)
from app.vocabulary import (
    count_mastered,
    count_words,
    get_word,
    list_words,
    mark_mastered,
    review_word,
    update_word,
)

log = logging.getLogger("app.review.service_v2")


def _now_ms() -> int:
    return int(datetime.now().timestamp() * 1000)


def _clamp_star(value: int) -> int:
    """星级夹到 ``[1, GRADUATION_STAR]``。"""
    return max(1, min(GRADUATION_STAR, int(value)))


def _clamp_stage(value: int) -> int:
    """排期档位夹到 ``[0, MAX_STAGE_V2]``。"""
    return max(0, min(MAX_STAGE_V2, int(value)))


def interval_at(stage: int) -> int:
    """某一排期档位的间隔（毫秒）。"""
    return SRS_INTERVALS_MINUTES_V2[_clamp_stage(stage)] * 60_000


# ── 配置 ────────────────────────────────────────────────────────────


def get_config() -> dict[str, Any]:
    """读取 v2 配置。"""
    return store_v2.load_config()


def update_config(updates: Mapping[str, Any]) -> dict[str, Any]:
    """合并配置并落库。"""
    config = store_v2.save_config(dict(updates))
    log.info("复习 v2 配置已更新：%s", sorted(updates.keys()))
    return config


# ── 统计 ────────────────────────────────────────────────────────────


def get_stats() -> dict[str, Any]:
    """单词本统计：total / mastered(已归档) / unmastered。

    - ``total`` = 生词本全部词数；
    - ``mastered`` = v2 毕业（``mastered_at`` 非空）的词数；
    - ``unmastered`` = 其余（尚未在 v2 毕业）。
    """
    total = count_words()
    mastered = count_mastered()
    return {
        "total": total,
        "mastered": mastered,
        "unmastered": max(0, total - mastered),
    }


def _today_notified_count(now: int) -> int:
    """今天 v2 已提醒的词数（读 v2 自己的每日统计表 ``review_v2_stats``）。"""
    stats = store_v2.load_stats()
    today_key = get_day_key(datetime.fromtimestamp(now / 1000))
    return int(stats.get(today_key, {}).get("total", 0))


# ── 取词 / 列表生成 ─────────────────────────────────────────────────


def _candidate_words() -> list[dict[str, Any]]:
    """可进新列表的候选词：生词本里尚未 v2 毕业的词。"""
    return [
        record
        for record in list_words(limit=10000, offset=0, sort_by="created_at", sort_order="asc")[0]
        if not record.get("mastered_at")
    ]


def generate_list(now: Optional[int] = None) -> dict[str, Any]:
    """生成一个新的复习列表（随机抽词）。

    - 已有活跃列表时**不重复生成**（唯一活跃列表约束），返回该列表 + ``created=False``；
    - 从候选词（排除活跃列表里的词、排除已毕业词）里**随机抽样** ``list_size`` 个；
    - 候选不足额时按实际数生成，并在响应里说明（``requested`` vs ``actual``）；
    - 每词初始 star=1、stage=0、立即到期（``next_due_at=now``）。
    """
    now = now if now is not None else _now_ms()
    config = store_v2.load_config()
    size = int(config.get("list_size", 20))

    active = store_v2.get_active_list()
    if active:
        return {
            "created": False,
            "reason": "activeExists",
            "list": _list_summary(active),
        }

    exclude = store_v2.active_list_word_ids()
    candidates = [w for w in _candidate_words() if w["id"] not in exclude]
    picked = random.sample(candidates, min(size, len(candidates)))

    if not picked:
        return {
            "created": False,
            "reason": "noCandidates",
            "requested": size,
            "actual": 0,
        }

    lst, _seq = store_v2.create_list(size, now)
    items = [
        {
            "list_id": lst["id"],
            "word_id": record["id"],
            "word": record.get("word", ""),
            "translation": record.get("translation", ""),
            "star": 1,
            "stage": 0,
            "graduated": False,
            "graduated_at": None,
            "next_due_at": now,
            "last_notified_at": None,
            "last_rated_at": None,
            "review_count": 0,
            "push_count": 0,
            "pending_review": False,
            "last_example": None,
            "last_sentence_chinese": None,
            "last_collocations": [],
            "last_angle": None,
        }
        for record in picked
    ]
    store_v2.insert_items(items)

    log.info("复习 v2 新列表 #%d：收 %d 词（候选 %d）", lst["seq"], len(items), len(candidates))
    return {
        "created": True,
        "requested": size,
        "actual": len(items),
        "candidates": len(candidates),
        "list": _list_summary(store_v2.get_list(lst["id"]) or lst),
        "items": [_item_summary(item) for item in items],
    }


def ensure_active_list(now: Optional[int] = None) -> dict[str, Any]:
    """保证存在一个活跃列表：没有就生成（自动归档后补位用）。"""
    now = now if now is not None else _now_ms()
    if store_v2.get_active_list():
        return {"created": False, "reason": "activeExists"}
    return generate_list(now)


def _list_summary(lst: Mapping[str, Any]) -> dict[str, Any]:
    counts = store_v2.count_items(lst["id"])
    return {
        "id": lst["id"],
        "seq": lst["seq"],
        "status": lst["status"],
        "size": lst["size"],
        "created_at": lst["created_at"],
        "archived_at": lst.get("archived_at"),
        "total": counts["total"],
        "graduated": counts["graduated"],
        "remaining": counts["remaining"],
    }


def _item_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "list_id": item["list_id"],
        "word_id": item["word_id"],
        "word": item.get("word", ""),
        "translation": item.get("translation", ""),
        "star": item.get("star", 1),
        "stage": item.get("stage", 0),
        "graduated": bool(item.get("graduated")),
        "next_due_at": item.get("next_due_at"),
    }


def list_lists(limit: int = 100) -> list[dict[str, Any]]:
    """侧边栏：列表概览（活跃置顶 + 历史归档按归档时间倒序）。"""
    return [_list_summary(lst) for lst in store_v2.list_lists(limit)]


def get_list_detail(list_id: str) -> Optional[dict[str, Any]]:
    """列表详情 + 剩余/毕业词。"""
    lst = store_v2.get_list(list_id)
    if not lst:
        return None
    summary = _list_summary(lst)
    items = store_v2.list_items(list_id)
    summary["items"] = [_item_summary(item) for item in items]
    return summary


def _maybe_archive(list_id: str, now: int) -> bool:
    """全词毕业 → 列表自动归档。返回是否归档了。"""
    counts = store_v2.count_items(list_id)
    if counts["total"] > 0 and counts["graduated"] == counts["total"]:
        store_v2.archive_list(list_id, now)
        log.info("复习 v2 列表 #%s 全词毕业，已自动归档", list_id)
        return True
    return False


# ── 会话 ────────────────────────────────────────────────────────────


def build_session(now: Optional[int] = None) -> dict[str, Any]:
    """组装活跃列表的复习会话：今日到期词 + 首张卡。

    - 已推送未评分的词（pending）优先；
    - 再加「今天到期、今天没复习过」的词（含被每日配额推迟到 23:59:59 的词，
      它们仍算今天到期）；
    - 列表空（全毕业）→ ``state=empty`` + ``empty_reason``，并尝试自动归档 + 生成下一个。
    """
    now = now if now is not None else _now_ms()
    day_start = get_start_of_day_ms(now)
    end_of_today = get_end_of_day_ms(now)

    active = store_v2.get_active_list()
    if not active:
        return {
            "state": "empty",
            "empty_reason": "noActiveList",
            "list": None,
            "words": [],
            "first_card": None,
            "practice": False,
        }

    # 先清掉指向已删生词的孤儿词条：它们组不出卡片，留在队列里会让前端
    # 一路跳空、整场空转到「本组复习完成」。清完再取到期/待评分词。
    store_v2.prune_orphan_items(active["id"])

    pending = store_v2.list_pending_items(active["id"])
    pending_ids = {item["word_id"] for item in pending}
    due = [
        item
        for item in store_v2.list_due_items(active["id"], end_of_today, limit=200)
        if item["word_id"] not in pending_ids
    ]

    chosen = pending + due
    words = [
        {
            "word_id": item["word_id"],
            "word": item.get("word", ""),
            "star": item.get("star", 1),
            "stage": item.get("stage", 0),
            "pending": item.get("pending_review", False),
        }
        for item in chosen
    ]
    first_card = build_card(chosen[0]["word_id"], active["id"]) if chosen else None

    counts = store_v2.count_items(active["id"])
    return {
        "state": "ready" if chosen else "empty",
        "empty_reason": None if chosen else "nothingDue",
        "list": _list_summary(active),
        "graduated_total": counts["graduated"],
        "words": words,
        "first_card": first_card,
        "practice": False,
        "today_rated": sum(
            1
            for item in store_v2.list_items(active["id"])
            if item.get("last_rated_at") and int(item["last_rated_at"]) >= day_start
        ),
        "next_due_at": _next_due_at(active["id"]),
    }


def build_practice_session(list_id: str, now: Optional[int] = None) -> dict[str, Any]:
    """组装归档列表的**纯练习**重刷会话。

    练习只走一遍列表里未毕业的词（通常为空——归档即全毕业；若有残留未毕业词
    也一并给练），**不动 star / stage / 到期时间 / 不进提醒**，评分时只刷
    生词本 ``review_count`` / ``last_reviewed_at``。
    """
    now = now if now is not None else _now_ms()
    lst = store_v2.get_list(list_id)
    if not lst:
        return {"state": "empty", "empty_reason": "noSuchList", "words": [], "first_card": None, "practice": True}

    # 归档列表也可能残留孤儿词条（生词本删过词），同样清掉再重刷。
    store_v2.prune_orphan_items(list_id)

    items = [item for item in store_v2.list_items(list_id)]
    words = [
        {
            "word_id": item["word_id"],
            "word": item.get("word", ""),
            "star": item.get("star", 1),
            "stage": item.get("stage", 0),
            "graduated": bool(item.get("graduated")),
        }
        for item in items
    ]
    first_card = build_card(words[0]["word_id"], list_id) if words else None
    return {
        "state": "ready" if words else "empty",
        "empty_reason": None if words else "allGraduated",
        "list": _list_summary(lst),
        "words": words,
        "first_card": first_card,
        "practice": True,
    }


def build_early_session(now: Optional[int] = None) -> dict[str, Any]:
    """组装**活跃列表**的「提前复习」纯练习会话。

    活跃列表今天没有到期词（``nothingDue``）但用户想现在再练一组时用：把活跃
    列表里**全部未毕业的词**（按到期时间升序，最多 ``list_size`` 个）拉出来走
    一遍。**纯练习**——只刷生词本 ``review_count`` / ``last_reviewed_at``，
    **不动 star / stage / 到期时间 / 不进提醒**（提前练不加速毕业、不打乱 SRS
    节奏，与归档列表重刷同口径）。

    与 :func:`build_session`（只返回今日到期词）的区别：那个是「今天该复习的量」，
    这个是「我想现在把整张列表再过一遍」。返回形状与 ``build_session`` 一致，
    额外带 ``early=True`` 供前端标注。
    """
    now = now if now is not None else _now_ms()
    active = store_v2.get_active_list()
    if not active:
        return {
            "state": "empty",
            "empty_reason": "noActiveList",
            "list": None,
            "words": [],
            "first_card": None,
            "practice": True,
            "early": True,
        }

    # 活跃列表同样可能残留孤儿词条（生词本删过词），先清掉再重刷。
    store_v2.prune_orphan_items(active["id"])

    size = int(active.get("size") or store_v2.load_config().get("list_size", 20))
    items = [
        item
        for item in store_v2.list_items(active["id"])
        if not item.get("graduated")
    ][: max(1, size)]
    words = [
        {
            "word_id": item["word_id"],
            "word": item.get("word", ""),
            "star": item.get("star", 1),
            "stage": item.get("stage", 0),
            "graduated": bool(item.get("graduated")),
        }
        for item in items
    ]
    first_card = build_card(words[0]["word_id"], active["id"]) if words else None
    return {
        "state": "ready" if words else "empty",
        "empty_reason": None if words else "allGraduated",
        "list": _list_summary(active),
        "words": words,
        "first_card": first_card,
        "practice": True,
        "early": True,
    }


def _next_due_at(list_id: str) -> Optional[int]:
    """列表里下一个到期时刻（未毕业词）；没有则 ``None``。"""
    dues = [
        int(item["next_due_at"])
        for item in store_v2.list_items(list_id)
        if not item.get("graduated") and item.get("next_due_at")
    ]
    return min(dues) if dues else None


# ── 卡片 ────────────────────────────────────────────────────────────


def build_card(word_id: str, list_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    """组装一张 v2 复习卡片。

    - **全部释义**：``query_word()`` 返回的 ``senses`` 原样透出；
    - 例句/搭配：列表词条里缓存的（常用义）例句，没有则空（前端按需 ``/example`` 拉）；
    - 注释：该词已收藏的释义/例句/语法（倒序、Markdown）。
    词不在生词本（历史遗留）时返回 ``None``。
    """
    record = get_word(word_id)
    if not record:
        return None

    item = None
    if list_id:
        item = store_v2.get_item(list_id, word_id)
    if item is None:
        item = store_v2.get_item_by_word(word_id)

    word = record.get("word", "")
    definition: Optional[dict[str, Any]] = None
    try:
        definition = query_word(word.lower())
    except Exception as exc:  # noqa: BLE001 —— 词典挂了不该让整张卡片打不开
        log.warning("查询词典释义失败（%s）：%s", word, exc)

    star = item.get("star", 1) if item else 1
    return {
        "word_id": word_id,
        "word": word,
        "translation": record.get("translation", ""),
        "phonetic": record.get("phonetic"),
        "star": _clamp_star(star),
        "graduation_star": GRADUATION_STAR,
        "stage": item.get("stage", 0) if item else 0,
        "graduated": bool(item.get("graduated")) if item else False,
        "definition": definition,
        # 例句不再由卡片带缓存值：进词时前端当场 /example 新生成（每场都不同）。
        "note": record.get("note") or "",
        "annotations": store_v2.list_annotations(word_id),
    }


def save_note(word_id: str, text: str) -> Optional[dict[str, Any]]:
    """保存一个词的笔记（纯文本，Markdown）到生词本 ``note`` 字段。

    与收藏的例句（``review_annotations``）**彻底无关**：笔记是这个单词唯一的
    一段文字备注，整体覆盖写。词不在生词本时返回 ``None``。
    """
    record = get_word(word_id)
    if not record:
        return None
    return update_word(word_id, {"note": text})


def refresh_example(
    word_id: str, list_id: Optional[str] = None
) -> Optional[dict[str, Any]]:
    """按需生成（并缓存）一个词的常用义例句。

    例句围绕词典最常用的 1–2 个意思（忽略偏僻义）。任何一步失败只影响例句
    本身：复习照常，最差退回空例句。词不在任何 v2 列表时也能生成（但不缓存）。
    """
    record = get_word(word_id)
    if not record:
        return None

    item = None
    if list_id:
        item = store_v2.get_item(list_id, word_id)
    if item is None:
        item = store_v2.get_item_by_word(word_id)

    word = record.get("word", "")
    senses = None
    try:
        definition = query_word(word.lower())
        senses = definition.get("senses") if definition else None
    except Exception as exc:  # noqa: BLE001
        log.warning("查询词典释义失败（%s）：%s", word, exc)

    entry = {
        "word": word,
        "translation": record.get("translation", ""),
        "context_text": record.get("context_text") or "",
        "push_count": item.get("push_count", 0) if item else 0,
    }
    # v2 例句配置：读 v2 自己的 ``generate_example`` 开关与 ``llm`` 连接信息
    # （base_url / api_key / model），与 v1 配置完全独立。例句按需生成、失败降级，
    # 关掉 ``generate_example`` 时 ``build_example`` 会退回无 LLM 的本地例句。
    v2_config = store_v2.load_config()
    example_config: dict[str, Any] = {
        "generate_example": bool(v2_config.get("generate_example", True)),
        "llm": v2_config.get("llm", {}),
    }
    example = build_example(
        entry, example_config, senses=senses, use_common_prompt=True,
    )

    if item is not None:
        updated = dict(item)
        updated["last_example"] = example.get("sentence") or None
        updated["last_sentence_chinese"] = example.get("sentence_chinese") or None
        updated["last_collocations"] = example.get("collocations") or []
        updated["last_angle"] = example.get("angle")
        store_v2.upsert_items([updated])

    return {
        "word_id": word_id,
        "example": example.get("sentence") or "",
        "sentence_chinese": example.get("sentence_chinese") or "",
        "collocations": example.get("collocations") or [],
        "source": example.get("source", "bare"),
        "reason": example.get("reason", ""),
    }


# ── 评分 / 毕业 ─────────────────────────────────────────────────────


def _graduate(item: dict[str, Any], now: int) -> dict[str, Any]:
    """把一个词毕业归档：star 顶格、移出排期、生词本记「已掌握」。"""
    updated = dict(item)
    updated["star"] = GRADUATION_STAR
    updated["graduated"] = True
    updated["graduated_at"] = now
    updated["next_due_at"] = None
    updated["pending_review"] = False
    store_v2.upsert_items([updated])
    mark_mastered(item["word_id"], note=V2_MASTERED_NOTE)
    log.info("复习 v2「%s」毕业归档", item.get("word"))
    return updated


def rate_word(
    word_id: str,
    rating: str,
    *,
    list_id: Optional[str] = None,
    next_word_id: Optional[str] = None,
    practice: bool = False,
) -> Optional[dict[str, Any]]:
    """记录一次评分（``remembered`` / ``forgotten``），返回下一张卡片。

    - **记得**：star +1（封顶 15）、stage +1（封顶 MAX），按新 stage 顺延到期；
    - **忘了**：star −1（下限 1）、stage 重置 0，按最近间隔很快再见；
    - 同时刷 ``review_count`` / ``last_rated_at``，并回写生词本记账；
    - star 达 15 → 毕业（生词本记「已掌握」），从复习流移除；
    - **纯练习**（归档列表重刷 / 活跃列表提前复习）不在此路径：走
      :func:`practice_rate`，不动进度。``practice=True`` 或列表本身已归档都会
      转纯练习——前者供「提前复习」显式声明，后者保持归档重刷的旧行为。
    """
    if rating not in ("remembered", "forgotten"):
        raise ValueError("评分只能是 remembered 或 forgotten")

    now = _now_ms()
    item = store_v2.get_item_by_word(word_id) if not list_id else store_v2.get_item(list_id, word_id)
    if item is None:
        return None

    lst = store_v2.get_list(item["list_id"])
    if practice or bool(lst and lst["status"] == "archived"):
        return practice_rate(word_id, list_id=item["list_id"], next_word_id=next_word_id)

    star = _clamp_star(int(item.get("star", 1)))
    stage = _clamp_stage(int(item.get("stage", 0)))

    if rating == "remembered":
        new_star = _clamp_star(star + 1)
        new_stage = _clamp_stage(stage + 1)
        next_due = now + interval_at(new_stage)
    else:
        new_star = _clamp_star(star - 1)
        new_stage = 0
        next_due = now + interval_at(0)

    updated = dict(item)
    updated["star"] = new_star
    updated["stage"] = new_stage
    updated["next_due_at"] = next_due
    updated["last_rated_at"] = now
    updated["review_count"] = int(item.get("review_count", 0)) + 1
    updated["pending_review"] = False

    graduated = new_star >= GRADUATION_STAR
    if graduated:
        updated = _graduate(updated, now)
    else:
        store_v2.upsert_items([updated])

    # 回写生词本记账（复习次数属于生词本，网页评分也要算）。失败只记日志。
    if review_word(word_id) is None:
        log.warning("「%s」评分后回写生词本失败：词不在生词本", item.get("word"))

    # 列表全毕业 → 自动归档 → 补位生成下一个
    if graduated and _maybe_archive(item["list_id"], now):
        ensure_active_list(now)

    if next_word_id and next_word_id != word_id:
        return build_card(next_word_id, item["list_id"])
    return None


def practice_rate(
    word_id: str,
    *,
    list_id: Optional[str] = None,
    next_word_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """归档列表重刷：**纯练习**，只刷生词本 ``review_count`` / ``last_reviewed_at``。

    绝不更新 star / stage / 到期时间 / 不进提醒（重刷不触发任何字段更新）。
    """
    item = store_v2.get_item_by_word(word_id) if not list_id else store_v2.get_item(list_id, word_id)
    if item is None:
        return None

    # 生词本记账（次数/时间），不动 v2 进度。
    if review_word(word_id) is None:
        log.warning("「%s」重刷后回写生词本失败：词不在生词本", item.get("word"))

    if next_word_id and next_word_id != word_id:
        return build_card(next_word_id, item["list_id"])
    return None


def master_word(word_id: str, *, list_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    """「已掌握」按钮：直接把星级写为 15 → 立即毕业归档。

    用户唯一手动归档单词的方式。列表因此走向空 → 自动归档 → 生成下一个。
    """
    now = _now_ms()
    item = store_v2.get_item_by_word(word_id) if not list_id else store_v2.get_item(list_id, word_id)
    if item is None:
        return None

    updated = _graduate(dict(item), now)
    updated["review_count"] = int(item.get("review_count", 0)) + 1
    updated["last_rated_at"] = now
    store_v2.upsert_items([updated])

    # 记一次复习（掌握也是复习了一次）
    review_word(word_id)

    if _maybe_archive(item["list_id"], now):
        ensure_active_list(now)

    return {"word_id": word_id, "graduated": True, "star": GRADUATION_STAR}


# ── 注释（收藏释义/例句/语法）───────────────────────────────────────


def add_annotation(
    *,
    word_id: str,
    kind: str,
    content: str,
    list_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """收藏一条释义/例句/语法解释到该词的注释区（累积多条、Markdown）。

    **不写** ``vocabulary_words.note``。``content`` 只存文本，Markdown 渲染在前端。
    """
    record = get_word(word_id)
    if not record:
        return None
    if not (content or "").strip():
        return None
    return store_v2.add_annotation(
        word_id=word_id,
        word=record.get("word", ""),
        kind=kind,
        content=content,
        source_list=list_id,
        now=_now_ms(),
    )


def list_annotations(word_id: str) -> list[dict[str, Any]]:
    """某词全部注释（倒序）。"""
    return store_v2.list_annotations(word_id)


def delete_annotation(annotation_id: str) -> bool:
    """删除一条注释。"""
    return store_v2.delete_annotation(annotation_id)


# ── 调度（一天最多一条通知，沿用 v1 闸门）───────────────────────────


def run_review_tick(now: Optional[int] = None) -> dict[str, Any]:
    """跑一轮 v2 调度：把活跃列表里今天到点的词合成**一条**通知推出去。

    沿用 v1 的闸门口径：免打扰只挡通知不改到期、一天最多提醒一次、
    推送失败退避且不占阶梯。通知只报「今天有几个词要复习」、不列具体词
    （点通知跳复习页直接进列表）；不再设每日配额，当天全部到期词一次进这条通知。
    因单词级排期，每天到期数量不固定（毕业制下列表剩余词逐渐减少）。
    """
    now = now if now is not None else _now_ms()
    now_dt = datetime.fromtimestamp(now / 1000)
    today_key = get_day_key(now_dt)

    outcome: dict[str, Any] = {
        "pushed": 0,
        "words": 0,
        "failed": 0,
        "deferred": 0,
        "stopped_because": None,
    }

    v2_config = store_v2.load_config()
    if not v2_config.get("enabled"):
        outcome["stopped_because"] = "disabled"
        return outcome

    active = store_v2.get_active_list()
    if not active:
        outcome["stopped_because"] = "noActiveList"
        return outcome

    # 到点的孤儿词条（指向已删生词）清出去，别进通知批次也组不出卡片。
    store_v2.prune_orphan_items(active["id"])

    pending = store_v2.list_pending_items(active["id"])
    if pending:
        # 上次推送还没评分：不再发第二条，等用户把 pending 走完。
        outcome["stopped_because"] = "alreadyNotified"
        outcome["deferred"] = len(pending)
        return outcome

    end_of_today = get_end_of_day_ms(now)
    due = store_v2.list_due_items(active["id"], end_of_today, limit=200)

    quiet_hours = v2_config.get("quiet_hours", {})
    if is_within_quiet_hours(now_dt, quiet_hours):
        outcome["deferred"] = len(due)
        outcome["stopped_because"] = "quietHours"
        return outcome

    today_total = _today_notified_count(now)
    if today_total > 0:
        outcome["deferred"] = len(due)
        outcome["stopped_because"] = "alreadyNotified"
        return outcome

    # 通知只报「今天有几个词要复习」，不列具体词；点击通知跳复习页直接进列表。
    # 不再设每日配额：当天全部到期词一次性进这一条通知（一场复习由「每个列表
    # 收词数」天然决定规模）。仍一天只发一条（上面 today_total>0 已挡）。
    batch = due
    if not batch:
        outcome["stopped_because"] = "nothingDue"
        return outcome

    notify_words: list[str] = []  # 正文不列词，只报数量
    try:
        delivered = send_batch_notification(
            count=len(batch), words=notify_words, launch_url=V2_REVIEW_PAGE_URL
        )
        if not delivered:
            raise RuntimeError("Windows 通知发送失败")
    except Exception as exc:  # noqa: BLE001 —— 推送失败不占阶梯、不计额度
        outcome["failed"] = len(batch)
        outcome["stopped_because"] = "pushFailed"
        log.warning("复习 v2 推送失败（%d 个词）：%s", len(batch), exc)
        return outcome

    for item in batch:
        updated = dict(item)
        updated["pending_review"] = True
        updated["last_notified_at"] = now
        updated["push_count"] = int(item.get("push_count", 0)) + 1
        store_v2.upsert_items([updated])

    # 统计记下整批词数（写 v2 自己的 review_v2_stats，驱动「一天一次」）
    stats = store_v2.prune_stats(store_v2.load_stats(), now_dt)
    stats.setdefault(today_key, {"total": 0, "per_word": {}})
    per_word = stats[today_key]["per_word"]
    for item in batch:
        wid = item["word_id"]
        per_word[wid] = int(per_word.get(wid, 0)) + 1
    stats[today_key]["total"] += len(batch)
    store_v2.save_stats(stats)

    outcome["pushed"] = 1
    outcome["words"] = len(batch)

    return outcome


def next_wakeup_seconds_v2(max_sleep: int) -> int:
    """v2 独立计算的「距离下次该醒还差多少秒」，供调度器取 v1/v2 更早者。

    与 v1 的 :func:`ReviewScheduler._next_wait_seconds` 平行：v2 不再搭 v1 唤醒
    节奏的便车，而是按**自己的**提醒开关、活跃列表到期时间、免打扰窗口算。
    没有活跃列表 / 提醒关着 / 没有到期词 / 已被 pending 卡住时返回 ``max_sleep``
    （调度器睡满上限，到点靠固定 tick 再查）。
    """
    config = store_v2.load_config()
    if not config.get("enabled"):
        return max_sleep

    active = store_v2.get_active_list()
    if not active:
        return max_sleep

    now = _now_ms()
    # pending 未评分的词卡住新一轮推送：没有「下次提醒」概念，睡满即可。
    if store_v2.list_pending_items(active["id"]):
        return max_sleep

    end_of_today = get_end_of_day_ms(now)
    due = store_v2.list_due_items(active["id"], end_of_today, limit=1)
    if not due:
        return max_sleep

    earliest = min(int(item.get("next_due_at") or 0) for item in due)
    due_dt = datetime.fromtimestamp(max(earliest, now) / 1000)
    allowed = get_next_allowed_timestamp(due_dt, config.get("quiet_hours", {}))
    seconds = max(1, (allowed - now) // 1000)
    return int(min(max(seconds, 1), max_sleep))


def get_status() -> dict[str, Any]:
    """v2 运行状态（页面上显示的那一排数字）。"""
    now = _now_ms()
    config = store_v2.load_config()
    active = store_v2.get_active_list()
    counts = store_v2.count_items(active["id"]) if active else {"total": 0, "graduated": 0, "remaining": 0}
    return {
        "active_list": _list_summary(active) if active else None,
        "remaining": counts["remaining"],
        "graduated_in_list": counts["graduated"],
        "stats": get_stats(),
        "notification_available": is_available(),
        "config": config,
    }


__all__ = [
    "add_annotation",
    "build_card",
    "build_early_session",
    "build_practice_session",
    "build_session",
    "delete_annotation",
    "ensure_active_list",
    "generate_list",
    "get_config",
    "get_list_detail",
    "get_stats",
    "get_status",
    "interval_at",
    "list_annotations",
    "list_lists",
    "master_word",
    "next_wakeup_seconds_v2",
    "practice_rate",
    "rate_word",
    "refresh_example",
    "run_review_tick",
    "save_note",
    "update_config",
]