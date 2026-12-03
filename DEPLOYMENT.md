# Foreclosure Intelligence — Production Deployment & Operations Guide

## 1. Architecture Overview (Single Ubuntu Cloud VM + Docker Compose)

```text
Internet / Client Browser
        │  HTTP(S) :80 / :443
        ▼
┌───────────────────────────────┐
│  frontend (Nginx unprivileged)│  - Serves built React/Vite SPA
│  port 8080 -> host :80        │  - Proxies /api/* -> api:8000
└──────────────┬────────────────┘  - SSE unbuffered (/api/properties/stream)
               │
               ▼
┌───────────────────────────────┐      LISTEN / NOTIFY      ┌──────────────────────────────┐
│  api (Gunicorn + Uvicorn x2)  │◄─────────────────────────►│  postgres (PostgreSQL 16)    │
│  port 8000                    │                           │  volume: postgres_data       │
└──────────────┬────────────────┘                           └──────────────▲───────────────┘
               │                                                           │
               │ Shared persistent volume (documents_data)                 │
               ▼                                                           │
     /app/data/documents ◄─────────────────────────────────────────────────┴──────────────┐
                                                                                          │
┌─────────────────────────────────────────────────────────────────────────────────────────┘
│  worker (`python -m app.worker`)
│  - Runs APScheduler + bounded ThreadPoolExecutor + Poppler/Tesseract OCR
│  - Uses PostgreSQL advisory locks (`pg_try_advisory_lock`) to prevent overlapping jobs
│  - Claims admin-queued ConnectedSource syncs & recovers stale running jobs on restart
└──────────────────────────────────────────────────────────────────────────────────────────
```

One-off **`migrate`** container runs `alembic upgrade head` before `api` and `worker` start.

---

## 2. Deployment Blockers Identified & Resolved

1. **Missing PostgreSQL v3 driver (`psycopg[binary]`)**: `DATABASE_URL` uses `postgresql+psycopg://...`, whereas the old `requirements.txt` only listed `psycopg2-binary`. Updated `requirements.txt` and pinned compatible ranges; dev/test packages moved to `requirements-dev.txt`.
2. **Windows-hardcoded Poppler fallback**: `app/services/pdf.py` previously fell back to `C:\Dev\poppler-26.09.0\Library\bin`. Updated `get_poppler_path()` to detect Linux `pdftoppm` on `PATH` first and install `poppler-utils` + `tesseract-ocr` inside the Docker runtime image.
3. **In-process scheduler & OCR inside FastAPI**: `app/main.py` previously started `APScheduler` inside ASGI `lifespan()`, duplicating jobs under multi-worker Gunicorn and blocking HTTP requests with OCR. Extracted `app/worker.py` into a separate container (`RUN_INPROCESS_SCHEDULER=false` on API).
4. **Overlapping & orphaned jobs**: Added PostgreSQL advisory locks (`pg_try_advisory_lock`), APScheduler `max_instances=1` + `coalesce=True`, and `recover_stale_ingestion_runs()` on worker boot.
5. **Cross-process SSE & cache invalidation**: Added PostgreSQL `LISTEN / NOTIFY` (`PgEventListener` + `broker.publish`) so worker updates immediately trigger API SSE events and cache invalidation without introducing Redis.
6. **Non-authoritative schema creation**: Removed unconditional import-time `Base.metadata.create_all(engine)` from `app/main.py`; `migrate` container (`alembic upgrade head`) is authoritative.
7. **Hardcoded localhost URLs**: Removed hardcoded `127.0.0.1:8000` / `localhost:5173` assumptions across CORS (`CORS_ALLOW_ORIGINS`), embeddings (`OLLAMA_HOST`), and frontend SPA/SSE/document links (`VITE_API_BASE_URL=/api`).
8. **Upload & temp-file safety**: Added streaming upload size enforcement (`MAX_UPLOAD_MB`), `%PDF-` header check, persistent `DOCUMENT_STORAGE_DIR`, and stopped `PNBSourceAdapter` from leaking unmanaged `/tmp` PDFs.
9. **Observability & health checks**: Added `/healthz`, `/readyz`, structured JSON logging (`LOG_FORMAT=json`), `x-request-id` correlation, and sanitized production exception handling (`APP_ENV=production`).

