"""Redis key 模板与 TTL 的唯一定义处。

模板用 str.format 填充，占位符名字要跟调用方的关键字参数一致；
TTL 跟 key 放在一起，避免"key 改了、过期时间忘了改"。

只有仍被生产代码使用的 key 才留在这里——文档列表缓存与会话归属缓存在数据模型
改造后已无调用方，随功能一起删除，避免「测试还在断言一段死代码」。
"""

# 用户长期偏好全文缓存（整份 Markdown；键里带 doc 是为了与已删除的逐字段
# 偏好缓存区分开，旧键不会再被读到）
PREFS_KEY = "prefs:doc:{user_id}"
PREFS_TTL = 1800

# JWT 黑名单：TTL 由调用方按 token 剩余有效期计算，不设固定值
BLACKLIST_KEY = "blacklist:{jti}"

# 账号级失效标记：TTL 统一取 refresh token 的 7 天，理由是「谁还可能带着旧凭据」。
# access token 只有 15 分钟，但 refresh token 能在 7 天内不断换发新的 access；
# 标记必须活到最后一个旧 refresh 自然过期，否则删号/改密后第 16 分钟起，
# 拿旧 refresh 换发就会重新拿到可用的 access。7 天后旧 refresh 已不可能有效，
# 标记再留着只会白占内存。
ACCOUNT_STATE_TTL = 7 * 24 * 3600

# 改密码时刻（epoch 秒，带小数以区分同一秒内的签发顺序）。
# token 的 iat 早于它即视为改密前签发的旧凭据。
PASSWORD_CHANGED_KEY = "pwd_changed:{username}"

# 已删账号标记：值任意，存在即表示该用户名已注销。
# 与 refresh token 生命周期绑定，见 ACCOUNT_STATE_TTL 的说明。
DELETED_USER_KEY = "deleted_user:{username}"

# 登录失败计数（防撞库的封禁判断）
LOGIN_FAIL_KEY = "login_fail:{username}"
LOGIN_FAIL_TTL = 900

# 速率限制：window 是 epoch 分钟数（int(time.time() // 60)），换窗口即换桶
RATE_KEY = "rate:{user_id}:{window}"
RATE_TTL = 60
