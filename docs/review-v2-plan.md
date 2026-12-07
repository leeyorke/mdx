# 复习系统 v2 设计：列表制 + 单词级毕业制（星级 1–15）+ 注释收藏

> 状态：设计稿（后端 `/api/v2/review/*` + 前端 v2 页面 `/review/v2`）。
> 关联现有实现：`docs/review.md`、`app/review/*`。v1 保持不动，v2 用独立新表。

## 0. 背景与目标

现有复习是「全局单一队列」（`review_schedule` + 全局到期调度 + 生词补位 + 毕业露头）。
v2 改成**「固定列表 + 单词级毕业制」**：

- 每次生成 **20 个词**（数量可设）构成一个「复习列表」，作为"一批要啃下的词"；
- 列表里**每个词按自己的 stage** 排下次到期时间，谁到期谁进复习（不要求整列表整齐划一）；
- **星级 = 毕业进度**：star 1–15。评分「记得」star +1、「忘了」star −1（下限 1）；
  star 到 **15 → 该词自动毕业（归档）**，从此不再进任何新列表；
- 单词页加**「已掌握」按钮**：点击直接把 star 写成 15 → 立即毕业归档；
- 列表里所有词都毕业 → 列表空 → **列表自动归档** → 程序生成下一个新列表；
  **用户不能整列表手动归档**，唯一手动归档单词的方式是「已掌握」按钮；
- 卡片先查词典 API 展示**全部释义**，再由 AI 生成**围绕常用义**的例句与固定搭配
  （舍弃偏僻义，帮用户记住常用义）；
- 释义/例句/搭配/AI 语法解释加**收藏按钮**，收藏进该词的**「注释」区**
  （独立于生词本笔记，支持 **Markdown** 渲染，累积多条、按时间倒序全展示）；
- **归档列表可重刷**：侧边栏点开已归档列表重新复习，**纯练习**——只更新
  `review_count` / `last_reviewed_at`，不动 star / stage / 到期时间 / 不进提醒。

> **必然结果（毕业制的固有代价）**：因每个词按自己节奏毕业，"2 轮 = 20 余天"的
> 确定性不再存在——快词几次就 15 星毕业，难词反复「忘了」会卡更久，列表耗时因人而异。
> 这是选择毕业制的直接后果，已与用户确认。

### 本轮范围

- 后端 `/api/v2/review/*`：列表制数据模型、单词级调度、星级毕业、自动归档、
  卡片（全释义 + 常用义例句）、注释收藏、单词本统计、配置。
- 前端：新建单文件页面 `app/review/static/review_v2.html`，路由 `/review/v2`。
  含顶部统计条、侧边栏（活跃 + 历史归档列表）、会话式复习、全释义卡片、
  常用义例句、「已掌握」按钮、星级展示、释义/例句/语法收藏按钮、注释区（Markdown）。
- 现有 v1 `/api/review/*`、`review_schedule`、`review.html` **保持不动**，
  v2 用独立新表，二者数据层隔离。

### 成功标准

- 同一时刻**最多一个** active 列表；列表空（全毕业）后自动归档并生成下一个。
- 列表固定收 `list_size`(20) 个词；新列表从剩余词（不在活跃列表、未毕业）里**随机**抽。
- 每词按自身 stage 排期；「记得 +1 星 / 忘了 −1 星 + stage 重置」；
  star=15 或点「已掌握」→ 该词毕业，不再进新列表。
- 列表内全词毕业 → 列表自动归档；归档列表可在侧边栏重刷（纯练习，只刷次数/时间）。
- 卡片返回词典全部释义 + 围绕常用义的 AI 例句/搭配。
- 收藏写进 `review_annotations`，注释区 Markdown 渲染、累积多条倒序；
  **不改动 `vocabulary_words.note`**。
- 顶部统计 total / mastered(已归档) / unmastered 正确。
- 新增 `script/test_review_v2.py`（纯脚本、隔离 `user_test.db`）跑通 v2；
  v1 `script/test_review.py` 保持全绿。

## 1. 数据模型（新表，`app/review/store_v2.py`）

