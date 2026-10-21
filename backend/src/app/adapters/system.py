import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from uuid import UUID, uuid4

SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAX_MEMORY = 128 * 1024 * 1024
SALT_BYTES = 16
KEY_BYTES = 32
TOKEN_BYTES = 32
HASH_PARTS = 6
SCHEME = "scrypt"


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class SecureIds:
    def new_id(self) -> UUID:
        return uuid4()

    def new_token(self) -> str:
        return secrets.token_urlsafe(TOKEN_BYTES)


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=SCRYPT_MAX_MEMORY,
        dklen=KEY_BYTES,
    )


class ScryptPasswordHasher:
    """Медленный хэш пароля scrypt из стандартной библиотеки (ADR-0014): пароль не хранится."""

    def hash(self, password: str) -> str:
        salt = secrets.token_bytes(SALT_BYTES)
        key = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
        parts = (
            SCHEME,
            str(SCRYPT_N),
            str(SCRYPT_R),
            str(SCRYPT_P),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(key).decode("ascii"),
        )
        return "$".join(parts)

    def verify(self, password: str, hashed: str) -> bool:
        parts = hashed.split("$")
        if len(parts) != HASH_PARTS or parts[0] != SCHEME:
            return False
        try:
            n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
            salt = base64.b64decode(parts[4])
            expected = base64.b64decode(parts[5])
            actual = _scrypt(password, salt, n, r, p)
        except ValueError:
            return False
        return hmac.compare_digest(actual, expected)
