"""LDOCE6 英英词典模块测试

覆盖（对齐 docs/ldoce6-api-feature.md §7 测试清单）：
1. 数据层 query_word_en：run 多词性（verb+noun 同条）、China 专名不被小写回退误伤、
   RUN 经 .lower() 回退、hello 无 verb_table 不报错（字段可选）、@@@LINK= 重定向跟随、
   未收录词返回 None
2. 纯函数 parse_ldoce6_entry：字段齐全、例句文本不含 `·` 项目符号、跨 span 直连不插空格
3. search_words_en 前缀搜索
4. 纯英英硬校验：解析结果全文无中文字符（红线）
5. API 路由：/api/ldoce6/word/{word}（200 / 404 / full 开关）、/api/ldoce6/search

运行: uv run python -X utf8 script/test_ldoce6.py
"""

import json
import os
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# 不随主 app 自动启动监听（本测试不涉及监听，避免副作用）
os.environ["MDX_WATCH_AUTOSTART"] = "0"

from app.ldoce6 import (  # noqa: E402
    parse_ldoce6_entry,
    query_word_en,
    search_words_en,
)
from app.main import app as fastapi_app  # noqa: E402

PASS = 0
FAIL = 0
FAILURES = []

# 纯英英硬校验用：任何中文字符都不该出现在英英词条解析结果里
_CJK = re.compile(r"[\u4e00-\u9fff]")

# 极小 LDOCE6 结构样本（用于纯函数测试，不依赖 1GB 词典库）
SAMPLE_HTML = (
    '<span class="entry"><span class="entryhead">'
    '<span class="hwd">testword</span>'
    '<span class="proncodes"><span class="neutral">/</span>'
    '<span class="pron">testw&#601;rd</span><span class="neutral">/</span></span>'
    '<span class="level tooltip">&#9679;&#9679;&#9679;</span>'
    '<span class="freq">S1</span><span class="pos">noun</span>'
    '<a href="sound://hwd/bre/1/a.mp3"><img src="img/spkr_r.png"></a>'
    '<span class="buttons"><span class="popup-button">Word Origin</span>'
    '<div class="at-link"><span class="entry"><span class="popheader popetym">WORD ORIGIN</span>'
    '<span class="hyphenation">testword</span>'
    '<div class="etymology"><b>Origin:</b></div>'
    '<span class="etymsense"><span class="etymorigin">old root</span></span>'
    '</span></div></span></span>'
    '<a name="anchor"></a>'
    '<span class="sense"><span class="sensenum">1</span>'
    '<span class="signpost">a sign</span>'
    '<span class="def">a definition of <span class="nondv">'
    '<span class="refhwd">crossref</span><span class="suffix">s</span></span></span>'
    '<span class="neutral">:</span>'
    '<span class="example"><a href="sound://exa/bre/1/b.mp3"><img src="img/spkr_g.png"></a>'
    '<span class="neutral">&#183; </span>An example sentence.</span>'
    '<span class="example">Another <span class="colloinexa">key phrase</span> here.</span>'
    '<span class="f2nbox"><span class="heading">Register</span>'
    '<span class="expl">informal use <span class="example">'
    '<span class="neutral">&#183; </span>Register example.</span></span></span>'
    '</span></span>'
)


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✔ {name}")
    else:
        FAIL += 1
        FAILURES.append(name)
        print(f"  ✘ {name} {detail}")


def assert_no_cjk(name: str, obj) -> None:
    """纯英英硬校验：序列化后全文无中文字符"""
    text = json.dumps(obj, ensure_ascii=False)
    m = _CJK.search(text)
    check(name, m is None, f"发现中文字符 {m.group(0)!r}" if m else "")


# ── 1. 数据层 query_word_en ───────────────────────────────────────────


