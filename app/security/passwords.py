"""
Password hashing and verification utilities.

Teaching note:
- Use Argon2 (argon2-cffi) for password hashing. It's memory-hard and modern.
- Never store plaintext passwords; store only the hash.
"""
from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

_ph = PasswordHasher()


def hash_password(plaintext: str) -> str:
    return _ph.hash(plaintext)


def verify_password(plaintext: str, password_hash: str) -> bool:
    try:
        _ph.verify(password_hash, plaintext)
        return True
    except VerifyMismatchError:
        return False

