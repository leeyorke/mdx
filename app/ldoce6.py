"""LDOCE6 英英词典查询模块 - 封装朗文当代高级英语辞典第 6 版（英英版）的查询与解析

数据源：项目根目录 `LDOCE6EnEn.db`（1156 MB，只读），表结构 `mdx(entry, paraphrase)`
+ 索引 `mdx_entry_index(entry)`，与 `oaldpe.db` 同属 Mdx→SQLite 转换格式。

与现有 OALD 链路（`app/dictionary.py`）**互不干扰**：
- OALD 键不区分大小写、查询前 `.lower()`；LDOCE6 键大小写敏感、专名与普通词各有
  独立键（`China` / `china`），**必须先精确查原词、未命中再退 `.lower()`**（见 §大小写回退）。
- LDOCE6 正文纯英英，无需像 CALD4 那样剔除中文节点。

HTML 结构（第三套选择器，与 OALD `h1.headword/span.sense`、CALD4 `div.cald4/span.kk`
都不同，全部经实测确认）：
    词条根      span.entry（同形词合并在同一条 paraphrase 里，可能是多个 span.entry 兄弟块）
    词头        span.hwd（连字提示 span.hyphenation，同形词序号 span.homnum）
    音标        span.proncodes > span.pron（英）/ span.amevarpron（美变体）
    词频        span.level.tooltip（●●● 点数）/ span.freq（S1/W1）/ span.ac（AWL）
    词性        span.pos（entryhead 内，同形词块各一份）
    释义        span.def（正文）/ span.signpost（路标）
    例句        span.example（span.neutral 是例句前的 `·` 项目符号，需剔除）
    释义编号    span.sensenum（Entry menu 与正文两处出现，见 §sensenum 二义）
    搭配        span.colloinexa
    语域        span.registerlab
    短语动词    span.phrvbentry > span.phrvbhwd
    动词变位    span.inflections（entryhead 内 pasttense/pastpart/prespart）+ 变位表 table
    词源        div.at-link > span.entry > span.popheader.popetym（弹层）
    弹层大块    div.at-link（Entry menu / CORPUS / THESAURUS / WORD FAMILY 等，默认裁剪）

关键点：**`div.at-link` 是弹层容器**（词源、Entry menu、语料例句、他库例句、Thesaurus、
搭配、词族……全部藏在 entryhead 的 buttons 里）。解析时一律只认「不在 div.at-link 内」的
顶层 `span.entry` 块与其直接子级，天然绕开所有弹层大块——这正是默认响应不臃肿的原因；
`?full=true` 才把弹层内容作为附加字段返回。
"""

import re
import sqlite3
from pathlib import Path

from bs4 import BeautifulSoup
from lemmajet.lemmatizer.en import lemmatize

from app.mdx_codec import decode_value

# 重定向标记与最大跳转次数（防环）
_LINK_PREFIX = "@@@LINK="
MAX_REDIRECTS = 5

# 语域/语法标记等弹层外的杂类 span，提取释义/例句文本时要剔除的"非正文"类名
# （neutral 是 `·` 项目符号与 `:` 分隔符；arrow 是折叠箭头 `►`；aux 是变位表助动词）
_NOISE_CLASSES = {"neutral", "arrow", "sensenum", "infllab"}

# 词形还原兜底只对「全小写纯字母」词生效：含数字/空格/连字符/大写的不还原，
# 交给既有大小写回退处理（如 `10%` 仍走 @@@LINK 路径、`China`/`RUN` 走原逻辑）。
_LEMMATIZABLE_RE = re.compile(r"^[a-z]+$")


def _get_db_path() -> str:
    """获取 LDOCE6 词典库路径（项目根目录），写法对齐 app/dictionary.py:_get_db_path()"""
    return str(Path(__file__).resolve().parent.parent / "LDOCE6EnEn.db")


def _connect() -> sqlite3.Connection:
    """只读打开词典库。

    - `mode=ro`：物理上杜绝误写（该库 1156 MB，只读访问）。
    - `text_factory` 用 utf-8 + replace 解码：防个别脏字节炸掉整条查询。
    """
    path = _get_db_path()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.text_factory = lambda b: b.decode("utf-8", "replace")
    return conn


