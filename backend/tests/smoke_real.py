"""真实 PG + Redis 下的端到端冒烟测试。

不依赖智谱 API：只走注册/登录/刷新/登出、JWT 鉴权、cache-aside、限流。
"""
import httpx
import uuid

BASE = "http://127.0.0.1:8000/api"
# trust_env=False：绕过系统代理，否则 localhost 会被 Clash 拦
c = httpx.Client(base_url=BASE, trust_env=False, timeout=15)

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


u = f"smoke_{uuid.uuid4().hex[:8]}"
pw = "Test12345"

print("\n[1] 注册与登录")
r = c.post("/auth/register", json={"username": u, "password": pw})
check("register 2xx", r.status_code in (200, 201), r.text[:200])

r = c.post("/auth/login", json={"username": u, "password": pw})
check("login 200", r.status_code == 200, r.text[:200])
body = r.json()
access = body.get("access_token", "")
refresh = body.get("refresh_token", "")
check("拿到 access_token", bool(access))
check("拿到 refresh_token", bool(refresh))
check("token_type=bearer", body.get("token_type") == "bearer", str(list(body)))

print("\n[2] 未带 token 访问受保护路由")
r = c.get("/documents/list")
check("401", r.status_code == 401, f"got {r.status_code} {r.text[:150]}")
env = r.json()
check("统一 envelope 含 code/message/trace_id",
      set(env.keys()) >= {"code", "message", "trace_id"}, str(env))

print("\n[3] 带 token 访问")
H = {"Authorization": f"Bearer {access}"}
r = c.get("/documents/list", headers=H)
check("documents/list 200", r.status_code == 200, r.text[:200])
print(f"        返回: {r.text[:120]}")

r = c.get(f"/preferences/{u}", headers=H)
check("preferences 200", r.status_code == 200, r.text[:200])

print("\n[4] 越权访问别人的 preferences")
r = c.get("/preferences/someone_else", headers=H)
check("403 越权", r.status_code == 403, f"got {r.status_code} {r.text[:150]}")

print("\n[5] 伪造 token")
bad = access[:-4] + ("aaaa" if not access.endswith("aaaa") else "bbbb")
r = c.get("/documents/list", headers={"Authorization": f"Bearer {bad}"})
check("篡改签名 401", r.status_code == 401, f"got {r.status_code}")

print("\n[6] refresh")
r = c.post("/auth/refresh", json={"refresh_token": refresh})
check("refresh 200", r.status_code == 200, r.text[:200])
new_access = r.json().get("access_token", "")
check("换到新 access_token", bool(new_access) and new_access != access)

print("\n[7] 登出后黑名单生效")
r = c.post("/auth/logout", headers=H, json={"refresh_token": refresh})
check("logout 204", r.status_code == 204, f"got {r.status_code} {r.text[:150]}")
r = c.get("/documents/list", headers=H)
check("登出后原 access token 401", r.status_code == 401, f"got {r.status_code}")
r = c.post("/auth/refresh", json={"refresh_token": refresh})
check("登出后 refresh token 401", r.status_code == 401, f"got {r.status_code} {r.text[:150]}")

print("\n[8] 错误密码")
r = c.post("/auth/login", json={"username": u, "password": "WrongPass123"})
check("错误密码 401", r.status_code == 401, f"got {r.status_code}")

print("\n[9] 参数校验")
r = c.post("/auth/register", json={"username": "ab", "password": "short"})
check("短用户名/弱密码 422", r.status_code == 422, f"got {r.status_code}")

print(f"\n结果: {ok} passed, {fail} failed")
print(f"测试用户: {u}")
