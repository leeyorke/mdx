# CALD4 英英词典查询接口 · 方案

> 状态：方案待实现。本文档描述为 `CALD4.db` 新增的英英查询接口设计，实现前为权威设计说明，
> 实现后与代码同等权威（遵循 CLAUDE.md「改行为前先读对应文档」）。

## 一、词典实测结论

对根目录 `CALD4.db`（245 MB，只读访问）实测确认：**它是词典，且实为「英汉双解」剑桥词典，不是纯英英**。

| 项目 | 实测值 |
|------|--------|
| `meta.title` | Cambridge Advanced Learner's Dictionary (4th Edition) |
| 版本说明 | 英汉双解·光盘母本校准·全量深度审计版 |
| 表结构 | `mdx(entry, paraphrase)` + `meta(key, value)` + 索引 `mdx_entry_index(entry)` |
| 总条数 | 206,263 |
| 真实词条 | 64,833 |
| `@@@LINK=` 重定向 | 141,430（占 68%，与 `oaldpe.db` 同款重定向机制） |
| 含中文的词条 | 59,465 / 64,833（92%）→ 双解，非纯英英 |
| `meta` 关键项 | `stripkey=No`、`keycasesensitive=No`、`format=Html`、`zip=0`、`encoding=UTF-8` |

### HTML 结构（与 oaldpe 完全不同，现有解析器无法复用）

`oaldpe.db` 词条用 `h1.headword` / `span.sense` / `span.def` / `div.phons_br` 等结构，
`app/dictionary.py:parse_dictionary_entry()` 就是围着这套选择器写的。CALD4 是另一套：

- 根节点 `<div class="cald4">`。
- 发音按钮：`<a class="snd-btn snd-uk|snd-us" href="sound://xxx.aac">`，英/美各一；音标紧随其后。
- 词性：`<pos ...>noun</pos>`；语域/词频标签 `<sub>LITERARY</sub>`；罗马分节 `<span class="roman-badge">Ⅰ</span>`。
- 释义块：`<num class="def-num">1</num>` + `<span class="kk">`，`kk` 内含：
  - CEFR 等级 `<span class="cefr cefr-B2">B2</span>`
  - **英文释义**（`kk` 内纯文本，中文被隔离在独立 `<span class="zh">` 里）
  - 例句 `<font color="#336699">英文<span class="zhex">中文</span></font>`
- 固定搭配块 `<div class="cald4-phrase-block">`；同义词 `<a class="thes-pill" href="entry://Thesaurus: ...">`。

**英英接口的核心**：英文释义与中文释义在 DOM 上是分开的节点（`.kk` 内正文 vs `span.zh`），
解析时默认 `decompose()` 掉 `span.zh` / `span.zhex` 即得纯英英，无需正则清洗。

### 查询与索引注意

- 精确 `WHERE entry = ?` 走 `mdx_entry_index`（SEARCH）。
- `WHERE entry = ? COLLATE NOCASE` **用不上索引，触发全表 SCAN** → 坚持沿用现有
  `word.lower()` + 精确 `=` 策略，不引入 `COLLATE NOCASE`。

## 二、设计决策（已确认）

| 决策点 | 结论 |
|--------|------|
| 释义范围 | **英英为主，可选带中文**：默认剔除全部中文；`?bilingual=true` 时同结构额外返回中文 |
| 接口形态 | **新增独立 `/api/cald4/*`，与 OALD 并存**；不改现有 `/api/word`、`/api/search` |
| 数据源 | 只读 `CALD4.db`，路径解析写法对齐 `app/dictionary.py:_get_db_path()` |

## 三、变更清单

### 1. 新模块 `app/cald4.py`

- `_get_db_path()` → 项目根 `CALD4.db`。
- `parse_cald4_entry_en(html, bilingual=False)`：BeautifulSoup 解析，默认移除 `.zh`/`.zhex`。
- `query_word_en(word, bilingual=False)`：`SELECT ... WHERE entry = ?`（传 `word.lower()`）
  → 跟随 `@@@LINK=`（设最大跳转次数防环）→ 解析；未命中返回 `None`。
- `search_words_en(query, limit=20)`：`entry LIKE 'query%'`，`query.lower()`。

返回结构（英英默认，所有字段可选、缺则不返回该键）：

```
headword, pos, phonetics{uk, us}, audio{uk, us}, cefr,
senses[{number, definition, examples[{text}], phrases[], thesaurus[]}]
```

`bilingual=true` 时：每个 sense 增 `chinese_definition`，每个 example 增 `chinese`。

### 2. 路由 `app/main.py`

- `GET /api/cald4/word/{word}`（query 参数 `bilingual: bool = False`），404 文案对齐现有风格。
- `GET /api/cald4/search?q=&limit=`，复用现有 `SearchResponse`。
- 新增英英响应 Pydantic 模型；根端点 `/` 的接口清单补两条。
- **`app/dictionary.py` 与现有 OALD 路由不改一行。**

### 3. 文档与测试

- 本文档 `docs/cald4.md`：词典身份、选择器对照表、英英剔除中文要点、接口示例、bilingual 开关。
- `docs/api.md` 补 `/api/cald4/word`、`/api/cald4/search` 两条例目。
- 新增 `script/test_cald4.py`（纯脚本、无 pytest），覆盖：hello/abandon/run 英英解析、
  `@@@LINK` 跟随、bilingual 开关、search 前缀、404。运行：`uv run python -X utf8 script/test_cald4.py`。

## 四、成功标准

1. `GET /api/cald4/word/{word}` 常见词返回结构化英英 JSON，默认无任何中文字段。
2. `?bilingual=true` 同结构额外带中文释义/中文例句。
3. `@@@LINK=` 重定向正确跟随（实测 14 万条）。
4. `GET /api/cald4/search?q=` 前缀搜索可用。
5. 现有 `/api/word`、`/api/search`、GoldenDict、复习、例句等链路行为不变。
6. `uv run python -X utf8 script/test_cald4.py` 独立跑通。

## 五、边界与风险

- **多词/词组条目**：真实词条中约 29,302 条含空格（如 `abandon yourself to sth`）。精确匹配
  查不到时暂不做模糊兜底（与 OALD 一致），前缀发现交给 `search` 端点。
- **重定向环**：加最大跳转保护，避免极端数据死循环。
- **索引失效**：坚持 `word.lower()` + 精确 `=`，不引入 `COLLATE NOCASE` 全表扫描。
- **字段缺失**：部分词条无 `roman-badge` / CEFR（如 `hello`），所有字段可选处理。

## 六、明确假设

- 模块命名 `app/cald4.py`，路由前缀 `/api/cald4/`。
- `CALD4.db` 与其他 `.db` 一样属本地数据、不入版本管理。
- 本方案先行审阅，实现（模块 + 路由 + 测试 + `docs/api.md`）待确认后另行开工。
