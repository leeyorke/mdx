"""复习系统 v2 测试（列表制 + 单词级毕业制）

覆盖 docs/review-v2-plan.md 的全部要点，全部跑在隔离的临时库上（不碰真实
``user.db``；v2 三张表与生词本都指到临时文件）：

1. 列表生成：随机抽样、排除活跃/已毕业词、唯一活跃约束、剩余不足额；
2. 评分：记得 star+1/stage+1、忘了 star−1/stage 归零、边界（star 1 与 15、stage 0 与 MAX）；
3. 毕业：star 达 15 自动毕业、「已掌握」直接毕业、毕业词不再排期/不进新列表；
4. 列表自动归档：全词毕业 → archived + 自动生成下一个；
5. 归档重刷：只刷 review_count/last_reviewed_at，不动 star/stage/next_due_at；
6. 卡片全释义；常用义例句 prompt（format_common_senses）；
7. 注释收藏：累积多条、倒序、不写 vocabulary_words.note；
8. 单词本统计 total / mastered / unmastered 口径；
9. v2 调度只出 active 列表到期词（免打扰/一天一次/配额闸门）。

运行: uv run python -X utf8 script/test_review_v2.py
"""

import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# 测试期间不让 GoldenDict 监听随主 app 自动启动
os.environ["MDX_WATCH_AUTOSTART"] = "0"

import app.review.service_v2 as service_v2  # noqa: E402
import app.review.store_v2 as store_v2  # noqa: E402
import app.vocabulary as vocabulary  # noqa: E402
from app.review.constants import (  # noqa: E402
    GRADUATION_STAR,
    MAX_STAGE_V2,
    SRS_INTERVALS_MINUTES_V2,
)
from app.review.example import format_common_senses  # noqa: E402

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✔ {name}")
    else:
        FAIL += 1
        FAILURES.append(name)
        print(f"  ✘ {name} {detail}")


NOW = int(datetime(2026, 3, 10, 12, 0, 0).timestamp() * 1000)


# ── 夹具 ──────────────────────────────────────────────────────────────


def _setup(tmp: str):
    """把 v2 三张表 + 生词本都指到临时库。

    时钟冻结（``service_v2._now_ms → NOW``）由 :func:`_run` 统一打补丁：评分/毕业/
    归档里写的 ``last_rated_at`` / ``graduated_at`` / ``next_due_at`` 都基于 ``NOW``，
    断言才稳定（否则真实墙钟 > NOW，"按新 stage 顺延"这类时间点断言会差一个真实偏移）。
    """
    db_path = Path(tmp) / "review_v2.db"
    vocabulary.DB_FILE = db_path
    return db_path


def _add_words(names_translations) -> list[str]:
    """批量加生词（未复习），返回 ID 列表。"""
    ids = []
    for name, trans in names_translations:
        record, _created = vocabulary.add_word(name, trans)
        ids.append(record["id"])
    return ids


def _make_v2_enabled() -> None:
    """打开 v2 自己的提醒开关（通知用 mock，不真弹）。

    v2 是独立分支：提醒开关 / 免打扰 / 配额都读写 v2 自己的 ``v2_config``，
    不再借用 v1 的 config。
    """
    service_v2.update_config(
        {
            "enabled": True,
            "quiet_hours": {"enabled": False, "start": "23:00", "end": "08:00"},
        }
    )


def _reset_pending(active_id: str, word_ids) -> None:
    """把列表里仍在的词重置成「未待评分、未评过分、立即到期」，供下一轮调度重推。

    毕业词（词条已不在列表查询里返回为 None 的情形）直接跳过。
    """
    for wid in word_ids:
        item = store_v2.get_item(active_id, wid)
        if item is None:
            continue
        item["pending_review"] = False
        item["last_rated_at"] = None
        item["next_due_at"] = NOW
        store_v2.upsert_items([item])


# ── 1. 列表生成 ───────────────────────────────────────────────────────


