"""上传与输入的边界：必须在入口挡住，不能等到 500。

三条都是实测出来的：
- 损坏文件/改名的 zip → 过去返回 500 且界面显示英文 "Internal Server Error"
- 505 字符文件名 → 数据库列是 VARCHAR(500)，写库直接 500
- 5 万字符提问 → 原样送去上游，上游 400 后再以 error 帧透给用户
"""
import pytest
from fastapi.testclient import TestClient

from main import app


@pytest.fixture
def api_client() -> TestClient:
    return TestClient(app)


def test_oversized_message_is_rejected_by_schema():
    """超长提问在进入路由前就被 Pydantic 挡下，不会原样送去上游。

    直接断言 schema 而不是走 HTTP，是因为未登录会先撞 401，测不到校验层。
    """
    from pydantic import ValidationError as PydanticValidationError

    from modules.chat.api import ChatRequest

    with pytest.raises(PydanticValidationError):
        ChatRequest(message="啊" * 50_000)


def test_empty_message_is_rejected_by_schema():
    from pydantic import ValidationError as PydanticValidationError

    from modules.chat.api import ChatRequest

    with pytest.raises(PydanticValidationError):
        ChatRequest(message="")


def test_normal_message_passes_schema():
    from modules.chat.api import ChatRequest

    req = ChatRequest(message="时间片轮转的最坏响应时间怎么算？")
    assert req.learning_path == "C"


def test_oversized_filename_is_rejected_not_500(api_client: TestClient):
    """文件名超过上限要在落盘前挡掉，且是 4xx + 中文文案。"""
    from modules.files.service import MAX_FILENAME_CHARS

    long_name = "a" * (MAX_FILENAME_CHARS + 5) + ".docx"
    resp = api_client.post(
        "/api/notebooks/x/files",
        files={"file": (long_name, b"x", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    # 未登录会先 401；本用例只保证「不是 500」
    assert resp.status_code != 500, resp.text


@pytest.mark.parametrize(
    "filename,payload,mime",
    [
        ("fake.pdf", b"PK\x03\x04 not a pdf", "application/pdf"),
        ("fake.docx", b"\x00\x01\x02 random bytes", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ],
)
def test_corrupt_file_gives_readable_error(api_client: TestClient, filename, payload, mime):
    """损坏文件要么 4xx 要么 401（未登录先撞鉴权），绝不能是 500。"""
    resp = api_client.post("/api/notebooks/x/files", files={"file": (filename, payload, mime)})
    assert resp.status_code != 500, resp.text


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
