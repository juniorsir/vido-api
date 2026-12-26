from __future__ import annotations

import json
import re
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models import ReleaseCache, SyncEvent, utcnow

_SHA256_RE = re.compile(r"\b([a-fA-F0-9]{64})\b")


def _normalize_sha256(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.lower().startswith("sha256:"):
        cleaned = cleaned[7:].strip()
    if len(cleaned) == 64 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        return cleaned.lower()
    return None


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Vido-Control-API/1.0",
    }
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    return headers


def parse_github_release_payload(kind: str, repo_slug: str, payload: dict[str, Any]) -> dict[str, Any]:
    tag_name = str(payload.get("tag_name") or "").strip()
    title = str(payload.get("name") or tag_name).strip()
    notes = str(payload.get("body") or "").strip()
    html_url = str(payload.get("html_url") or f"https://github.com/{repo_slug}/releases/tag/{tag_name}").strip()
    published_at = str(payload.get("published_at") or "").strip()
    raw_assets = payload.get("assets") or []

    assets: list[dict[str, Any]] = []
    checksum_url = ""

    for asset in raw_assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        if not name or not url.startswith("https://"):
            continue
        lower = name.lower()

        if kind == "app":
            if lower.endswith(".apk"):
                assets.append(
                    {
                        "name": name,
                        "download_url": url,
                        "size_bytes": int(asset.get("size") or 0),
                        "sha256": _normalize_sha256(asset.get("digest")),
                    }
                )
            elif (
                not checksum_url
                and (lower.endswith(".sha256") or lower.endswith(".sha256sum") or "sha256sums" in lower or "checksum" in lower)
            ):
                checksum_url = url
        else:
            # yt-dlp release assets
            if name == "yt-dlp":
                assets.append(
                    {
                        "name": name,
                        "download_url": url,
                        "size_bytes": int(asset.get("size") or 0),
                        "sha256": _normalize_sha256(asset.get("digest")),
                    }
                )
            elif name == "SHA2-256SUMS":
                checksum_url = url

    # Fallback: try extracting SHA-256 from release notes for single-APK app releases
    if kind == "app" and len(assets) == 1 and not assets[0].get("sha256") and notes:
        match = _SHA256_RE.search(notes)
        if match:
            assets[0]["sha256"] = match.group(1).lower()

    return {
        "kind": kind,
        "repo_slug": repo_slug,
        "tag_name": tag_name,
        "title": title,
        "notes": notes,
        "release_page_url": html_url,
        "checksum_url": checksum_url,
        "assets": assets,
        "published_at": published_at,
    }


def upsert_release_cache(
    db: Session,
    parsed: dict[str, Any],
    *,
    source: str,
) -> ReleaseCache:
    kind = parsed["kind"]
    row = db.get(ReleaseCache, kind)
    if row is None:
        row = ReleaseCache(kind=kind)
        db.add(row)

    row.repo_slug = parsed["repo_slug"]
    row.tag_name = parsed["tag_name"]
    row.title = parsed["title"]
    row.notes = parsed["notes"]
    row.release_page_url = parsed["release_page_url"]
    row.checksum_url = parsed["checksum_url"]
    row.assets_json = json.dumps(parsed["assets"])
    row.published_at = parsed["published_at"]
    row.synced_at = utcnow()
    row.sync_source = source

    db.add(SyncEvent(source=source, summary=f"Synced {kind} release {row.tag_name or '(empty)'} from {row.repo_slug}"))
    db.commit()
    db.refresh(row)
    return row


async def sync_latest_from_github(db: Session, kind: str, *, source: str = "github_api") -> ReleaseCache:
    repo_slug = settings.github_app_repo if kind == "app" else settings.github_ytdlp_repo
    url = f"https://api.github.com/repos/{repo_slug}/releases/latest"
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(url, headers=_github_headers())
        resp.raise_for_status()
        payload = resp.json()
    parsed = parse_github_release_payload(kind, repo_slug, payload)
    return upsert_release_cache(db, parsed, source=source)
