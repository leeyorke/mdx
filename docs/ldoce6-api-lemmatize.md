# LDOCE6 词形还原兜底 · 方案（LemmaJet）

> 状态：**已实现**。解决「查曲折形式报未收录」的问题（如 `harms` 显示「朗文英英词典未收录」，
> 但 `harm` 能查到）。本文档描述为 `/api/ldoce6/*` 新增的词形还原兜底设计，与代码同等权威
> （遵循 CLAUDE.md「改行为前先读对应文档」）。
>
> 前置阅读：`docs/ldoce6.md`（LDOCE6 纯英英词典 API 基础方案）。

## 一、背景与根因

`GET /api/ldoce6/word/harms` 返回 404 → 复习页显示「朗文英英词典未收录「harms」」，但 `harm` 能查到。

对根目录 `LDOCE6EnEn.db` 实测确认根因：**LDOCE6 的 MDX 键不收录全部曲折形式**。

| 词 | 键是否存在 | 说明 |
|----|-----------|------|
| `harm` / `books` / `ran` / `running` / `went` / `mice` / `geese` / `better` | ✅ 存在 | 多数是真实词条（非 `@@@LINK=`） |
| `harms` / `harmed` / `harming` / `studies` | ❌ **不存在** | 既不是键、也没有 `@@@LINK=` 可跟 |

`query_word_en()`（`app/ldoce6.py`）现有三步：精确查原词 → 未命中退 `.lower()` → 跟随 `@@@LINK=`。
`harms` 这类词三步全落空，只能 `return None` → 前端判为「未收录」。

OALD（`oaldpe.db`）之所以 `harms` 查得到，是因为它几乎给每个曲折形式都建了键——与本方案无关，
**OALD 链路一行不改**。

## 二、选型：LemmaJet

