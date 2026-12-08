# LDOCE6 纯英英词典 API · 功能开发指导说明

> 状态：**开发指导文档**。配套设计文档见 `docs/ldoce6-api-design.md`（接口契约 / 字段定义），
> 上游方案见 `docs/ldoce6.md`（词典实测结论）。本文档面向**实现者**，给出可直接照做的
> 模块结构、解析算法、边界处理与测试清单。
>
> 数据源：根目录 `LDOCE6EnEn.db`（朗文当代高级英语辞典第 6 版 **英英版**，纯英英，1156 MB，只读）。
> 现有 OALD 链路（`app/dictionary.py`、`/api/word`、`/api/search`）**一行不改**。

---

## 1. 功能目标

为 `LDOCE6EnEn.db` 提供结构化**纯英英**查询接口，与现有 OALD 接口并存、零干扰：

- `GET /api/ldoce6/word/{word}`：查单个词的英英释义（含多词性、音标、发音、词频、例句、搭配、词源、动词表）。
- `GET /api/ldoce6/search?q=`：按前缀搜索单词（用于输入联想 / 前缀发现）。

**非目标**（明确不做，避免范围蔓延）：
- 不返回任何中文字段（LDOCE6 正文本身纯英文，无需像 CALD4 那样剔除中文节点）。
- 不改动现有 OALD 路由、`app/dictionary.py`、GoldenDict / 复习 / 例句等任何既有链路。
- 不做模糊 / 容错匹配（拼写纠错、`did you mean`）；只做精确查询 + 前缀搜索。

---

## 2. 模块结构

新增一个独立模块 + 两条路由，不动任何既有文件。

```
app/
  ldoce6.py          # 新增：数据层 + 解析器（对应 app/dictionary.py 的角色）
  main.py            # 修改：追加 2 条路由 + 响应模型（末尾 Dictionary 区附近）
script/
  test_ldoce6.py     # 新增：纯脚本测试（无 pytest），对齐 script/ 下其余五个脚本风格
docs/
  ldoce6.md                  # 上游方案（已存在）
  ldoce6-api-feature.md      # 本文档
  ldoce6-api-design.md       # 接口设计文档
  api.md                     # 修改：补 2 条端点条目 + 响应示例
```

### 2.1 `app/ldoce6.py` 职责边界

| 函数 | 职责 |
|------|------|
| `_get_db_path()` | 返回项目根 `LDOCE6EnEn.db` 绝对路径。写法对齐 `app/dictionary.py:_get_db_path()`：`Path(__file__).resolve().parent.parent / "LDOCE6EnEn.db"` |
| `_connect()` | `sqlite3.connect(path)`，设 `text_factory` 以 `utf-8` + `replace` 解码（防个别脏字节炸掉整条查询） |
| `parse_ldoce6_entry(entry_html)` | 纯函数：HTML → 结构化 dict。**不做任何 IO**，可单测 |
| `query_word_en(word)` | 查库 → 大小写回退 → 跟随 `@@@LINK=` → 调解析器；未命中返回 `None` |
| `search_words_en(query, limit=20)` | `entry LIKE 'query%'` 前缀搜索，返回 `list[str]` |

> 解析器刻意做成纯函数（HTML 进、dict 出），和 `app/dictionary.py:parse_dictionary_entry` 一致，
> 这样测试无需真连 1GB 的库即可覆盖解析逻辑。

---

## 3. 数据访问层实现要点

### 3.1 连接与只读

```python
def _get_db_path() -> str:
    return str(Path(__file__).resolve().parent.parent / "LDOCE6EnEn.db")
```

- 沿用 `app/dictionary.py` 的「每次查询新建连接、用完即关」模式（该库 1GB，但单条查询走索引很快）。
- 不引入连接池 / 常驻连接——与现有模块保持一致，避免引入新依赖。
- 建议 `sqlite3.connect(f"file:{path}?mode=ro", uri=True)` 只读打开，物理上杜绝误写。

### 3.2 查询语句（索引友好）

```sql
-- 精确查询（走 mdx_entry_index）
SELECT entry, paraphrase FROM mdx WHERE entry = ?;

-- 前缀搜索（走索引 range scan）
SELECT entry FROM mdx WHERE entry LIKE ? LIMIT ?;   -- 参数 f"{query}%"
```

**严禁** `COLLATE NOCASE`：实测 `WHERE entry=? COLLATE NOCASE` 触发 `SCAN TABLE mdx`
（全表扫描 11 万行 + 索引失效），而精确 `=` 走 `SEARCH TABLE mdx USING INDEX`。大小写处理见 §4。

---

## 4. 关键算法

### 4.1 大小写回退（LDOCE6 特有，必须实现）

