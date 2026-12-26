from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import asc, desc, select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import Base, SessionLocal, engine, get_db
from app.github_sync import parse_github_release_payload, sync_latest_from_github, upsert_release_cache
from app.models import AppConfig, ReleaseCache, SocialLink, Sponsor, SyncEvent, utcnow
from app.security import (
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    create_session_token,
    is_authenticated,
    sanitize_url,
    verify_admin_password,
    verify_ci_bearer,
    verify_github_signature,
)

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _iso(dt) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        return dt.isoformat() + "Z"
    return dt.isoformat()


def _get_or_create_config(db: Session) -> AppConfig:
    cfg = db.get(AppConfig, 1)
    if cfg is None:
        cfg = AppConfig(id=1)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def _seed_defaults(db: Session) -> None:
    _get_or_create_config(db)
    if not settings.seed_defaults:
        return
    has_socials = db.scalar(select(SocialLink.id).limit(1)) is not None
    if not has_socials:
        db.add(
            SocialLink(
                platform="github",
                label="GitHub",
                url=f"https://github.com/{settings.github_app_repo}",
                handle=f"@{settings.github_app_repo.split('/')[0]}",
                sort_order=0,
                is_active=True,
            )
        )
        db.commit()


def _serialize_release(row: ReleaseCache | None, kind: str) -> dict[str, Any]:
    if row is None:
        return {
            "latest_version": "",
            "version_name": "",
            "release_title": "",
            "release_notes": "",
            "release_page_url": "",
            "checksum_url": "",
            "assets": [],
            "published_at": "",
            "synced_at": "",
            "sync_source": "",
        }
    try:
        assets = json.loads(row.assets_json or "[]")
        if not isinstance(assets, list):
            assets = []
    except json.JSONDecodeError:
        assets = []

    tag = row.tag_name or ""
    clean_ver = tag.lstrip("vV")
    data: dict[str, Any] = {
        "latest_version": tag,
        "version_name": clean_ver,
        "release_title": row.title or tag,
        "release_notes": row.notes or "",
        "release_page_url": row.release_page_url or "",
        "checksum_url": row.checksum_url or "",
        "assets": assets,
        "published_at": row.published_at or "",
        "synced_at": _iso(row.synced_at),
        "sync_source": row.sync_source or "",
    }
    if kind == "ytdlp":
        first = assets[0] if assets else {}
        data["download_url"] = first.get("download_url", "")
        data["sha256_url"] = row.checksum_url or ""
    return data


def build_public_config(db: Session) -> dict[str, Any]:
    cfg = _get_or_create_config(db)
    app_rel = db.get(ReleaseCache, "app")
    ytdlp_rel = db.get(ReleaseCache, "ytdlp")

    sponsors = db.scalars(
        select(Sponsor)
        .where(Sponsor.is_active.is_(True))
        .order_by(asc(Sponsor.sort_order), asc(Sponsor.id))
    ).all()
    socials = db.scalars(
        select(SocialLink)
        .where(SocialLink.is_active.is_(True))
        .order_by(asc(SocialLink.sort_order), asc(SocialLink.id))
    ).all()

    try:
        extra = json.loads(cfg.extra_json or "{}")
        if not isinstance(extra, dict):
            extra = {}
    except json.JSONDecodeError:
        extra = {}

    app_payload = _serialize_release(app_rel, "app")
    app_payload["min_supported_version"] = cfg.min_supported_version or ""
    app_payload["force_update"] = bool(cfg.force_app_update)

    ytdlp_payload = _serialize_release(ytdlp_rel, "ytdlp")
    ytdlp_payload["force_update"] = bool(cfg.force_ytdlp_update)

    return {
        "schema_version": 1,
        "updated_at": _iso(cfg.updated_at),
        "app": app_payload,
        "ytdlp": ytdlp_payload,
        "announcement": {
            "enabled": bool(cfg.announcement_enabled),
            "id": cfg.announcement_id or "default",
            "title": cfg.announcement_title or "",
            "message": cfg.announcement_message or "",
            "severity": cfg.announcement_severity or "info",
            "cta_label": cfg.announcement_cta_label or "",
            "cta_url": cfg.announcement_cta_url or "",
            "dismissible": bool(cfg.announcement_dismissible),
        },
        "sponsors": [
            {
                "id": s.id,
                "name": s.name,
                "tagline": s.tagline,
                "logo_url": s.logo_url,
                "banner_url": s.banner_url,
                "cta_label": s.cta_label,
                "cta_url": s.cta_url,
                "tier": s.tier,
                "sort_order": s.sort_order,
            }
            for s in sponsors
        ]
        if cfg.sponsor_section_enabled
        else [],
        "socials": [
            {
                "id": soc.id,
                "platform": soc.platform,
                "label": soc.label,
                "url": soc.url,
                "handle": soc.handle,
                "sort_order": soc.sort_order,
            }
            for soc in socials
        ]
        if cfg.socials_section_enabled
        else [],
        "flags": {
            "maintenance_mode": bool(cfg.maintenance_mode),
            "maintenance_message": cfg.maintenance_message or "",
            "sponsor_section_enabled": bool(cfg.sponsor_section_enabled),
            "socials_section_enabled": bool(cfg.socials_section_enabled),
            "recommended_poll_interval_minutes": int(cfg.recommended_poll_interval_minutes or 360),
        },
        "extra": extra,
    }


