"""例句生成

复习提醒最好带一句新鲜例句——只有「hello / 你好」的通知没有记忆价值。

生成走可选的 OpenAI 兼容接口（配置里填 base_url / api_key / model 即可）；
没配 LLM、或者调用失败时，会退回收藏这个词时抓到的上下文句子，再不行就
只显示生词和翻译。**任何一步都不能让推送失败**：例句只是锦上添花。
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional

# ``httpx`` 从公共客户端 re-export：既有例句单测把 ``app.review.example.httpx``
# 当 mock 目标，而真正发请求的地方已经搬到 ``llm_client``——两边引用同一个模块
# 对象，mock 才拦得住。别改成 ``import httpx``，否则测试会去打真的网络。
import httpx  # noqa: F401

from app.review import llm_client
from app.review.constants import (
    EXAMPLE_COLLOCATION_LIMIT,
    REVIEW_EXAMPLE_ANGLES,
)

log = logging.getLogger("app.review.example")

_SYSTEM_PROMPT = (
    "You are an English teacher helping a Chinese learner build vocabulary. "
    "You always answer with a single JSON object and nothing else."
)

_USER_PROMPT_TEMPLATE = """\
Target word: {word}
Dictionary translation: {translation}
{context_line}
Usage angle: {angle}

Write ONE short natural English sentence that uses the target word in a way that
fits the usage angle, and that differs from the previous example.

Answer with a single JSON object using exactly these keys:
{{
  "sentence": "the English sentence",
  "sentence_chinese": "该句子的中文翻译",
  "collocations": [
    {{"text": "reach a verdict", "chinese": "作出裁决"}}
  ]
}}

Rules:
- The sentence must contain the target word exactly as written.
- Keep it under 25 words.
- "collocations" must contain 1-5 common collocations of the target word.
- Each collocation needs a short "chinese" note explaining what it means.
- No markdown, no explanation, JSON only.
"""

#: v2（列表制 + 毕业制）专用 prompt：卡片已展示词典全部释义，例句要**围绕常用义**，
#: 舍弃偏僻义，帮用户先记住最常见的 1–2 个意思。与 v1 的区别是显式传入常用义
#: 释义并约束例句/搭配都围绕它。
_USER_PROMPT_TEMPLATE_COMMON = """\
Target word: {word}
Part of speech: {pos}
Most common meanings (from dictionary, most frequent first):
{common_senses}

Usage angle: {angle}

Write ONE short natural English sentence that uses the target word in its MOST
COMMON meaning shown above, and that differs from the previous example. Ignore
rare or obscure senses entirely.

Answer with a single JSON object using exactly these keys:
{{
  "sentence": "the English sentence",
  "sentence_chinese": "该句子的中文翻译",
  "collocations": [
    {{"text": "reach a verdict", "chinese": "作出裁决"}}
  ]
}}

Rules:
- The sentence must contain the target word exactly as written.
- The sentence must reflect one of the most common meanings above (not a rare sense).
- Keep it under 25 words.
- "collocations" must contain 1-5 common collocations of the target word in that
  common meaning.