def test_generate_list() -> None:
    print("\n[1] 列表生成")

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        ids = _add_words([(f"word{i}", f"释义{i}") for i in range(25)])

        # 唯一活跃列表约束：已有活跃列表时不重复生成
        first = service_v2.generate_list(now=NOW)
        check("第一次生成成功", first["created"] is True, first)
        check("默认收 20 词（候选 25 足额）", first["actual"] == 20, first)
        check("requested = 20", first["requested"] == 20)

        again = service_v2.generate_list(now=NOW)
        check("已有活跃列表时不重复生成", again["created"] is False and again["reason"] == "activeExists", again)

        active = store_v2.get_active_list()
        check("活跃列表唯一且存在", active is not None and active["status"] == "active")
        items = store_v2.list_items(active["id"])
        check("列表词条 20 个", len(items) == 20)
        check(
            "每词初始 star=1 / stage=0 / 立即到期",
            all(
                item["star"] == 1 and item["stage"] == 0 and item["next_due_at"] == NOW
                for item in items
            ),
        )
        # 抽中的词都在候选里、且不在活跃列表外重复
        check("抽中的词来自候选", {item["word_id"] for item in items} <= set(ids))

        # 排除已毕业词：把其中一个词毕业，再生成新列表时不该再选中它
        store_v2.archive_list(active["id"], NOW)  # 归档，腾出活跃名额
        graduated_id = items[0]["word_id"]
        vocabulary.mark_mastered(graduated_id)
        second = service_v2.generate_list(now=NOW)
        check("归档后能生成新列表", second["created"] is True, second)
        picked = {item["word_id"] for item in store_v2.list_items(store_v2.get_active_list()["id"])}
        check("已毕业（mastered）的词不再被选中", graduated_id not in picked, picked)

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        # 剩余不足额：只有 5 个候选，list_size 默认 20 → 按实际 5 个生成
        _add_words([(f"sparse{i}", f"释{i}") for i in range(5)])
        result = service_v2.generate_list(now=NOW)
        check("候选不足额按实际数生成", result["created"] is True and result["actual"] == 5, result)
        check("requested 仍是 20", result["requested"] == 20)

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        # 生词本为空 → 无候选
        result = service_v2.generate_list(now=NOW)
        check("无候选时不生成", result["created"] is False and result["reason"] == "noCandidates", result)


# ── 2. 评分 ───────────────────────────────────────────────────────────


def test_rating() -> None:
    print("\n[2] 评分（记得/忘了 + 边界）")

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        (wid,) = _add_words([("ephemeral", "adj. 短暂的")])
        service_v2.generate_list(now=NOW)
        active_id = store_v2.get_active_list()["id"]

        # 记得：star+1 / stage+1 / 到期按新 stage 顺延
        service_v2.rate_word(wid, "remembered", list_id=active_id)
        item = store_v2.get_item(active_id, wid)
        check(
            "记得 star+1 / stage+1",
            item["star"] == 2 and item["stage"] == 1,
            item,
        )
        check(
            "记得到期按新 stage 的间隔顺延",
            item["next_due_at"] == NOW + SRS_INTERVALS_MINUTES_V2[1] * 60_000,
            item["next_due_at"],
        )
        check("记得后 review_count+1、last_rated_at 刷新", item["review_count"] == 1 and item["last_rated_at"] == NOW)
        check("记得回写生词本 review_count", vocabulary.get_word(wid)["review_count"] == 1)

        # 忘了：star−1 / stage 归零 / 很快再见
        service_v2.rate_word(wid, "forgotten", list_id=active_id)
        item = store_v2.get_item(active_id, wid)
        check("忘了 star−1", item["star"] == 1, item["star"])
        check("忘了 stage 重置 0", item["stage"] == 0, item["stage"])
        check(
            "忘了到期按最近间隔（很快再见）",
            item["next_due_at"] == NOW + SRS_INTERVALS_MINUTES_V2[0] * 60_000,
        )

        # 边界：star 到 1 再忘了 → 下限 1（不再降）
        service_v2.rate_word(wid, "forgotten", list_id=active_id)
        item = store_v2.get_item(active_id, wid)
        check("忘了不会掉到 1 以下", item["star"] == 1, item["star"])

        # stage 封顶：一直记得，stage 不超过 MAX_STAGE_V2
        for _ in range(MAX_STAGE_V2 + 3):
            if store_v2.get_item(active_id, wid)["star"] >= GRADUATION_STAR:
                break
            service_v2.rate_word(wid, "remembered", list_id=active_id)
        item = store_v2.get_item(active_id, wid)
        check("stage 封顶 MAX_STAGE_V2", item["stage"] <= MAX_STAGE_V2, item["stage"])

        # 非法评分
        try:
            service_v2.rate_word(wid, "wrong", list_id=active_id)
            check("非法评分被拒绝", False)
        except ValueError:
            check("非法评分被拒绝", True)

        # 词不在列表 → None
        check("词不在列表时评分返回 None", service_v2.rate_word("nope", "remembered") is None)


