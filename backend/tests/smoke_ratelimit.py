"""分别验证两个独立机制：IP 限流 与 账号锁定。

关键：测 IP 限流时必须每次换用户名，否则先撞上账号锁定，测不到限流。
"""
import asyncio
import uuid

import httpx
import redis.asyncio as aioredis

REDIS = "redis://192.168.153.129:7000/0"


async def clear(*patterns):
    c = aioredis.from_url(REDIS, decode_responses=True)
    n = 0
    for p in patterns:
        ks = await c.keys(p)
        if ks:
            n += await c.delete(*ks)
    await c.aclose()
    return n


def client():
    return httpx.Client(base_url="http://127.0.0.1:8000/api", trust_env=False, timeout=15)


print("=" * 60)
print("测试 A：IP 限流（每次换用户名，避开账号锁定）")
print("=" * 60)
asyncio.run(clear("rate:*", "login_fail:*"))
c = client()
first_429 = None
for i in range(25):
    u = f"rl_{uuid.uuid4().hex[:10]}"  # 每次全新用户名，永不触发锁定
    r = c.post("/auth/login", json={"username": u, "password": "WrongPass123"})
    if r.status_code == 429 and first_429 is None:
        first_429 = i + 1
        print(f"  第 {i+1} 次首次 429")
        print(f"  响应: {r.text[:160]}")
        break
print(f"  结论: 第 {first_429} 次开始限流，文档标称 20/min →",
      "一致" if first_429 == 21 else f"不一致（实际 {first_429}）")

print()
print("=" * 60)
print("测试 B：账号锁定（同一用户名连错）")
print("=" * 60)
asyncio.run(clear("rate:*", "login_fail:*"))
c = client()
u = f"lock_{uuid.uuid4().hex[:8]}"
first_lock = None
for i in range(10):
    r = c.post("/auth/login", json={"username": u, "password": "WrongPass123"})
    if r.status_code == 429 and first_lock is None:
        first_lock = i + 1
        print(f"  第 {i+1} 次被锁定")
        print(f"  响应: {r.text[:200]}")
        break
print(f"  结论: 第 {first_lock} 次锁定，设计为 5 次失败后锁 →",
      "一致" if first_lock == 6 else f"不一致（实际 {first_lock}）")

print()
print("=" * 60)
print("测试 C：锁定期间换对密码也应被拒")
print("=" * 60)
r = c.post("/auth/login", json={"username": u, "password": "AnyCorrectPw123"})
print(f"  状态 {r.status_code}: {r.text[:200]}")
print("  结论:", "锁定优先于密码校验，正确" if r.status_code == 429 else "锁定未生效")

print()
print("=" * 60)
print("测试 D：锁定后登录成功应清零失败计数")
print("=" * 60)
asyncio.run(clear("rate:*", "login_fail:*"))
u2 = f"clr_{uuid.uuid4().hex[:8]}"
c.post("/auth/register", json={"username": u2, "password": "GoodPass12345"})
for _ in range(3):
    c.post("/auth/login", json={"username": u2, "password": "WrongPass123"})
r = c.post("/auth/login", json={"username": u2, "password": "GoodPass12345"})
print(f"  3 次失败后正确登录 → 状态 {r.status_code}")


async def peek():
    cc = aioredis.from_url(REDIS, decode_responses=True)
    v = await cc.get(f"login_fail:{u2}")
    await cc.aclose()
    return v


print(f"  登录成功后 login_fail:{u2} = {asyncio.run(peek())}",
      "→ 已清零" if asyncio.run(peek()) is None else "→ 未清零")
