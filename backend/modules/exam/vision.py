
from __future__ import annotations

import asyncio
import base64
import time

import structlog

from config import get_settings, get_vision_client

logger = structlog.get_logger()

PAGE_MAX_TOKENS = 16000

_VISION_TEMPERATURE = 0.1

PROBE_BUDGET_S = 30.0

_PROBE_PROMPT = "图里是一个数字，只回答这个数字，不要解释。"

_PROBE_IMAGE: dict[str, bytes] = {}


def _probe_png() -> bytes:
    if "png" not in _PROBE_IMAGE:
        import pymupdf as fitz

        doc = fitz.open()
        try:
            page = doc.new_page(width=120, height=120)
            page.insert_text((40, 90), "7", fontsize=80, color=(0, 0, 0))
            _PROBE_IMAGE["png"] = page.get_pixmap(dpi=100).tobytes("png")
        finally:
            doc.close()
    return _PROBE_IMAGE["png"]

_PROBE: dict[str, object] = {"probed": False, "available": False}


class VisionUnavailable(RuntimeError):
    pass


def configured() -> bool:
    return bool((get_settings().chat_vision_model or "").strip())


def reset_probe() -> None:
    _PROBE["probed"] = False
    _PROBE["available"] = False


def image_message(prompt: str, png: bytes) -> list[dict]:
    encoded = base64.b64encode(png).decode("ascii")
    return [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{encoded}"},
                },
            ],
        }
    ]


async def vision_available(deadline_at: float | None = None) -> bool:
    if not configured():
        return False
    if _PROBE["probed"]:
        return bool(_PROBE["available"])

    client = get_vision_client()
    if client is None:
        logger.warning("exam_vision_unavailable", reason="no_client")
        _PROBE.update(probed=True, available=False)
        return False

    budget = deadline_at if deadline_at is not None else time.monotonic() + PROBE_BUDGET_S
    started_at = time.monotonic()
    try:
        await asyncio.to_thread(
            client.text_with_finish_reason,
            image_message(_PROBE_PROMPT, _probe_png()),
            session_id="exam-probe",
            temperature=0.0,
            max_tokens=2048,
            deadline_at=budget,
            stage="exam_vision_probe",
        )
    except Exception as exc:  # noqa: BLE001 —— 探测失败就是降级信号，不是错误
        if isinstance(exc.__cause__, ValueError):
            logger.warning("exam_vision_probe_empty", error=str(exc)[:200])
            _PROBE.update(probed=True, available=True)
            return True
        logger.warning("exam_vision_unavailable", error=str(exc)[:200])
        _PROBE.update(probed=True, available=False)
        return False

    _PROBE.update(probed=True, available=True)
    logger.info(
        "exam_vision_ready",
        model=get_settings().chat_vision_model,
        probe_ms=round((time.monotonic() - started_at) * 1000),
    )
    return True


async def ask_json(
    png: bytes,
    prompt: str,
    *,
    deadline_at: float,
    max_tokens: int = PAGE_MAX_TOKENS,
    session_id: str | None = None,
) -> tuple[str | None, str | None]:
    client = get_vision_client()
    if client is None:
        raise VisionUnavailable("chat_vision_model 未配置")

    return await asyncio.to_thread(
        client.text_with_finish_reason,
        image_message(prompt, png),
        session_id=session_id,
        temperature=_VISION_TEMPERATURE,
        max_tokens=max_tokens,
        deadline_at=deadline_at,
        stage="exam_split",
    )
