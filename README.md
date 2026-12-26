# Vido Control API (`vido-api`)

Lightweight **FastAPI + PostgreSQL** backend for **Vido** (`io.github.juniorsir.vido`), built for **one-click Render deployment**.

It replaces constant GitHub polling from every user's phone with a single ETag-cached config endpoint (`GET /api/v1/config`), plus a password-protected **Admin Panel** where you can manage:

- **Cached GitHub Releases** (auto-updated instantly via GitHub Webhook or GitHub Actions)
- **Force-update policy & minimum supported version**
- **Sponsors** (name, tagline, logo/banner URLs, tier, CTA link, show/hide toggle)
- **Social Links** (GitHub, Telegram, Discord, X, YouTube, Instagram, Website, Email)
- **Announcements / Broadcast banners**
- **Feature Flags, Maintenance Mode & Arbitrary Extra JSON** (for future features without redeploying)

---

## Endpoints

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/health` | Public | Render health check |
| `GET` | `/api/v1/config` | Public | Single cached config payload (supports `ETag` / `304 Not Modified`) |
| `GET` | `/api/v1/releases` | Public | Cached latest `app` + `ytdlp` releases |
| `GET` | `/api/v1/sponsors` | Public | Active sponsor cards |
| `GET` | `/api/v1/socials` | Public | Active social links |
| `POST` | `/api/v1/webhooks/github` | `X-Hub-Signature-256` | GitHub Release webhook receiver |
| `POST` | `/api/v1/webhooks/release` | `Authorization: Bearer <CI_WEBHOOK_TOKEN>` | Push release updates from GitHub Actions |
| `GET/POST` | `/admin` | Session cookie | Built-in web Admin Panel |

---

## Deploy to Render (One-Click Blueprint)

1. Go to [Render Dashboard](https://dashboard.render.com/) → **New → Blueprint**.
2. Select **`juniorsir/vido-api`**.
3. Render reads [`render.yaml`](render.yaml) and provisions:
   - Free **Python 3.12 Web Service** (`vido-api`)
   - Free **PostgreSQL Database** (`vido-api-db`)
   - Auto-generated `SESSION_SECRET`, `GITHUB_WEBHOOK_SECRET`, and `CI_WEBHOOK_TOKEN`
4. Enter your desired **`ADMIN_PASSWORD`** when prompted, then click **Apply**.
5. Once live at `https://vido-api.onrender.com`, visit `/admin` to log in and click **Sync Both** to seed your initial Vido & `yt-dlp` release cache!

> **Note on Render Free Postgres:** Render's free PostgreSQL tier expires after 30 days—if you want a permanent zero-cost database long term, point `DATABASE_URL` to a free **Neon** or **Supabase** PostgreSQL database instead.

---

## Connect GitHub Release Webhook (Zero-Polling Updates)

In **`juniorsir/vido` → Settings → Webhooks → Add webhook**:
- **Payload URL:** `https://<your-render-url>/api/v1/webhooks/github`
- **Content type:** `application/json`
- **Secret:** copy `GITHUB_WEBHOOK_SECRET` from Render → Environment
- **Events:** Let me select individual events → check **Releases** only.

Every time you publish a new Vido release, GitHub pushes it instantly to your Render server, and every app client reads the cached metadata from `/api/v1/config` (with `304 Not Modified` when unchanged!).

### Optional: Push from GitHub Actions (`release.yml`)
Add repository secrets `VIDO_API_URL` and `CI_WEBHOOK_TOKEN`, then add a final step in `release.yml`:
```yaml
- name: Notify Vido Control API
  run: |
    curl -fsS -X POST "${{ secrets.VIDO_API_URL }}/api/v1/webhooks/release" \
      -H "Authorization: Bearer ${{ secrets.CI_WEBHOOK_TOKEN }}" \
      -H "Content-Type: application/json" \
      -d '{"kind":"app","sync_from_github":true}'
```

---

## Local Development & Tests

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest -v
ADMIN_PASSWORD=devpass uvicorn app.main:app --reload
```
