import asyncio
import json
import re
from typing import Any, Dict, Optional

from astrbot.api import logger

_THINK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)


def strip_think_blocks(text: str) -> str:
    if not text:
        return ""
    return _THINK_RE.sub("", text).strip()


def extract_llm_response_text(response: object) -> str:
    if response is None:
        return ""
    for attr in ("completion_text", "text", "content"):
        value = getattr(response, attr, None)
        if isinstance(value, str) and value.strip():
            return strip_think_blocks(value)
    result_chain = getattr(response, "result_chain", None)
    get_plain = getattr(result_chain, "get_plain_text", None)
    if callable(get_plain):
        plain = get_plain()
        if isinstance(plain, str) and plain.strip():
            return strip_think_blocks(plain)
    return ""


def parse_llm_json(raw_text: str) -> Optional[Dict[str, Any]]:
    """Strip <think> / code fences and decode the first valid JSON object."""
    cleaned = strip_think_blocks(raw_text)
    if not cleaned:
        return None
    fenced = _FENCE_RE.search(cleaned)
    candidates = [fenced.group(1).strip(), cleaned] if fenced else [cleaned]
    decoder = json.JSONDecoder()
    for text in candidates:
        idx = 0
        while True:
            pos = text.find("{", idx)
            if pos == -1:
                break
            try:
                obj, _ = decoder.raw_decode(text, pos)
            except ValueError:
                idx = pos + 1
                continue
            if isinstance(obj, dict):
                return obj
            idx = pos + 1
    return None


async def call_llm_text(
    context: object,
    umo: str,
    *,
    system_prompt: str,
    user_prompt: str,
    timeout: float = 15.0,
    scene: str = "LLM",
) -> Optional[str]:
    """Invoke AstrBot v4 llm_generate with strict timeout and no 429 text_chat fallback."""
    get_pid = getattr(context, "get_current_chat_provider_id", None)
    llm_gen = getattr(context, "llm_generate", None)
    if not callable(get_pid) or not callable(llm_gen):
        return None

    try:
        provider_id = await get_pid(umo=umo)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(f"基米炉石传说助手[{scene}]获取当前模型失败：{exc}")
        return None

    if not provider_id:
        return None

    try:
        resp = await asyncio.wait_for(
            llm_gen(
                chat_provider_id=provider_id,
                prompt=user_prompt,
                system_prompt=system_prompt,
            ),
            timeout=timeout,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(f"基米炉石传说助手[{scene}]大模型调用失败，将使用规则降级：{exc}")
        return None

    text = extract_llm_response_text(resp)
    return text or None


async def call_llm_json(
    context: object,
    umo: str,
    *,
    system_prompt: str,
    user_prompt: str,
    timeout: float = 18.0,
    scene: str = "LLM",
) -> Optional[Dict[str, Any]]:
    raw = await call_llm_text(
        context,
        umo,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        timeout=timeout,
        scene=scene,
    )
    if not raw:
        return None
    parsed = parse_llm_json(raw)
    if parsed is None:
        logger.warning(f"基米炉石传说助手[{scene}]大模型返回非合法 JSON，将使用规则降级。")
    return parsed