def test_query_word_en() -> None:
    print("[1] query_word_en：多词性 / 大小写回退 / 重定向 / 未收录")

    run = query_word_en("run")
    check("run 命中", run is not None and "senses" in run)
    senses = (run or {}).get("senses", [])
    pos_set = {s.get("pos") for s in senses}
    check("run senses 同时含 verb 与 noun（多词性同条）",
          "verb" in pos_set and "noun" in pos_set, f"pos={pos_set}")
    check("run 顶层 pos 聚合为 'verb | noun'", (run or {}).get("pos") == "verb | noun",
          repr((run or {}).get("pos")))
    check("run 含 verb_table（动词变位）", "verb_table" in (run or {}))
    check("run 含 phrasal_verbs", len((run or {}).get("phrasal_verbs", [])) > 0)
    check("run 词频 stars=3", (run or {}).get("frequency", {}).get("stars") == 3)
    assert_no_cjk("run 解析结果无中文", run)

    china = query_word_en("China")
    check("China 命中专名词条", china is not None and china.get("headword") == "China",
          repr((china or {}).get("headword")))
    china_def = " ".join(s.get("definition", "") for s in (china or {}).get("senses", []))
    check("China 是专名释义（含 eastern Asia）", "eastern Asia" in china_def,
          china_def[:60])
    assert_no_cjk("China 解析结果无中文", china)

    # 大小写回退不误伤：china（普通词义）与 China（专名）是不同词条
    lower_china = query_word_en("china")
    check("china 命中普通词义（headword 小写）",
          lower_china is not None and lower_china.get("headword") == "china",
          repr((lower_china or {}).get("headword")))

    run_upper = query_word_en("RUN")
    check("RUN 经 .lower() 回退命中 run",
          run_upper is not None and run_upper.get("headword") == "run"
          and "senses" in run_upper,
          repr((run_upper or {}).get("headword")))

    hello = query_word_en("hello")
    check("hello 命中", hello is not None and "senses" in hello)
    check("hello 无 verb_table 时不报错（字段可选）", "verb_table" not in (hello or {}))
    assert_no_cjk("hello 解析结果无中文", hello)

    # @@@LINK= 重定向：10% → 5 percent/5%/10 percent/10%（交叉引用块）
    pct = query_word_en("10%")
    check("10% 重定向跟随到目标释义（senses 非空）",
          pct is not None and len(pct.get("senses", [])) > 0,
          f"got {pct}")
    assert_no_cjk("10% 重定向解析结果无中文", pct)

    # ── 词形还原兜底（docs/ldoce6-api-lemmatize.md §6）──────────────────
    harms = query_word_en("harms")
    check("harms 词形还原命中（senses 非空）",
          harms is not None and len(harms.get("senses", [])) > 0, f"got {harms}")
    check("harms headword == harm（不覆盖 headword）",
          (harms or {}).get("headword") == "harm", repr((harms or {}).get("headword")))
    check("harms 带 queried_word == 'harms'",
          (harms or {}).get("queried_word") == "harms", repr((harms or {}).get("queried_word")))
    assert_no_cjk("harms 解析结果无中文", harms)

    studies = query_word_en("studies")
    check("studies 规则还原命中 study（-ies→-y）",
          (studies or {}).get("headword") == "study"
          and (studies or {}).get("queried_word") == "studies",
          repr((studies or {}).get("headword")))

    # 不规则变化兜底：eaten 在 LDOCE6 里不是键（无独立词条），经 LemmaJet 还原到 eat
    eaten = query_word_en("eaten")
    check("eaten 不规则还原命中 eat（经 fallback，queried_word=eaten）",
          (eaten or {}).get("headword") == "eat"
          and (eaten or {}).get("queried_word") == "eaten",
          repr((eaten or {}).get("headword")))

    # went/geese/better 在 LDOCE6 里**本就是键**（§1 实测），按设计「精确查优先」直接返回
    # 自身词条、查询成功且不带 queried_word——还原兜底只在「查不到」时触发，不误伤正常查询。
    # 这里验证它们查询成功（不 404），并单独验证 LemmaJet 的不规则还原能力。
    from lemmajet.lemmatizer.en import lemmatize as _lem
    check("LemmaJet 不规则：went→go / geese→goose / better→good",
          _lem("went") == "go" and _lem("geese") == "goose" and _lem("better") == "good",
          f'{_lem("went")}/{_lem("geese")}/{_lem("better")}')
    for w in ("went", "geese", "better"):
        r = query_word_en(w)
        check(f"{w}（本身是键）查询成功且不带 queried_word",
              r is not None and len(r.get("senses", [])) > 0 and "queried_word" not in r,
              repr((r or {}).get("headword")))

    # running 本就是键，正常命中且不带 queried_word（验证未回归、原形不被误伤）
    running = query_word_en("running")
    check("running 本就是键，命中且不带 queried_word",
          running is not None and "senses" in running and "queried_word" not in running,
          repr((running or {}).get("headword")))

    # 大小写行为不变：China 专名 / RUN 小写回退都不走还原、不带 queried_word
    check("China 专名词条不带 queried_word", "queried_word" not in (query_word_en("China") or {}))
    run_upper = query_word_en("RUN")
    check("RUN 经小写回退命中且不带 queried_word",
          (run_upper or {}).get("headword") == "run"
          and "queried_word" not in (run_upper or {}),
          repr((run_upper or {}).get("headword")))

    check("未收录词返回 None", query_word_en("zzzznotaword") is None)