# ── 文本工具 ──────────────────────────────────────────────────────────


def _clean_text(node) -> str:
    """取节点文本并折叠空白（HTML 里大量换行/缩进，需压成单空格）

    用 `get_text()`（分隔符为空串）而非 `get_text(" ")`：LDOCE6 的行内间距本就靠
    文本节点自身携带，跨 span 直连（如 refhwd `civilization` + suffix `s` →
    `civilizations`）不该被人为插空格。
    """
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text()).strip()


def _strip_noise(node) -> None:
    """就地剔除节点内的"非正文"噪声 span（项目符号 `·`、折叠箭头 `►`、释义编号等）"""
    for cls in _NOISE_CLASSES:
        for el in node.find_all("span", class_=cls):
            el.decompose()


def _clone_clean(node):
    """深拷贝节点并剔除弹层与噪声，返回一个干净的 BeautifulSoup 片段"""
    clone = BeautifulSoup(str(node), "html.parser")
    top = clone.find(True)  # 第一个真实标签
    if top is None:
        return clone
    for at in top.find_all("div", class_="at-link"):
        at.decompose()
    for a in top.find_all("a"):
        a.decompose()  # 发音按钮等，无正文文本
    _strip_noise(top)
    return clone


# ── 头部信息（音标 / 发音 / 词频 / 词性） ─────────────────────────────


def _parse_head(eh) -> dict:
    """解析 entryhead：音标、发音地址、词频（不含词性——词性在块循环里按同形词聚合）"""
    head: dict = {}

    # 音标：英 span.pron / 美变体 span.amevarpron（`$` 是共享前缀标记，去掉）
    pron = eh.find("span", class_="pron")
    if pron:
        head["phonetics_brE"] = f"/{pron.get_text(strip=True)}/"
    ame = eh.find("span", class_="amevarpron")
    if ame:
        variant = ame.get_text(strip=True).replace("$", "").strip()
        if variant:
            head["phonetics_amE"] = f"/{variant}/"

    # 发音地址：a[href^="sound://hwd/bre|ame/..."]，英美各一
    br_audio = eh.find("a", href=re.compile(r"^sound://hwd/bre/"))
    if br_audio:
        head["audio_brE"] = br_audio["href"]
    am_audio = eh.find("a", href=re.compile(r"^sound://hwd/ame/"))
    if am_audio:
        head["audio_amE"] = am_audio["href"]

    # 词频：level.tooltip 的 ● 点数；freq 是 S/W 等级；ac 是 AWL 学术词表标记
    frequency: dict = {}
    level = eh.find("span", class_="level")
    if level:
        stars = level.get_text(strip=True).count("●")
        if stars:
            frequency["stars"] = stars
    freqs = [f.get_text(strip=True) for f in eh.find_all("span", class_="freq")]
    spoken = next((f for f in freqs if f.startswith("S")), None)
    written = next((f for f in freqs if f.startswith("W")), None)
    if spoken:
        frequency["spoken"] = spoken
    if written:
        frequency["written"] = written
    ac = eh.find("span", class_="ac")
    if ac and ac.get_text(strip=True):
        frequency["academic"] = ac.get_text(strip=True)
    if frequency:
        head["frequency"] = frequency

    return head


# ── 释义 / 例句 / 搭配 / 语域 ─────────────────────────────────────────


def _own_def(sense) -> str:
    """取该 sense 自己的 span.def（排除嵌套子义 exponent、语域框 f2nbox 内的 def）"""
    for d in sense.find_all("span", class_="def"):
        if (
            d.find_parent("span", class_="exponent") is None
            and d.find_parent("span", class_="f2nbox") is None
            and d.find_parent("span", class_="sense") is sense
        ):
            return _clean_text(_clone_clean(d))
    return ""


