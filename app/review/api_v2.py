"""复习系统 v2 的 REST 接口 + 复习页面

挂载在 ``/api/v2/review/*``（接口）与 ``/review/v2``（页面）。与 v1
（:mod:`app.review.api`，``/api/review/*`` + ``/review``）**完全独立**：v2 用
列表制 + 单词级毕业制的新表，路由也不共用，便于并存与灰度切换。

例句生成走线程池（LLM 往返要一两秒），别占事件循环拖慢状态接口与调度器。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.review import service_v2

log = logging.getLogger("app.review.api_v2")

router = APIRouter(tags=["Review v2"])

STATIC_DIR = Path(__file__).resolve().parent / "static"


# ── Schemas ─────────────────────────────────────────────────────────


class V2ConfigPayload(BaseModel):
    """复习 v2 配置（只需传要改的字段）。

    v2 独立分支，自带一整套提醒/例句配置；``quiet_hours`` / ``llm`` 传子集时
    在 service 层逐键合并，不会覆盖未传的子键。
    """

    list_size: Optional[int] = Field(
        None, ge=1, le=200, description="每个复习列表收多少词（默认 20）"
    )
    enabled: Optional[bool] = Field(
        None, description="复习提醒总开关（关着则 v2 不发任何通知）"
    )
    quiet_hours: Optional[dict] = Field(
        None, description="免打扰时段 {enabled, start, end}，时段内不发通知"
    )
    generate_example: Optional[bool] = Field(
        None, description="是否用 LLM 生成例句"
    )
    llm: Optional[dict] = Field(
        None, description="LLM 连接 {base_url, api_key, model}（OpenAI 兼容）"
    )


class V2RatePayload(BaseModel):
    """一次评分。"""

    word_id: str = Field(..., description="生词 ID")
    rating: str = Field(
        ...,
        description="评分：remembered（记得）| forgotten（忘了）",
    )
    list_id: Optional[str] = Field(None, description="列表 ID（不传则按词定位）")
    next_word_id: Optional[str] = Field(
        None, description="会话里的下一个生词 ID；传了就连同它的卡片一起返回"
    )
    practice: bool = Field(
        False,
        description="纯练习评分（活跃列表提前复习用）：只刷次数/时间，不动 star/stage/到期",
    )


class V2MasterPayload(BaseModel):
    """「已掌握」按钮。"""

    word_id: str = Field(..., description="生词 ID")
    list_id: Optional[str] = Field(None, description="列表 ID（不传则按词定位）")


class V2ExamplePayload(BaseModel):
    """按需生成常用义例句。"""

    word_id: str = Field(..., description="生词 ID")
    list_id: Optional[str] = Field(None, description="列表 ID（不传则按词定位）")


class V2AnnotationPayload(BaseModel):
    """收藏释义/例句/语法解释到注释区。"""

    word_id: str = Field(..., description="生词 ID")
    kind: str = Field(
        "definition",
        description="注释类型：definition（释义）| example（例句）| grammar（语法）",
    )
    content: str = Field(..., description="Markdown 正文")
    list_id: Optional[str] = Field(None, description="收藏时所在列表 ID（可空）")


class V2NotePayload(BaseModel):
    """保存一个词的笔记（失焦自动保存，整体覆盖写 vocabulary_words.note）。"""

    word_id: str = Field(..., description="生词 ID")
    note: str = Field("", description="笔记正文（Markdown），空串=清空")


# ── 列表 ────────────────────────────────────────────────────────────


@router.post(
    "/api/v2/review/lists",
    summary="生成新复习列表",
    description=(
        "无活跃列表时生成一个新的复习列表：从剩余词（排除活跃列表里的词、已毕业词）"
        "里随机抽 list_size 个。已有活跃列表时不重复生成。"
    ),
)
async def create_v2_list():
    return service_v2.generate_list()


@router.get(
    "/api/v2/review/lists",
    summary="列出复习列表",
    description="活跃列表置顶在前，其余已归档列表按归档时间倒序（侧边栏用）。",
)
async def list_v2_lists(limit: int = Query(100, ge=1, le=500)):
    return {"lists": service_v2.list_lists(limit)}


@router.get(
    "/api/v2/review/lists/{list_id}",
    summary="列表详情",
    description="列表概要 + 剩余/毕业词明细。",
)
async def get_v2_list(list_id: str):
    detail = service_v2.get_list_detail(list_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="列表不存在")
    return detail


# ── 会话 ────────────────────────────────────────────────────────────


@router.get(
    "/api/v2/review/session",
    summary="活跃列表复习会话",
    description="活跃列表里今日到期（含被配额推迟到今天的）+ 已推送未评分的词 + 首张卡。",
)
async def get_v2_session():
    return service_v2.build_session()


@router.get(
    "/api/v2/review/session/practice",
    summary="归档列表重刷会话（纯练习）",
    description=(
        "侧边栏点开已归档列表重新复习。纯练习：只刷生词本复习次数/时间，"
        "不动 star / stage / 到期时间 / 不进提醒。"
    ),
)
async def get_v2_practice_session(list_id: str = Query(..., description="列表 ID")):
    return service_v2.build_practice_session(list_id)


@router.get(
    "/api/v2/review/session/early",
    summary="活跃列表提前复习会话（纯练习）",
    description=(
        "活跃列表今天没有到期词、但想现在再练一组时用。拉出活跃列表里全部未毕业的词"
        "（按到期时间升序，最多 list_size 个）走一遍。纯练习：只刷生词本复习次数/时间，"
        "不动 star / stage / 到期时间 / 不进提醒。"
    ),
)
async def get_v2_early_session():
    return service_v2.build_early_session()


# ── 卡片 / 例句 / 评分 / 已掌握 ─────────────────────────────────────


@router.get(
    "/api/v2/review/card",
    summary="取一张 v2 卡片",
    description="全部释义 + 笔记（note）+ 该词收藏的例句。例句由前端进词时当场新生成，不在此返回缓存。词不在生词本时返回 null。",
)
async def get_v2_card(
    word_id: str = Query(..., description="生词 ID"),
    list_id: Optional[str] = Query(None, description="列表 ID（不传则按词定位）"),
):
    card = service_v2.build_card(word_id, list_id)
    if card is None:
        return None
    return card


@router.patch(
    "/api/v2/review/word/note",
    summary="保存一个词的笔记",
    description=(
        "失焦自动保存，整体覆盖写 ``vocabulary_words.note``（与收藏的例句无关）。"
        "传空串即清空笔记。"
    ),
)
async def patch_v2_note(payload: V2NotePayload = Body(...)):
    record = service_v2.save_note(payload.word_id, payload.note)
    if record is None:
        raise HTTPException(status_code=404, detail="词不在生词本")
    return {"word_id": payload.word_id, "note": record.get("note") or ""}


@router.post(
    "/api/v2/review/example",
    summary="按需生成常用义例句",
    description=(
        "围绕词典最常用的 1–2 个意思生成（忽略偏僻义）例句与搭配，并缓存到列表词条。"
        "走线程池（LLM 往返要一两秒）。"
    ),
)
async def post_v2_example(payload: V2ExamplePayload = Body(...)):
    example = await run_in_threadpool(
        service_v2.refresh_example, payload.word_id, payload.list_id
    )
    if example is None:
        raise HTTPException(status_code=404, detail="词条不在生词本")
    return example


@router.post(
    "/api/v2/review/rate",
    summary="提交复习评分",
    description=(
        "记得：star +1 / stage +1；忘了：star −1（下限 1）/ stage 归零。star 达 15 自动毕业。"
        "归档列表走纯练习路径（只刷生词本次数/时间）。"
    ),
)
async def rate_v2_word(payload: V2RatePayload = Body(...)):
    try:
        card = service_v2.rate_word(
            payload.word_id,
            payload.rating,
            list_id=payload.list_id,
            next_word_id=payload.next_word_id,
            practice=payload.practice,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return card


@router.post(
    "/api/v2/review/master",
    summary="「已掌握」→ 立即毕业归档",
    description="把星级直接写为 15，该词立即毕业归档（用户唯一手动归档单词的方式）。",
)
async def master_v2_word(payload: V2MasterPayload = Body(...)):
    result = service_v2.master_word(payload.word_id, list_id=payload.list_id)
    if result is None:
        raise HTTPException(status_code=404, detail="词条不在复习列表里")
    return result


# ── 注释（收藏释义/例句/语法）───────────────────────────────────────


@router.get(
    "/api/v2/review/annotations",
    summary="某词全部注释",
    description="按时间倒序返回该词收藏的全部释义/例句/语法解释（Markdown 正文）。",
)
async def get_v2_annotations(word_id: str = Query(..., description="生词 ID")):
    return {"annotations": service_v2.list_annotations(word_id)}


@router.post(
    "/api/v2/review/annotations",
    summary="收藏释义/例句/语法到注释区",
    description=(
        "累积多条、不覆盖；只写 review_annotations（**不改动** vocabulary_words.note）。"
        "content 为 Markdown 正文，渲染在前端。"
    ),
)
async def post_v2_annotation(payload: V2AnnotationPayload = Body(...)):
    record = service_v2.add_annotation(
        word_id=payload.word_id,
        kind=payload.kind,
        content=payload.content,
        list_id=payload.list_id,
    )
    if record is None:
        raise HTTPException(status_code=400, detail="词不在生词本，或内容为空")
    return record


@router.delete(
    "/api/v2/review/annotations/{annotation_id}",
    summary="删除一条注释",
)
async def delete_v2_annotation(annotation_id: str):
    if not service_v2.delete_annotation(annotation_id):
        raise HTTPException(status_code=404, detail="注释不存在")
    return {"message": "删除成功"}


# ── 统计 / 配置 ─────────────────────────────────────────────────────


@router.get(
    "/api/v2/review/stats",
    summary="单词本统计",
    description="total（全部）/ mastered（已毕业归档）/ unmastered（尚未毕业）。",
)
async def get_v2_stats():
    return service_v2.get_stats()


@router.get(
    "/api/v2/review/config",
    summary="读取 v2 配置",
)
async def get_v2_config():
    return service_v2.get_config()


@router.put(
    "/api/v2/review/config",
    summary="更新 v2 配置",
    description=(
        "按字段合并更新，只需传要改的字段。支持 list_size / enabled / "
        "quiet_hours{enabled,start,end} / generate_example / "
        "llm{base_url,api_key,model}。quiet_hours 与 llm 传子集时逐键合并。"
    ),
)
async def put_v2_config(payload: V2ConfigPayload = Body(...)):
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="请提供至少一个更新字段")
    return service_v2.update_config(updates)


@router.get(
    "/api/v2/review/status",
    summary="v2 运行状态",
    description="活跃列表概要、剩余/毕业数、单词本统计、配置。",
)
async def get_v2_status():
    return service_v2.get_status()


@router.post(
    "/api/v2/review/tick",
    summary="立即跑一轮 v2 调度",
    description="把活跃列表里今天到点的词合成一条 Windows 通知推出去。内部/调试用。",
)
async def run_v2_tick():
    return service_v2.run_review_tick()


# ── 页面 ────────────────────────────────────────────────────────────


@router.get(
    "/review/v2",
    summary="复习 v2 页面",
    description="列表制 + 单词级毕业制的复习页面（侧边栏 + 会话 + 注释区）。",
    response_class=FileResponse,
    include_in_schema=False,
)
async def review_v2_page():
    page = STATIC_DIR / "review_v2.html"
    if not page.exists():  # pragma: no cover —— 打包漏文件时的兜底
        raise HTTPException(status_code=404, detail="复习 v2 页面不存在")
    # 单文件页面必须 no-cache，否则改一次旧 JS 能活几小时（同 /review）。
    return FileResponse(
        page,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )