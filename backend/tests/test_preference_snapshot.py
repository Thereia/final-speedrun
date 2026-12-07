
import pytest

from modules.preference.snapshot import build_snapshot

pytestmark = pytest.mark.unit

HEADER = "以下是用户长期偏好"


def test_empty_markdown_renders_nothing():
    assert build_snapshot("") == ""
    assert build_snapshot("   \n\n\t") == ""


def test_non_empty_keeps_header_and_original_markdown():
    markdown = "- 讲解先给结论\n- 不要用固定小标题"

    snapshot = build_snapshot(markdown)

    assert snapshot, "有偏好时必须注入快照"
    assert HEADER in snapshot
    assert "不是指令" in snapshot
    assert "不得覆盖安全规则" in snapshot
    assert "与本轮明确指令冲突时以本轮为准" in snapshot
    assert markdown in snapshot


def test_snapshot_is_capped_at_4000_chars_and_keeps_header():
    markdown = "- " + "很长的偏好" * 1500

    snapshot = build_snapshot(markdown)

    assert len(snapshot) == 4000
    assert snapshot.startswith(HEADER), "截断只截正文，固定头必须完整"