def _own_examples(sense) -> list:
    """取该 sense 直接拥有的例句（排除子义 exponent、语域框 f2nbox 内的例句）"""
    out = []
    for ex in sense.find_all("span", class_="example"):
        if (
            ex.find_parent("span", class_="exponent") is not None
            or ex.find_parent("span", class_="f2nbox") is not None
            or ex.find_parent("span", class_="sense") is not sense
        ):
            continue
        audio_el = ex.find("a", href=re.compile(r"^sound://exa/"))
        audio = audio_el["href"] if audio_el else None
        text = _clean_text(_clone_clean(ex))
        if text:
            item = {"text": text}
            if audio:
                item["audio"] = audio
            out.append(item)
    return out


def _own_collocations(sense) -> list:
    """收集该 sense 内的搭配 span.colloinexa（去重、保序）"""
    seen = set()
    out = []
    for c in sense.find_all("span", class_="colloinexa"):
        text = _clean_text(c)
        if text and text.lower() not in seen:
            seen.add(text.lower())
            out.append(text)
    return out


def _own_register(sense) -> str:
    """取该 sense 的语域标签 span.registerlab（如 informal）"""
    for r in sense.find_all("span", class_="registerlab"):
        if r.find_parent("span", class_="f2nbox") is None:
            text = _clean_text(r)
            if text:
                return text
    return ""


def _sub_senses(sense) -> list:
    """收集该 sense 内折叠的子义（span.exponent > div.content），返回 [{definition, examples}]"""
    out = []
    for exp in sense.find_all("span", class_="exponent"):
        content = exp.find("div", class_="content")
        if content is None:
            continue
        sub: dict = {}
        d = content.find("span", class_="def")
        if d:
            sub["definition"] = _clean_text(_clone_clean(d))
        examples = []
        for ex in content.find_all("span", class_="example"):
            text = _clean_text(_clone_clean(ex))
            if text:
                examples.append({"text": text})
        if examples:
            sub["examples"] = examples
        if sub:
            out.append(sub)
    return out


def _parse_sense(sense, pos_text: str) -> dict | None:
    """解析单个正文释义块 span.sense → 结构化 dict；空块返回 None"""
    data: dict = {}
    if pos_text:
        data["pos"] = pos_text

    num = sense.find("span", class_="sensenum", recursive=False)
    if num is None:
        num = sense.find("span", class_="sensenum")
    if num:
        n = num.get_text(strip=True)
        if n:
            data["number"] = n

    sg = sense.find("span", class_="signpost")
    if sg:
        t = _clean_text(sg)
        if t:
            data["signpost"] = t

    definition = _own_def(sense)
    if definition:
        data["definition"] = definition

    register = _own_register(sense)
    if register:
        data["register"] = register

    examples = _own_examples(sense)
    if examples:
        data["examples"] = examples

    collocations = _own_collocations(sense)
    if collocations:
        data["collocations"] = collocations

    subsenses = _sub_senses(sense)
    if subsenses:
        data["subsenses"] = subsenses

    return data or None


# ── 词源 / 动词变位 / 短语动词 ────────────────────────────────────────


def _extract_word_origin(block) -> str:
    """从弹层 div.at-link > span.popheader.popetym 提取词源文本（去掉弹层标题）"""
    header = block.select_one("div.at-link span.popheader.popetym")
    if header is None:
        return ""
    at_link = header.find_parent("div", class_="at-link")
    inner = at_link.find("span", class_="entry") if at_link else None
    if inner is None:
        return ""
    for h in inner.find_all("span", class_="popheader"):
        h.decompose()
    for hy in inner.find_all("span", class_="hyphenation"):
        hy.decompose()
    for hn in inner.find_all("span", class_="homnum"):
        hn.decompose()  # 词源弹层里带同形词序号（"1Origin:..."），去掉
    return _clean_text(inner)


