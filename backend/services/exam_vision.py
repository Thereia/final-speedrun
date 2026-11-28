"""试卷的视觉调用点：多模态 content parts + 能力探测（`docs/archive/spec-p2-exam-bank.md` §1）。

## 为什么拼 content parts 在这里，而不是在 ChatClient 里

`ChatClient.text_with_finish_reason` 把 `messages` 原样转给 OpenAI SDK（它是 payload 的
一部分，多模态 `content` 数组自然生效）。给客户端加一个
「这条消息带图」的分支，等于让客户端知道调用方的业务（哪一页、哪一次切题），而它现在
只知道「一段 messages、一个预算」。所以拼装属于调用点的边界，`llm/chat.py` 一行不改。

## 为什么只看 `chat_vision_model` 就够

端点、base_url、api_key 全部沿用 chat 那套（`config.get_vision_client`）。两个用途各配
一个模型名，换哪个都不影响另一个；地址多一份就是多一处会静默配错的东西。

## 能力探测为什么必须有

`chat_vision_model` 配了一个不存在的模型名、或者端点根本不接受图片时，每一次切题都会
先烧一次 8000 token 的失败调用。探测只在**每个进程第一次要用视觉**时发一次极小请求，
失败就记 `exam_vision_unavailable` 并把这个进程的视觉能力判成不可用——试卷退回按页，
与今天完全一致，不报错、不阻塞上传。

探测结果只活在进程里（`_PROBE`），不进库：它不是「这份试卷的状态」，是「这个部署现在
能不能看图」。换了 `.env` 重启即重新探测。
"""

from __future__ import annotations

import asyncio
import base64
import time

import structlog

from config import get_settings, get_vision_client

logger = structlog.get_logger()

# 每页的 token 预算。**不是「正文上限」**：推理型网关的 `max_tokens` 是「思考 + 正文」
# 共享，实测 150dpi 的真卷页把 8000 全花在思考上、正文 0 字，而 100dpi 的同一页用了
# 6134（5692 思考 + 442 正文）。100dpi 也救不了文字密的页：真卷 `9942df26` 的第 2、3
# 页在 8000 下 4 次尝试全部 `finish_reason=length` + 正文 None（日志里只有一句「视觉
# 返回空正文」），同一页同参数只把预算提到 16000 就成功（思考 6565 + 正文 1033）。
# 所以下限是 16000，且与 `DPI` 是一对：放大图片等于放大思考，两个旋钮必须一起动
# （P2 §0.2）。
PAGE_MAX_TOKENS = 16000

# 读字要的是「照着抄」，不是「发挥」：温度压到 0.1
_VISION_TEMPERATURE = 0.1

# 探测预算（秒）：一次极小图请求，够慢网关回一个包即可。取 30 而不是 120：
# 探测失败只是「这个部署没有视觉」，等 120 秒才降级是白让用户等。
PROBE_BUDGET_S = 30.0

_PROBE_PROMPT = "图里是一个数字，只回答这个数字，不要解释。"

# 探测图：一张 120×120 的白底图，中间一个 7。**图里必须真有东西可读**——纯白图会让
# 思考型模型直接回空正文，而空正文在客户端那一层是「形状不对」，探出来的结论就成了
# 「这个部署没有视觉」。有字可读时，正文为空才是真信号。
_PROBE_IMAGE: dict[str, bytes] = {}


def _probe_png() -> bytes:
    """生成（并缓存）那张探测图；只在第一次探测时渲一次。"""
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

# 探测结果：`probed` 表示这个进程问过了，`available` 是问出来的答案。
# 用 dict 而不是两个模块级变量：测试要一次性换掉整份状态（`reset_probe`），
# 换字典比逐个 setattr 少一处漏改。
_PROBE: dict[str, object] = {"probed": False, "available": False}


class VisionUnavailable(RuntimeError):
    """视觉不可用（没配模型 / 探测失败）。切题按此整卷退回按页。"""


def configured() -> bool:
    """`chat_vision_model` 有没有配（不打网络，纯读设置）。"""
    return bool((get_settings().chat_vision_model or "").strip())


def reset_probe() -> None:
    """把探测状态清回「没问过」。测试与 `--reload` 之外没人该调它。"""
    _PROBE["probed"] = False
    _PROBE["available"] = False


def image_message(prompt: str, png: bytes) -> list[dict]:
    """拼一条带图的消息：`[{"role": "user", "content": [text, image_url]}]`。

    顺序是**文字在前、图在后**：模型的指令要先于素材读到，"这是第几页、按什么规则抄"
    写在图后面时，实测会被当成对上一页的补注。

    `image_url` 用 data URI 而不是公网 URL：试卷是用户私有文件，落在本地磁盘上，
    没有可访问的 URL，也不该为了切题把它上传到别处。
    """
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
    """这个部署现在能不能看图；每个进程只探测一次。

    三种「不可用」：没配 `chat_vision_model`（零成本短路，连客户端都不建）、探测报错
    （拿不到客户端、端点拒绝、预算耗尽）、以及探测已经被判过不可用。
    """
    if not configured():
        return False
    if _PROBE["probed"]:
        return bool(_PROBE["available"])

    client = get_vision_client()
    if client is None:  # 配置与客户端不一致：按「不可用」处理，不要抛
        logger.warning("exam_vision_unavailable", reason="no_client")
        _PROBE.update(probed=True, available=False)
        return False

    budget = deadline_at if deadline_at is not None else time.monotonic() + PROBE_BUDGET_S
    started_at = time.monotonic()
    try:
        await asyncio.to_thread(
            client.text_with_finish_reason,
            image_message(_PROBE_PROMPT, _probe_png()),
            # 探测也要带会话头：转发通道对每一条请求都要求它，漏了会把「端点收不收图」
            # 误判成「端点不可用」
            session_id="exam-probe",
            temperature=0.0,
            max_tokens=2048,
            deadline_at=budget,
            stage="exam_vision_probe",
        )
    except Exception as exc:  # noqa: BLE001 —— 探测失败就是降级信号，不是错误
        # 形状校验失败（`_expect_message` 抛的那个 ValueError）不等于端点不可用：
        # 它说明请求被收下、模型回了话，只是正文为空（思考烧光预算）。这种「能看图
        # 但这一页没读出字」的情况由**逐页**判定（§4.5：空正文按 failed 处理），
        # 不该把整个部署的视觉能力判死。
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
    """把一页图交给视觉模型，返回 `(正文, finish_reason)`；解析留给调用方。

    不在这里解析 JSON：解析失败要不要重试一次，是**这一页**的语义（切题知道重试
    一次还能救、第三次就该判这一页 failed），客户端不知道。

    **正文可能是 `None`，不是空串。** `text_with_finish_reason` 返回的是
    `choice.message.content`，思考把预算烧光时它是 `None`（150dpi 实测就是
    `finish_reason='length'` + 正文 None）。调用方一律写
    `if content is None or not content.strip()`，直接 `content.strip()` 会 AttributeError。

    `session_id` 是转发通道的会话级请求头（一张卷 = 一个会话）。有些网关对每一条请求
    都要求它、缺了直接 400，所以调用方必须给一个**稳定**的值（同一份卷同一串），
    不要用随机数——那等于每页开一个新会话。

    `stage="exam_split"` 是日志与错误信息的来源标记：一次切题是一串同 stage 的调用，
    按页码区分靠调用方自己记日志。
    """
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
