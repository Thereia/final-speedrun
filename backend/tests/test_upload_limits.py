import pytest
from fastapi.testclient import TestClient

from main import app


@pytest.fixture
def api_client() -> TestClient:
    return TestClient(app)


def test_oversized_message_is_rejected_by_schema():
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
    from modules.files.service import MAX_FILENAME_CHARS

    long_name = "a" * (MAX_FILENAME_CHARS + 5) + ".docx"
    resp = api_client.post(
        "/api/notebooks/x/files",
        files={"file": (long_name, b"x", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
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


pytestmark = pytest.mark.unit
