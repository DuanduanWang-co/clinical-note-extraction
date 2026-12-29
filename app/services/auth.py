"""Creates and hashes access keys. Only hashes are stored, so a leaked database does not leak keys."""
import hashlib
import secrets


def new_key() -> str:
    return f"mra_{secrets.token_urlsafe(32)}"


def hash_key(key: str) -> str:
    # Keys are 256-bit random values that cannot be guessed, so no slow password hash is needed
    return hashlib.sha256(key.encode()).hexdigest()