# ── 3. 毕业 ───────────────────────────────────────────────────────────


def test_graduation() -> None:
    print("\n[3] 毕业（star 15 / 已掌握 / 不再进新列表）")

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        (wid,) = _add_words([("serendipity", "n. 意外发现珍奇事物的运气")])
        service_v2.generate_list(now=NOW)
        active_id = store_v2.get_active_list()["id"]

        # star 达 15 自动毕业：从 1 连续记得 14 次
        for _ in range(GRADUATION_STAR - 1):
            item = store_v2.get_item(active_id, wid)
            if item["graduated"]:
                break
            service_v2.rate_word(wid, "remembered", list_id=active_id)
        item = store_v2.get_item(active_id, wid)
        check("star 满 15 自动毕业", item["star"] == GRADUATION_STAR and item["graduated"] is True, item)
        check("毕业词 next_due_at 为空（不再排期）", item["next_due_at"] is None, item["next_due_at"])
        check("毕业词 graduated_at 写入", item["graduated_at"] == NOW, item["graduated_at"])
        # 毕业记进生词本（mastered_at + note）
        record = vocabulary.get_word(wid)
        check("毕业在生词本记 mastered_at", record["mastered_at"] is not None, record)
        check("毕业写「已掌握」备注", (record["note"] or "").strip() != "", record["note"])
        # 毕业词不进到期/待评分查询
        check("毕业词不进到期查询", wid not in {i["word_id"] for i in store_v2.list_due_items(active_id, NOW + 10**9)})
        check("毕业词不进待评分查询", wid not in {i["word_id"] for i in store_v2.list_pending_items(active_id)})

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        (wid,) = _add_words([("luminate", "v. 发亮")])
        service_v2.generate_list(now=NOW)
        active_id = store_v2.get_active_list()["id"]

        # 「已掌握」按钮：直接 star=15 毕业归档
        result = service_v2.master_word(wid, list_id=active_id)
        check("已掌握返回毕业结果", result is not None and result["graduated"] is True, result)
        item = store_v2.get_item(active_id, wid)
        check("已掌握后 star=15、已毕业", item["star"] == GRADUATION_STAR and item["graduated"] is True, item)
        check("已掌握写生词本 mastered_at", vocabulary.get_word(wid)["mastered_at"] is not None)
        check("已掌握后不再排期", item["next_due_at"] is None)

        # 词不在列表 → 404 路径（service 返回 None）
        check("已掌握对不在列表的词返回 None", service_v2.master_word("nope") is None)


# ── 4. 列表自动归档 ───────────────────────────────────────────────────


def test_auto_archive() -> None:
    print("\n[4] 列表自动归档 + 生成下一个")

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        ids = _add_words([(f"w{i}", f"释{i}") for i in range(25)])
        service_v2.generate_list(now=NOW)
        first = store_v2.get_active_list()

        # 全词毕业 → 列表自动归档 + 自动生成下一个
        first_ids = [i["word_id"] for i in store_v2.list_items(first["id"])]
        for wid in first_ids:
            service_v2.master_word(wid, list_id=first["id"])

        archived = store_v2.get_list(first["id"])
        check("全词毕业 → 列表自动归档", archived["status"] == "archived" and archived["archived_at"] == NOW, archived)
        nxt = store_v2.get_active_list()
        check("自动生成下一个活跃列表", nxt is not None and nxt["id"] != first["id"], nxt)
        check("新列表序号递增", nxt["seq"] > first["seq"], (first["seq"], nxt["seq"]))
        # 新列表排除已毕业词（首列表的词都 mastered 了，不该再出现）
        new_ids = {i["word_id"] for i in store_v2.list_items(nxt["id"])}
        check("新列表排除已毕业词", new_ids.isdisjoint(set(first_ids)), new_ids)
        check("新列表收剩余候选（25-20=5）", len(new_ids) == 5, len(new_ids))

        # _maybe_archive 对未满的列表不动
        check("未全毕业的列表不归档", service_v2._maybe_archive(nxt["id"], NOW) is False)


# ── 5. 归档重刷（纯练习）─────────────────────────────────────────────


