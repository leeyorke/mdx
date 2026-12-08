# api


## API 端点

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/` | API 信息 |
| `GET` | `/api/word/{word}` | 查询单词完整释义（结构化 JSON，OALD 英汉） |
| `GET` | `/api/search?q=前缀&limit=20` | 按前缀模糊搜索单词（OALD） |
| `GET` | `/api/ldoce6/word/{word}?full=false` | LDOCE6 英英查词（朗文第 6 版英英版，纯英英，无中文字段） |
| `GET` | `/api/ldoce6/search?q=前缀&limit=20` | LDOCE6 英英前缀搜索 |
| `POST` | `/api/vocabulary` | 添加生词到生词本 |
| `GET` | `/api/vocabulary?limit=20&offset=0&sortBy=createdAt&sortOrder=desc&search=` | 分页查询生词本 |
| `GET` | `/api/vocabulary/{word_id}` | 查看生词详情 |
| `PATCH` | `/api/vocabulary/{word_id}` | 更新生词（star / translation / note） |
| `DELETE` | `/api/vocabulary/{word_id}` | 删除生词 |
| `POST` | `/api/vocabulary/{word_id}/review` | 标记复习一次 |
| `GET` | `/api/review/status` | 复习提醒状态（可复习词数、今日已复习/已提醒、下次到期、通知是否可用） |
| `GET` | `/api/review/config` | 读取复习提醒配置 |
| `PUT` | `/api/review/config` | 更新复习提醒配置 |
| `GET` | `/api/review/session?mode=auto\|manual` | 组装一次复习会话（有序词表 + 第一张卡片） |
| `POST` | `/api/review/example` | 按需生成（并缓存）一个词的例句 |
| `POST` | `/api/review/sync` | 用生词本对齐复习队列（内部，调度器用） |
| `POST` | `/api/review/tick` | 立刻跑一轮调度：一天最多一条批量通知（内部/调试） |
| `DELETE` | `/api/review/queue` | 清空复习队列（内部/调试） |
| `GET` | `/api/review/card?word_id=` | 取一张复习卡片 |
| `POST` | `/api/review/rate` | 记录复习评分 `{word_id, kind, next_word_id?}`，返回下一张卡片 |
| `POST` | `/api/review/notify-test` | 发送一条测试通知（内部/调试，页面已无入口） |
| `GET` | `/api/review/pending` | 待评分的词列表 |
| `GET` | `/review` | 复习页面（会话式复习 + 配置） |
| `GET` | `/docs` | Swagger UI 交互文档（FastAPI 自动生成） |

### 复习成果检验（写作 + LLM 评卷）

详见 `docs/writing.md`。评卷复用复习提醒配置里的 `llm`（`base_url` / `api_key` /
`model`），不单独配置。

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/review/writing/challenge` | 取检验词表（**只给词形不给释义**），可选 `word_ids`（逗号分隔）/ `mode` |
| `POST` | `/api/review/writing/grade` | `{task_id, text, mode}` → 分数 + 用词覆盖 + 逐条批改 + 内联高亮 span |
| `POST` | `/api/review/writing/draft` | `{task_id, text, mode}` 保存草稿为笔记（不打分） |
| `POST` | `/api/review/writing/notes` | `{submission_id}` 把已评卷的提交存为写作笔记 |
| `GET` | `/api/review/writing/notes` | 分页列笔记，`filter=all\|high\|improve` + `sortBy`/`sortOrder`，带三档计数 |
| `GET` | `/api/review/writing/notes/{id}` | 单篇笔记详情（含完整评卷结果） |
| `DELETE` | `/api/review/writing/notes/{id}` | 删除笔记 |
| `GET` | `/verify` | 检验页面（写作 + 评卷弹层 + 写作笔记列表） |

## 请求及响应示例

### `GET /api/word/{word}`
> 查询一个单词的完整释义