- Each collocation needs a short "chinese" note explaining what it means.
- No markdown, no explanation, JSON only.
"""


def parse_llm_payload(raw: str) -> Optional[dict[str, Any]]:
    """从模型输出里解析 JSON；解析不了就返回 ``None``。

    解析逻辑（剥围栏、兜底抓 JSON 块）在 :mod:`app.review.llm_client`，例句与
    写作评卷共用。保留这个旧名字，既有例句单测引用的是它。
    """
    return llm_client.parse_json_payload(raw)


def pick_angle(push_count: int) -> str:
    """按推送次数轮换使用场景。"""
    if push_count <= 0:
        return REVIEW_EXAMPLE_ANGLES[0]
    return REVIEW_EXAMPLE_ANGLES[push_count % len(REVIEW_EXAMPLE_ANGLES)]


#: 传给常用义 prompt 的释义条数上限（最常用的前 1–2 个意思）。
COMMON_SENSE_LIMIT = 2


def format_common_senses(
    senses: Any, limit: int = COMMON_SENSE_LIMIT
) -> tuple[str, str]:
    """从词典释义里挑出最常用的前 ``limit`` 个意思，拼成 prompt 文本。

    返回 ``(prompt 文本, 词性)``。``senses`` 是 :func:`app.dictionary.query_word`
    返回的 ``senses`` 数组（每项含 ``definition`` / ``chinese_definition`` /
    ``pos``）。解析不了、或没有可用释义时返回空串——调用方据此退回 v1 的
    普通 prompt（只带 translation）。
    """
    if not isinstance(senses, list):
        return "", ""

    lines: list[str] = []
    pos = ""
    for index, sense in enumerate(senses[: max(1, int(limit))], start=1):
        if not isinstance(sense, Mapping):
            continue
        en = str(sense.get("definition") or "").strip()
        zh = str(sense.get("chinese_definition") or "").strip()
        if not pos:
            pos = str(sense.get("pos") or "").strip()
        if not (en or zh):
            continue
        meaning = " / ".join(part for part in (en, zh) if part)
        lines.append(f"{index}. {meaning}")

    return ("\n".join(lines), pos)


def normalize_collocations(raw: Any) -> list[dict[str, str]]:
    """把搭配统一成 ``[{"text", "chinese"}]``。

    ``chinese`` 是这个搭配的中文意思——只背搭配不知道意思等于没背。
    兼容两种形状：新版模型输出带 ``chinese`` 的对象；老库、老输出里的纯
    字符串意思留空，页面只显示搭配本身。
    """
    if not isinstance(raw, list):
        return []

    normalized: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, Mapping):
            text = str(item.get("text") or "").strip()
            chinese = str(item.get("chinese") or "").strip()
        else:
            text = str(item or "").strip()
            chinese = ""
        if text:
            normalized.append({"text": text, "chinese": chinese})
        if len(normalized) >= EXAMPLE_COLLOCATION_LIMIT:
            break
    return normalized


def _llm_config(config: Mapping[str, Any]) -> tuple[str, str, str]:
    """取 ``(base_url, api_key, model)``——委托给公共客户端。"""
    return llm_client.llm_config(config)


def _llm_headers(api_key: str, base_url: str) -> dict[str, str]:
    """LLM 请求头——委托给公共客户端。

    请求 OpenRouter 时额外带上 ``HTTP-Referer`` / ``X-Title`` 两个归属头
    （官方推荐，用于在 OpenRouter 后台展示调用来源）；其他提供商不认识
    这两个头，就不带。
    """
    return llm_client._llm_headers(api_key, base_url)


#: 代理从标准环境变量读，但**不用 httpx 自己的解析**：它的 NO_PROXY 解析
#: 碰到 ``[::1]`` 这种带方括号的 IPv6 会抛 ``InvalidURL: Invalid port``——
#: 不是请求失败，是 Client 都构造不出来，请求根本发不出去（``app/eudic.py``
#: 里有同一个坑的长注释）。自己取出 URL 直接塞给 ``proxy=`` 参数绕开。
PROXY_ENV_NAMES = llm_client.PROXY_ENV_NAMES


def _resolve_proxy() -> Optional[str]:
    """从环境变量里取代理地址，没有就返回 None（直连）。"""
    return llm_client.resolve_proxy()


def _request_example(
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """调用 OpenAI 兼容接口拿例句，返回 ``(解析结果, 失败原因)``。

    成功时 ``(dict, None)``；失败时 ``(None, 原因)``——原因透传给调用方，
    让前端能显示「HTTP 429 限流」这种具体原因，而不是笼统的「生成失败」。

    传输（代理、归属头、超时、异常兜底）全在 :mod:`app.review.llm_client`，
    这里只负责例句自己的 prompt 形状与解析。既有的例句单测（mock
    ``example.httpx.Client``）不用改一行——``example.httpx`` 与
    ``llm_client.httpx`` 是同一个模块对象，mock 照样拦得住真正发请求的地方。
    """
    config = {"llm": {"base_url": base_url, "api_key": api_key, "model": model}}
    content, reason = llm_client.chat_with_reason(
        config, system=_SYSTEM_PROMPT, user=prompt, temperature=0.9
    )
    if content is None:
        return None, (reason or "LLM 未返回内容")
    parsed = parse_llm_payload(content)
    if parsed is None:
        return None, "模型输出解析不出 JSON"
    return parsed, None



def build_example(
    entry: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    senses: Any = None,
    use_common_prompt: bool = False,
) -> dict[str, Any]:
    """给一个词条准备例句。

    返回 ``{"sentence", "sentence_chinese", "collocations", "angle", "source",
    "reason"}``，其中 ``collocations`` 是 ``[{"text", "chinese"}]``（搭配 + 中文
    意思），``source`` 取值 ``llm`` / ``context`` / ``bare``。``reason`` 只在
    LLM 生成失败（``source`` 为 ``bare``）时带上具体原因，供前端显示；成功或
    走 context 兜底时为空串。

    ``use_common_prompt=True``（复习 v2）时走「常用义」prompt：把词典最常用的
    前 1–2 个意思显式传给模型，要求例句与搭配都围绕常用义、忽略偏僻义。只有
    真能从 ``senses`` 里挑出常用义时才用它，否则退回 v1 的普通 prompt。
    """
    word = str(entry.get("word", ""))
    translation = str(entry.get("translation", ""))
    context_text = str(entry.get("context_text") or "").strip()
    # GoldenDict 抓到的「上下文」有时就是生词本身，那当例句毫无意义。
    if context_text.lower() == word.lower():
        context_text = ""
    angle = pick_angle(int(entry.get("push_count", 0) or 0))

    # LLM 失败的具体原因（透传前端）；成功、跳过 LLM、或走了 context 兜底时为空。
    llm_reason = ""

    if config.get("generate_example", True):
        base_url, api_key, model = _llm_config(config)
        if base_url and model:
            context_line = (
                f"Sentence the learner collected this word in: {context_text}"
                if context_text
                else ""
            )
            common_text, pos = ("", "")
            if use_common_prompt:
                common_text, pos = format_common_senses(senses)
            if common_text:
                prompt = _USER_PROMPT_TEMPLATE_COMMON.format(
                    word=word,
                    pos=pos or "—",
                    common_senses=common_text,
                    angle=angle,
                )
            else:
                prompt = _USER_PROMPT_TEMPLATE.format(
                    word=word,
                    translation=translation.replace("\n", " / "),
                    context_line=context_line,
                    angle=angle,
                )
            parsed, reason = _request_example(base_url, api_key, model, prompt)
            if parsed:
                sentence = str(parsed.get("sentence") or "").strip()
                if sentence:
                    return {
                        "sentence": sentence,
                        "sentence_chinese": str(
                            parsed.get("sentence_chinese") or ""
                        ).strip(),
                        "collocations": normalize_collocations(
                            parsed.get("collocations")
                        ),
                        "angle": angle,
                        "source": "llm",
                        "reason": "",
                    }
            llm_reason = reason or "LLM 未返回有效例句"

    if context_text:
        return {
            "sentence": context_text,
            "sentence_chinese": "",
            "collocations": [],
            "angle": angle,
            "source": "context",
            "reason": "",
        }

    return {
        "sentence": "",
        "sentence_chinese": "",
        "collocations": [],
        "angle": angle,
        "source": "bare",
        "reason": llm_reason,
    }