```sql
CREATE TABLE review_lists (
    id             TEXT PRIMARY KEY,
    seq            INTEGER NOT NULL,              -- 列表序号，单调递增
    status         TEXT NOT NULL DEFAULT 'active',-- active | archived
    size           INTEGER NOT NULL DEFAULT 20,   -- 目标收词数
    created_at     INTEGER NOT NULL,
    archived_at    INTEGER                         -- 全词毕业时写入
);

CREATE TABLE review_list_items (
    list_id         TEXT NOT NULL,
    word_id         TEXT NOT NULL,
    word            TEXT NOT NULL,
    translation     TEXT NOT NULL,
    star            INTEGER NOT NULL DEFAULT 1,   -- 1..15，毕业进度（15=毕业）
    stage           INTEGER NOT NULL DEFAULT 0,   -- 轮内排期游标（0..MAX_STAGE_V2）
    graduated       INTEGER NOT NULL DEFAULT 0,   -- 1=已毕业（从列表移除/不再排期）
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
CREATE INDEX idx_rli_due ON review_list_items(list_id, next_due_at);

-- 注释：收藏的释义/例句/搭配/语法解释，按词累积多条，全展示
CREATE TABLE review_annotations (
    id          TEXT PRIMARY KEY,
    word_id     TEXT NOT NULL,
    word        TEXT NOT NULL,
    kind        TEXT NOT NULL,                   -- definition | example | grammar
    content     TEXT NOT NULL,                   -- Markdown 正文
    source_list TEXT,                            -- 收藏时所在列表 id（可空）
    created_at  INTEGER NOT NULL
);
CREATE INDEX idx_rann_word ON review_annotations(word_id, created_at DESC);
```

- **删除了旧的 `level` 字段**：星级 `star` 即毕业进度，不再另设档位。每词只留
  `star`(毕业) + `stage`(排期) 两个进度字段。
- `review_settings`（JSON）v2 配置：`list_size`(20)、`v2_enabled`。
  （旧设计里的 `round_count`/`target_rounds` **移除**——毕业制下没有"轮"的概念，
  列表何时结束由全词毕业决定，不由轮数决定。）
- 「唯一活跃列表」在 service 层保证：生成新列表前校验无 `status='active'` 列表。
- 注释按 `word_id` 聚合（跨列表共享）。

### star 与 v1 `vocabulary_words.star` 的关系

- v1 生词本 star 是 1–5（用户手动设），v2 列表内 star 是 1–15（毕业进度），
  **两者语义不同，不实时同步**，避免 v2 评分覆盖用户手动星级。
- 仅在**毕业时**（star 达 15）向 `vocabulary_words` 记一次"已掌握"（写法见 §5），
  作为生词本侧的掌握标记。

## 2. 排期阶梯（`stage` → 下次隔多久）

`constants.py` 新增：

```python
SRS_INTERVALS_MINUTES_V2 = (120, 300, 720, 1440, 2880, 4320, 5760)
#  2时  5时  12时  1天   2天   3天   4天
MAX_STAGE_V2 = 6   # 7 档
GRADUATION_STAR = 15
```

- `stage` 决定**下次隔多久**：stage=0 隔 2 时、stage=6 隔 4 天。
- 「记得」`stage +1`（封顶 MAX）；「忘了」`stage 重置到 0`（下次很快再出现）。
- 阶梯是常量，微调直接改这一行。

## 3. 评分与毕业语义（核心）

每词每次评分（`POST /rate`，body `{list_id, word_id, rating: remembered|forgotten}`）：

| 动作 | star（毕业进度） | stage（排期） | next_due_at |
|------|-----------------|---------------|-------------|
| 「记得」remembered | +1（封顶 15） | +1（封顶 MAX） | 按新 stage 的间隔顺延 |
| 「忘了」forgotten   | −1（下限 1）  | 重置 0        | 按最近间隔（很快再见） |

- 同时刷 `review_count + 1`、`last_rated_at`、`last_reviewed_at`。
- **毕业判定**：star 达 `GRADUATION_STAR`(15) **或**用户点「已掌握」→
  `graduated=1`、`graduated_at=now`、`next_due_at=NULL`（不再排期/不再进复习），
  并向 `vocabulary_words` 记"已掌握"标记。