```json
{
  "headword": "apply",
  "id": "apply_h_1",
  "pos": "verb",
  "phonetics": {
    "uk": "/əˈplaɪ/",
    "us": "/əˈplaɪ/"
  },
  "senses": [
    {
      "number": "1",
      "definition": "to make a formal request, usually in writing, for something such as a job, a loan, permission for something, a place at a university, etc.",
      "chinese_definition": "（通常以书面形式）申请，请求",
      "examples": [
        {
          "text": "",
          "chinese": "你应该当面／写信申请。"
        },
        {
          "text": "apply for job",
          "chinese": "我已经决定申请这份新工作。"
        },
        {
          "text": "",
          "chinese": "他们已成功申请政治庇护。"
        },
        {
          "text": "apply for a visa/passport/grant/licence",
          "chinese": "申请签证／护照／拨款／执照"
        },
        {
          "text": "applied for permission",
          "chinese": "开发商申请建造 200 多栋房屋的规划许可。"
        },
        {
          "text": "",
          "chinese": "向公司／大学申请"
        },
        {
          "text": "",
          "chinese": "他们可以向法院申请撤销该决定。"
        },
        {
          "text": "",
          "chinese": "他已报名参军。"
        }
      ]
    },
    {
      "number": "2",
      "definition": "to affect or be relevant to somebody/something",
      "chinese_definition": "有关；涉及",
      "examples": [
        {
          "text": "",
          "chinese": "18 岁以下者按特殊情况处理。"
        },
        {
          "text": "rules applied",
          "chinese": "这些条例适用于员工及其工作中的行为。"
        },
        {
          "text": "",
          "chinese": "我所说的只涉及你们中的一些人。"
        },
        {
          "text": "apply equally",
          "chinese": "该政策将平等地适用于所有人。"
        },
        {
          "text": "law applied",
          "chinese": "该法律仅适用于成员国的工人。"
        },
        {
          "text": "",
          "chinese": "“乏味”这个词绝对和她的小说沾不上边儿。"
        }
      ]
    },
    {
      "number": "3",
      "definition": "to use something or make something work in a particular situation",
      "chinese_definition": "使用；应用",
      "examples": [
        {
          "text": "apply pressure",
          "chinese": "施加政治压力"
        },
        {
          "text": "apply principles",
          "chinese": "这项挑战让学生能够应用他们在课堂上学到的经济原理。"
        },
        {
          "text": "",
          "chinese": "实施经济制裁"
        },
        {
          "text": "",
          "chinese": "应用测试/方法/技术/方法/规则"
        },
        {
          "text": "apply standards",
          "chinese": "我们需要对自己和他人采用相同的标准。"
        },
        {
          "text": "",
          "chinese": "这项新技术已应用于农业。"
        },
        {
          "text": "",
          "chinese": "现在是运用你所学知识的时候了。"
        }
      ]
    },
    {
      "number": "4",
      "definition": "to put or spread something such as paint, cream, etc. onto a surface",
      "chinese_definition": "涂；敷；施",
      "examples": [
        {
          "text": "",
          "chinese": "把乳霜薄薄地抹在脸和脖子上。"
        },
        {
          "text": "",
          "chinese": "胶水应涂在两个表面上。"
        },
        {
          "text": "",
          "chinese": "她梳了梳头，然后仔细地化了妆。"
        },
        {
          "text": "",
          "chinese": "油漆是用细刷子涂的。"
        }
      ]
    },
    {
      "number": "5",
      "definition": "to work at something or study something very hard",
      "chinese_definition": "勤奋工作；努力学习",
      "examples": [
        {
          "text": "",
          "chinese": "努力学习就会通过考试。"
        },
        {
          "text": "",
          "chinese": "我们绞尽脑汁寻求解决问题的办法。"
        }
      ]
    },
    {
      "number": "6",
      "definition": "to press on something hard with your hand, foot, etc. to make something work or have an effect on something",
      "chinese_definition": "手压；脚踩",
      "examples": [
        {
          "text": "",
          "chinese": "踩刹车"
        },
        {
          "text": "",
          "chinese": "压住伤口可以止血。"
        }
      ]
    }
  ]
}
```

### `GET /api/search?q=前缀&limit=20`
> 按前缀模糊搜索单词
```json
{
  "query": "aban",
  "results": [
    "abandon",
    "abandon's",
    "abandon_1",
    "abandon_2",
    "abandonable",
    "abandoned",
    "abandoned",
    "abandonedly",
    "abandoner",
    "abandoner's"
  ],
  "count": 10
}
```

### `GET /api/ldoce6/word/{word}`
> LDOCE6 英英查词（朗文当代高级英语辞典第 6 版 英英版，**纯英英，响应不含任何中文字段**）

查询 `run`（多词性 + 词频 + 释义，节选）。同形词合并在同一条 entry 内一次返回全部词性；
大小写智能回退（先精确匹配原词保住 `China` 专名，未命中再退小写 `RUN` → `run`）；
自动跟随词典内部 `@@@LINK=` 变体重定向。

- `frequency.stars` 为朗文词频点数（1–3，对应 `●●●`）；`spoken`/`written` 为口语/书面
  频率等级（如 `S1`/`W1`）；`academic` 为学术词表标记（`AWL` 或缺省）。
- 音标 / 发音地址为朗文原始 `sound://` 协议，客户端需自行适配播放。
- 默认裁剪 `EXAMPLES FROM THE CORPUS`、`EXAMPLES FROM OTHER DICTIONARIES` 等大块内容；
  传 `full=true` 取全量（额外返回 `popups` 字段）。
- 字段均为可选：该词条缺某项（如 `hello` 无 `verb_table`）时**不返回该键**。

```json
{
  "headword": "run",
  "pos": "verb | noun",
  "phonetics": {
    "brE": "/rʌn/"
  },
  "audio": {
    "brE": "sound://hwd/bre/5/run_n0205.mp3",
    "amE": "sound://hwd/ame/f/run1.mp3"
  },
  "frequency": {
    "stars": 3,
    "spoken": "S1",
    "written": "W1"
  },
  "senses": [
    {
      "pos": "verb",
      "number": "1",
      "signpost": "move quickly using your legs",
      "definition": "to move quickly using your legs",
      "register": "not polite",
      "examples": [
        { "text": "I ran down the stairs as fast as I could.", "audio": "sound://exa/ame/8/laad3exa_71758.mp3" }
      ],
      "collocations": []
    }
  ],
  "phrasal_verbs": [
    "run across somebody/something",
    "run after somebody/something"
  ],
  "word_origin": "Origin: Old English rinnan",
  "verb_table": {
    "simple_form": "run",
    "past": "ran",
    "past_participle": "run",
    "present_participle": "running"
  }
}
```