def _bump_config(db: Session) -> AppConfig:
    cfg = _get_or_create_config(db)
    cfg.updated_at = utcnow()
    db.commit()
    db.refresh(cfg)
    return cfg


def _require_admin(request: Request) -> None:
    if not is_authenticated(request):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin authentication required")


def _redirect_admin(notice: str = "", error: str = "") -> RedirectResponse:
    params = []
    if notice:
        from urllib.parse import quote_plus
        params.append(f"notice={quote_plus(notice)}")
    if error:
        from urllib.parse import quote_plus
        params.append(f"error={quote_plus(error)}")
    suffix = f"?{'&'.join(params)}" if params else ""
    return RedirectResponse(url=f"/admin{suffix}", status_code=status.HTTP_303_SEE_OTHER)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        _seed_defaults(db)
    yield


app = FastAPI(title=settings.app_title, version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

@app.get("/", include_in_schema=False)
def root():
    return {
        "service": "vido-api",
        "status": "ok",
        "config_endpoint": "/api/v1/config",
        "admin_panel": "/admin",
    }


@app.get("/health")
def health(db: Session = Depends(get_db)):
    cfg = _get_or_create_config(db)
    return {
        "status": "ok",
        "updated_at": _iso(cfg.updated_at),
    }


@app.get("/api/v1/config")
def get_config(request: Request, response: Response, db: Session = Depends(get_db)):
    payload = build_public_config(db)
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    etag = f'"{hashlib.sha256(body).hexdigest()[:24]}"'

    headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=300",
    }
    inm = (request.headers.get("if-none-match") or "").strip()
    if inm and inm.removeprefix("W/").strip() == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)


@app.get("/api/v1/releases")
def get_releases(db: Session = Depends(get_db)):
    cfg = build_public_config(db)
    return {
        "updated_at": cfg["updated_at"],
        "app": cfg["app"],
        "ytdlp": cfg["ytdlp"],
    }


@app.get("/api/v1/sponsors")
def get_sponsors(db: Session = Depends(get_db)):
    return {"sponsors": build_public_config(db)["sponsors"]}


@app.get("/api/v1/socials")
def get_socials(db: Session = Depends(get_db)):
    return {"socials": build_public_config(db)["socials"]}


# ---------------------------------------------------------------------------
# Webhooks (GitHub Release Webhook + GitHub Actions CI Push)
# ---------------------------------------------------------------------------

