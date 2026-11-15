from preferences.manager import PreferenceManager
from preferences.schemas import UserPreference
from config import create_zhipu_client
import json
import structlog

logger = structlog.get_logger()

# 触发隐式规则的关键词
RULES = [
    (["换个例子", "换一个例子", "另一个例子"],
     lambda p: setattr(p, "example_quality_threshold",
                       min(100, p.example_quality_threshold + 10))),
    (["再详细点", "详细一点", "展开讲", "more detail"],
     lambda p: setattr(p, "depth", "deep")),
    (["简单点", "简洁点", "简短点", "太长了"],
     lambda p: setattr(p, "depth", "brief")),
]


class PreferenceLearner:
    """
    偏好学习：规则匹配 + LLM 提取合并为统一入口。
    规则匹配覆盖高频场景（低成本），LLM 提取兜底复杂意图。
    """

    def __init__(self):
        self.manager = PreferenceManager()
        self.llm = create_zhipu_client()

    async def learn(
        self,
        user_id: str,
        user_message: str,
        recent_history: list[str] | None = None,
    ) -> None:
        """统一学习入口：每次用户发消息后调用"""
        pref = await self.manager.get(user_id)

        # 1. 规则匹配（高频场景，零 LLM 消耗）
        if self._apply_rules(user_message, pref):
            await self.manager.save(pref)
            return

        # 2. LLM 提取（复杂偏好意图，仅在规则未命中时调用）
        if recent_history and len(recent_history) >= 3:
            extracted = self._llm_extract(recent_history[-5:])
            if extracted:
                pref = self._merge(pref, extracted)
                await self.manager.save(pref)

    def _apply_rules(self, text: str, pref: UserPreference) -> bool:
        """规则匹配，返回是否命中"""
        for keywords, action in RULES:
            if any(kw in text for kw in keywords):
                action(pref)
                logger.info("preference_rule_matched",
                            text=text[:50], action=str(keywords))
                return True
        return False

    def _llm_extract(self, recent_history: list[str]) -> dict | None:
        """用 LLM 从最近对话中提取偏好变化"""
        prompt = f"""从以下对话片段中提取用户的学习偏好，只在能明确判断时输出，否则输出空 JSON。

对话：
{chr(10).join(recent_history)}

输出 JSON（只含有变化的字段，未提及的不输出）：
{{"output_format": "...", "depth": "brief|detailed|deep"}}"""

        try:
            response = self.llm.chat.completions.create(
                model="glm-4-flash",
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
            )
            return json.loads(response.choices[0].message.content)
        except Exception as e:
            logger.warning("llm_extract_failed", error=str(e))
            return None

    def _merge(self, pref: UserPreference, extracted: dict) -> UserPreference:
        """将 LLM 提取结果合并到偏好对象"""
        if "output_format" in extracted and extracted["output_format"]:
            pref.output_format = extracted["output_format"]
        if "depth" in extracted and extracted["depth"] in ("brief", "detailed", "deep"):
            pref.depth = extracted["depth"]
        return pref

    async def record_tool_usage(self, user_id: str, tool_name: str) -> None:
        """记录工具使用频率（用于推断偏好工具）"""
        pref = await self.manager.get(user_id)
        if tool_name not in pref.preferred_tools:
            # 超过 3 次使用同一工具则加入偏好列表
            # 简单计数放在 preferences_data 扩展字段里
            pass
        await self.manager.save(pref)
