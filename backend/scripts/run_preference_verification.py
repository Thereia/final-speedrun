"""阶段 3：跑 12 条推理结果（6 个用例 × 2 个快照）。

运行：python -m backend.scripts.run_preference_verification

输出：backend/scripts/results/preference_ab_results.json
  - 12 条结果，按 case_id 和 snapshot 组织
  - 每条包含：case_id, snapshot_id, question, answer, sources
"""

import asyncio
import json
import sys
import os
from pathlib import Path

# 加载 .env 文件
from dotenv import load_dotenv
env_file = Path(__file__).parent.parent / ".env"
if env_file.exists():
    load_dotenv(env_file)

# 确保能导入 backend 模块
sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "tests"))

from services.chat_service import prepare, stream_events, ChatTurn
from services.notebook_service import notebook_service
from preferences.store import PreferenceStore
from chat_test_utils import InMemoryChatRepository, FakeNotebookService
import structlog

logger = structlog.get_logger()

FIXTURES_DIR = Path(__file__).parent / "fixtures"
RESULTS_DIR = Path(__file__).parent / "results"


def load_cases() -> list[dict]:
    """加载 6 个演示用例。"""
    path = FIXTURES_DIR / "preference_ab_cases.json"
    with open(path) as f:
        data = json.load(f)
    return data["cases"]


def load_snapshots() -> dict[str, str]:
    """加载两个快照（A: 无, B: 有偏好）。"""
    path = FIXTURES_DIR / "preference_ab_snapshots.json"
    with open(path) as f:
        data = json.load(f)
    return data["snapshots"]


async def run_one_inference(
    case: dict,
    snapshot_id: str,
    prepared_turn,
) -> dict:
    """跑一条推理，返回结果。"""
    logger.info(
        "inference_start",
        case_id=case["case_id"],
        snapshot_id=snapshot_id,
    )
    
    # 收集这一轮的答案、来源、工具调用等
    answer_parts = []
    sources = []
    stages = []
    selected_tools = []
    error_msg = None
    
    try:
        async for frame in stream_events(prepared_turn):
            frame_type = frame.get("type")
            
            if frame_type == "token":
                answer_parts.append(frame.get("text", ""))
            elif frame_type == "sources":
                sources = frame.get("sources", [])
            elif frame_type == "stage":
                stages.append(frame.get("stage"))
            elif frame_type == "done":
                selected_tools = frame.get("selected_tools", [])
            elif frame_type == "error":
                error_msg = frame.get("message")
                logger.error("inference_error", error=frame)
    except Exception as e:
        error_msg = str(e)
        logger.error("inference_exception", error=error_msg)
    
    answer = "".join(answer_parts)
    
    result = {
        "case_id": case["case_id"],
        "snapshot_id": snapshot_id,
        "question": case["question"],
        "answer": answer,
        "sources": sources,
        "stages": stages,
        "selected_tools": selected_tools,
        "materials": case["materials"],
        "expected_keywords": case["expected_keywords"],
    }
    
    if error_msg:
        result["error"] = error_msg
    
    logger.info(
        "inference_done",
        case_id=case["case_id"],
        snapshot_id=snapshot_id,
        answer_len=len(answer),
        error=error_msg,
    )
    return result


async def main():
    """主逻辑：跑 12 条推理。"""
    # 确保目录存在
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    
    cases = load_cases()
    snapshots = load_snapshots()
    
    logger.info("loaded_fixtures", case_count=len(cases), snapshot_count=len(snapshots))
    
    # 准备测试环境：用内存替身，不连真 LLM/数据库
    fake_notebooks = FakeNotebookService()
    fake_repo = InMemoryChatRepository()
    
    # 创建测试用户和笔记本
    user_id = "test_user"
    notebook_id = fake_notebooks.new(user_id)
    
    logger.info("test_setup", user_id=user_id, notebook_id=notebook_id)
    
    # 收集所有 12 条结果
    all_results = []
    
    # 对每个用例
    for case in cases:
        # 对每个快照
        for snapshot_id in ["A", "B"]:
            snapshot_text = snapshots.get(snapshot_id, "")
            
            # 准备本轮对话：注入快照覆盖
            turn = ChatTurn(
                user_id=user_id,
                notebook_id=notebook_id,
                message=case["question"],
                learning_path="C",
                regenerate=False,
            )
            
            try:
                prepared = await prepare(
                    turn,
                    repository=fake_repo,
                    notebooks=fake_notebooks,
                    preferences=PreferenceStore(),
                    override_snapshot=snapshot_text,  # 注入快照
                )
            except Exception as e:
                logger.error("prepare_failed", case_id=case["case_id"], error=str(e))
                all_results.append({
                    "case_id": case["case_id"],
                    "snapshot_id": snapshot_id,
                    "question": case["question"],
                    "answer": "",
                    "sources": [],
                    "error": f"prepare failed: {str(e)}",
                })
                continue
            
            # 跑推理
            try:
                result = await run_one_inference(
                    case,
                    snapshot_id,
                    prepared,
                )
                all_results.append(result)
            except Exception as e:
                logger.error(
                    "inference_failed",
                    case_id=case["case_id"],
                    snapshot_id=snapshot_id,
                    error=str(e),
                )
                all_results.append({
                    "case_id": case["case_id"],
                    "snapshot_id": snapshot_id,
                    "question": case["question"],
                    "answer": "",
                    "sources": [],
                    "error": str(e),
                })
    
    # 写出结果
    output_path = RESULTS_DIR / "preference_ab_results.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "total": len(all_results),
                "results": all_results,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )
    
    logger.info("results_written", path=str(output_path), count=len(all_results))
    print(f"\n✅ 完成！12 条结果已写入：{output_path}")


if __name__ == "__main__":
    asyncio.run(main())