用 [LemmaJet](https://pypi.org/project/lemmajet/)（`lemmajet`，MIT，纯 Python、**零运行时依赖**，
Python ≥ 3.9）做词形还原。相比自写规则表，它**内建不规则变化**，无需自维护词表。

隔离临时 venv 装 `lemmajet==0.9.0` 实测（`from lemmajet.lemmatizer.en import lemmatize`）：

| 输入 | lemmatize 输出 | 类型 |
|------|---------------|------|
| `harms` / `harmed` / `harming` | `harm` | 规则（名词复数 / 动词三单 / 过去 / 现在） |
| `studies` | `study` | 规则（`-ies→-y`） |
| `went` | `go` | 不规则 |
| `mice` | `mouse` | 不规则 |
| `geese` | `goose` | 不规则 |
| `better` | `good` | 不规则（比较级） |
| `took` | `take` | 不规则 |
| `knives` | `knife` | 不规则（`-ves→-fe`） |
| `running` | `run` | 规则（双写辅音还原） |
| `harm` / `gas` | `harm` / `gas` | **原形原样返回，不误伤** |

关键性质：**已是原形的词返回自身**，因此适合做「查不到再还原」的兜底——不会把正常查询带偏。

> 体积：wheel ~15MB（内含 6 语言模型），零传递依赖，可接受。

## 三、变更清单（实现阶段）

### 1. 依赖 `pyproject.toml`

- `dependencies` 加 `lemmajet`（当前 `0.9.0`），随后 `uv sync`。
- ⚠️ 若 `uv sync` 报 uv cache 权限错（曾遇 `...uv\cache\sdists-v9\.git: 拒绝访问`），
  设 `UV_CACHE_DIR` 指向一个新目录再 sync。

### 2. `app/ldoce6.py`

- 模块级 `from lemmajet.lemmatizer.en import lemmatize`（库冷启动极快、无副作用）。
- 抽内部辅助 **`_resolve(conn, key) -> dict | None`**：把「取一条键 + 跟随 `@@@LINK=` + 解析」封装，
  供三处复用（原词 / `.lower()` / 还原候选），避免复制重定向与解析逻辑。
- 改 `query_word_en()`：原「精确查 → `.lower()` 回退」都未命中后、`return None` 前，加兜底——
  - 仅对**全小写纯字母**词生效（含数字/空格/连字符/大写的不还原，交给既有大小写回退；
    `10%` 仍走 LINK 路径）。
  - `lemma = lemmatize(word)`；若 `lemma != word`，调 `_resolve(conn, lemma)`，**首个命中即返回**。
  - **命中必须真实存在**（DB 查得到才算），`gas→gas` 这类不误伤；真正未收录的词最终仍 `None`。
  - 命中还原候选时在返回 dict 补可选字段 **`queried_word: word`**（原始查询词形），**不覆盖**
    `headword`；普通命中不加此键（向后兼容）。

### 3. `app/main.py`

无需改动——`get_ldoce6_word_endpoint()` 直接透传 `query_word_en()` 返回值，新字段自动带出。

### 4. `app/review/static/review_v2.html`

- 「未收录」分支保持不变（仍可能真没有）。
- 正常渲染头部（`ldoce6-head`）后，若 `entry.queried_word` 存在，追加一行低调小字提示：
  「未直接收录「harms」，已显示原形 harm 的释义。」样式复用 `ldoce6-empty` 或新增弱化 class，不抢正文视觉。

## 四、数据流 / 契约变化

- **响应 schema**：`GET /api/ldoce6/word/{word}` 成功响应新增**可选**字段 `queried_word?: string`。
  仅当经词形还原命中时出现；既有字段全部不变，旧调用方无感。
- **行为变化**：原先 404 的曲折词（`harms`/`harmed`/`harming`/`studies`/`went`/`mice`…）现在返回
  原形词条 + `queried_word`；真正未收录的词（`zzzznotaword`）**仍 404**，不变。

## 五、边界与失败模式

- **还原到不存在的原形**：靠「候选必须 DB 命中」兜住，最坏多一两次索引查询（走 `mdx_entry_index`，开销极小）。
- **歧义**：`-s` 既可能是名词复数也可能是动词三单；LemmaJet 归一到唯一词典原形，用户可从
  `queried_word` 得知查的是哪个原形。
- **大小写**：还原仅对小写纯字母词，`China`/`RUN` 走原逻辑，互不干扰。
- **缓存**：复习页 `ldoce6Cache` 按原始 word 缓存，还原结果自然缓存到 `harms` 键下，前端缓存逻辑不改。
- **import 失败**：LemmaJet 纯 Python 无依赖，正常 `uv sync` 即可，不做额外降级。

## 六、测试与验收

沿用项目「纯脚本无 pytest」约定，在 `script/test_ldoce6.py` 的 `test_query_word_en` 补断言
（运行 `uv run python -X utf8 script/test_ldoce6.py`）：

1. `query_word_en("harms")` 非空、`senses` 非空、`headword == "harm"`、`queried_word == "harms"`、无中文。
2. `query_word_en("studies")` 命中 `study`（`-ies→-y`）。不规则路径用 `query_word_en("eaten")` 命中
   `eat`——`eaten` 在 LDOCE6 **不是键**，真正走 fallback。另单独断言 LemmaJet 的不规则能力
   `went→go`/`geese→goose`/`better→good`；并断言 `went`/`geese`/`better` 因**本就是键**（见 §一 实测）
   按「精确查优先」返回自身词条、查询成功且不带 `queried_word`（还原兜底不误伤正常查询）。
3. `query_word_en("running")` 仍命中且**不带** `queried_word`（本就是键，验证未回归）。
4. `query_word_en("zzzznotaword")` 仍返回 `None`（真正未收录不误报）。
5. `query_word_en("China")` / `"RUN"` 大小写行为不变。

## 七、明确假设

- 词形还原放**后端数据层**（而非前端循环试词），使复习页与任何 LDOCE6 调用方统一受益，
  且只需一次 HTTP 往返。
- 引入 `lemmajet` 一个新依赖（零传递依赖，~15MB wheel，可接受）。
- 不自写规则表 / 不引入 `nltk`、`lemminflect` 等其它依赖。
- 文档同步：`docs/ldoce6.md` 查询流程小节补一句「未命中时用 LemmaJet 做词形还原兜底」并指向本文档。