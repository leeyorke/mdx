# LDOCE6 纯英英词典 API · 方案

> 状态：**已实现**。接口契约见 `docs/ldoce6-api-design.md`，实现指导见
> `docs/ldoce6-api-feature.md`，代码见 `app/ldoce6.py` + `app/main.py`（`/api/ldoce6/*`），
> 测试见 `script/test_ldoce6.py`。本文档描述为 `LDOCE6EnEn.db` 新增的纯英英查询接口设计，
> 实现后与代码同等权威（遵循 CLAUDE.md「改行为前先读对应文档」）。
>
> 另一本 `CALD4.db` 实为「英汉双解」、非纯英英，其方案（`docs/cald4.md`）按用户决定**暂时搁置**。

## 一、词典实测结论

对根目录 `LDOCE6EnEn.db`（1156 MB，只读访问）实测确认：**这是纯英英词典**。

| 项目 | 实测值 |
|------|--------|
| `meta.title` | **LDOCE6 En-En**（朗文当代高级英语辞典第 6 版 英英版） |
| 表结构 | `mdx(entry, paraphrase)` + `meta(key, value)` + 索引 `mdx_entry_index(entry)` |
| 总条数 | 118,351 |
| 真实词条 | 87,790 |
| `@@@LINK=` 重定向 | 30,561（26%） |
| 含中文的真实词条 | **1**（`faq-index`，内容是「数据来自 pdawiki.com / 制作日期 2016 年」的制作说明，非词条） |
| `meta` 关键项 | `stripkey=Yes`、`keycasesensitive=No`、`format=Html`、`zip=0`、`encoding=UTF-8` |

与 `oaldpe.db`、`CALD4.db` 同属 Mdx→SQLite 转换格式，但体积是 CALD4 的 4.5 倍——单条更冗长
（带词源、动词表、海量例句、搭配）。

### 朗文特色内容（纯英英）

- 词频点 `●●●`；口语/书面频率等级 `S1` / `W1`；学术词表 `AWL`。
- 词性标记（`verb` / `noun` / `[transitive]` 等）、语域标签（`informal` 等，`span.registerlab`）。
- `Word Origin` 词源、`Verb Table` 动词变位表、同义辨析（Thesaurus）、搭配（collocations）。

## 二、HTML 结构（第三套选择器，需独立解析器）

`oaldpe.db` 用 `h1.headword / span.sense / span.def`，`CALD4.db` 用 `div.cald4 / span.kk`，
LDOCE6 又是另一套，三者互不复用，必须新写解析器 `parse_ldoce6_entry()`：

| 结构 | 选择器 |
|------|--------|
| 词条根 | `span.entry` |
| 词头 | `span.hwd`（连字提示 `span.hyphenation`） |
| 音标 | `span.proncodes > span.pron`（`span.neutral` 包裹斜杠） |
| 词性 | `span.pos` |
| 释义 | `span.def` |
| 例句 | `span.example`（`span.neutral` 是例句前的 `·` 项目符号） |
| 释义编号 | `span.sensenum`（Entry menu 内）+ 正文编号 |
| 释义路标 | `span.signpost`（如 `move quickly using your legs`） |
| Entry 菜单 | `div.at-link > span.entrymenu > span.menuitem`（词义目录） |
| 搭配 | `span.colloinexa` |
| 语域 | `span.registerlab` |
| 短语/子义 | `span.exponent > span.exp.display` + `div.content` |
| 同义关联 | `span.thespropform` |
| 动词变位 | `span.verb_form` |

发音：词头 `a[href^="sound://hwd/bre|ame/...mp3"]`（英/美各一）；例句发音 `sound://exa/...`。

**与 CALD4 的本质区别**：LDOCE6 正文本身纯英文，**无需剔除中文节点**；英英接口直接解析即可。

## 三、两个关键设计点（LDOCE6 特有，已实测）

### 1. 同形词不是分开的键

`run` 是**单条 entry**，已含 `verb | noun` 全部 44 个释义；实测 `run1` / `run2` 这类键为 **0 条**。
查 `run` 一次即得全部词性。因此 `senses[]` 按 `pos` 分组即可，**无需按同形词后缀拆分**。

### 2. 大小写策略（与现有 OALD 的 `.lower()` 冲突）