LDOCE6 的键大小写敏感，且专名与普通词**各有独立键**：

| 查询 | 键存在情况 |
|------|-----------|
| `Hello` / `Run` | **0 条**（只有小写键） |
| `China` / `china` | **各有独立键**（专名 vs 普通词义） |

盲目 `.lower()` 会把 `China` 查到 `china`（普通词义），**丢失专名词条**。因此查词顺序：

```
1. 精确查原词 word          → 命中即用（保住 China）
2. 未命中 → 精确查 word.lower()  → 命中即用（RUN → run）
3. 仍未命中 → 返回 None
```

> 对比现有 OALD：`app/main.py` 直接 `query_word(word.lower())`。LDOCE6 **不能**这么做，
> 必须先原词后小写。这是两本词典实现上的核心差异之一。

### 4.2 `@@@LINK=` 重定向跟随

LDOCE6 有 30,561 条重定向（26%），多为变体词形互指（如 `10%` → `5 percent/5%/10 percent/10%`）。
跟随逻辑对齐 `app/dictionary.py:query_word`，但**必须加最大跳转次数防环**：

```python
MAX_REDIRECTS = 5
for _ in range(MAX_REDIRECTS):
    row = fetch(entry)
    if row is None:
        return None
    para = row["paraphrase"]
    if not para.startswith("@@@LINK="):
        break
    entry = para[len("@@@LINK="):].strip()
else:
    return None   # 超过最大跳转，判定为环，放弃
return parse_ldoce6_entry(para)
```

> 重定向目标本身可能仍是 `@@@LINK=`（链式），故用循环而非单次 if。目标词形可能是
> `5 percent/5%/10 percent/10%` 这类**组合键**，仍需再走一次精确查询。

### 4.3 解析器（纯函数，第三套选择器）

LDOCE6 的 HTML 结构与 OALD（`h1.headword/span.sense`）、CALD4（`div.cald4/span.kk`）都不同，
选择器对照如下（**全部经实测确认**）：

| 结构 | 选择器 | 说明 |
|------|--------|------|
| 词条根 | `span.entry` | |
| 词头 | `span.hwd` | 连字提示在 `span.hyphenation` |
| 音标 | `span.proncodes > span.pron` | `span.neutral` 包裹 `/` 斜杠 |
| 词性 | `span.pos` | `verb` / `noun` / `[transitive]` 等 |
| 释义 | `span.def` | 英文定义正文 |
| 例句 | `span.example` | `span.neutral` 是例句前的 `·` 项目符号，需剔除 |
| 释义编号 | `span.sensenum` | **注意二义**，见 §4.4 |
| 释义路标 | `span.signpost` | 如 `move quickly using your legs` |
| Entry 菜单 | `div.at-link > span.entrymenu > span.menuitem` | 词义目录，见 §4.4 |
| 搭配 | `span.colloinexa` | 如 `had a hit` |
| 语域 | `span.registerlab` | 如 `informal` |
| 短语/子义 | `span.exponent > span.exp.display` + `div.content` | 可折叠块 |
| 同义关联 | `span.thespropform` | |
| 动词变位 | `span.verb_form` | |
| 词头发音 | `a[href^="sound://hwd/bre|ame/...mp3"]` | 英/美各一 |
| 例句发音 | `a[href^="sound://exa/...mp3"]` | |

解析产出结构见设计文档 `docs/ldoce6-api-design.md` §字段定义。所有字段**可选**：缺则不返回该键
（`hello` 无 `Verb Table`、`abandon` 无 Entry menu 都是正常情况）。

> 用 BeautifulSoup（项目已有依赖）。解析器里**不要**用正则剥标签——嵌套 `span` 层级深，
> 正则易错；统一 `soup.select()` / `find()`。

### 4.4 `sensenum` 二义：区分「词义目录」与「正文释义」

`span.sensenum` 在两处出现：
1. **Entry menu**（`div.at-link > span.entrymenu`）——词义速查目录（`run` 有 44 条）。
2. **正文**——真正的编号释义。

`run` 是单条 entry 已含 `verb | noun` 全部 44 个释义（实测 `run1`/`run2` 键为 0 条），所以：

- **不要**把 Entry menu 当成释义列表（那只是目录/锚点）。
- 正文释义以 `span.def` / `span.signpost` 所在块为准；`senses[]` 按 `pos` 分组。
- Entry menu 可丢弃，或单独塞进 `entry_menu` 字段供前端做跳转目录（默认丢弃，见 §6 响应裁剪）。

---

## 5. 路由实现要点（`app/main.py`）

在 Dictionary 区附近追加，风格对齐现有 `/api/word`、`/api/search`：