def _extract_verb_table(block) -> dict | None:
    """从 entryhead 的 span.inflections 提取动词变位表（simple/past/过去分词/现在分词）"""
    infl = block.select_one("span.entryhead > span.inflections")
    if infl is None:
        return None
    table: dict = {}

    def _grab(cls: str) -> str:
        el = infl.find("span", class_=cls)
        if el is None:
            return ""
        # 去掉 infllab（"past tense" 之类标签）与分隔逗号，只留词形
        for lab in el.find_all("span", class_="infllab"):
            lab.decompose()
        for neu in el.find_all("span", class_="neutral"):
            neu.decompose()
        return _clean_text(el).strip(",;: ")

    past = _grab("pasttense")
    past_part = _grab("pastpart")
    pres_part = _grab("prespart")

    if past:
        table["past"] = past
    if past_part:
        table["past_participle"] = past_part
    if pres_part:
        table["present_participle"] = pres_part

    # simple form：变位表里通常有完整 table，取 Present 行的 verb_form；否则用词头
    verb_table_el = block.find("table")
    simple = ""
    if verb_table_el is not None:
        for tr in verb_table_el.select("tr"):
            c1 = tr.find("td", class_="col1")
            if c1 and c1.get_text(strip=True) == "Present":
                form = tr.find("span", class_="verb_form")
                if form:
                    simple = form.get_text(strip=True)
                    break
    if simple:
        table["simple_form"] = simple

    return table or None


def _extract_phrasal_verbs(block) -> list:
    """收集短语动词 span.phrvbentry > span.phrvbhwd 文本（如 run across somebody/something）"""
    out = []
    for pv in block.find_all("span", class_="phrvbentry", recursive=False):
        hwd = pv.find("span", class_="phrvbhwd")
        if hwd:
            text = _clean_text(hwd)
            if text:
                out.append(text)
    return out


# ── 弹层大块（?full=true 才返回） ─────────────────────────────────────


def _extract_popups(block) -> dict:
    """提取 entryhead buttons 里的弹层大块（语料例句 / 他库例句 / Thesaurus / 词族 / 搭配…）

    默认响应不含这些（体积大、价值相对低）；`?full=true` 时作为附加字段返回。
    Entry menu（词义目录）单独丢弃——那只是锚点目录，不是释义。
    """
    sections: dict = {}
    for header in block.select("div.at-link span.popheader"):
        title = _clean_text(header)
        if not title or title.upper().startswith("MENU FOR"):
            continue
        at_link = header.find_parent("div", class_="at-link")
        inner = at_link.find("span", class_="entry") if at_link else None
        if inner is None:
            continue
        clone = BeautifulSoup(str(inner), "html.parser")
        top = clone.find(True)
        if top is None:
            continue
        for h in top.find_all("span", class_="popheader"):
            h.decompose()
        text = _clean_text(top)
        # 同名弹层（多同形词块会重复）只留第一份
        if text and title not in sections:
            sections[title] = text
    return sections


def _parse_crossref_entry(soup) -> dict:
    """兜底解析交叉引用块（`div.entry` + `div.phrvbref`）。

    这类块是 @@@LINK= 变体重定向的落点，内容形如：
        ➔ 5 percent (5%)/10 percent (10%) etc at percent — equal to five, ten etc parts...
    即「指向某词条某义项」的引用列表，没有完整词条结构。这里把每条 refline 解析成
    一个 sense：definition 取 span.def，cross_reference 取 lexunit + refhwd。
    """
    ref = soup.select_one("div.entry div.phrvbref")
    if ref is None:
        return {}
    senses = []
    for line in ref.select("div.refline"):
        definition = ""
        d = line.find("span", class_="def")
        if d:
            definition = _clean_text(_clone_clean(d))
        cross_reference = ""
        lex = line.find("span", class_="lexunit")
        refhwd = line.find("span", class_="refhwd")
        if lex:
            cross_reference = _clean_text(lex)
            if refhwd:
                cross_reference += f" at {_clean_text(refhwd)}"
        if not definition and not cross_reference:
            continue
        sense: dict = {}
        if definition:
            sense["definition"] = definition
        if cross_reference:
            sense["cross_reference"] = cross_reference
        senses.append(sense)
    if not senses:
        return {}
    return {"senses": senses}


# ── 主解析器（纯函数：HTML 进、dict 出，不做任何 IO） ─────────────────