---

## 3. Running Locally with Docker Compose

```bash
# 1. Create environment configuration
cp .env.example .env
# Edit .env and set POSTGRES_PASSWORD, JWT_SECRET_KEY, and GEMINI_API_KEY (or LLM_API_KEY / OLLAMA_HOST)

# 2. Build and start all services (postgres -> migrate -> api & worker -> frontend)
docker compose up -d --build

# 3. Verify health
docker compose ps
curl -fsS http://127.0.0.1/api/healthz
curl -fsS http://127.0.0.1/api/readyz
```

Open `http://localhost` in your browser.

---

## 4. Deploying to an Ubuntu Cloud VM

### 4.1 One-time Ubuntu Server Setup (Ubuntu 22.04 / 24.04 LTS)

```bash
# Install Docker Engine & Docker Compose plugin
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg ufw
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg
echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
  $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
  sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# Allow non-root deployment user to run docker (re-login afterwards)
sudo usermod -aG docker "$USER"

# Configure firewall
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable
```

### 4.2 HTTPS / TLS Termination (Recommended: Host Caddy Reverse Proxy)

Expose the containerized Nginx frontend on loopback only by setting in `.env`:

```env
FRONTEND_BIND_IP=127.0.0.1
HTTP_PORT=8080
CORS_ALLOW_ORIGINS=https://your-domain.example.com
```

Then install Caddy on Ubuntu for automatic Let's Encrypt HTTPS:

```bash
sudo apt-get install -y caddy
sudo tee /etc/caddy/Caddyfile > /dev/null <<'EOF'
your-domain.example.com {
    reverse_proxy 127.0.0.1:8080 {
        flush_interval -1
    }
}
EOF
sudo systemctl reload caddy
```

(`flush_interval -1` guarantees Server-Sent Events stream immediately without buffering.)

### 4.3 Versioned Deployment Workflow

Always deploy tagged releases (never unpinned `latest` alone) so rollbacks are instant and deterministic:

```bash
# On Ubuntu VM inside /opt/foreclosure-intelligence
git fetch --tags origin
export APP_VERSION=v2026.12.03-1   # or git tag / commit SHA
git checkout "${APP_VERSION}"

# Verify .env exists and contains real secrets (never overwrite existing .env)
test -f .env

# Take a pre-deploy backup before running migrations
./scripts/backup_db.sh

# Build versioned images
APP_VERSION="${APP_VERSION}" docker compose build

# Run authoritative Alembic migration first
APP_VERSION="${APP_VERSION}" docker compose run --rm migrate

# Roll API, Worker, and Frontend to the new version
APP_VERSION="${APP_VERSION}" docker compose up -d api worker frontend

# Verify readiness and active migration head
curl -fsS http://127.0.0.1:${HTTP_PORT:-80}/api/readyz
docker compose exec -T api alembic current
```

---

## 5. Rollback Workflow

### Application Code Rollback (Zero Schema Breaking Change)

```bash
export PREV_VERSION=v2026.12.01-1
git checkout "${PREV_VERSION}"
APP_VERSION="${PREV_VERSION}" docker compose up -d --build api worker frontend
curl -fsS http://127.0.0.1:${HTTP_PORT:-80}/api/readyz
```

### Full Rollback When a Migration Must Be Reverted

1. Stop `api` and `worker` before restoring or downgrading:
   ```bash
   docker compose stop api worker
   ```
2. Restore the pre-deploy database dump (recommended over partial `alembic downgrade` when data changed):
   ```bash
   ./scripts/restore_db.sh backups/foreclosure_db_YYYYMMDDTHHMMSSZ.dump --yes
   ```
3. Checkout `${PREV_VERSION}` and bring services back up:
   ```bash
   git checkout "${PREV_VERSION}"
   APP_VERSION="${PREV_VERSION}" docker compose up -d --build api worker frontend
   ```

---

## 6. Database Backups & Cron Automation

```bash
chmod +x scripts/backup_db.sh scripts/restore_db.sh
./scripts/backup_db.sh
```

To run daily encrypted-at-rest local backups at 02:00 UTC via host cron:

```cron
0 2 * * * cd /opt/foreclosure-intelligence && ./scripts/backup_db.sh >> /var/log/foreclosure-backup.log 2>&1
```