```python
from app.ldoce6 import query_word_en, search_words_en

class Ldoce6EntryResponse(BaseModel):
    model_config = {"extra": "allow"}        # 对齐 WordEntryResponse 的宽松策略

# SearchResponse 直接复用（query/results/count 结构完全一致）
```

- `GET /api/ldoce6/word/{word}`：`result = query_word_en(word)`；`None` → `HTTPException(404, f"未找到单词 '{word}' 的释义")`。**不要**预先 `.lower()`（见 §4.1）。
- `GET /api/ldoce6/search?q=&limit=`：`limit` 用 `Query(20, ge=1, le=100)`；复用 `SearchResponse`。
- `tags=["Dictionary"]`（或新建 `["LDOCE6"]`，二选一，团队统一即可）。
- 根端点 `/` 的 `endpoints` 字典补两条 LDOCE6 入口。

---

## 6. 响应体积控制（重要）

LDOCE6 单条 HTML 极长（词源 + 动词变位表 + 海量例句 + `EXAMPLES FROM THE CORPUS`），
`run` 的纯文本就 2000+ 字符，原始 HTML 数十 KB。默认响应**应裁剪**大块内容：

- 默认**剔除**：`EXAMPLES FROM THE CORPUS`、`EXAMPLES FROM OTHER DICTIONARIES`（语料/他库例句，量大价值低）。
- 默认**保留**：释义、路标、常规例句、搭配、词频、词性、音标、发音。
- `verb_table` / `word_origin`：默认保留（体积可控且有学习价值）；若实测整体响应过大，改为 `?full=true` 才返回。
- 提供 `?full=true` 开关：返回未裁剪的全量结构。

> 具体阈值需实现时实测响应字节数后定夺；本文档只定策略方向，不锁死数值。

---

## 7. 测试清单（`script/test_ldoce6.py`）

纯脚本、无 pytest、`if __name__ == "__main__":` 收尾，对齐 `script/test_goldendict.py` 等现有风格。
运行：`uv run python -X utf8 script/test_ldoce6.py`。

| # | 用例 | 断言要点 |
|---|------|---------|
| 1 | `query_word_en("run")` | 命中；`senses` 非空且**同时含 verb 与 noun**（多词性同条） |
| 2 | `query_word_en("China")` | 命中**专名**词条（非 `china` 普通词义）——验证大小写回退不误伤 |
| 3 | `query_word_en("RUN")` | 经 `.lower()` 回退命中 `run` |
| 4 | `query_word_en("hello")` | 命中；无 `verb_table` 时不报错（字段可选） |
| 5 | 重定向词（如 `10%`） | `@@@LINK=` 正确跟随到目标释义 |
| 6 | `parse_ldoce6_entry(sample_html)` | 纯函数解析：字段齐全、例句文本不含 `·` 项目符号、无中文残留 |
| 7 | `search_words_en("aban", 10)` | 返回 ≤10 条、均以 `aban` 开头 |
| 8 | `query_word_en("zzzznotaword")` | 返回 `None` |
| 9 | 解析结果整体 | **全文无 `[\u4e00-\u9fff]`**（纯英英硬校验） |

> 用例 2、9 是本功能的**红线**：2 防大小写回退误伤专名，9 防任何中文漏进英英接口。

---

## 8. 边界与风险

| 风险 | 处理 |
|------|------|
| 响应体积过大 | §6 裁剪策略 + `?full=true` 开关 |
| `sensenum` 二义 | §4.4 区分 Entry menu 与正文释义 |
| 重定向环 / 链式 | §4.2 `MAX_REDIRECTS=5` 上限 |
| 重定向目标是组合键 | 目标再走一次精确查询即可，无需特殊处理 |
| 多词/短语条目（约 4.7 万含空格，如 `run a bath`） | 精确匹配查不到**不做模糊兜底**（与 OALD 一致），前缀发现交 `search` |
| 索引失效 | 全程精确 `=`，禁用 `COLLATE NOCASE` |
| 脏数据解码 | `text_factory` 用 `utf-8` + `replace` |

---

## 9. 验收标准

1. `GET /api/ldoce6/word/run` 返回含 verb|noun 全释义的**纯英英** JSON。
2. `GET /api/ldoce6/word/China` 返回专名词条（非 `china` 普通词义）。
3. `@@@LINK=` 重定向正确跟随。
4. `GET /api/ldoce6/search?q=aban` 前缀搜索可用。
5. 现有 OALD 链路（`/api/word`、`/api/search`、GoldenDict、复习、例句）行为**完全不变**。
6. `uv run python -X utf8 script/test_ldoce6.py` 独立跑通、全绿。
7. 解析结果全文无中文字符。
```
