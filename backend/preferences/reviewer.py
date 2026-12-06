
from __future__ import annotations

import time

import structlog

logger = structlog.get_logger()

MAX_MARKDOWN_CHARS = 4000

MAX_NEW_ITEMS = 3

REVIEW_BUDGET_S = 120.0

REVIEW_RULES = f"""你在维护一份「用户长期偏好」Markdown。只保留能从用户原话里指出出处的显式长期偏好。

规则：
- 只保存用户显式说过的长期偏好，并且能在对话里指出是哪一句原话。
- 禁止从话题、语气、使用的工具推断偏好。「他总问操作系统」不是偏好。
- 一次性请求不算偏好，除非用户用「总是 / 以后 / 记住」这类词，或明确表达长期的好恶。
- 已有内容必须逐字保留；只有当新对话明确推翻某条、或用户明确要求删除时才改。
- 一次最多新增 {MAX_NEW_ITEMS} 条，能不加就不加。
- 输出整份 Markdown（不是 diff），不要标题、不要代码块；每一条一行，以「- 」开头，
  条与条之间可以有空行。
- 拿不准就原样返回当前内容。

只输出 JSON：{{"markdown": "<整份 Markdown>"}}。"""


def _render_window(window_messages) -> str:
    lines = []
    for message in window_messages or []:
        role = message.get("role") or "user"
        label = {"user": "用户", "assistant": "助手"}.get(role, role)
        lines.append(f"{label}：{message.get('content') or ''}")
    return "\n".join(lines) if lines else "（没有可复盘的对话）"


def _is_bullet_list(markdown: str) -> bool:
    for line in markdown.splitlines():
        if line.strip() and not line.startswith("- "):
            return False
    return True


class PreferenceReviewer:

    def __init__(self, llm=None) -> None:
        self._llm = llm

    @property
    def llm(self):
        """延迟取进程级客户端：模块导入时不建网络对象。"""
        if self._llm is None:
            from config import get_chat_client

            self._llm = get_chat_client()
        return self._llm

    def review(
        self,
        current_markdown: str,
        window_messages,
        *,
        session_id: str | None = None,
    ) -> str | None:
        current = current_markdown or ""
        messages = [
            {"role": "system", "content": REVIEW_RULES},
            {
                "role": "user",
                "content": (
                    f"当前偏好 Markdown：\n{current or '（空）'}\n\n"
                    f"最近对话：\n{_render_window(window_messages)}"
                ),
            },
        ]

        try:
            response = self.llm.json(
                messages,
                session_id=session_id,
                deadline_at=time.monotonic() + REVIEW_BUDGET_S,
                stage="prefs_review",
            )
        except Exception as exc:
            logger.warning("prefs_review_failed", error=str(exc))
            return None

        return self._validate(response, current)

    @staticmethod
    def _validate(response, current: str) -> str | None:
        if not isinstance(response, dict):
            logger.warning("prefs_review_invalid", reason="not_an_object")
            return None

        markdown = response.get("markdown")
        if not isinstance(markdown, str):
            logger.warning("prefs_review_invalid", reason="markdown_not_string")
            return None

        candidate = markdown.strip()
        if len(candidate) > MAX_MARKDOWN_CHARS:
            logger.warning(
                "prefs_review_invalid",
                reason="too_long",
                chars=len(candidate),
            )
            return None
        if candidate and not _is_bullet_list(candidate):
            logger.warning("prefs_review_invalid", reason="not_a_bullet_list")
            return None
        if not candidate and current.strip():
            logger.warning("prefs_review_invalid", reason="empty_would_wipe")
            return None

        return candidate
