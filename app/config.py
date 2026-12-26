from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str
    admin_password: str
    session_secret: str
    github_app_repo: str
    github_ytdlp_repo: str
    github_webhook_secret: str
    ci_webhook_token: str
    github_token: str
    cookie_secure: bool
    seed_defaults: bool
    app_title: str = "Vido Control"


def load_settings() -> Settings:
    raw_db = os.getenv("DATABASE_URL", "").strip()
    if not raw_db:
        raw_db = "sqlite:///./vido_api.db"
    elif raw_db.startswith("postgres://"):
        raw_db = raw_db.replace("postgres://", "postgresql+psycopg://", 1)
    elif raw_db.startswith("postgresql://"):
        raw_db = raw_db.replace("postgresql://", "postgresql+psycopg://", 1)

    return Settings(
        database_url=raw_db,
        admin_password=os.getenv("ADMIN_PASSWORD", "").strip(),
        session_secret=os.getenv("SESSION_SECRET", "").strip() or "dev-insecure-session-secret-change-me",
        github_app_repo=os.getenv("GITHUB_APP_REPO", "juniorsir/vido").strip() or "juniorsir/vido",
        github_ytdlp_repo=os.getenv("GITHUB_YTDLP_REPO", "yt-dlp/yt-dlp").strip() or "yt-dlp/yt-dlp",
        github_webhook_secret=os.getenv("GITHUB_WEBHOOK_SECRET", "").strip(),
        ci_webhook_token=os.getenv("CI_WEBHOOK_TOKEN", "").strip(),
        github_token=os.getenv("GITHUB_TOKEN", "").strip(),
        cookie_secure=_env_bool("COOKIE_SECURE", False),
        seed_defaults=_env_bool("SEED_DEFAULTS", True),
    )


settings = load_settings()