def test_practice_rebrush() -> None:
    print("\n[5] 归档列表重刷（纯练习）")

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        (wid,) = _add_words([("verdict", "n. 裁决")])
        service_v2.generate_list(now=NOW)
        active_id = store_v2.get_active_list()["id"]
        service_v2.master_word(wid, list_id=active_id)  # 毕业 → 列表归档
        vocab_before = vocabulary.get_word(wid)
        item_before = store_v2.get_item(active_id, wid)

        practice = service_v2.build_practice_session(active_id, now=NOW)
        check("归档列表能组出重刷会话", practice["state"] == "ready" and practice["practice"] is True, practice)
        check("重刷会话含该词", wid in {w["word_id"] for w in practice["words"]})

        # 纯练习评分：只刷生词本次数/时间，不动 v2 进度
        service_v2.practice_rate(wid, list_id=active_id)
        vocab_after = vocabulary.get_word(wid)
        item_after = store_v2.get_item(active_id, wid)
        check("重刷刷新生词本 review_count", vocab_after["review_count"] == vocab_before["review_count"] + 1)
        check("重刷刷新生词本 last_reviewed_at", vocab_after["last_reviewed_at"] is not None)
        check("重刷不动 star", item_after["star"] == item_before["star"])
        check("重刷不动 stage", item_after["stage"] == item_before["stage"])
        check("重刷不动 next_due_at", item_after["next_due_at"] == item_before["next_due_at"])
        check("重刷不动 graduated", item_after["graduated"] is item_before["graduated"])

        # 归档列表的评分走 rate_word 也自动落到纯练习路径
        service_v2.rate_word(wid, "remembered", list_id=active_id)
        item_again = store_v2.get_item(active_id, wid)
        check("归档列表评分不改变进度", item_again["star"] == item_before["star"] and item_again["stage"] == item_before["stage"])

        # 不存在的列表
        check("不存在的列表重刷返回 empty", service_v2.build_practice_session("nope", now=NOW)["state"] == "empty")


# ── 6. 卡片 / 常用义例句 prompt ──────────────────────────────────────


def test_card_and_common_senses() -> None:
    print("\n[6] 卡片全释义 + 常用义例句 prompt")

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        (wid,) = _add_words([("ephemeral", "adj. 短暂的")])
        service_v2.generate_list(now=NOW)
        active_id = store_v2.get_active_list()["id"]

        # 卡片：全释义（词典未收录该假词 → definition 为 None，但 translation 透出）
        card = service_v2.build_card(wid, active_id)
        check("卡片能组出来", card is not None and card["word"] == "ephemeral", card)
        check("卡片带星级与毕业上限", card["star"] == 1 and card["graduation_star"] == GRADUATION_STAR, card)
        check("卡片带注释列表（初始为空）", card["annotations"] == [], card["annotations"])

    # 常用义 prompt：从词典 senses 里挑最常用的前 2 个
    senses = [
        {"number": "1", "definition": "lasting for a very short time", "chinese_definition": "短暂的", "pos": "adjective"},
        {"number": "2", "definition": "short-lived", "chinese_definition": "短命的", "pos": "adjective"},
        {"number": "3", "definition": "a rare obscure sense", "chinese_definition": "偏僻义", "pos": "adjective"},
    ]
    text, pos = format_common_senses(senses)
    check("常用义只取前 2 条", "1." in text and "2." in text and "3." not in text, text)
    check("常用义带词性", pos == "adjective", pos)
    check("常用义带中英释义", "短暂的" in text and "lasting for a very short time" in text, text)

    empty_text, empty_pos = format_common_senses(None)
    check("无 senses 返回空（退回普通 prompt）", empty_text == "" and empty_pos == "", (empty_text, empty_pos))


# ── 7. 注释收藏 ───────────────────────────────────────────────────────