@app.post("/api/v1/webhooks/github")
async def github_webhook(request: Request, db: Session = Depends(get_db)):
    raw_body = await request.body()
    if not verify_github_signature(raw_body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature")

    event = request.headers.get("X-GitHub-Event", "").strip().lower()
    if event == "ping":
        return {"ok": True, "event": "ping"}

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload") from exc

    if event != "release":
        return {"ok": True, "ignored": event}

    action = str(payload.get("action") or "").lower()
    if action not in {"published", "released", "edited"}:
        return {"ok": True, "ignored_action": action}

    release = payload.get("release") or {}
    if release.get("draft") or release.get("prerelease"):
        return {"ok": True, "ignored": "draft_or_prerelease"}

    repo_slug = str((payload.get("repository") or {}).get("full_name") or settings.github_app_repo).strip()
    kind = "ytdlp" if repo_slug.lower() == settings.github_ytdlp_repo.lower() else "app"
    parsed = parse_github_release_payload(kind, repo_slug, release)
    row = upsert_release_cache(db, parsed, source="webhook")
    _bump_config(db)
    return {"ok": True, "kind": kind, "tag": row.tag_name}


@app.post("/api/v1/webhooks/release")
async def ci_release_webhook(request: Request, db: Session = Depends(get_db)):
    if not verify_ci_bearer(request.headers.get("Authorization")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bearer token")

    payload = await request.json()
    kind = str(payload.get("kind") or "app").strip().lower()
    if kind not in {"app", "ytdlp"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="kind must be 'app' or 'ytdlp'")

    if payload.get("sync_from_github"):
        try:
            row = await sync_latest_from_github(db, kind, source="ci")
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"GitHub API sync failed: {exc}",
            ) from exc
        _bump_config(db)
        return {"ok": True, "kind": kind, "tag": row.tag_name}

    repo_slug = str(payload.get("repo_slug") or (settings.github_app_repo if kind == "app" else settings.github_ytdlp_repo))
    parsed = parse_github_release_payload(kind, repo_slug, payload)
    row = upsert_release_cache(db, parsed, source="ci")
    _bump_config(db)
    return {"ok": True, "kind": kind, "tag": row.tag_name}


# ---------------------------------------------------------------------------
# Admin Panel (HTML + Form Actions)
# ---------------------------------------------------------------------------

@app.get("/admin/login", response_class=HTMLResponse)
def admin_login_page(request: Request):
    if is_authenticated(request):
        return RedirectResponse(url="/admin", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "error": request.query_params.get("error", ""),
            "password_configured": bool(settings.admin_password),
        },
    )


@app.post("/admin/login")
def admin_login_submit(password: str = Form("")):
    if not settings.admin_password:
        return RedirectResponse(
            url="/admin/login?error=ADMIN_PASSWORD+is+not+set+in+environment+variables",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    if not verify_admin_password(password):
        return RedirectResponse(
            url="/admin/login?error=Invalid+password",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    resp = RedirectResponse(url="/admin", status_code=status.HTTP_303_SEE_OTHER)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=create_session_token(),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    return resp


@app.post("/admin/logout")
def admin_logout():
    resp = RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    resp.delete_cookie(SESSION_COOKIE_NAME)
    return resp


@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard(request: Request, db: Session = Depends(get_db)):
    if not is_authenticated(request):
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)

    cfg = _get_or_create_config(db)
    sponsors = db.scalars(select(Sponsor).order_by(asc(Sponsor.sort_order), asc(Sponsor.id))).all()
    socials = db.scalars(select(SocialLink).order_by(asc(SocialLink.sort_order), asc(SocialLink.id))).all()
    events = db.scalars(select(SyncEvent).order_by(desc(SyncEvent.id)).limit(15)).all()
    app_rel = db.get(ReleaseCache, "app")
    ytdlp_rel = db.get(ReleaseCache, "ytdlp")
    preview = json.dumps(build_public_config(db), indent=2)

    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "cfg": cfg,
            "sponsors": sponsors,
            "socials": socials,
            "events": events,
            "app_rel": _serialize_release(app_rel, "app") if app_rel else None,
            "ytdlp_rel": _serialize_release(ytdlp_rel, "ytdlp") if ytdlp_rel else None,
            "app_repo": settings.github_app_repo,
            "ytdlp_repo": settings.github_ytdlp_repo,
            "preview_json": preview,
            "webhook_secret_set": bool(settings.github_webhook_secret),
            "ci_token_set": bool(settings.ci_webhook_token),
            "db_backend": "PostgreSQL" if settings.database_url.startswith("postgresql") else "SQLite (local)",
            "notice": request.query_params.get("notice", ""),
            "error": request.query_params.get("error", ""),
        },
    )


