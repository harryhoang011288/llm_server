"""The second sign-in step: a 6-digit code from an authenticator app (RFC 6238), or a recovery code that works once."""
import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import quote

SECONDS = 30
RECOVERY_CODES = 8
ISSUER = "LLM Chat"


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), step.to_bytes(8, "big"), "sha1").digest()
    at = digest[-1] & 15
    return f"{(int.from_bytes(digest[at:at + 4], 'big') & 0x7fffffff) % 10**6:06}"


def matching_step(secret: str, given: str, after: int = 0):
    """The time step of a right code, or None. Clocks may differ by half a minute. A code works once: `after` is the
    step of the last one used."""
    now = int(time.time()) // SECONDS
    given = given.replace(" ", "")
    return next((step for step in (now, now - 1, now + 1)
                 if step > after and hmac.compare_digest(code(secret, step).encode(), given.encode("utf-8", "replace"))), None)


def link(secret: str, username: str) -> str:
    """What the QR code holds."""
    return f"otpauth://totp/{quote(ISSUER)}:{quote(username)}?secret={secret}&issuer={quote(ISSUER)}"


def recovery_codes() -> list:
    """Like k3m9-x7qa. Without letters and digits that look alike."""
    letters = "abcdefghjkmnpqrstuvwxyz23456789"
    return ["-".join("".join(secrets.choice(letters) for _ in range(5)) for _ in range(2)) for _ in range(RECOVERY_CODES)]


def recovery_hash(given: str) -> str:
    """They are random, so a fast hash is enough."""
    return hashlib.sha256("".join(c for c in given.lower() if c.isalnum()).encode("utf-8", "replace")).hexdigest()


def start(secret: str, step: int):
    """What the account keeps, and the recovery codes to show once."""
    codes = recovery_codes()
    return {"secret": secret, "used": step, "recovery": [recovery_hash(c) for c in codes]}, codes


def check(saved: dict, given: str):
    """The account's new state after a right code, or None."""
    step = matching_step(saved["secret"], given, saved["used"])
    if step is not None:
        return {**saved, "used": step}
    spent = recovery_hash(given)
    if spent in saved["recovery"]:
        return {**saved, "recovery": [h for h in saved["recovery"] if h != spent]}
    return None
