"""访问密钥的生成和哈希。数据库只存哈希，泄露数据库文件不等于泄露密钥。"""
import hashlib
import secrets


def new_key() -> str:
    return f"mra_{secrets.token_urlsafe(32)}"


def hash_key(key: str) -> str:
    # 密钥是 256 位随机数，无法穷举，不需要像密码那样用很慢的哈希
    return hashlib.sha256(key.encode()).hexdigest()