def parse_ldoce6_entry(entry_html: str, full: bool = False) -> dict:
    """解析 LDOCE6 词条 HTML → 结构化英英 dict。

    同形词（如 run 的 verb / noun）在同一条 paraphrase 里是多个顶层 span.entry 兄弟块，
    这里合并成**一条** entry：senses 按 pos 分组、phrasal_verbs / word_origin / verb_table
    取各块的并集。所有字段可选：缺则不返回该键。

    `full=False`（默认）裁剪弹层大块（语料例句 / 他库例句 / Thesaurus / 搭配…），控制响应
    体积；`full=True` 返回未裁剪的全量结构（见设计文档 §响应体积控制）。

    某些变体键（如 `10%`）经 @@@LINK= 重定向后落到**交叉引用块**（`div.entry` +
    `div.phrvbref`，内容是「➔ 5 percent … at percent — 释义」而非正常词条）。这类块没有
    span.entry，走 `_parse_crossref_entry` 兜底，否则会解析出空 dict。
    """
    soup = BeautifulSoup(entry_html, "html.parser")

    # 只认不在弹层 div.at-link 内的顶层 span.entry 块（真正的同形词条目）
    blocks = [
        e
        for e in soup.select("span.entry")
        if e.find_parent("div", class_="at-link") is None
    ]

    if not blocks:
        crossref = _parse_crossref_entry(soup)
        return crossref if crossref else {}

    data: dict = {}
    senses: list = []
    phrasal_verbs: list = []
    word_origin = ""
    verb_table: dict | None = None
    popups: dict = {}
    pos_list: list = []

    for block in blocks:
        eh = block.find("span", class_="entryhead", recursive=False)
        if eh is None:
            continue

        # 头部字段（headword / 音标 / 发音 / 词频）只从第一个块取一次
        if "headword" not in data:
            hwd = eh.find("span", class_="hwd")
            if hwd:
                data["headword"] = _clean_text(hwd)
            data.update(_parse_head(eh))

        # 该同形词块的词性：entryhead 的**直接** pos span（recursive=False，避免抓到
        # 弹层 Thesaurus/词族里的 pos）。可能多个（如 hello 的 interjection + noun）。
        pos_parts = [
            _clean_text(p).strip(", ")
            for p in eh.find_all("span", class_="pos", recursive=False)
        ]
        pos_parts = [p for p in pos_parts if p]
        block_pos = ", ".join(pos_parts)
        if block_pos and block_pos not in pos_list:
            pos_list.append(block_pos)

        # 正文释义：只取该块的直接子级 span.sense（天然排除弹层与短语动词内的 sense）
        for sense in block.find_all("span", class_="sense", recursive=False):
            parsed = _parse_sense(sense, block_pos)
            if parsed:
                senses.append(parsed)

        phrasal_verbs.extend(_extract_phrasal_verbs(block))

        if not word_origin:
            word_origin = _extract_word_origin(block)
        if verb_table is None:
            verb_table = _extract_verb_table(block)
        if full and not popups:
            popups = _extract_popups(block)  # 只有 full=true 才提取弹层大块

    # 顶层词性：跨同形词块聚合、去重（run → "verb | noun"）
    if pos_list:
        data["pos"] = " | ".join(pos_list)

    # 把扁平的头部键（phonetics_brE / audio_brE …）归并成设计文档的嵌套结构
    phonetics: dict = {}
    audio: dict = {}
    for region in ("brE", "amE"):
        if f"phonetics_{region}" in data:
            phonetics[region] = data.pop(f"phonetics_{region}")
        if f"audio_{region}" in data:
            audio[region] = data.pop(f"audio_{region}")
    if phonetics:
        data["phonetics"] = phonetics
    if audio:
        data["audio"] = audio

    if senses:
        data["senses"] = senses
    if phrasal_verbs:
        data["phrasal_verbs"] = phrasal_verbs
    if word_origin:
        data["word_origin"] = word_origin
    if verb_table:
        data["verb_table"] = verb_table
    if popups:
        data["popups"] = popups

    return data


# ── 查询（大小写回退 + @@@LINK 跟随） ─────────────────────────────────


