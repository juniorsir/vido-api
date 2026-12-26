from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test_vido.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("ADMIN_PASSWORD", "super-secret-pass")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-123456")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "test-gh-webhook-secret")
    monkeypatch.setenv("CI_WEBHOOK_TOKEN", "test-ci-bearer-token")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("SEED_DEFAULTS", "true")

    # Reload modules so fresh env vars take effect per test
    for mod in list(sys.modules):
        if mod == "app" or mod.startswith("app."):
            del sys.modules[mod]

    main_mod = importlib.import_module("app.main")
    with TestClient(main_mod.app) as c:
        yield c


def _sign_github(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_health_and_config_etag_304(client: TestClient):
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r1 = client.get("/api/v1/config")
    assert r1.status_code == 200
    etag = r1.headers.get("etag")
    assert etag
    data = r1.json()
    assert data["schema_version"] == 1
    assert len(data["socials"]) == 1
    assert data["socials"][0]["platform"] == "github"

    # Conditional GET returns 304 Not Modified with zero body
    r2 = client.get("/api/v1/config", headers={"If-None-Match": etag})
    assert r2.status_code == 304
    assert r2.content == b""


def test_github_release_webhook_signature_and_cache(client: TestClient):
    payload = {
        "action": "published",
        "repository": {"full_name": "juniorsir/vido"},
        "release": {
            "tag_name": "v1.4.0",
            "name": "Vido v1.4.0",
            "body": "Major update!",
            "draft": False,
            "prerelease": False,
            "html_url": "https://github.com/juniorsir/vido/releases/tag/v1.4.0",
            "published_at": "2026-12-26T00:00:00Z",
            "assets": [
                {
                    "name": "vido-v1.4.0.apk",
                    "size": 111000000,
                    "browser_download_url": "https://github.com/juniorsir/vido/releases/download/v1.4.0/vido-v1.4.0.apk",
                    "digest": "sha256:" + "a" * 64,
                },
                {
                    "name": "SHA256SUMS.txt",
                    "size": 84,
                    "browser_download_url": "https://github.com/juniorsir/vido/releases/download/v1.4.0/SHA256SUMS.txt",
                },
            ],
        },
    }
    body = json.dumps(payload).encode("utf-8")

    # Bad signature rejected
    bad = client.post(
        "/api/v1/webhooks/github",
        content=body,
        headers={"X-GitHub-Event": "release", "X-Hub-Signature-256": "sha256=deadbeef"},
    )
    assert bad.status_code == 401

    # Valid signature updates cache
    good = client.post(
        "/api/v1/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "release",
            "X-Hub-Signature-256": _sign_github(body, "test-gh-webhook-secret"),
        },
    )
    assert good.status_code == 200
    assert good.json() == {"ok": True, "kind": "app", "tag": "v1.4.0"}

    cfg = client.get("/api/v1/config").json()
    assert cfg["app"]["latest_version"] == "v1.4.0"
    assert cfg["app"]["version_name"] == "1.4.0"
    assert cfg["app"]["assets"][0]["sha256"] == "a" * 64
    assert cfg["app"]["checksum_url"].endswith("SHA256SUMS.txt")


def test_ci_bearer_webhook(client: TestClient):
    r_bad = client.post(
        "/api/v1/webhooks/release",
        json={"kind": "ytdlp", "tag_name": "2026.12.25"},
        headers={"Authorization": "Bearer wrong"},
    )
    assert r_bad.status_code == 401

    r_ok = client.post(
        "/api/v1/webhooks/release",
        json={
            "kind": "ytdlp",
            "tag_name": "2026.12.25",
            "html_url": "https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.25",
            "assets": [
                {
                    "name": "yt-dlp",
                    "size": 3000000,
                    "browser_download_url": "https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.25/yt-dlp",
                },
                {
                    "name": "SHA2-256SUMS",
                    "size": 500,
                    "browser_download_url": "https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.25/SHA2-256SUMS",
                },
            ],
        },
        headers={"Authorization": "Bearer test-ci-bearer-token"},
    )
    assert r_ok.status_code == 200
    yt = client.get("/api/v1/config").json()["ytdlp"]
    assert yt["latest_version"] == "2026.12.25"
    assert yt["download_url"].endswith("/yt-dlp")
    assert yt["sha256_url"].endswith("/SHA2-256SUMS")


