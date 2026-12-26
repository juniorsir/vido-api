from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AppConfig(Base):
    """Singleton row (id=1) holding dynamic app configuration, announcement & flags."""

    __tablename__ = "app_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    # App update policy
    min_supported_version: Mapped[str] = mapped_column(String(64), default="")
    force_app_update: Mapped[bool] = mapped_column(Boolean, default=False)
    force_ytdlp_update: Mapped[bool] = mapped_column(Boolean, default=False)
    recommended_poll_interval_minutes: Mapped[int] = mapped_column(Integer, default=360)

    # Broadcast announcement banner
    announcement_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    announcement_id: Mapped[str] = mapped_column(String(64), default="welcome-1")
    announcement_title: Mapped[str] = mapped_column(String(160), default="")
    announcement_message: Mapped[str] = mapped_column(Text, default="")
    announcement_severity: Mapped[str] = mapped_column(String(24), default="info")  # info | promo | warning
    announcement_cta_label: Mapped[str] = mapped_column(String(64), default="")
    announcement_cta_url: Mapped[str] = mapped_column(String(512), default="")
    announcement_dismissible: Mapped[bool] = mapped_column(Boolean, default=True)

    # Feature flags / maintenance
    maintenance_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    maintenance_message: Mapped[str] = mapped_column(Text, default="")
    sponsor_section_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    socials_section_enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    # Arbitrary extra JSON object editable from the Admin Panel for future app features
    extra_json: Mapped[str] = mapped_column(Text, default="{}")


class ReleaseCache(Base):
    """Cached latest GitHub release for 'app' or 'ytdlp' so mobile clients never spam GitHub."""

    __tablename__ = "release_cache"

    kind: Mapped[str] = mapped_column(String(32), primary_key=True)  # "app" | "ytdlp"
    repo_slug: Mapped[str] = mapped_column(String(160), default="")
    tag_name: Mapped[str] = mapped_column(String(80), default="")
    title: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    release_page_url: Mapped[str] = mapped_column(String(512), default="")
    checksum_url: Mapped[str] = mapped_column(String(512), default="")
    assets_json: Mapped[str] = mapped_column(Text, default="[]")
    published_at: Mapped[str] = mapped_column(String(64), default="")
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sync_source: Mapped[str] = mapped_column(String(32), default="manual")  # webhook | ci | github_api | manual


class Sponsor(Base):
    __tablename__ = "sponsors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    tagline: Mapped[str] = mapped_column(String(280), default="")
    logo_url: Mapped[str] = mapped_column(String(512), default="")
    banner_url: Mapped[str] = mapped_column(String(512), default="")
    cta_label: Mapped[str] = mapped_column(String(64), default="Learn more")
    cta_url: Mapped[str] = mapped_column(String(512), default="")
    tier: Mapped[str] = mapped_column(String(32), default="partner")  # gold | partner | community
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SocialLink(Base):
    __tablename__ = "social_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(40), default="website")  # github | telegram | discord | x | youtube | instagram | website | email
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    handle: Mapped[str] = mapped_column(String(80), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SyncEvent(Base):
    """Lightweight audit log of webhook/sync/admin update events."""

    __tablename__ = "sync_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    summary: Mapped[str] = mapped_column(String(320), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
