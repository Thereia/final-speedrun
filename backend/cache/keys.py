"""Redis key 模板与 TTL 的唯一定义处。

其他模块统一 `from cache.keys import DOCS_LIST_KEY, DOCS_LIST_TTL`。
模板用 str.format 填充，占位符名字要跟调用方的关键字参数一致；
TTL 跟 key 放在一起，避免"key 改了、过期时间忘了改"。
"""

# 文档列表缓存
DOCS_LIST_KEY = "docs:{user_id}:{category}"
DOCS_LIST_TTL = 300

# 用户偏好缓存
PREFS_KEY = "prefs:{user_id}"
PREFS_TTL = 1800

# Session 归属（session_id -> user_id）
SESSION_UID_KEY = "session:{session_id}:uid"
SESSION_UID_TTL = 86400

# JWT 黑名单：TTL 由调用方按 token 剩余有效期计算，不设固定值
BLACKLIST_KEY = "blacklist:{jti}"

# 登录失败计数（防撞库的封禁判断）
LOGIN_FAIL_KEY = "login_fail:{username}"
LOGIN_FAIL_TTL = 900

# 速率限制：window 是 epoch 分钟数（int(time.time() // 60)），换窗口即换桶
RATE_KEY = "rate:{user_id}:{window}"
RATE_TTL = 60
