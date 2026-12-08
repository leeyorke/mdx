"""FastAPI 字典查询接口"""

import logging
from contextlib import asynccontextmanager
from typing import Optional, List

from fastapi import FastAPI, HTTPException, Query, Path, Body
from pydantic import BaseModel, Field

from app.dictionary import query_word, search_words
from app.ldoce6 import query_word_en, search_words_en
from app import eudic
from app.eudic_api import router as eudic_router
from app.goldendict import start_embedded_watcher, stop_embedded_watcher
from app.review.api import router as review_router
from app.review.api_v2 import router as review_v2_router
from app.review.scheduler import scheduler as review_scheduler
from app.vocabulary import (
    add_word,
    count_words_by_source,
    delete_word,
    get_word,
    list_words,
    review_word,
    set_word_source,
    update_word,
)

log = logging.getLogger("app.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """随主应用启停 GoldenDict 监听器与复习提醒调度器（失败不影响 API 服务）"""
    try:
        start_embedded_watcher()
    except Exception:
        log.exception("GoldenDict 监听启动失败（不影响 API 服务）")
    try:
        await review_scheduler.start()
    except Exception:
        log.exception("复习提醒调度器启动失败（不影响 API 服务）")
    try:
        yield
    finally:
        try:
            await review_scheduler.stop()
        except Exception:
            log.exception("复习提醒调度器停止时出错")
        try:
            stop_embedded_watcher()
        except Exception:
            log.exception("GoldenDict 监听停止时出错")


app = FastAPI(
    title="OALD 词典 API",
    description="Oxford Advanced Learner's Dictionary 英汉词典查询接口",
    version="1.0.0",
    contact={"name": "API Support", "email": "support@example.com"},
    license={"name": "MIT"},
    servers=[{"url": "http://127.0.0.1:4080", "description": "本地开发服务"}],
    external_docs={
        "description": "项目 README",
        "url": "/README.md",
    },
    lifespan=lifespan,
)

# 复习提醒（艾宾浩斯主动复习）：REST 接口 + /review 复习页面
app.include_router(review_router)

# 复习系统 v2（列表制 + 单词级毕业制）：独立接口 + /review/v2 页面
app.include_router(review_v2_router)

# 欧路生词本接入：配置、同步、写回
app.include_router(eudic_router)


# ── Request schemas ─────────────────────────────────────────────────


class AddVocabularyWordPayload(BaseModel):
    word: str = Field(
        ...,
        description="要添加的单词",
    )
    translation: str = Field(
        ...,
        description="单词的翻译",
    )
    context_url: Optional[str] = Field(
        None,
        description="上下文链接",
    )
    context_text: Optional[str] = Field(
        None,
        description="上下文文本",
    )
    source_language: Optional[str] = Field(
        None,
        description="源语言",
    )
    target_language: Optional[str] = Field(
        None,
        description="目标语言",
    )
    note: Optional[str] = Field(
        None,
        description="备注",
    )
    from_context: Optional[str] = Field(
        None,
        description="单词出处：收藏时所在的完整句子（仅前端划线收藏写入）",
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "word": "hello",
                    "translation": "你好",
                    "context_url": "https://example.com",
                    "context_text": "Used in a sentence.",
                    "source_language": "en",
                    "target_language": "zh",
                    "note": "Important word",
                    "from_context": "When you're left with no option.",
                }
            ]
        }
    }


class UpdateVocabularyWordPayload(BaseModel):
    star: Optional[int] = Field(
        None,
        ge=1,
        le=5,
        description="评分（1-5）",
    )
    translation: Optional[str] = Field(
        None,
        description="新的翻译",
    )
    note: Optional[str] = Field(
        None,
        description="新的备注",
    )

    model_config = {
        "json_schema_extra": {
            "examples": [{"star": 5, "translation": "新的翻译", "note": "更新后的笔记"}]
        }
    }


class EudicSyncStatus(BaseModel):
    """欧路侧的同步结果。

    写操作（新增/改星级/删除）会把结果带回来：欧路那边失败时**本地已经
    改成功了**，所以这里只报告，不回滚。
    """

    ok: bool = Field(description="是否成功同步到欧路")
    error: Optional[str] = Field(None, description="失败原因")

    model_config = {
        "json_schema_extra": {
            "examples": [{"ok": False, "error": "token 无效或已过期"}]
        }
    }


class VocabularyRecordResponse(BaseModel):
    id: str = Field(description="生词 ID")
    word: str = Field(description="单词")
    translation: str = Field(description="翻译")
    context_url: Optional[str] = Field(None, description="上下文链接")
    context_text: Optional[str] = Field(None, description="上下文文本")
    source_language: Optional[str] = Field(None, description="源语言")
    target_language: Optional[str] = Field(None, description="目标语言")
    star: int = Field(description="评分（1-5）")
    created_at: int = Field(description="创建时间（毫秒时间戳）")
    last_reviewed_at: Optional[int] = Field(
        None, description="最后复习时间（毫秒时间戳）"
    )
    review_count: int = Field(description="复习次数")
    note: Optional[str] = Field(None, description="备注")
    source: str = Field(
        "local", description="来源：local = 本地收藏，eudic = 欧路生词本"
    )
    phonetic: Optional[str] = Field(None, description="音标（欧路侧带过来的）")
    from_context: Optional[str] = Field(
        None, description="单词出处：收藏时所在的完整句子（仅前端划线收藏写入）"
    )

    model_config = {"from_attributes": True}


class AddVocabularyWordResponse(VocabularyRecordResponse):
    eudic_sync: Optional[EudicSyncStatus] = Field(
        None, description="欧路侧同步结果（没涉及欧路时为 null）"
    )
    duplicate: bool = Field(
        False,
        description="true = 生词本里已有这个词（大小写不敏感），本次没有新增记录，返回的是已有记录",
    )


class PatchVocabularyWordResponse(VocabularyRecordResponse):
    eudic_sync: Optional[EudicSyncStatus] = Field(
        None, description="欧路侧同步结果（没涉及欧路时为 null）"
    )


class VocabularyListResponse(BaseModel):
    records: List[VocabularyRecordResponse] = Field(description="生词记录列表")
    total: int = Field(description="总记录数")
    limit: int = Field(description="每页数量")
    offset: int = Field(description="偏移量")
    by_source: dict[str, int] = Field(
        default_factory=dict,
        description="各来源的生词数量（不受当前搜索/筛选影响）",
    )

    model_config = {"from_attributes": True}


class VocabularyMessageResponse(BaseModel):
    message: str = Field(description="消息文本")
    eudic_sync: Optional[EudicSyncStatus] = Field(
        None, description="欧路侧同步结果（没涉及欧路时为 null）"
    )


class WordEntryResponse(BaseModel):
    model_config = {"extra": "allow"}


class Ldoce6EntryResponse(BaseModel):
    """LDOCE6 英英词条响应。字段全部可选、缺则不返回该键，故用 extra=allow 放行任意结构。"""

    model_config = {"extra": "allow"}


class SearchResponse(BaseModel):
    query: str = Field(description="搜索关键词")
    results: List[str] = Field(description="匹配结果列表")
    count: int = Field(description="结果数量")


# ── Root / Dictionary ───────────────────────────────────────────────


@app.get(
    "/",
    summary="API 信息",
    description="返回 API 的基本信息和可用端点列表。",
    tags=["Root"],
    responses={
        200: {
            "description": "API 信息",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "API 信息",
                            "value": {
                                "name": "OALD 词典 API",
                                "version": "1.0.0",
                                "endpoints": {
                                    "查找单词": "GET /api/word/{word}",
                                    "搜索单词": "GET /api/search?q=前缀",
                                    "LDOCE6 英英查词": "GET /api/ldoce6/word/{word}",
                                    "LDOCE6 英英搜索": "GET /api/ldoce6/search?q=前缀",
                                    "添加生词": "POST /api/vocabulary",
                                    "查询生词": "GET /api/vocabulary",
                                    "查看生词": "GET /api/vocabulary/{word_id}",
                                    "更新生词": "PATCH /api/vocabulary/{word_id}",
                                    "删除生词": "DELETE /api/vocabulary/{word_id}",
                                    "复习生词": "POST /api/vocabulary/{word_id}/review",
                                    "复习提醒状态": "GET /api/review/status",
                                    "复习提醒配置": "GET /api/review/config",
                                    "复习页面": "GET /review",
                                },
                            },
                        }
                    },
                }
            },
        }
    },
)
async def root():
    return {
        "name": "OALD 词典 API",
        "version": "1.0.0",
        "endpoints": {
            "查找单词": "GET /api/word/{word}",
            "搜索单词": "GET /api/search?q=前缀",
            "LDOCE6 英英查词": "GET /api/ldoce6/word/{word}",
            "LDOCE6 英英搜索": "GET /api/ldoce6/search?q=前缀",
            "添加生词": "POST /api/vocabulary",
            "查询生词": "GET /api/vocabulary",
            "查看生词": "GET /api/vocabulary/{word_id}",
            "更新生词": "PATCH /api/vocabulary/{word_id}",
            "删除生词": "DELETE /api/vocabulary/{word_id}",
            "复习生词": "POST /api/vocabulary/{word_id}/review",
            "复习提醒状态": "GET /api/review/status",
            "复习提醒配置": "GET /api/review/config",
            "复习页面": "GET /review",
        },
    }


@app.get(
    "/api/word/{word}",
    summary="查询单词详情",
    description="查询指定单词在 OALD 词典中的完整释义，包括词性、发音、释义、例句和主题标签。",
    tags=["Dictionary"],
    response_model=WordEntryResponse,
    responses={
        404: {
            "description": "单词未找到",
            "content": {
                "application/json": {"example": {"detail": "未找到单词 'hello' 的释义"}}
            },
        },
        200: {
            "description": "查询成功",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "单词释义",
                            "value": {
                                "headword": "hello",
                                "pos": "exclamation",
                                "phonetics": {"uk": "həˈləʊ", "us": "həˈloʊ"},
                                "senses": [
                                    {
                                        "number": "1",
                                        "definition": "used as a greeting",
                                        "chinese_definition": "你好；哈罗",
                                        "examples": [
                                            {
                                                "text": "Hello, how are you?",
                                                "chinese": "你好，你好吗？",
                                            }
                                        ],
                                        "topics": [
                                            {"name": "Communication", "level": "B1"}
                                        ],
                                    }
                                ],
                            },
                        }
                    },
                }
            },
        },
    },
)
async def get_word_endpoint(
    word: str = Path(..., description="要查询的单词", examples=[{"value": "hello"}]),
):
    """查询指定单词的完整释义"""
    result = query_word(word.lower())
    if result is None:
        raise HTTPException(status_code=404, detail=f"未找到单词 '{word}' 的释义")
    return result or {}


@app.get(
    "/api/search",
    summary="搜索单词",
    description="根据前缀在 OALD 词典中模糊搜索匹配的单词列表。",
    tags=["Dictionary"],
    response_model=SearchResponse,
    responses={
        422: {
            "description": "参数验证失败",
            "content": {
                "application/json": {
                    "example": {
                        "detail": [
                            {
                                "loc": ["query", "q"],
                                "msg": "field required",
                                "type": "value_error.missing",
                            }
                        ]
                    }
                }
            },
        },
        200: {
            "description": "搜索成功",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "搜索示例",
                            "value": {
                                "query": "hel",
                                "results": ["hello", "help"],
                                "count": 2,
                            },
                        }
                    },
                }
            },
        },
    },
)
async def search(
    q: str = Query(..., description="搜索前缀", examples=[{"value": "hel"}]),
    limit: int = Query(
        20,
        ge=1,
        le=100,
        description="返回结果数量",
        examples=[{"value": 20}],
    ),
):
    """按前缀模糊搜索单词"""
    results = search_words(q.lower(), limit)
    return {"query": q, "results": results, "count": len(results)}


# ── LDOCE6 英英词典（朗文当代高级英语辞典第 6 版 英英版，纯英英） ─────────


@app.get(
    "/api/ldoce6/word/{word}",
    summary="LDOCE6 英英单词查询",
    description=(
        "查询指定单词在朗文当代高级英语辞典第 6 版（英英版）中的完整英英释义，"
        "返回词头、音标、英美发音、词频、逐条释义（路标/例句/搭配/语域）、短语动词、"
        "词源、动词变位表。同形词（run 的 verb/noun）合并在同一条 entry 内一次返回。"
        "大小写智能回退：先精确匹配原词（保住 China 专名），未命中再退小写（RUN → run）。"
        "自动跟随词典内部 @@@LINK= 变体重定向。**纯英英**，响应不含任何中文字段。"
    ),
    tags=["LDOCE6"],
    response_model=Ldoce6EntryResponse,
    responses={
        404: {
            "description": "单词未找到",
            "content": {
                "application/json": {
                    "example": {"detail": "未找到单词 'zzzznotaword' 的释义"}
                }
            },
        },
        200: {
            "description": "查询成功",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "查 run（多词性 + 词频 + 释义，节选）",
                            "value": {
                                "headword": "run",
                                "pos": "verb | noun",
                                "phonetics": {"brE": "/rʌn/"},
                                "audio": {
                                    "brE": "sound://hwd/bre/5/run_n0205.mp3",
                                    "amE": "sound://hwd/ame/f/run1.mp3",
                                },
                                "frequency": {
                                    "stars": 3,
                                    "spoken": "S1",
                                    "written": "W1",
                                },
                                "senses": [
                                    {
                                        "pos": "verb",
                                        "number": "1",
                                        "signpost": "move quickly using your legs",
                                        "definition": "to move quickly using your legs",
                                        "register": None,
                                        "examples": [
                                            {"text": "She ran to meet him.", "audio": None}
                                        ],
                                        "collocations": [],
                                    }
                                ],
                                "phrasal_verbs": [
                                    "run across somebody/something",
                                    "run after somebody/something",
                                ],
                                "word_origin": "Origin: Old English rinnan",
                                "verb_table": {
                                    "simple_form": "run",
                                    "past": "ran",
                                    "past_participle": "run",
                                    "present_participle": "running",
                                },
                            },
                        }
                    },
                }
            },
        },
    },
)
async def get_ldoce6_word_endpoint(
    word: str = Path(..., description="要查询的单词（服务端不做 .lower() 预处理）", examples=[{"value": "run"}]),
    full: bool = Query(
        False,
        description="true 时返回未裁剪全量结构（含语料例句等大块内容）；false 裁剪大块",
    ),
):
    """查询 LDOCE6 英英释义（大小写智能回退 + @@@LINK 跟随）

    注意：不要预先 .lower()——LDOCE6 专名与普通词各有独立键（China/china），
    必须先原词精确查、未命中再退小写，由 query_word_en 内部处理。
    """
    result = query_word_en(word, full=full)
    if result is None:
        raise HTTPException(status_code=404, detail=f"未找到单词 '{word}' 的释义")
    return result or {}


@app.get(
    "/api/ldoce6/search",
    summary="LDOCE6 英英单词前缀搜索",
    description=(
        "按前缀在朗文英英词典中搜索单词，返回匹配的单词列表。仅做前缀匹配"
        "（LIKE 'prefix%'），走索引，不做模糊/容错/拼写纠错。用于输入联想、"
        "拼写不确定时的词形发现（如 aban → abandon / abandoned / abandonment …）。"
    ),
    tags=["LDOCE6"],
    response_model=SearchResponse,
    responses={
        422: {
            "description": "参数验证失败",
            "content": {
                "application/json": {
                    "example": {
                        "detail": [
                            {
                                "loc": ["query", "q"],
                                "msg": "field required",
                                "type": "value_error.missing",
                            }
                        ]
                    }
                }
            },
        },
        200: {
            "description": "搜索成功",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "搜 aban",
                            "value": {
                                "query": "aban",
                                "results": [
                                    "abandon",
                                    "abandoned",
                                    "abandonment",
                                    "abandon ship",
                                    "abandon to",
                                    "abandonware",
                                ],
                                "count": 6,
                            },
                        }
                    },
                }
            },
        },
    },
)
async def ldoce6_search(
    q: str = Query(..., description="搜索前缀（大小写不敏感，服务端统一小写）", examples=[{"value": "aban"}]),
    limit: int = Query(
        20,
        ge=1,
        le=100,
        description="返回结果数量上限",
        examples=[{"value": 20}],
    ),
):
    """按前缀搜索 LDOCE6 英英单词"""
    results = search_words_en(q, limit)
    return {"query": q, "results": results, "count": len(results)}


# ── Vocabulary ──────────────────────────────────────────────────────


@app.post(
    "/api/vocabulary",
    summary="添加生词",
    description="将新单词添加到用户的生词本中。生词本已有时（大小写不敏感）不重复添加，直接返回已有记录并标记 duplicate。",
    tags=["Vocabulary"],
    response_model=AddVocabularyWordResponse,
    responses={
        422: {
            "description": "请求体验证失败",
            "content": {
                "application/json": {
                    "example": {
                        "detail": [
                            {
                                "loc": ["body", "word"],
                                "msg": "field required",
                                "type": "value_error.missing",
                            }
                        ]
                    }
                }
            },
        },
        200: {
            "description": "创建成功（生词本已有时返回已有记录）",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "生词记录",
                            "value": {
                                "id": "550e8400-e29b-41d4-a716-446655440000",
                                "word": "hello",
                                "translation": "你好",
                                "context_url": None,
                                "context_text": None,
                                "source_language": None,
                                "target_language": None,
                                "star": 1,
                                "created_at": 1700000000000,
                                "last_reviewed_at": None,
                                "review_count": 0,
                                "note": None,
                                "duplicate": False,
                            },
                        },
                        "duplicate": {
                            "summary": "生词本已有时（不新增记录）",
                            "value": {
                                "id": "550e8400-e29b-41d4-a716-446655440000",
                                "word": "hello",
                                "translation": "你好",
                                "context_url": None,
                                "context_text": None,
                                "source_language": None,
                                "target_language": None,
                                "star": 3,
                                "created_at": 1699990000000,
                                "last_reviewed_at": None,
                                "review_count": 2,
                                "note": None,
                                "duplicate": True,
                            },
                        },
                    },
                }
            },
        },
    },
)
async def create_vocabulary(
    payload: AddVocabularyWordPayload = Body(..., description="生词信息"),
):
    """添加生词到生词本（重复收藏不新增记录）"""
    record, created = add_word(
        word=payload.word,
        translation=payload.translation,
        context_url=payload.context_url,
        context_text=payload.context_text,
        source_language=payload.source_language,
        target_language=payload.target_language,
        note=payload.note,
        from_context=payload.from_context,
    )

    if not created:
        # 生词本里已有这个词：不再插一条，也不再推欧路——首次收藏时已经
        # 推过（欧路侧 POST /studylist/word 本身是 upsert，重复推只会
        # 刷新它的 add_time，没有意义）。
        return {**record, "duplicate": True}

    eudic_sync = None
    if eudic.sync_new_words_enabled():
        # 推欧路失败**不回滚**本地：本地这条已经收好了，回滚会让用户
        # 以为收藏没成功，词却从列表里消失了。
        try:
            eudic.push_new_word(
                record["word"],
                int(record["star"]),
                record.get("context_text") or "",
            )
            category_id = eudic.config_category_id()
            record = set_word_source(
                record["id"],
                "eudic",
                eudic.make_source_id(category_id, record["word"]),
                category_id,
            ) or record
            eudic_sync = {"ok": True}
        except (eudic.EudicError, ValueError) as exc:
            log.warning("同步到欧路失败：%s", exc)
            eudic_sync = {"ok": False, "error": str(exc)}

    return {**record, "duplicate": False, "eudic_sync": eudic_sync}


@app.get(
    "/api/vocabulary",
    summary="分页查询生词本",
    description="分页获取用户的生词本列表，支持按创建时间、星级或单词排序，并可按单词模糊搜索。",
    tags=["Vocabulary"],
    response_model=VocabularyListResponse,
    responses={
        422: {
            "description": "参数验证失败",
            "content": {
                "application/json": {
                    "example": {
                        "detail": [
                            {
                                "loc": ["query", "limit"],
                                "msg": "value_error.number.not_le",
                                "type": "value_error.number.not_le",
                            }
                        ]
                    }
                }
            },
        },
        200: {
            "description": "查询成功",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "分页示例",
                            "value": {
                                "records": [
                                    {
                                        "id": "550e8400-e29b-41d4-a716-446655440000",
                                        "word": "hello",
                                        "translation": "你好",
                                        "context_url": None,
                                        "context_text": None,
                                        "source_language": None,
                                        "target_language": None,
                                        "star": 5,
                                        "created_at": 1700000000000,
                                        "last_reviewed_at": 1700000000000,
                                        "review_count": 2,
                                        "note": "复习用",
                                    }
                                ],
                                "total": 1,
                                "limit": 20,
                                "offset": 0,
                            },
                        }
                    },
                }
            },
        },
    },
)
async def list_vocabulary(
    limit: int = Query(
        20, ge=1, le=500, description="返回数量", examples=[{"value": 20}]
    ),
    offset: int = Query(0, ge=0, description="偏移量", examples=[{"value": 0}]),
    sortBy: str = Query(
        "createdAt",
        description="排序字段: createdAt | star | word",
        examples=[{"value": "createdAt"}],
    ),
    sortOrder: str = Query(
        "desc",
        description="排序方向: asc | desc",
        examples=[{"value": "desc"}],
    ),
    search: Optional[str] = Query(
        None, description="按 word 模糊搜索", examples=[{"value": "hel"}]
    ),
    source: Optional[str] = Query(
        None,
        description="按来源过滤: all | local | eudic（不传 = 全部）",
        examples=[{"value": "all"}],
    ),
):
    """分页查询生词本"""
    # 将前端驼峰字段名映射为 SQLite 字段名
    sort_map = {"createdAt": "created_at", "star": "star", "word": "word"}
    sort_by_db = sort_map.get(sortBy, "created_at")

    records, total = list_words(
        limit=limit,
        offset=offset,
        sort_by=sort_by_db,
        sort_order=sortOrder,
        search=search,
        source=source,
    )
    return {
        "records": records,
        "total": total,
        "limit": limit,
        "offset": offset,
        "by_source": count_words_by_source(),
    }


@app.get(
    "/api/vocabulary/{word_id}",
    summary="查看生词详情",
    description="根据生词 ID 查看详细信息。",
    tags=["Vocabulary"],
    response_model=VocabularyRecordResponse,
    responses={
        404: {
            "description": "生词不存在",
            "content": {"application/json": {"example": {"detail": "生词不存在"}}},
        },
        200: {
            "description": "查询成功",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "生词详情",
                            "value": {
                                "id": "550e8400-e29b-41d4-a716-446655440000",
                                "word": "hello",
                                "translation": "你好",
                                "context_url": None,
                                "context_text": None,
                                "source_language": None,
                                "target_language": None,
                                "star": 3,
                                "created_at": 1700000000000,
                                "last_reviewed_at": 1700000000000,
                                "review_count": 1,
                                "note": "复习用",
                            },
                        }
                    },
                }
            },
        },
    },
)
async def get_vocabulary(
    word_id: str = Path(
        ...,
        description="生词 ID",
        examples=[{"value": "550e8400-e29b-41d4-a716-446655440000"}],
    ),
):
    """按 ID 查看生词详情"""
    record = get_word(word_id)
    if record is None:
        raise HTTPException(status_code=404, detail="生词不存在")
    return record or {}


@app.patch(
    "/api/vocabulary/{word_id}",
    summary="更新生词",
    description="更新生词的评分、翻译或笔记。至少需要提供一个更新字段。",
    tags=["Vocabulary"],
    response_model=PatchVocabularyWordResponse,
    responses={
        400: {
            "description": "未提供更新字段",
            "content": {
                "application/json": {"example": {"detail": "请提供至少一个更新字段"}}
            },
        },
        404: {
            "description": "生词不存在",
            "content": {"application/json": {"example": {"detail": "生词不存在"}}},
        },
        422: {
            "description": "请求体验证失败",
            "content": {
                "application/json": {
                    "example": {
                        "detail": [
                            {
                                "loc": ["body", "star"],
                                "msg": "value_error.number.not_le",
                                "type": "value_error.number.not_le",
                            }
                        ]
                    }
                }
            },
        },
        200: {
            "description": "更新成功",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "更新后的生词",
                            "value": {
                                "id": "550e8400-e29b-41d4-a716-446655440000",
                                "word": "hello",
                                "translation": "你好",
                                "context_url": None,
                                "context_text": None,
                                "source_language": None,
                                "target_language": None,
                                "star": 5,
                                "created_at": 1700000000000,
                                "last_reviewed_at": 1700000001000,
                                "review_count": 1,
                                "note": "更新后的笔记",
                            },
                        }
                    },
                }
            },
        },
    },
)
async def patch_vocabulary(
    word_id: str = Path(
        ...,
        description="生词 ID",
        examples=[{"value": "550e8400-e29b-41d4-a716-446655440000"}],
    ),
    payload: UpdateVocabularyWordPayload = Body(..., description="更新负载"),
):
    """更新生词（star / translation / note）"""
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="请提供至少一个更新字段")

    record = update_word(word_id, updates)
    if record is None:
        raise HTTPException(status_code=404, detail="生词不存在")

    eudic_sync = None
    if record.get("source") == "eudic" and "star" in updates:
        try:
            eudic.push_star(record["word"], int(updates["star"]))
            eudic_sync = {"ok": True}
        except eudic.EudicError as exc:
            # 本地星级已经改好了，只是没同步过去——报告出来，不回滚。
            log.warning("同步星级到欧路失败：%s", exc)
            eudic_sync = {"ok": False, "error": str(exc)}

    return {**record, "eudic_sync": eudic_sync}


@app.delete(
    "/api/vocabulary/{word_id}",
    summary="删除生词",
    description="根据生词 ID 永久删除生词记录。",
    tags=["Vocabulary"],
    response_model=VocabularyMessageResponse,
    responses={
        404: {
            "description": "生词不存在",
            "content": {"application/json": {"example": {"detail": "生词不存在"}}},
        },
        200: {
            "description": "删除成功",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "删除响应",
                            "value": {"message": "删除成功"},
                        }
                    },
                }
            },
        },
    },
)
async def remove_vocabulary(
    word_id: str = Path(
        ...,
        description="生词 ID",
        examples=[{"value": "550e8400-e29b-41d4-a716-446655440000"}],
    ),
):
    """删除生词"""
    # 先取记录：要知道它是不是欧路来的，才知道要不要同步删除
    existing = get_word(word_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="生词不存在")

    if not delete_word(word_id):
        raise HTTPException(status_code=404, detail="生词不存在")

    eudic_sync = None
    if existing.get("source") == "eudic":
        try:
            eudic.push_delete(existing["word"])
            eudic_sync = {"ok": True}
        except eudic.EudicError as exc:
            # 本地已经删掉了，欧路那边还留着——告诉调用方。
            log.warning("同步删除到欧路失败：%s", exc)
            eudic_sync = {"ok": False, "error": str(exc)}

    return {"message": "删除成功", "eudic_sync": eudic_sync}


@app.post(
    "/api/vocabulary/{word_id}/review",
    summary="标记复习",
    description="将生词标记为复习一次，自动增加复习次数并更新最后复习时间。",
    tags=["Vocabulary"],
    response_model=VocabularyRecordResponse,
    responses={
        404: {
            "description": "生词不存在",
            "content": {"application/json": {"example": {"detail": "生词不存在"}}},
        },
        200: {
            "description": "复习成功",
            "content": {
                "application/json": {
                    "examples": {
                        "normal": {
                            "summary": "复习响应",
                            "value": {
                                "id": "550e8400-e29b-41d4-a716-446655440000",
                                "word": "hello",
                                "translation": "你好",
                                "context_url": None,
                                "context_text": None,
                                "source_language": None,
                                "target_language": None,
                                "star": 2,
                                "created_at": 1700000000000,
                                "last_reviewed_at": 1700000002000,
                                "review_count": 2,
                                "note": None,
                            },
                        }
                    },
                }
            },
        },
    },
)
async def review_vocabulary(
    word_id: str = Path(
        ...,
        description="生词 ID",
        examples=[{"value": "550e8400-e29b-41d4-a716-446655440000"}],
    ),
):
    """标记复习一次"""
    record = review_word(word_id)
    if record is None:
        raise HTTPException(status_code=404, detail="生词不存在")
    return record