- **毕业词立即从复习流移除**：当天会话若正排到它，跳过；列表剩余数减 1。

> 打分的意义（回应"按钮失效"顾虑）：在毕业制下，「记得/忘了」**直接决定 star
> 升降与 stage 排期**——「记得」推 star 往 15 走、间隔拉长；「忘了」降 star、
> stage 归零很快再见。按钮是毕业制的核心驱动，不是记账。

### 列表状态机

- 列表收词：生成时从 `vocabulary_words` 排除「在活跃列表中的词」和「已毕业词
  （star=15）」，对剩余词**随机抽样** `list_size` 个（`ORDER BY RANDOM() LIMIT ?`）。
  剩余词不足 `list_size` 时按实际数生成并在响应说明。
- 列表内所有词 `graduated=1` → **列表自动归档**（`status='archived'`、写
  `archived_at`）→ 程序自动生成下一个新列表（若还有可选词）。
- **用户不整列表归档**；「已掌握」按钮逐词归档，间接让列表走向空 → 自动归档。

## 4. 调度器接入

v2 是**独立分支**：提醒开关、免打扰、每日配额、LLM 例句配置都读写 v2 自己的
`v2_config`，每日额度记在 v2 自己的 `review_v2_stats` 表，**不依赖也不改动 v1**
（v1 关着，v2 到点照样能提醒）。

- v2 提醒总开关 = `v2_config.v2_enabled`（调度器跑不跑 v2 tick）+ `v2_config.enabled`
  （v2 发不发通知）。两者都开才推。
- 提醒只来源于 **active 列表**里 `graduated=0 且 next_due_at<=now` 的词；
  闸门口径与 v1 同形——「一天最多一条通知 + 免打扰只挡通知 + 推送失败退避」，
  但配额统计走 v2 自己的 `review_v2_stats`。
- `run_review_tick`（v2 版）挑 active 列表到期词组批次、置 `pending_review`、
  推送后写 `push_count`/`last_notified_at`；生词本记账走 `review_word`。
- 调度器唤醒：v1、v2 各算一个下次唤醒时刻，**取更早者**（`next_wakeup_seconds_v2`），
  v2 不搭 v1 唤醒节奏的便车。
- 注意：因单词级排期，**每天到期数量不固定**（毕业制下列表剩余词逐渐减少）。

## 5. 卡片 / 例句 / 注释收藏 / 已掌握

- **卡片**：`query_word()` 返回全部 senses，原样透出全部释义。
- **例句**：改 `example.py` prompt —— 传入排前的常用义 senses，显式指示
  「例句只体现最常用 1–2 个意思，忽略偏僻义」；搭配同样围绕常用义。
- **注释收藏** `POST /api/v2/review/annotations`：body
  `{word_id, word, kind: definition|example|grammar, content}` → 写一行
  `review_annotations`（累积多条，不覆盖、不写 `vocabulary_words.note`）。
  `GET /api/v2/review/annotations?word_id=` 按时间倒序返回该词全部注释。
  语法解释走 `kind=grammar`。
- **已掌握** `POST /api/v2/review/master`：body `{list_id, word_id}` →
  star=15、毕业归档（同毕业判定路径）。

