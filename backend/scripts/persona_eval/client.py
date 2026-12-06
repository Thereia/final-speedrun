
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

    def ask(self, notebook_id: str, message: str, *, retries: int = 3) -> dict:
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
