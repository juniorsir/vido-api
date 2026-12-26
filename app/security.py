from __future__ import annotations

import hashlib
import hmac
from urllib.parse import urlparse

from fastapi import Request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import settings

SESSION_COOKIE_NAME = "vido_admin_session"
SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 7  # 7 days


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.session_secret, salt="vido-admin-auth")


def create_session_token() -> str:
    return _serializer().dumps({"role": "admin"})


def is_authenticated(request: Request) -> bool:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return False
    try:
        data = _serializer().loads(token, max_age=SESSION_MAX_AGE_SECONDS)
        return data.get("role") == "admin"
    except (BadSignature, SignatureExpired):
        return False


def verify_admin_password(submitted: str) -> bool:
    if not settings.admin_password:
        return False
    return hmac.compare_digest(submitted.encode("utf-8"), settings.admin_password.encode("utf-8"))


def verify_github_signature(body: bytes, signature_header: str | None) -> bool:
    if not settings.github_webhook_secret or not signature_header:
        return False
    prefix = "sha256="
    if not signature_header.startswith(prefix):
        return False
    expected = prefix + hmac.new(
        settings.github_webhook_secret.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def verify_ci_bearer(auth_header: str | None) -> bool:
    if not settings.ci_webhook_token or not auth_header:
        return False
    prefix = "Bearer "
    if not auth_header.startswith(prefix):
        return False
    token = auth_header[len(prefix):].strip()
    return hmac.compare_digest(token.encode("utf-8"), settings.ci_webhook_token.encode("utf-8"))


def sanitize_url(raw: str | None, *, allow_mailto: bool = False) -> str:
    """Allow only safe HTTP(S) (and optionally mailto:) URLs."""
    value = (raw or "").strip()
    if not value:
        return ""
    parsed = urlparse(value)
    allowed = {"http", "https"} | ({"mailto"} if allow_mailto else set())
    if parsed.scheme.lower() not in allowed:
        return ""
    return value
