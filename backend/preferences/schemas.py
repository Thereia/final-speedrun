from pydantic import BaseModel, Field, ConfigDict
from typing import Literal
from datetime import datetime


class UserPreference(BaseModel):
    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat()}
    )
    
    """用户学习偏好（单层，合并显式+隐式）"""
    user_id: str

    # 输出格式（用户说一次就记住）
    # 默认空 = 不覆盖学习模式的结构；只有用户明确表达过格式偏好才注入提示词
    output_format: str = ""

    # 讲解深度
    depth: Literal["brief", "detailed", "deep"] = "detailed"

    # 例子质量阈值（0-100，追问"换个例子"时递增）
    example_quality_threshold: int = Field(default=70, ge=0, le=100)

    # 偏好工具（从使用频率推断）
    preferred_tools: list[str] = Field(default_factory=list)

    # 更新时间
    updated_at: datetime = Field(default_factory=datetime.utcnow)