**失败（404）**

```json
{ "detail": "未找到单词 'zzzznotaword' 的释义" }
```

### `GET /api/ldoce6/search?q=前缀&limit=20`
> LDOCE6 英英前缀搜索（仅前缀匹配，走索引，不做模糊/容错/拼写纠错）

```json
{
  "query": "aban",
  "results": [
    "abandon",
    "abandon a pretence",
    "abandon ship",
    "abandon to",
    "abandon/give up/drop a pretence",
    "abandoned",
    "abandonment",
    "abandonware"
  ],
  "count": 8
}
```

> `count` 为本次实际返回条数（受 `limit` 约束），非全量匹配总数。结果可能包含
> 多词短语（如 `run a bath`）与变体词形。

### `POST /api/vocabulary`

> 添加生词。**生词本已有时（大小写不敏感，全表）不重复添加**：返回已有记录，
> 响应带 `duplicate: true`，不会插入第二行，也不会刷新 `created_at`。首次添加
> 才走欧路推送（`eudic_sync`）。

**请求体**

> 字段为 snake_case。`from_context` 是单词出处（收藏时所在的完整句子），仅前端
> 划线收藏写入；欧路 / GoldenDict 等其它途径不传（落库为空）。

```json
{
  "word": "apple",
  "translation": "苹果",
  "context_url": "https://example.com/article/1",
  "context_text": "I ate an apple.",
  "source_language": "eng",
  "target_language": "zho",
  "note": "test",
  "from_context": "I ate an apple."
}
```

**响应**

```json
{
  "id": "f96978fb-1b87-40ca-999d-9fa908dd7464",
  "word": "apple",
  "translation": "苹果",
  "context_url": "https://example.com/article/1",
  "context_text": "I ate an apple.",
  "source_language": "eng",
  "target_language": "zho",
  "star": 1,
  "created_at": 1748832000000,
  "last_reviewed_at": null,
  "review_count": 0,
  "note": "test",
  "source": "local",
  "phonetic": null,
  "from_context": "I ate an apple.",
  "duplicate": false
}
```

### `GET /api/vocabulary`

> 分页查询生词本。

**查询参数**

- `limit`：返回数量，默认 20，范围 1-100
- `offset`：偏移量，默认 0
- `sortBy`：排序字段，可选 `createdAt` | `star` | `word`，默认 `createdAt`
- `sortOrder`：排序方向，可选 `asc` | `desc`，默认 `desc`
- `search`：按 `word` 模糊搜索，可选

**响应**

```json
{
  "records": [
    {
      "id": "f96978fb-1b87-40ca-999d-9fa908dd7464",
      "word": "apple",
      "translation": "苹果",
      "context_url": "https://example.com/article/1",
      "context_text": "I ate an apple.",
      "source_language": "eng",
      "target_language": "zho",
      "star": 5,
      "created_at": 1748832000000,
      "last_reviewed_at": 1748832600000,
      "review_count": 1,
      "note": "记住了",
      "source": "local",
      "phonetic": null,
      "from_context": "I ate an apple."
    }
  ],
  "total": 1,
  "limit": 20,
  "offset": 0
}
```

### `GET /api/vocabulary/{word_id}`

> 查看单个生词详情

**响应**

```json
{
  "id": "f96978fb-1b87-40ca-999d-9fa908dd7464",
  "word": "apple",
  "translation": "苹果",
  "context_url": "https://example.com/article/1",
  "context_text": "I ate an apple.",
  "source_language": "eng",
  "target_language": "zho",
  "star": 1,
  "created_at": 1748832000000,
  "last_reviewed_at": null,
  "review_count": 0,
  "note": "test",
  "source": "local",
  "phonetic": null,
  "from_context": "I ate an apple."
}
```

### `PATCH /api/vocabulary/{word_id}`

> 更新生词，仅允许修改 `star`、`translation`、`note`。

**请求体**

```json
{
  "star": 5,
  "note": "记住了"
}
```

### `DELETE /api/vocabulary/{word_id}`

> 删除生词。

**响应**

```json
{
  "message": "删除成功"
}
```

### `POST /api/vocabulary/{word_id}/review`

> 标记复习一次，`review_count` +1 并更新 `last_reviewed_at`。

**响应**

```json
{
  "id": "f96978fb-1b87-40ca-999d-9fa908dd7464",
  "word": "apple",
  "translation": "苹果",
  "context_url": "https://example.com/article/1",
  "context_text": "I ate an apple.",
  "source_language": "eng",
  "target_language": "zho",
  "star": 5,
  "created_at": 1748832000000,
  "last_reviewed_at": 1748832600000,
  "review_count": 1,
  "note": "记住了",
  "source": "local",
  "phonetic": null,
  "from_context": "I ate an apple."
}
```