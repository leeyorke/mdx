# LDOCE6 纯英英词典 API · 接口设计文档

> 依据 `docs/RESTfulAPI接口文档模板.md` 编写。配套开发指导见 `docs/ldoce6-api-feature.md`，
> 上游方案见 `docs/ldoce6.md`。
>
> 数据源 `LDOCE6EnEn.db`（朗文当代高级英语辞典第 6 版 **英英版**，纯英英）。
> 所有响应**不含任何中文字段**。

---

## 接口一

### 1 接口名称

LDOCE6 英英单词查询接口

### 2 接口描述

- 查询指定单词在朗文当代高级英语辞典第 6 版（英英版）中的完整英英释义
- 返回结构化 JSON：词头、音标、英美发音地址、词频等级、逐条释义（含路标 / 例句 / 搭配 / 语域）、短语动词、词源、动词变位表
- 同形词（如 `run` 的 verb / noun）合并在**同一条** entry 内，一次返回全部词性
- 大小写智能回退：先精确匹配原词（保住 `China` 专名），未命中再退小写（`RUN` → `run`）
- 自动跟随词典内部 `@@@LINK=` 变体重定向
- **纯英英**，响应不含任何中文字段

### 3 请求地址

`{apiAddress}/api/ldoce6/word/{word}`

### 4 请求方式

**GET**

### 5 请求参数

#### 5.1 Header 参数

| 参数名       | 必选 | 类型/参数值      | 说明         |
| ------------ | ---- | ---------------- | ------------ |
| Content-Type | 是   | application/json | 请求参数类型 |

#### 5.2 Path 参数

| 参数名 | 必选 | 类型   | 限制条件       | 说明                                             |
| ------ | ---- | ------ | -------------- | ------------------------------------------------ |
| word   | 是   | string | 1 < length ≤ 45 | 要查询的单词。**服务端不做 `.lower()` 预处理**，原样参与精确匹配 |

#### 5.3 Query 参数

| 参数名 | 必选 | 类型    | 限制条件 | 说明                                                                 |
| ------ | ---- | ------- | -------- | -------------------------------------------------------------------- |
| full   | 否   | boolean | 默认 false | `true` 时返回未裁剪全量结构（含语料例句等大块内容）；`false` 时裁剪大块，控制响应体积 |

**注意事项**:
- `word` 大小写敏感：`China` 命中专名词条，`china` 命中普通词义，二者是**不同词条**。
- 若原词无独立键（如 `RUN` / `Hello`），服务端自动回退小写再查。
- 多词短语（如 `run a bath`）走精确匹配，查不到时**不做模糊兜底**；前缀发现请用接口二。

**需要调用到的其他接口**:

| 接口名称       | 接口地址                              | 用途说明                         |
| -------------- | ------------------------------------- | -------------------------------- |
| 英英单词搜索   | `{apiAddress}/api/ldoce6/search`      | 前缀搜索，用于不确定拼写时发现词形 |

### 6 返回示例

**成功（200）**——查 `run`（多词性 + 词频 + 释义，节选）：

```json
{
  "headword": "run",
  "pos": "verb | noun",
  "phonetics": {
    "brE": "/rʌn/",
    "amE": "/rʌn/"
  },
  "audio": {
    "brE": "sound://hwd/bre/5/run_n0205.mp3",
    "amE": "sound://hwd/ame/f/run1.mp3"
  },
  "frequency": {
    "stars": 3,
    "spoken": "S1",
    "written": "W1",
    "academic": null
  },
  "senses": [
    {
      "pos": "verb",
      "number": "1",
      "signpost": "move quickly using your legs",
      "definition": "to move quickly using your legs",
      "register": null,
      "examples": [
        { "text": "She ran to meet him.", "audio": null }
      ],
      "collocations": []
    }
  ],
  "phrasal_verbs": [
    "run across somebody/something",
    "run after somebody/something"
  ],
  "word_origin": "Old English rinnan",
  "verb_table": {
    "simple_form": "run",
    "past": "ran",
    "past_participle": "run",
    "present_participle": "running"
  }
}
```

> 字段均为可选：该词条缺某项（如 `hello` 无 `verb_table`、`abandon` 无 Entry menu）时**不返回该键**。

**失败（404）**：

```json
{
  "detail": "未找到单词 'zzzznotaword' 的释义"
}
```

### 7 备注

- 音标 / 发音地址为朗文原始 `sound://` 协议，客户端需自行适配播放（与现有 OALD 发音机制独立）。
- `frequency.stars` 为朗文词频点数（1–3，对应 `●●●`）；`spoken`/`written` 为口语/书面频率等级（如 `S1`/`W1`）；`academic` 为学术词表标记（`AWL` 或 null）。
- 响应默认裁剪 `EXAMPLES FROM THE CORPUS`、`EXAMPLES FROM OTHER DICTIONARIES` 等大块内容；传 `full=true` 取全量。
- 更多既有接口返回风格参考 `docs/api.md`。

---

## 接口二

### 1 接口名称

LDOCE6 英英单词前缀搜索接口

### 2 接口描述

- 按前缀在朗文英英词典中搜索单词，返回匹配的单词列表
- 用于输入联想、拼写不确定时的词形发现（如 `aban` → `abandon` / `abandoned` / `abandonment` …）
- 仅做前缀匹配（`LIKE 'prefix%'`），走索引，不做模糊 / 容错 / 拼写纠错
- 返回结构与现有 `GET /api/search` 完全一致，便于前端复用

### 3 请求地址

`{apiAddress}/api/ldoce6/search`

### 4 请求方式

**GET**

### 5 请求参数

#### 5.1 Header 参数

| 参数名       | 必选 | 类型/参数值      | 说明         |
| ------------ | ---- | ---------------- | ------------ |
| Content-Type | 是   | application/json | 请求参数类型 |

#### 5.2 Query 参数

| 参数名 | 必选 | 类型   | 限制条件        | 说明                                   |
| ------ | ---- | ------ | --------------- | -------------------------------------- |
| q      | 是   | string | 1 ≤ length      | 搜索前缀。大小写不敏感由服务端 `.lower()` 处理 |
| limit  | 否   | int    | 1 ≤ limit ≤ 100 | 返回结果数量上限，默认 20              |

**注意事项**:
- `q` 传大写亦可（服务端统一小写后匹配）。
- 结果可能包含多词短语（如 `run a bath`）与变体词形。

### 6 返回示例

**成功（200）**——搜 `aban`：

```json
{
  "query": "aban",
  "results": [
    "abandon",
    "abandoned",
    "abandonment",
    "abandon ship",
    "abandon to",
    "abandonware"
  ],
  "count": 6
}
```

### 7 备注

- `count` 为本次实际返回条数（受 `limit` 约束），非全量匹配总数。
- 结果按 `entry` 字典序返回；排序稳定性不做强保证。
- 前缀过短（如单字母）匹配量大，建议前端限制最小输入长度以控制响应。
```