@app.post("/admin/releases/sync")
async def admin_sync_release(request: Request, kind: str = Form("all"), db: Session = Depends(get_db)):
    _require_admin(request)
    targets = ["app", "ytdlp"] if kind == "all" else [kind]
    synced = []
    errors = []
    for t in targets:
        if t not in {"app", "ytdlp"}:
            continue
        try:
            row = await sync_latest_from_github(db, t, source="manual")
            synced.append(f"{t}: {row.tag_name}")
        except Exception as exc:
            errors.append(f"{t}: {exc}")
    if synced:
        _bump_config(db)
    if errors:
        return _redirect_admin(notice=", ".join(synced), error=" | ".join(errors))
    return _redirect_admin(notice=f"Synced {', '.join(synced)}")


@app.post("/admin/settings")
def admin_update_settings(
    request: Request,
    min_supported_version: str = Form(""),
    force_app_update: str | None = Form(None),
    force_ytdlp_update: str | None = Form(None),
    recommended_poll_interval_minutes: int = Form(360),
    sponsor_section_enabled: str | None = Form(None),
    socials_section_enabled: str | None = Form(None),
    maintenance_mode: str | None = Form(None),
    maintenance_message: str = Form(""),
    extra_json: str = Form("{}"),
    db: Session = Depends(get_db),
):
    _require_admin(request)
    try:
        parsed_extra = json.loads(extra_json.strip() or "{}")
        if not isinstance(parsed_extra, dict):
            return _redirect_admin(error="Extra JSON must be a JSON object ({ ... }).")
    except json.JSONDecodeError as exc:
        return _redirect_admin(error=f"Invalid Extra JSON: {exc.msg}")

    cfg = _get_or_create_config(db)
    cfg.min_supported_version = min_supported_version.strip()
    cfg.force_app_update = force_app_update == "on"
    cfg.force_ytdlp_update = force_ytdlp_update == "on"
    cfg.recommended_poll_interval_minutes = max(15, min(10080, int(recommended_poll_interval_minutes)))
    cfg.sponsor_section_enabled = sponsor_section_enabled == "on"
    cfg.socials_section_enabled = socials_section_enabled == "on"
    cfg.maintenance_mode = maintenance_mode == "on"
    cfg.maintenance_message = maintenance_message.strip()
    cfg.extra_json = json.dumps(parsed_extra, indent=2)
    cfg.updated_at = utcnow()
    db.add(SyncEvent(source="admin", summary="Updated policy, feature flags & extra JSON"))
    db.commit()
    return _redirect_admin(notice="Settings saved.")


@app.post("/admin/announcement")
def admin_update_announcement(
    request: Request,
    announcement_enabled: str | None = Form(None),
    announcement_id: str = Form("welcome-1"),
    announcement_title: str = Form(""),
    announcement_message: str = Form(""),
    announcement_severity: str = Form("info"),
    announcement_cta_label: str = Form(""),
    announcement_cta_url: str = Form(""),
    announcement_dismissible: str | None = Form(None),
    db: Session = Depends(get_db),
):
    _require_admin(request)
    sev = announcement_severity.strip().lower()
    if sev not in {"info", "promo", "warning"}:
        sev = "info"
    cfg = _get_or_create_config(db)
    cfg.announcement_enabled = announcement_enabled == "on"
    cfg.announcement_id = announcement_id.strip() or "default"
    cfg.announcement_title = announcement_title.strip()
    cfg.announcement_message = announcement_message.strip()
    cfg.announcement_severity = sev
    cfg.announcement_cta_label = announcement_cta_label.strip()
    cfg.announcement_cta_url = sanitize_url(announcement_cta_url)
    cfg.announcement_dismissible = announcement_dismissible == "on"
    cfg.updated_at = utcnow()
    db.add(SyncEvent(source="admin", summary=f"Updated announcement '{cfg.announcement_id}' (enabled={cfg.announcement_enabled})"))
    db.commit()
    return _redirect_admin(notice="Announcement updated.")