def _fetch(conn: sqlite3.Connection, word: str):
    """精确查单条（走 mdx_entry_index，禁用 COLLATE NOCASE 以免全表扫描）

    paraphrase 支持 zlib 压缩 BLOB（新库）与明文 TEXT（旧库），取回后自适应解压，
    保证调用方始终拿到 str（见 app/mdx_codec.py:decode_value）。
    """
    cur = conn.execute("SELECT entry, paraphrase FROM mdx WHERE entry = ?", (word,))
    row = cur.fetchone()
    if row is None:
        return None
    return (row[0], decode_value(row[1]))


def _resolve(conn: sqlite3.Connection, key: str, full: bool = False) -> dict | None:
    """取一条键 + 跟随 @@@LINK= 重定向 + 解析成结构化 dict。

    供 query_word_en 的三次候选查找复用（原词 / .lower() / 词形还原候选），避免复制
    重定向与解析逻辑。键不存在、重定向成环、或正文无 HTML 时返回 None。
    """
    row = _fetch(conn, key)
    if row is None:
        return None
    paraphrase = row[1]  # _fetch 已解压，直接是 str

    # 跟随 @@@LINK= 重定向（目标可能仍是变体/组合键，需循环再查）
    for _ in range(MAX_REDIRECTS):
        if not paraphrase.startswith(_LINK_PREFIX):
            break
        target = paraphrase[len(_LINK_PREFIX):].strip()
        row = _fetch(conn, target)
        if row is None:
            return None
        paraphrase = row[1]
    else:
        return None  # 超过最大跳转，判定为环，放弃

    if "<" not in paraphrase:
        return None
    return parse_ldoce6_entry(paraphrase, full=full)


def query_word_en(word: str, full: bool = False) -> dict | None:
    """查 LDOCE6 英英释义；未命中返回 None。

    查找顺序（LDOCE6 特有，不能像 OALD 那样直接 .lower()）：
        1. 精确查原词              → 命中即用（保住 China 专名词条）
        2. 未命中 → 精确查 word.lower() → 命中即用（RUN → run）
        3. 仍未命中且为小写纯字母词 → LemmaJet 词形还原兜底（harms → harm、went → go）
        4. 仍未命中 → None
    命中后跟随词典内部 @@@LINK= 变体重定向（链式，最多 MAX_REDIRECTS 跳防环）。
    `full=True` 透传给解析器，返回未裁剪的全量结构。

    词形还原兜底见 docs/ldoce6-api-lemmatize.md：LDOCE6 的 MDX 键不收录全部曲折形式
    （`harms`/`studies` 既不是键也无 @@@LINK 可跟）。LemmaJet 对**已是原形**的词原样返回
    自身，故适合「查不到再还原」——不会把正常查询带偏。还原候选**必须 DB 命中**才算
    （`gas→gas` 不误伤），真正未收录的词最终仍返回 None。经还原命中时在结果补
    `queried_word`（原始查询词形），不覆盖 `headword`；普通命中不加此键（向后兼容）。
    """
    conn = _connect()
    try:
        # 1. 精确查原词；2. 未命中退 .lower()
        result = _resolve(conn, word, full=full)
        if result is None and word != word.lower():
            result = _resolve(conn, word.lower(), full=full)

        # 3. 词形还原兜底：仅对小写纯字母词，还原结果需 DB 真实命中
        if result is None and _LEMMATIZABLE_RE.match(word):
            lemma = lemmatize(word)
            if lemma != word:
                result = _resolve(conn, lemma, full=full)
                if result is not None:
                    result["queried_word"] = word

        return result
    finally:
        conn.close()


def search_words_en(query: str, limit: int = 20) -> list[str]:
    """前缀搜索单词（entry LIKE 'query%'，走索引 range scan），返回 entry 列表。

    服务端统一 `.lower()` 后匹配（与设计文档一致）；只做前缀匹配，不做模糊/容错。
    """
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT entry FROM mdx WHERE entry LIKE ? LIMIT ?",
            (f"{query.lower()}%", limit),
        )
        return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()
