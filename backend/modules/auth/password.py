"""密码哈希：直接使用 bcrypt 库。

为什么不用 passlib：passlib 1.7.4（2020 年后停止维护）与本机环境
Python 3.14 + bcrypt 5.0 不兼容 —— 其 bcrypt 后端自检会拿超过 72 字节的
secret 调 bcrypt.hashpw，bcrypt 5.0 改为直接抛 ValueError，CryptContext
初始化即失败；退回 bcrypt 4.3 虽能跑，但每次启动打印
"trapped error reading bcrypt version" 的 traceback，且需要把 bcrypt 钉在
<5，Docker 里按 requirements 默认安装会再次踩坑。

直接调用 bcrypt 是依赖面最小且可靠的做法：产出的 $2b$ 哈希与 passlib 完全
兼容，历史密码无需迁移。

bcrypt 只处理前 72 字节：超长明文在这里显式拒绝（hash）/ 判失败（verify），
而不是静默截断让两个不同密码等价，也不会让 bcrypt 5 抛异常打成 500。
"""
import bcrypt

BCRYPT_MAX_BYTES = 72


def _is_too_long(password: str) -> bool:
    return len(password.encode("utf-8")) > BCRYPT_MAX_BYTES


def hash_password(password: str) -> str:
    """生成 bcrypt 哈希；明文超过 72 字节抛 ValueError。"""
    if _is_too_long(password):
        raise ValueError(f"密码不能超过 {BCRYPT_MAX_BYTES} 字节（bcrypt 上限）")
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """校验明文与哈希是否匹配；哈希损坏或明文超长一律返回 False。"""
    if not hashed or _is_too_long(plain):
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        # 库里的哈希不是合法 bcrypt 串（脏数据）时按校验失败处理，避免 500
        return False
