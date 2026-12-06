"""P2（试卷变题库）测试的共用替身：一份真卷页的 PNG、脚本化视觉客户端、渲图替身。

为什么单独一个模块：c2（切题）/ c3（按题出题）/ c4（分类）三条链的替身是同一套，
各抄一份就会出现「一处改了 canned 输出、另一处还在断言旧形状」。

## 像素从哪来

`tests/fixtures/exam-page-1.png` 是真卷 `9942df26` 第 1 页在 **100dpi** 下的渲图
（`docs/archive/spec-p2-exam-bank.md` §9 的 fixture 做法，与 `pdf-tagged-deck.pdf` 同一个先例）。
CI 里不调真模型：像素是真的，模型用 `ScriptedVision` 返回 canned 输出。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
EXAM_PAGE_PNG = BACKEND_ROOT / "tests" / "fixtures" / "exam-page-1.png"

# §0.2 那次真实调用的形状（真卷第 1 页：一、15 分 右线性文法 → DFA/正则/文法，答案段同名
# 题号）。喂给 CI 的 canned 响应就是它：合并/归一化/落库要断言的确定性的东西都在里面。
CANNED_PAGE_1 = {
    "page_role": "mixed",
    "questions": [
        {
            "number": 1,
            "sub": 1,
            "stem": "请构造出与该文法等价的 DFA，画出其状态转换图。",
            "answer": "正确给出 DFA，得 7 分，只给出 NFA，得 5 分。",
            "cross_page": False,
        },
        {
            "number": 1,
            "sub": 2,
            "stem": "写出与之等价的正规表达式。",
            "answer": "0*(1|ε)0*(1|ε)0*",
            "cross_page": False,
        },
        {
            "number": 1,
            "sub": 3,
            "stem": "写出不含 ε 产生式的右线性文法。",
            "answer": "S→0S|1A|0|1",
            "cross_page": False,
        },
    ],
}

# 「第 1 页有 3 道题」的另一种形状：只考题干、不带答案（题卷常见的纯题目页）
def questions_only(number: int, count: int = 2, *, page: int | None = None) -> dict:
    return {
        "page_role": "questions",
        "questions": [
            {
                "number": number,
                "sub": sub,
                "stem": f"第 {number} 题第 {sub} 问（第 {page} 页）的题干",
                "answer": None,
                "cross_page": False,
            }
            for sub in range(1, count + 1)
        ],
    }


def page_of(prompt: str) -> int:
    """从 prompt 里取出「第 N 页 的 N」：切题 prompt 的第一行就写着它。"""
    marker = "第 "
    index = prompt.find(marker)
    if index < 0:
        return 0
    digits = ""
    for char in prompt[index + len(marker) :]:
        if char.isdigit():
            digits += char
        else:
            break
    return int(digits) if digits else 0


class ScriptedVision:
    """按页号分派的视觉客户端替身（记录每一页被调用了几次）。

    `script` 是 `{页号: 配方}`，配方可以是：

    - `dict`：直接 `json.dumps` 成正文
    - `str`：原样当正文（用来造坏 JSON / 半截 JSON）
    - `Exception`：抛出来（造超时 / 429 / 网关 500）
    - 可调用：`fn(page)` 返回上面任一种

    没在 script 里的页返回「纯答案页」（`page_role=answers`、无题）：试卷里大多数页是
    这一种，逐条写进 script 只会让用例读不清哪条是断言面。
    """

    def __init__(self, script: dict[int, object] | None = None) -> None:
        self.script = dict(script or {})
        self.pages: list[int] = []
        self.probes = 0
        # 每一页请求要到的 token 预算（按调用次序）。配方可以读 `budgets[-1]`
        # 表达「预算够才读得出字」，那是「思考烧光预算」这个真实现象的唯一入口。
        self.budgets: list[int] = []

    # 与 ChatClient.text_with_finish_reason 同签名（多模态 messages 原样收下）
    def text_with_finish_reason(
        self,
        messages,
        *,
        session_id=None,
        temperature=None,
        max_tokens=None,
        deadline_at=None,
        stage=None,
    ):
        if stage == "exam_vision_probe":
            self.probes += 1
            return "7", "stop"

        parts = messages[0]["content"]
        prompt = parts[0]["text"] if isinstance(parts, list) else parts
        page = page_of(prompt)
        self.pages.append(page)
        self.budgets.append(int(max_tokens or 0))

        recipe = self.script.get(page, {"page_role": "answers", "questions": []})
        if callable(recipe) and not isinstance(recipe, type):
            recipe = recipe(page)
        if isinstance(recipe, Exception):
            raise recipe
        if isinstance(recipe, str):
            return recipe, "stop"
        return json.dumps(recipe, ensure_ascii=False), "stop"

    def calls_of(self, page: int) -> int:
        return self.pages.count(page)


class StubDocument:
    def __init__(self, pngs: list[bytes]) -> None:
        self._pngs = pngs

    def __enter__(self) -> "StubDocument":
        return self

    def __exit__(self, *_exc) -> None:
        return None

    @property
    def count(self) -> int:
        return len(self._pngs)

    def render(self, page_number: int) -> bytes:
        return self._pngs[page_number - 1]


class StubRenderer:
    """渲图替身：每一页都返回同一张真卷 PNG（不依赖 PyMuPDF 打开 PDF）。"""

    def __init__(self, pages: int, png: bytes | None = None) -> None:
        self.pages = pages
        self.png = png if png is not None else EXAM_PAGE_PNG.read_bytes()

    def open(self, _path: str) -> StubDocument:
        return StubDocument([self.png] * self.pages)


def vision_settings(monkeypatch, model: str = "stub-vision", settings_module=None):
    """让 `exam_vision.configured()` 为真，并清掉探测缓存。"""
    import types

    from modules.exam import vision as exam_vision

    target = settings_module or exam_vision
    monkeypatch.setattr(
        target,
        "get_settings",
        lambda: types.SimpleNamespace(chat_vision_model=model),
    )
    exam_vision.reset_probe()
    return exam_vision


def install_vision(monkeypatch, client: ScriptedVision) -> ScriptedVision:
    """把视觉客户端换成脚本替身（打桩点只有这一个：`exam_vision.get_vision_client`）。"""
    from modules.exam import vision as exam_vision

    monkeypatch.setattr(exam_vision, "get_vision_client", lambda: client)
    return client


async def seed_exam_file(
    db,
    *,
    user_id: str,
    notebook_id: str,
    filename: str = "期中试卷.pdf",
    file_path: str | None = None,
    pages: int = 3,
) -> str:
    """建一条 exam 文件（不切块：试卷本来就不切）+ 本笔记本关系，返回 file_id。"""
    from sqlalchemy import text

    file_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO files
                    (id, user_id, sha256, original_filename, doc_type, category,
                     file_path, size, created_at)
                VALUES (:id, :user_id, :sha256, :filename, 'pdf', 'exam',
                        :file_path, 1, now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": file_id,
                "user_id": user_id,
                "sha256": uuid.uuid4().hex * 2,
                "filename": filename,
                "file_path": file_path or str(EXAM_PAGE_PNG),
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO notebook_files
                    (id, notebook_id, file_id, display_name, is_enabled, added_at)
                VALUES (:id, :notebook_id, :file_id, NULL, true,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": file_id,
            },
        )
        await session.commit()
    return str(file_id)


async def seed_material_point(
    db,
    *,
    user_id: str,
    notebook_id: str,
    point_name: str = "DFA 与 NFA 的等价性",
    content: str = "第3章 词法分析：DFA 与 NFA 可以互相转换，子集构造法给出等价 DFA。",
    heading: str = "第3章 词法分析",
    page: int = 7,
    section: int = 2,
) -> dict:
    """建一份课件 + 一段 chunk + 一个笔记本级知识点 + 课件证据行。

    「有课件证据」是知识点能进套卡的前提（`_seed_file_points` / P2 §6.4 的搬运都要求
    证据能 INNER JOIN 到 chunk）。返回三个 id。
    """
    from sqlalchemy import text

    file_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    point_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO files
                    (id, user_id, sha256, original_filename, doc_type, category,
                     file_path, size, created_at)
                VALUES (:id, :user_id, :sha256, '编译原理课件.pdf', 'pdf', 'material',
                        '/tmp/p2-deck.pdf', 1, now() AT TIME ZONE 'UTC')
                """
            ),
            {"id": file_id, "user_id": user_id, "sha256": uuid.uuid4().hex * 2},
        )
        await session.execute(
            text(
                """
                INSERT INTO notebook_files
                    (id, notebook_id, file_id, display_name, is_enabled, added_at)
                VALUES (:id, :notebook_id, :file_id, NULL, true,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": file_id,
            },
        )
        # 有向量：课件才能被 validate_file_ids 放行（这份测试不真的检索，只要非空）
        await session.execute(
            text(
                """
                INSERT INTO chunks
                    (id, file_id, chunk_index, content, embedding, page_number,
                     section_idx, heading_path, created_at)
                VALUES (:id, :file_id, 0, :content, CAST(:embedding AS vector),
                        :page, :section, :heading, now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": chunk_id,
                "file_id": file_id,
                "content": content,
                "embedding": "[" + ",".join(["0.01"] * 2048) + "]",
                "page": page,
                "section": section,
                "heading": heading,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO notebook_knowledge_points
                    (id, notebook_id, point_key, name, aliases, created_at)
                VALUES (:id, :notebook_id, :key, :name, '[]'::jsonb,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": point_id,
                "notebook_id": uuid.UUID(str(notebook_id)),
                "key": point_name.lower(),
                "name": point_name,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO knowledge_point_evidence
                    (id, point_id, chunk_id, exam_question_id, created_at)
                VALUES (:id, :point_id, :chunk_id, NULL, now() AT TIME ZONE 'UTC')
                """
            ),
            {"id": uuid.uuid4(), "point_id": point_id, "chunk_id": chunk_id},
        )
        await session.commit()
    return {
        "file_id": str(file_id),
        "chunk_id": str(chunk_id),
        "point_id": str(point_id),
    }


async def seed_exam_questions(
    db,
    *,
    file_id: str,
    layout: str = "by_question",
    questions: list[tuple[int, int]] | None = None,
) -> list[str]:
    """给一份卷造题并写 `files.exam_layout`，返回题目 id（按传入顺序）。"""
    from sqlalchemy import text

    pairs = questions or [(1, 1), (1, 2), (2, 1)]
    ids: list[str] = []
    async with db() as session:
        await session.execute(
            text("UPDATE files SET exam_layout = :layout WHERE id = :file_id"),
            {"layout": layout, "file_id": uuid.UUID(file_id)},
        )
        for number, sub in pairs:
            question_id = uuid.uuid4()
            ids.append(str(question_id))
            await session.execute(
                text(
                    """
                    INSERT INTO exam_questions
                        (id, file_id, number, label, sub_number, stem, answer,
                         page_from, page_to, created_at)
                    VALUES (:id, :file_id, :number, :label, :sub, :stem, NULL,
                            :page, :page, now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": question_id,
                    "file_id": uuid.UUID(file_id),
                    "number": number,
                    "label": "一、",
                    "sub": sub,
                    "stem": f"简述 DFA 与 NFA 的等价性（{number}-{sub}）。",
                    "page": 2,
                },
            )
        await session.commit()
    return ids


async def classify(db, *, point_id: str, question_ids: list[str]) -> None:
    """写题目证据行 = 「这些题考这个点」（分类的结果）。"""
    from sqlalchemy import text

    async with db() as session:
        for question_id in question_ids:
            await session.execute(
                text(
                    """
                    INSERT INTO knowledge_point_evidence
                        (id, point_id, chunk_id, exam_question_id, created_at)
                    VALUES (:id, :point_id, NULL, :question_id,
                            now() AT TIME ZONE 'UTC')
                    ON CONFLICT (point_id, exam_question_id) DO NOTHING
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "point_id": uuid.UUID(point_id),
                    "question_id": uuid.UUID(question_id),
                },
            )
        await session.commit()


async def seed_exam_page_chunks(
    db, *, file_id: str, pages: int = 3
) -> None:
    """给 exam 文件造「按页原文」（页路径的输入，与 E1/E2 同形）。"""
    from sqlalchemy import text

    async with db() as session:
        for page in range(1, pages + 1):
            await session.execute(
                text(
                    """
                    INSERT INTO chunks
                        (id, file_id, chunk_index, content, page_number, created_at)
                    VALUES (:id, :file_id, :index, :content, :page,
                            now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "file_id": uuid.UUID(file_id),
                    "index": page - 1,
                    "content": f"第 {page} 页：第 {page} 题考的是进程调度",
                    "page": page,
                },
            )
        await session.commit()
