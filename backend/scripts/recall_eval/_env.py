"""检索评测的公共环境：**必须在 import config 之前**被导入。

为什么单独一个文件：`config.Settings` 在 import 时就把 `DATABASE_URL` 读进单例，
`storage.database` 又在 import 时按它建 engine。所以「用哪个库」这件事只有
在 import 之前改环境变量才生效，事后再改没有用。

评测库与产品库物理隔离：
- 库文件 `backend/data/eval.db`
- 页图落在 `backend/uploads/local/files/`（本地模式默认值，已被 .gitignore 覆盖）

语料与账号常量固定下来，脚本之间靠它们对齐；换语料就是换 EVAL_CORPUS_DIR
和 EVAL_USER_ID 两个环境变量，不需要改代码。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

# 相对路径，且 cwd 必须是 backend —— 与产品本地模式的口径一致（./data/local.db）。
DB_PATH = BACKEND / "data" / "eval.db"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./data/eval.db"
# 本地模式下 Redis 由内存实现顶上，这里显式指过去，免得起一个进程连远端。
os.environ["REDIS_URL"] = "memory://"

EVAL_USER_ID = "recall-eval"
EVAL_NOTEBOOK_TITLE = "recall-eval corpus"
CORPUS_DIR = BACKEND / "uploads" / "files"

# 这次评测的口径，写进结果文件，避免以后拿到数字却不知道是按什么算的。
K_LIST = (1, 5, 10)
MAX_GOLD_FOR_FULL_RECALL = 5

# 不进检索域的文档（按内容 sha256 前缀认，跨机器稳定；文件名的 UUID 会变）。
#
# 为什么排除：这两类不是「教学课件」。它们被当成课件灌进来之后，知识点提炼链路
# 会在试卷题面和课程信息表里找到概念，于是 gold 落在「某道题要求你用 DFA 造一个
# 自动机」这种位置——那种位置检索本来就不该命中，留着只会把 Recall 按住往下压。
#
# 判断依据是每份文件的第一块正文，逐份看过（`ingest.py` 的清单里能复现）。
# 12 位前缀在 20 份里唯一，加载时会断言只匹配到一份。
EXCLUDED_DOCS = {
    # —— 试卷与答案 ——
    "4404f99e1066": "期中考试试题（2022-2023）",
    "4769d2c93862": "期中考试试题（2020-2021）",
    "48126ad5de34": "期中考试（2020-2021，单页）",
    "9e9423c8889d": "期中考试答案 1/3",
    "cdea8d53d493": "期中考试答案（20 分题）",
    "ce709d550f18": "期中考试试题（2022-2023，另一份）",
    # —— 课程信息（syllabus）——
    "9a54b3c128c2": "《编译原理与技术》课程介绍：课程名称/学分/先修课程",
}

# 保留但已知有噪声：这两份是「复习题 + 课件」混编，开头几块是选择题，后面是
# 正常幻灯片。整份排除会丢掉大量真实课件内容，所以留着，噪声写进报告。
MIXED_REVIEW_DOCS = {
    "e60d0a5d0d10": "复习课件：开头是填空/选择题，中后段是 OS 幻灯片",
    "f8a8f589c168": "复习课件：开头是选择题，中后段是线程幻灯片",
}


# 知识点提炼用哪个模型（auto 兜底时）。glm-4-plus 而不是默认的 glm-4-flash：
# 标签质量直接决定这次评测有没有意义，「哪些概念算这个文件的知识点」本来就是
# 判断类任务，flash 会给出一堆泛化点。
FALLBACK_CHAT_MODEL = "glm-4-plus"


def ensure_chat_backend(preferred: str = "auto", model: str | None = None) -> str:
    """确认出题/提炼这条链路的模型真的能调通，返回实际生效的后端。

    `.env` 里的 `CHAT_*` 指向第三方转发通道，密钥过期就 401。评测脚本不该因此
    跑不动，也不该悄悄换模型——所以这里**先探一次**，探不通才回落到
    `ZHIPU_API_KEY`（embedding 用的就是它，能用就说明这把 key 是活的），
    并把「回落到哪里」打在输出里。

    preferred:
      - ``env``   只用 .env 配置，探不通直接退出
      - ``zhipu`` 直接用智谱，不看 .env 的 CHAT_*
      - ``auto``  先 env，失败回落智谱
    """
    import time

    from config import ZHIPU_OPENAI_BASE_URL, get_chat_client, get_settings, set_model_overrides

    def probe() -> str | None:
        try:
            get_chat_client().text(
                [{"role": "user", "content": "ok"}],
                # 必须带 session_id：转发通道缺这个头会回 400（不是密钥问题），
                # 不传就把「配置坏了」和「探针少传参数」混成一句话。
                session_id="recall-eval-probe",
                temperature=0,
                max_tokens=4,
                deadline_at=time.monotonic() + 30,
                stage="recall_eval_probe",
            )
            return None
        except Exception as exc:  # noqa: BLE001 —— 探针要把任何异常都翻成「不可用」
            return f"{type(exc).__name__}: {exc}"[:200]

    def switch_to_zhipu() -> str:
        chosen = model or FALLBACK_CHAT_MODEL
        set_model_overrides(
            {
                "chat_base_url": ZHIPU_OPENAI_BASE_URL,
                "chat_api_key": get_settings().zhipu_api_key,
                "chat_model": chosen,
            }
        )
        return chosen

    if preferred == "zhipu":
        chosen = switch_to_zhipu()
        error = probe()
        print(f"[chat] 使用智谱 {chosen}")
        if error:
            raise SystemExit(f"智谱也调不通：{error}")
        return f"zhipu:{chosen}"

    error = probe()
    if error is None:
        settings = get_settings()
        print(f"[chat] 使用 .env 配置：{settings.chat_model} @ {settings.chat_base_url}")
        return f"env:{settings.chat_model}"

    print(f"[chat] .env 的 CHAT_* 调不通（{error}）")
    if preferred == "env":
        raise SystemExit("拒绝悄悄换模型：修 .env，或显式传 --chat-backend zhipu")

    chosen = switch_to_zhipu()
    error = probe()
    if error:
        raise SystemExit(f"智谱也调不通：{error}")
    print(f"[chat] 回落智谱 {chosen}（embedding 用的同一把 key）")
    return f"zhipu:{chosen}"