## 6. API 面（`app/review/api_v2.py`，挂 `/api/v2/review`；页面挂 `/review/v2`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET  | `/review/v2` | v2 复习页面（`static/review_v2.html`，no-cache） |
| POST | `/api/v2/review/lists` | 生成新列表（无活跃列表时；随机抽 20 词） |
| GET  | `/api/v2/review/lists` | 列出列表（active/archived，侧边栏用） |
| GET  | `/api/v2/review/lists/{id}` | 列表详情 + 剩余/毕业词 |
| GET  | `/api/v2/review/session` | active 列表今日到期词 + 首张卡 |
| GET  | `/api/v2/review/session/early` | active 列表**提前复习**会话（纯练习：拉全部未毕业词走一遍，不动 star/stage/到期/不进提醒） |
| GET  | `/api/v2/review/session/practice?list_id=` | 归档列表重刷会话（纯练习） |
| GET  | `/api/v2/review/card?word_id=` | 单卡（全释义 + 缓存例句 + 该词注释） |
| POST | `/api/v2/review/rate` | 评分 `{list_id, word_id, rating}`，返回下一张 |
| POST | `/api/v2/review/master` | 「已掌握」→ star=15 毕业归档 |
| POST | `/api/v2/review/example` | 按需生成常用义例句 |
| GET  | `/api/v2/review/annotations?word_id=` | 某词全部注释（倒序） |
| POST | `/api/v2/review/annotations` | 收藏释义/例句/语法 → 注释区 |
| DELETE | `/api/v2/review/annotations/{id}` | 删除一条注释 |
| GET  | `/api/v2/review/stats` | 单词本统计 total / mastered(已归档) / unmastered |
| GET/PUT | `/api/v2/review/config` | list_size / v2_enabled |

## 7. 前端 `static/review_v2.html`（单文件，沿用 review.html 的 CSS 变量/暗色）

- **布局**：顶部统计条 + 左侧侧边栏（活跃列表置顶、历史归档列表按归档时间倒序）
  + 右侧主区（复习会话 / 单词卡 / 注释面板）。窄屏侧边栏折叠。
- **顶部统计条**：`GET /stats` 渲染「单词本总数 / 已掌握（已归档）/ 未掌握」。
- **侧边栏**：`GET /lists` 渲染；活跃列表显示剩余词数/毕业进度；点归档列表进入
  「重刷模式」（`/session/practice`，纯练习，UI 明显标注"复习已归档列表"）。
- **会话**：`GET /session` 拉今日到期词 → 一张张复习；每词显示当前 star(x/15)；
  「记得/忘了」按钮调 `/rate`；例句按需 `/example` 预加载（最多 3 个在飞）。
- **卡片**：全释义列表 + 例句 + 搭配 + **「已掌握」按钮**（点击 `/master`，
  该词立即毕业、从会话移除）+ 每块释义/例句/语法的**收藏按钮**（`/annotations`）。
- **注释区**：卡片右/下「注释」面板，`GET /annotations?word_id=` 渲染，Markdown
  渲染（内置 ~60 行轻量渲染器，覆盖标题/粗体/斜体/列表/代码/链接，HTML 转义防注入，
  不引外部依赖，符合单文件无构建约定）。
- **配置**：list_size / v2_enabled 设置项（沿用 review.html 配置区样式）。

## 8. 测试

新增 `script/test_review_v2.py`（纯脚本、隔离 `user_test.db`）：

- 列表生成：随机抽样、排除活跃/已毕业词、唯一活跃约束、剩余不足额；
- 评分：记得 star+1/stage+1、忘了 star−1/stage 归零、边界（star 1 与 15、stage 0 与 MAX）；
- 毕业：star 达 15 自动毕业、「已掌握」直接毕业、毕业词不再排期/不进新列表；
- 列表自动归档：全词毕业 → archived + 自动生成下一个；
- 归档重刷：只刷 review_count/last_reviewed_at，不动 star/stage/next_due_at；
- 卡片全释义；常用义例句 prompt；
- 注释收藏：累积多条、倒序、不写 `vocabulary_words.note`；
- 单词本统计 total / mastered / unmastered 口径；
- v2 调度只出 active 列表到期词。

v1 `script/test_review.py` 保持全绿。

## 9. 假设与边界

1. **取词**：随机抽样，排除活跃列表中的词与已毕业词；剩余不足额按实际生成并说明。
2. **毕业制无"轮"**：移除 round/target_rounds 概念，列表时长由全词毕业决定，因人而异。
3. **star 1–15 仅 v2 列表内**；不实时回写 v1 `vocabulary_words.star`（1–5），
   仅毕业时记一次"已掌握"标记。
4. **注释共享**：注释按词聚合、跨列表共享；删除列表不影响注释。
5. **Markdown**：注释区前端渲染，后端只存文本；渲染器转义 HTML 防注入。
6. **v1 共存**：本轮 v1 不动、v2 独立表；是否/何时用 v2 替换 v1 队列留待后续决定。