| 查询 | 键存在情况 |
|------|-----------|
| `Hello` / `Run` | **0 条**（小写才有） |
| `China` / `china` | **各有独立键** |

盲目 `word.lower()` 会把 `China` 查到 `china`（普通词义），丢失专名词条。故：

- **先精确查原词**（命中 `China`），**未命中再退 `word.lower()`**（`RUN`→`run`）。
- 全程用精确 `=` 走 `mdx_entry_index`；**不用 `COLLATE NOCASE`**（触发全表 SCAN、索引失效）。
- **仍未命中时，用 LemmaJet 做词形还原兜底**（`harms`→`harm`、`went`→`go`），仅对全小写纯字母词
  生效，且还原候选**必须 DB 命中**才算；详见 [`docs/ldoce6-api-lemmatize.md`](ldoce6-api-lemmatize.md)。

## 四、变更清单（实现阶段）

### 1. 新模块 `app/ldoce6.py`

- `_get_db_path()` → 项目根 `LDOCE6EnEn.db`，只读（写法对齐 `app/dictionary.py:_get_db_path()`）。
- `parse_ldoce6_entry(html)`：按上表选择器解析，产出结构化英英数据。
- `query_word_en(word)`：先精确查原词 → 未命中退 `.lower()` → 仍未命中且为小写纯字母词时
  LemmaJet 词形还原兜底 → 跟随 `@@@LINK=`（设最大跳转防环）→ 解析；未命中返回 `None`。
  还原命中时结果补可选 `queried_word`（原始查询词形），见 [`ldoce6-api-lemmatize.md`](ldoce6-api-lemmatize.md)。
- `search_words_en(query, limit=20)`：`entry LIKE 'query%'` 前缀搜索。

返回结构（**纯英英，无任何中文字段**；字段可选、缺则不返回该键）：

```
headword, pos, phonetics{brE, amE}, audio{brE, amE},
frequency{stars, spoken, written, academic},      # ●●● / S1 / W1 / AWL
senses[{number, signpost, definition, examples[], collocations[], register}],
phrasal_verbs[], word_origin, verb_table
```

### 2. 路由 `app/main.py`

- `GET /api/ldoce6/word/{word}`，404 文案对齐现有风格。
- `GET /api/ldoce6/search?q=&limit=`，复用现有 `SearchResponse`。
- 根端点 `/` 接口清单补两条。
- **`app/dictionary.py` 与现有 OALD 路由不改一行。**

### 3. 文档与测试

- `docs/api.md` 补 `/api/ldoce6/word`、`/api/ldoce6/search` 两条例目。
- 新增 `script/test_ldoce6.py`（纯脚本、无 pytest），覆盖：`run`（多词性）、`hello`、
  `China`/`china` 大小写、`@@@LINK` 跟随、解析结构、search 前缀、404。
  运行：`uv run python -X utf8 script/test_ldoce6.py`。

## 五、成功标准

1. `GET /api/ldoce6/word/run` 返回含 verb|noun 全释义的纯英英 JSON。
2. `China` 大小写正确、`@@@LINK=` 重定向正确跟随。
3. 现有 OALD 链路（`/api/word`、GoldenDict、复习、例句）行为不变。
4. `uv run python -X utf8 script/test_ldoce6.py` 独立跑通。

## 六、边界与风险

- **响应体积**：单条 HTML 极长（词源/动词表/海量例句），默认可裁剪 `verb_table`、
  `EXAMPLES FROM THE CORPUS` 等大块，或提供 `?full=true` 开关取全量。
- **编号二义**：`sensenum` 在 Entry menu 与正文两处出现，解析需区分「词义目录」与「正文释义」。
- **重定向链**：`@@@LINK=` 目标可能仍是变体词形（如 `10%`→`5 percent/5%/10 percent/10%`），需二次解析。
- **多词/短语条目**：约 4.7 万条含空格（如 `run a bath`）。精确匹配查不到时不做模糊兜底
  （与 OALD 一致），前缀发现交给 `search` 端点。

## 七、明确假设

- 模块命名 `app/ldoce6.py`，路由前缀 `/api/ldoce6/`。
- `LDOCE6EnEn.db` 与其他 `.db` 一样属本地数据、不入版本管理。
- 本方案先行审阅，实现（模块 + 路由 + 测试 + `docs/api.md`）待确认后另行开工。
