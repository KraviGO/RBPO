from hashlib import sha256


def token_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()