def test_annotations() -> None:
    print("\n[7] 注释收藏（累积/倒序/不写 note）")

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        (wid,) = _add_words([("ephemeral", "adj. 短暂的")])
        note_before = vocabulary.get_word(wid)["note"]

        a1 = service_v2.add_annotation(word_id=wid, kind="definition", content="**短暂的**：核心义", list_id="L1", )
        check("收藏释义成功", a1 is not None and a1["kind"] == "definition", a1)
        # 时间戳不同才能验证倒序：手动造两条不同 created_at
        a2 = store_v2.add_annotation(
            word_id=wid, word="ephemeral", kind="example", content="`ephemeral` 常见搭配", source_list="L1", now=NOW + 1000
        )
        a3 = store_v2.add_annotation(
            word_id=wid, word="ephemeral", kind="grammar", content="# 语法\n- 不可数", source_list=None, now=NOW + 2000
        )

        annotations = service_v2.list_annotations(wid)
        check("累积多条（3 条）", len(annotations) == 3, len(annotations))
        check("按时间倒序", [a["id"] for a in annotations] == [a3["id"], a2["id"], a1["id"]], [a["created_at"] for a in annotations])
        check("kind 种类齐全", {a["kind"] for a in annotations} == {"definition", "example", "grammar"})

        # 不写 vocabulary_words.note
        check("收藏不改动生词本 note", vocabulary.get_word(wid)["note"] == note_before)

        # 非法 kind 归到 definition；空内容拒绝
        weird = service_v2.add_annotation(word_id=wid, kind="bogus", content="x", list_id=None)
        check("非法 kind 归到 definition", weird["kind"] == "definition", weird)
        check("空内容收藏返回 None", service_v2.add_annotation(word_id=wid, kind="example", content="   ") is None)
        check("词不在生词本收藏返回 None", service_v2.add_annotation(word_id="nope", kind="example", content="x") is None)

        # 删除
        check("删除一条注释成功", service_v2.delete_annotation(a1["id"]) is True)
        check("删除后剩 3 条", len(service_v2.list_annotations(wid)) == 3)
        check("删除不存在的注释返回 False", service_v2.delete_annotation("nope") is False)


# ── 8. 单词本统计 ─────────────────────────────────────────────────────


def test_stats() -> None:
    print("\n[8] 单词本统计 total/mastered/unmastered")

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        ids = _add_words([(f"w{i}", f"释{i}") for i in range(6)])
        stats = service_v2.get_stats()
        check("total = 生词本总数", stats["total"] == 6, stats)
        check("初始 mastered = 0", stats["mastered"] == 0, stats)
        check("初始 unmastered = 6", stats["unmastered"] == 6, stats)

        # 毕业 2 个 → mastered=2、unmastered=4
        service_v2.generate_list(now=NOW)
        active_id = store_v2.get_active_list()["id"]
        for wid in [i["word_id"] for i in store_v2.list_items(active_id)][:2]:
            service_v2.master_word(wid, list_id=active_id)
        stats = service_v2.get_stats()
        check("毕业 2 个后 mastered=2", stats["mastered"] == 2, stats)
        check("unmastered = total - mastered", stats["unmastered"] == 4, stats)
        check("total 不变", stats["total"] == 6, stats)


# ── 9. v2 调度 ────────────────────────────────────────────────────────