def test_admin_auth_and_full_crud(client: TestClient):
    # Unauthenticated access redirects to login / blocks POST
    assert client.get("/admin", follow_redirects=False).status_code == 303
    assert client.post("/admin/sponsors", data={"name": "Nope"}).status_code == 401

    # Wrong password rejected
    bad_login = client.post("/admin/login", data={"password": "wrong"}, follow_redirects=False)
    assert bad_login.status_code == 303
    assert "error=" in bad_login.headers["location"]

    # Correct password sets session cookie
    ok_login = client.post("/admin/login", data={"password": "super-secret-pass"}, follow_redirects=False)
    assert ok_login.status_code == 303
    assert ok_login.headers["location"] == "/admin"

    # Dashboard renders cleanly
    dash = client.get("/admin")
    assert dash.status_code == 200
    assert "Vido Control" in dash.text

    # Add sponsor & reject javascript: URLs
    client.post(
        "/admin/sponsors",
        data={
            "name": "Acme Sponsor",
            "tagline": "Fast hosting",
            "cta_label": "Try now",
            "cta_url": "https://acme.example",
            "logo_url": "javascript:alert(1)",
            "tier": "gold",
            "sort_order": "1",
            "is_active": "on",
        },
    )
    sponsors = client.get("/api/v1/sponsors").json()["sponsors"]
    assert len(sponsors) == 1
    assert sponsors[0]["name"] == "Acme Sponsor"
    assert sponsors[0]["logo_url"] == ""  # unsafe scheme stripped
    sponsor_id = sponsors[0]["id"]

    # Hide then delete sponsor
    client.post(f"/admin/sponsors/{sponsor_id}/toggle")
    assert client.get("/api/v1/sponsors").json()["sponsors"] == []
    client.post(f"/admin/sponsors/{sponsor_id}/delete")

    # Add social link
    client.post(
        "/admin/socials",
        data={
            "platform": "telegram",
            "label": "Telegram",
            "url": "https://t.me/vidoapp",
            "handle": "@vidoapp",
            "sort_order": "2",
            "is_active": "on",
        },
    )
    socials = client.get("/api/v1/socials").json()["socials"]
    assert any(s["platform"] == "telegram" and s["handle"] == "@vidoapp" for s in socials)

    # Update announcement & extra JSON & flags
    client.post(
        "/admin/announcement",
        data={
            "announcement_enabled": "on",
            "announcement_id": "v13-launch",
            "announcement_title": "Welcome!",
            "announcement_message": "Sponsors & socials are now live.",
            "announcement_severity": "promo",
            "announcement_cta_label": "GitHub",
            "announcement_cta_url": "https://github.com/juniorsir/vido",
            "announcement_dismissible": "on",
        },
    )
    client.post(
        "/admin/settings",
        data={
            "min_supported_version": "1.2.0",
            "force_app_update": "on",
            "recommended_poll_interval_minutes": "180",
            "sponsor_section_enabled": "on",
            "socials_section_enabled": "on",
            "maintenance_message": "",
            "extra_json": '{"support_email": "hello@example.com"}',
        },
    )

    cfg = client.get("/api/v1/config").json()
    assert cfg["announcement"]["enabled"] is True
    assert cfg["announcement"]["id"] == "v13-launch"
    assert cfg["app"]["min_supported_version"] == "1.2.0"
    assert cfg["app"]["force_update"] is True
    assert cfg["flags"]["recommended_poll_interval_minutes"] == 180
    assert cfg["extra"]["support_email"] == "hello@example.com"