# ── 2. 纯函数 parse_ldoce6_entry ─────────────────────────────────────


def test_parse_entry() -> None:
    print("[2] parse_ldoce6_entry：纯函数解析（样本 HTML，不依赖词典库）")

    d = parse_ldoce6_entry(SAMPLE_HTML)
    check("headword 提取", d.get("headword") == "testword", repr(d.get("headword")))
    check("音标提取", d.get("phonetics", {}).get("brE") == "/testwərd/",
          repr(d.get("phonetics")))
    check("词头发音地址提取", d.get("audio", {}).get("brE") == "sound://hwd/bre/1/a.mp3",
          repr(d.get("audio")))
    check("词频 stars=3 / spoken=S1",
          d.get("frequency", {}).get("stars") == 3
          and d.get("frequency", {}).get("spoken") == "S1",
          repr(d.get("frequency")))
    check("词性提取", d.get("pos") == "noun", repr(d.get("pos")))
    check("senses 非空", len(d.get("senses", [])) == 1)

    sense = (d.get("senses") or [{}])[0]
    check("释义编号", sense.get("number") == "1", repr(sense.get("number")))
    check("路标 signpost", sense.get("signpost") == "a sign", repr(sense.get("signpost")))
    # 跨 span 直连不插空格：crossref + suffix s -> crossrefs
    check("定义跨 span 直连（crossrefs 不被拆成 crossref s）",
          "crossrefs" in sense.get("definition", "")
          and "crossref s" not in sense.get("definition", ""),
          repr(sense.get("definition")))
    examples = sense.get("examples", [])
    check("例句提取", len(examples) >= 2, f"got {examples}")
    all_example_text = " ".join(e.get("text", "") for e in examples)
    check("例句文本不含 `·` 项目符号", "·" not in all_example_text,
          repr(all_example_text))
    check("例句文本不含 `:` 分隔符残留", ": " not in all_example_text,
          repr(all_example_text))
    check("例句发音地址提取",
          any(e.get("audio") == "sound://exa/bre/1/b.mp3" for e in examples),
          repr(examples))
    check("搭配 colloinexa 提取", "key phrase" in sense.get("collocations", []),
          repr(sense.get("collocations")))
    # f2nbox（Register 语域框）内的例句不该混进主例句列表
    check("语域框内例句不混入主例句",
          all("Register example" not in e.get("text", "") for e in examples),
          repr(examples))
    check("词源提取（去掉弹层标题与连字提示）",
          "Origin:" in d.get("word_origin", "")
          and "WORD ORIGIN" not in d.get("word_origin", "")
          and d.get("word_origin", "").strip() != "testword",
          repr(d.get("word_origin")))
    assert_no_cjk("样本解析结果无中文", d)


