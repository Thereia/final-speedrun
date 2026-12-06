
import asyncio
import json
import sys
import os
from pathlib import Path

from dotenv import load_dotenv
env_file = Path(__file__).parent.parent / ".env"
if env_file.exists():
    load_dotenv(env_file)

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "tests"))

from modules.chat.service import prepare, stream_events, ChatTurn
from modules.notebook.service import notebook_service
from preferences.store import PreferenceStore
from chat_test_utils import InMemoryChatRepository, FakeNotebookService
import structlog

logger = structlog.get_logger()

FIXTURES_DIR = Path(__file__).parent / "fixtures"
RESULTS_DIR = Path(__file__).parent / "results"


def load_cases() -> list[dict]:
    path = FIXTURES_DIR / "preference_ab_cases.json"
    with open(path) as f:
        data = json.load(f)
    return data["cases"]


def load_snapshots() -> dict[str, str]:
    path = FIXTURES_DIR / "preference_ab_snapshots.json"
    with open(path) as f:
        data = json.load(f)
    return data["snapshots"]


async def run_one_inference(
    case: dict,
    snapshot_id: str,
    prepared_turn,
) -> dict:
    logger.info(
        "inference_start",
        case_id=case["case_id"],
        snapshot_id=snapshot_id,
    )
    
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
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    
    cases = load_cases()
    snapshots = load_snapshots()
    
    logger.info("loaded_fixtures", case_count=len(cases), snapshot_count=len(snapshots))
    
    fake_notebooks = FakeNotebookService()
    fake_repo = InMemoryChatRepository()
    
    user_id = "test_user"
    notebook_id = fake_notebooks.new(user_id)
    
    logger.info("test_setup", user_id=user_id, notebook_id=notebook_id)
    
    all_results = []
    
    for case in cases:
        for snapshot_id in ["A", "B"]:
            snapshot_text = snapshots.get(snapshot_id, "")
            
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
                    override_snapshot=snapshot_text,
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
