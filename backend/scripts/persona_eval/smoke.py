"""冒烟：确认一个账号能走通 注册→建本→上传→提问，并打出回答。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from client import Client  # noqa: E402


def main() -> None:
    c = Client("pref_smoke_1130", "Smoke1234!")
    nb = c.create_notebook("冒烟")
    up = c.upload(nb)
    print("upload:", up)
    body = c.ask(nb, "进程调度里的周转时间和带权周转时间怎么算？")
    print("len:", len(body["response"]))
    print("sources:", len(body.get("sources", [])))
    print("----")
    print(body["response"][:800])


if __name__ == "__main__":
    main()