def test_parse_real_entry() -> None:
    print("[3] parse_ldoce6_entry：真实词条（abandon，弹层大块默认裁剪）")

    abandon = query_word_en("abandon")
    check("abandon 命中且多义项", abandon is not None and len(abandon.get("senses", [])) >= 5,
          f"senses={len((abandon or {}).get('senses', []))}")
    # 默认（非 full）不返回弹层大块（语料例句 / 他库例句 / Thesaurus）
    check("默认裁剪弹层大块（无 popups 键）", "popups" not in (abandon or {}))
    full = query_word_en("abandon", full=True)
    check("full=true 返回弹层大块（含 CORPUS）",
          any("CORPUS" in k.upper() for k in (full or {}).get("popups", {})),
          repr(list((full or {}).get("popups", {}).keys())))
    assert_no_cjk("abandon 解析结果无中文", abandon)


# ── 3. search_words_en ────────────────────────────────────────────────


def test_search() -> None:
    print("[4] search_words_en：前缀搜索")

    results = search_words_en("aban", 10)
    check("aban 返回 ≤10 条", len(results) <= 10, f"got {len(results)}")
    check("aban 结果均以 aban 开头", all(r.startswith("aban") for r in results),
          repr(results))
    check("aban 含 abandon", "abandon" in results, repr(results))
    check("limit 生效（1 条）", len(search_words_en("aban", 1)) == 1)
    # 大写前缀也被服务端小写后匹配
    check("大写前缀 ABAN 同样匹配", all(r.startswith("aban") for r in search_words_en("ABAN", 10)))


# ── 4. API 路由 ───────────────────────────────────────────────────────


def test_api() -> None:
    print("[5] API 路由：/api/ldoce6/word、/api/ldoce6/search")
    from fastapi.testclient import TestClient

    with TestClient(fastapi_app) as client:
        r = client.get("/api/ldoce6/word/run")
        check("GET /api/ldoce6/word/run 200", r.status_code == 200)
        body = r.json()
        check("run 响应含 verb|noun 全释义", body.get("pos") == "verb | noun"
              and len(body.get("senses", [])) > 0, repr(body.get("pos")))
        assert_no_cjk("run API 响应无中文", body)

        r = client.get("/api/ldoce6/word/China")
        check("GET /api/ldoce6/word/China 返回专名",
              r.status_code == 200 and r.json().get("headword") == "China",
              repr(r.json().get("headword")))

        r = client.get("/api/ldoce6/word/zzzznotaword")
        check("未收录词 404", r.status_code == 404)
        check("404 文案风格一致", "未找到单词" in r.json().get("detail", ""),
              repr(r.json()))

        r = client.get("/api/ldoce6/word/run", params={"full": "true"})
        check("full=true 响应含弹层大块",
              r.status_code == 200 and "popups" in r.json())

        r = client.get("/api/ldoce6/search", params={"q": "aban", "limit": 5})
        check("GET /api/ldoce6/search 200", r.status_code == 200)
        j = r.json()
        check("search 返回 query/results/count",
              j.get("query") == "aban" and len(j.get("results", [])) == 5
              and j.get("count") == 5, repr(j))
        check("search 结果均以 aban 开头", all(x.startswith("aban") for x in j["results"]))

        # limit 越界校验（>100 报 422）
        r = client.get("/api/ldoce6/search", params={"q": "a", "limit": 101})
        check("limit>100 报 422", r.status_code == 422)

        # 根端点列出 LDOCE6 入口
        r = client.get("/")
        eps = r.json().get("endpoints", {})
        check("根端点含 LDOCE6 入口",
              any("ldoce6" in v for v in eps.values()), repr(eps))


def main() -> int:
    test_query_word_en()
    test_parse_entry()
    test_parse_real_entry()
    test_search()
    test_api()

    print()
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    if FAILURES:
        print("失败项:", FAILURES)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
