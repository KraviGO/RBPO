import hashlib
import hmac


def sign(secret: bytes, timestamp: str, body: bytes) -> str:
    return hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def verify(secret: bytes, timestamp: str | None, signature: str | None, body: bytes, now_ts: int, tolerance: int) -> str | None:
    if not timestamp or not signature:
        return "signature_missing"
    try:
        sent_at = int(timestamp)
    except ValueError:
        return "timestamp_invalid"
    if abs(now_ts - sent_at) > tolerance:
        return "timestamp_out_of_window"
    if not hmac.compare_digest(sign(secret, timestamp, body), signature):
        return "signature_invalid"
    return None
