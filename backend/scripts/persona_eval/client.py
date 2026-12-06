"""偏好实验的接口客户端：注册、建笔记本、上传课件、提问。

只走公开 HTTP 接口，不改服务端代码。用到 httpx（项目依赖里已有）。
"""

from __future__ import annotations

import time
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8010"
FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "os-ch3-scheduling.docx"


class Client:
    def __init__(self, username: str, password: str, *, register: bool = True) -> None:
        self.username = username
        self.http = httpx.Client(base_url=BASE, timeout=300.0, trust_env=False)
        if register:
            self._register(username, password)
        else:
            self._login(username, password)

    # --- 鉴权 ---------------------------------------------------------
    def _register(self, username: str, password: str) -> None:
        r = self.http.post(
            "/api/auth/register", json={"username": username, "password": password}
        )
        if r.status_code == 409:
            self._login(username, password)
            return
        r.raise_for_status()
        self._take(r.json())

    def _login(self, username: str, password: str) -> None:
        r = self.http.post(
            "/api/auth/login", json={"username": username, "password": password}
        )
        r.raise_for_status()
        self._take(r.json())

    def _take(self, body: dict) -> None:
        self.http.headers["Authorization"] = f"Bearer {body['access_token']}"

    # --- 笔记本 -------------------------------------------------------
    def create_notebook(self, title: str) -> str:
        r = self.http.post("/api/notebooks", json={"title": title})
        r.raise_for_status()
        return r.json()["notebook_id"]

    def upload(self, notebook_id: str, path: Path = FIXTURE) -> dict:
        with path.open("rb") as fh:
            r = self.http.post(
                f"/api/notebooks/{notebook_id}/files",
                files={"file": (path.name, fh, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
                data={"category": "material"},
            )
        r.raise_for_status()
        return r.json()

    # --- 提问 ---------------------------------------------------------
    def ask(self, notebook_id: str, message: str, *, retries: int = 3) -> dict:
        """非流式提问。429 与 5xx 退避重试，其余直接抛。"""
        for attempt in range(retries + 1):
            r = self.http.post(
                f"/api/notebooks/{notebook_id}/chat", json={"message": message}
            )
            if r.status_code == 429 and attempt < retries:
                time.sleep(15 * (attempt + 1))
                continue
            if r.status_code >= 500 and attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError("提问重试耗尽")
