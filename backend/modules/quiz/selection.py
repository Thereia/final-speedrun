
from __future__ import annotations

import random


ALPHA = 1.0

WEAKNESS_WINDOW = 3

DECAY_LAST_SET = 0.5
DECAY_TWO_SETS = 0.8
STALE_SETS = 3

EXPOSURE_BETA = 0.1

POINT_SHRINK = 0.25
FILE_SHRINK = 0.5
SECTION_FREE_QUOTA = 2
SECTION_SHRINK = 0.5

TOP_K = 2

TOPIC_BOOST = 1.5




def compute_weak(wrong: int, n: int) -> float:
    attempts = max(int(n or 0), 0)
    misses = min(max(int(wrong or 0), 0), attempts)
    return (misses + ALPHA) / (attempts + 2 * ALPHA)


def decay(sets_since_last_use: int) -> float:
    value = max(int(sets_since_last_use or 0), 0)
    if value == 1:
        return DECAY_LAST_SET
    if value == 2:
        return DECAY_TWO_SETS
    return 1.0


def exposure(used_count: int) -> float:
    return 1.0 / (1.0 + EXPOSURE_BETA * max(int(used_count or 0), 0))


def topic_factor(point: dict, topic: str | None) -> float:
    words = (topic or "").split()
    if not words:
        return 1.0
    haystack = f"{point.get('name') or ''} {point.get('heading_path') or ''}"
    return TOPIC_BOOST if any(word in haystack for word in words) else 1.0


def section_key(point: dict) -> tuple[str, int | None]:
    if point.get("section_idx") is not None:
        return (str(point.get("file_id")), int(point["section_idx"]))
    page = point.get("page")
    return (str(point.get("file_id")), int(page) if page is not None else 0)


def point_score(
    point: dict,
    *,
    point_cnt: int | None = None,
    file_cnt: int | None = None,
    sec_cnt: int | None = None,
    topic: str | None = None,
) -> float:
    if point_cnt is None:
        point_cnt = point.get("point_cnt") or 0
    if file_cnt is None:
        file_cnt = point.get("file_cnt") or 0
    if sec_cnt is None:
        sec_cnt = point.get("sec_cnt") or 0
    return (
        compute_weak(point.get("wrong", 0), point.get("n", 0))
        * decay(point.get("sets_since_last_use", 0))
        * exposure(point.get("used_count", 0))
        * topic_factor(point, topic)
        * POINT_SHRINK ** max(int(point_cnt), 0)
        * FILE_SHRINK ** max(int(file_cnt), 0)
        * SECTION_SHRINK ** max(int(sec_cnt) - SECTION_FREE_QUOTA, 0)
    )




def selection_seed(*, user_id: str, notebook_id: str, set_no: str) -> str:
    return f"{user_id}|{notebook_id}|{set_no}"


def select_points(
    candidates: list[dict],
    count: int,
    *,
    seed: str,
    topic: str | None = None,
) -> list[dict]:
    points = list(candidates)
    if not points or count <= 0:
        return []

    point_cnt = {_point_id(point): int(point.get("point_cnt") or 0) for point in points}
    file_cnt: dict[str, int] = {}
    sec_cnt: dict[tuple[str, int | None], int] = {}
    for point in points:
        file_cnt.setdefault(str(point.get("file_id")), int(point.get("file_cnt") or 0))
        sec_cnt.setdefault(section_key(point), int(point.get("sec_cnt") or 0))

    picked: list[dict] = []
    for round_no in range(1, count + 1):
        scores = {
            _point_id(point): point_score(
                point,
                point_cnt=point_cnt.get(_point_id(point), 0),
                file_cnt=file_cnt.get(str(point.get("file_id")), 0),
                sec_cnt=sec_cnt.get(section_key(point), 0),
                topic=topic,
            )
            for point in points
        }
        ranked = sorted(
            points, key=lambda point: (-scores[_point_id(point)], _point_id(point))
        )
        top = ranked[:TOP_K]
        rng = random.Random(f"{seed}|{round_no}")
        chosen = top[rng.randrange(len(top))]

        picked.append(chosen)
        point_id = _point_id(chosen)
        point_cnt[point_id] = point_cnt.get(point_id, 0) + 1
        file_id = str(chosen.get("file_id"))
        file_cnt[file_id] = file_cnt.get(file_id, 0) + 1
        key = section_key(chosen)
        sec_cnt[key] = sec_cnt.get(key, 0) + 1

    return picked


def _point_id(point: dict) -> str:
    return str(point.get("point_id"))
