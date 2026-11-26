"""偏好复盘：一次 LLM 调用把「整份 Markdown」原地更新。

复盘只在**能指出用户原话**时才新增条目（口径照 Hermes）：禁止从话题、语气、
工具使用量推断偏好；一次性请求不算，除非用户用「总是 / 以后 / 记住」或明确
表达长期好恶。已有内容逐字保留，除非新对话明确推翻或要求删除。

这里的职责只有三件：拼 prompt、调一次模型、校验输出。什么时候该复盘、
喂哪段窗口、游标推到哪，是 ``preferences/scheduler.py`` 的事。
"""

from __future__ import annotations

import time

import structlog

logger = structlog.get_logger()

# 偏好文档上限：与快照渲染的上限一致，避免「写得越长注入越多」
MAX_MARKDOWN_CHARS = 4000

# 一次复盘最多新增几条：防止模型把一段闲聊扩写成十几条“偏好”
MAX_NEW_ITEMS = 3

# 一次复盘的模型调用预算（秒）。后台任务、无人在等，失败代价只是下一轮重做同一段
# 窗口；不跟着 SDK 默认的 300s 走——那点时间只会在关停时把进程拖住。
REVIEW_BUDGET_S = 120.0

# 规则 prompt。措辞是契约的一部分（测试断言这些口径都在），改文案时别丢条件。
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
    """窗口消息 → prompt 里的对话文本（保留角色，模型才能判断谁说的）。"""
    lines = []
    for message in window_messages or []:
        role = message.get("role") or "user"
        label = {"user": "用户", "assistant": "助手"}.get(role, role)
        lines.append(f"{label}：{message.get('content') or ''}")
    return "\n".join(lines) if lines else "（没有可复盘的对话）"


def _is_bullet_list(markdown: str) -> bool:
    """非空行必须全部是 ``- `` 开头的列表项；空行允许（分段用）。"""
    for line in markdown.splitlines():
        if line.strip() and not line.startswith("- "):
            return False
    return True


class PreferenceReviewer:
    """偏好复盘器；``llm`` 只需要有 ``json(messages)``（见 llm/chat.py）。"""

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
        """调一次模型；非法输出 / 超时 / 异常一律返回 None（这一轮不写库）。

        session_id 必须传：有的 provider（本项目当前用的 opencode-go）要求会话级
        请求头，缺失会直接 400；复盘不走主对话，所以给它一个按笔记本稳定的 id。
        """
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
        except Exception as exc:  # 超时 / 非法 JSON / 上游 5xx 都走这里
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
        # 旧内容非空却返回空：按误清空处理，宁可不改也不清零
        if not candidate and current.strip():
            logger.warning("prefs_review_invalid", reason="empty_would_wipe")
            return None

        return candidate