@app.post("/admin/sponsors")
def admin_add_sponsor(
    request: Request,
    name: str = Form(...),
    tagline: str = Form(""),
    logo_url: str = Form(""),
    banner_url: str = Form(""),
    cta_label: str = Form("Learn more"),
    cta_url: str = Form(""),
    tier: str = Form("partner"),
    sort_order: int = Form(0),
    is_active: str | None = Form(None),
    db: Session = Depends(get_db),
):
    _require_admin(request)
    clean_name = name.strip()
    if not clean_name:
        return _redirect_admin(error="Sponsor name is required.")
    db.add(
        Sponsor(
            name=clean_name,
            tagline=tagline.strip(),
            logo_url=sanitize_url(logo_url),
            banner_url=sanitize_url(banner_url),
            cta_label=cta_label.strip() or "Learn more",
            cta_url=sanitize_url(cta_url),
            tier=tier.strip().lower() if tier.strip().lower() in {"gold", "partner", "community"} else "partner",
            sort_order=int(sort_order),
            is_active=is_active == "on",
        )
    )
    db.add(SyncEvent(source="admin", summary=f"Added sponsor '{clean_name}'"))
    _bump_config(db)
    return _redirect_admin(notice=f"Added sponsor '{clean_name}'.")


@app.post("/admin/sponsors/{sponsor_id}/toggle")
def admin_toggle_sponsor(request: Request, sponsor_id: int, db: Session = Depends(get_db)):
    _require_admin(request)
    sponsor = db.get(Sponsor, sponsor_id)
    if not sponsor:
        return _redirect_admin(error="Sponsor not found.")
    sponsor.is_active = not sponsor.is_active
    db.add(SyncEvent(source="admin", summary=f"Toggled sponsor '{sponsor.name}' -> {'active' if sponsor.is_active else 'hidden'}"))
    _bump_config(db)
    return _redirect_admin(notice=f"Updated sponsor '{sponsor.name}'.")


@app.post("/admin/sponsors/{sponsor_id}/delete")
def admin_delete_sponsor(request: Request, sponsor_id: int, db: Session = Depends(get_db)):
    _require_admin(request)
    sponsor = db.get(Sponsor, sponsor_id)
    if sponsor:
        name = sponsor.name
        db.delete(sponsor)
        db.add(SyncEvent(source="admin", summary=f"Deleted sponsor '{name}'"))
        _bump_config(db)
    return _redirect_admin(notice="Sponsor removed.")


@app.post("/admin/socials")
def admin_add_social(
    request: Request,
    platform: str = Form("website"),
    label: str = Form(...),
    url: str = Form(...),
    handle: str = Form(""),
    sort_order: int = Form(0),
    is_active: str | None = Form(None),
    db: Session = Depends(get_db),
):
    _require_admin(request)
    clean_label = label.strip()
    clean_url = sanitize_url(url, allow_mailto=True)
    if not clean_label or not clean_url:
        return _redirect_admin(error="Valid label and HTTP(S)/mailto URL are required.")
    db.add(
        SocialLink(
            platform=platform.strip().lower() or "website",
            label=clean_label,
            url=clean_url,
            handle=handle.strip(),
            sort_order=int(sort_order),
            is_active=is_active == "on",
        )
    )
    db.add(SyncEvent(source="admin", summary=f"Added social link '{clean_label}'"))
    _bump_config(db)
    return _redirect_admin(notice=f"Added social '{clean_label}'.")


@app.post("/admin/socials/{social_id}/toggle")
def admin_toggle_social(request: Request, social_id: int, db: Session = Depends(get_db)):
    _require_admin(request)
    social = db.get(SocialLink, social_id)
    if not social:
        return _redirect_admin(error="Social link not found.")
    social.is_active = not social.is_active
    db.add(SyncEvent(source="admin", summary=f"Toggled social '{social.label}' -> {'active' if social.is_active else 'hidden'}"))
    _bump_config(db)
    return _redirect_admin(notice=f"Updated social '{social.label}'.")


@app.post("/admin/socials/{social_id}/delete")
def admin_delete_social(request: Request, social_id: int, db: Session = Depends(get_db)):
    _require_admin(request)
    social = db.get(SocialLink, social_id)
    if social:
        label = social.label
        db.delete(social)
        db.add(SyncEvent(source="admin", summary=f"Deleted social '{label}'"))
        _bump_config(db)
    return _redirect_admin(notice="Social link removed.")