def test_v2_scheduler() -> None:
    print("\n[9] v2 调度（只出活跃列表到期词 + 闸门）")

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        ids = _add_words([(f"w{i}", f"释{i}") for i in range(25)])
        service_v2.generate_list(now=NOW)
        active_id = store_v2.get_active_list()["id"]
        list_word_ids = [i["word_id"] for i in store_v2.list_items(active_id)]

        # 提醒开关关着（默认 enabled=False）→ 不推送
        outcome = service_v2.run_review_tick(now=NOW)
        check("提醒关着时不推送", outcome["pushed"] == 0 and outcome["stopped_because"] == "disabled", outcome)

        _make_v2_enabled()

        calls: list[dict] = []

        def fake_notify(count, words, launch_url):
            calls.append({"count": count, "words": list(words), "launch_url": launch_url})
            return True

        # 到期词全部推送（通知只报数量，不列具体词）
        with mock.patch.object(service_v2, "send_batch_notification", fake_notify):
            outcome = service_v2.run_review_tick(now=NOW)
        check("一批只发一条通知", outcome["pushed"] == 1 and len(calls) == 1, outcome)
        check("通知覆盖活跃列表全部到期词", outcome["words"] == 20, outcome)
        check("通知正文不列具体词", calls[0]["words"] == [], calls[0]["words"])
        check("通知打开 v2 复习页面", "/review/v2" in calls[0]["launch_url"], calls[0]["launch_url"])

        # 推送后标记待评分
        items = {i["word_id"]: i for i in store_v2.list_items(active_id)}
        check(
            "推送后标记待评分 + 记推送次数",
            all(i["pending_review"] and i["push_count"] == 1 and i["last_notified_at"] == NOW for i in items.values()),
        )
        check("统计记下这批词数", service_v2._today_notified_count(NOW) == 20)

        # 一天一次：当天已推送过 → 不再发第二条
        calls.clear()
        _reset_pending(active_id, list_word_ids)  # 清掉待评分，模拟已走完
        with mock.patch.object(service_v2, "send_batch_notification", fake_notify):
            outcome = service_v2.run_review_tick(now=NOW)
        check("当天已提醒过 → 不发第二条", outcome["pushed"] == 0 and outcome["stopped_because"] == "alreadyNotified", outcome)
        check("没有第二条通知", len(calls) == 0)

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        _make_v2_enabled()
        # 无活跃列表 → noActiveList
        outcome = service_v2.run_review_tick(now=NOW)
        check("无活跃列表时不推送", outcome["stopped_because"] == "noActiveList", outcome)

    with tempfile.TemporaryDirectory() as tmp:
        _setup(tmp)
        _add_words([(f"w{i}", f"释{i}") for i in range(20)])
        service_v2.generate_list(now=NOW)
        active_id = store_v2.get_active_list()["id"]
        list_word_ids = [i["word_id"] for i in store_v2.list_items(active_id)]
        _make_v2_enabled()
        # 免打扰时段内不推送（不改到期）
        service_v2.update_config({"quiet_hours": {"enabled": True, "start": "00:00", "end": "23:59"}})
        before = {i["word_id"]: i["next_due_at"] for i in store_v2.list_items(active_id)}
        outcome = service_v2.run_review_tick(now=NOW)
        after = {i["word_id"]: i["next_due_at"] for i in store_v2.list_items(active_id)}
        check("免打扰时段内不推送", outcome["pushed"] == 0 and outcome["stopped_because"] == "quietHours", outcome)
        check("免打扰不改词的到期时间", before == after)

        # 不再设每日配额：当天全部到期词一次进这条通知（无「超额推迟」概念）
        service_v2.update_config(
            {"quiet_hours": {"enabled": False, "start": "23:00", "end": "08:00"}}
        )
        store_v2.save_stats({})  # 重置「一天一次」闸门（清空当天统计）
        _reset_pending(active_id, list_word_ids)
        calls.clear()

        def fake_notify2(count, words, launch_url):
            calls.append({"count": count})
            return True

        with mock.patch.object(service_v2, "send_batch_notification", fake_notify2):
            outcome = service_v2.run_review_tick(now=NOW)
        check("无配额一批推完全部到期词", outcome["pushed"] == 1 and outcome["words"] == 20, outcome)
        check("无超额推迟", outcome["deferred"] == 0, outcome)

        # 推送失败：不占阶梯、不计额度
        store_v2.save_stats({})  # 再次清空当天统计，重置「一天一次」闸门
        _reset_pending(active_id, list_word_ids)

        def failing_notify(count, words, launch_url):
            raise RuntimeError("通知发送失败")

        with mock.patch.object(service_v2, "send_batch_notification", failing_notify):
            outcome = service_v2.run_review_tick(now=NOW)
        check("推送失败不推送", outcome["pushed"] == 0 and outcome["failed"] == 20, outcome)
        check("推送失败不计当天额度", service_v2._today_notified_count(NOW) == 0)
        items = {i["word_id"]: i for i in store_v2.list_items(active_id)}
        check(
            "推送失败不占阶梯位置（stage 不动、仍可再试）",
            all(not i["pending_review"] and i["stage"] == 0 for i in items.values()),
        )


_NOW_PATCHER = None


def _run(test_fn) -> None:
    """跑一个测试函数：进/出各一次补丁（隔离临时库 + 冻结时钟）。"""
    global _NOW_PATCHER
    _NOW_PATCHER = mock.patch.object(service_v2, "_now_ms", return_value=NOW)
    _NOW_PATCHER.start()
    try:
        test_fn()
    finally:
        _NOW_PATCHER.stop()
        _NOW_PATCHER = None


def main() -> int:
    for fn in (
        test_generate_list,
        test_rating,
        test_graduation,
        test_auto_archive,
        test_practice_rebrush,
        test_card_and_common_senses,
        test_annotations,
        test_stats,
        test_v2_scheduler,
    ):
        _run(fn)

    print("\n" + "=" * 48)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    if FAILURES:
        print("失败项：")
        for name in FAILURES:
            print(f"  - {name}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())