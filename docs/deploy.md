# Deployment Guide

Context Shaper MCP runs as a standalone HTTP server backed by a single SQLite file. It is designed for a **2c4g VPS** or local development.

No authentication is built into v0. For external access, put a reverse proxy (nginx/caddy) in front with TLS and auth.

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `CS_DB_PATH` | `./data/db.sqlite` | Path to the SQLite database file. Parent directories are created automatically if missing. |
| `CS_HMAC_KEY` | `default-dev-key-change-me` | Secret key for HMAC-SHA256 cursor signing. **Must be set in production.** |
| `CS_HMAC_KEY_FILE` | *(none)* | Alternative: path to a file containing the HMAC secret (useful for Docker/systemd secrets). `CS_HMAC_KEY` takes precedence if both are set. |
| `CS_LOG_PATH` | *(none)* | Path to a JSONL access log file. If unset, log entries are written to stderr only. |

**Key resolution order** for cursor HMAC:
1. `CS_HMAC_KEY` environment variable (if non-empty).
2. Contents of file at `CS_HMAC_KEY_FILE` (stripped of whitespace).
3. Built-in dev key `default-dev-key-change-me` (development only -- do not use in production).

---

## Install and Test

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

Expected output: `165 passed`.

---

## Run the Server

```bash
export CS_DB_PATH=./data/db.sqlite
export CS_HMAC_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export CS_LOG_PATH=./data/access.log

python -m context_shaper.server
```

The server listens on `127.0.0.1:8000` and exposes the MCP endpoint at `/mcp`.

To verify it is running:

```bash
curl -s http://127.0.0.1:8000/mcp -X POST \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"test","version":"0.1"}}}'
```

A successful response is an SSE stream containing:

```
event: message
data: {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","capabilities":{...},"serverInfo":{"name":"Context Shaper MCP",...}}}
```

> **Note:** The streamable-http transport requires the `Accept: application/json, text/event-stream` header. Responses are delivered as server-sent events (SSE).

---

## Connect from Claude Code

```bash
claude mcp add --transport http --scope project context-shaper http://127.0.0.1:8000/mcp
```

This registers the server in your project's MCP configuration. Claude Code will discover the 4 tools (`datasets`, `view`, `snapshots`, `export`) automatically.

---

## systemd Unit Example

Create `/etc/systemd/system/context-shaper.service`:

```ini
[Unit]
Description=Context Shaper MCP Server
After=network.target

[Service]
Type=simple
User=mcp
Group=mcp
WorkingDirectory=/opt/context-shaper
ExecStart=/opt/context-shaper/.venv/bin/python -m context_shaper.server

Environment=CS_DB_PATH=/opt/context-shaper/data/db.sqlite
Environment=CS_HMAC_KEY_FILE=/opt/context-shaper/secrets/hmac.key
Environment=CS_LOG_PATH=/opt/context-shaper/logs/access.log

Restart=on-failure
RestartSec=5

# Hardening
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/context-shaper/data /opt/context-shaper/logs

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now context-shaper
sudo journalctl -u context-shaper -f
```

---

## SQLite WAL Notes

The server configures SQLite with:

- **WAL mode** (`PRAGMA journal_mode=WAL`) -- enables concurrent reads during writes.
- **busy_timeout=5000** -- waits up to 5 seconds on lock contention instead of failing immediately.
- **synchronous=NORMAL** -- balances durability with write performance.
- **foreign_keys=ON** -- enforces cascade deletes (datasets -> rows, snapshots -> snapshot_rows).

### WAL files

When the server is running, you will see three files:

```
data/db.sqlite        # Main database
data/db.sqlite-wal    # Write-ahead log
data/db.sqlite-shm    # Shared memory index
```

The `-wal` and `-shm` files are normal. They are checkpointed back into the main file automatically. Do not delete them while the server is running.

### Backup

**Safe backup while the server is running:**

```bash
sqlite3 /opt/context-shaper/data/db.sqlite ".backup /tmp/db-backup.sqlite"
```

This uses SQLite's online backup API and is safe to run at any time. Do **not** copy the `.sqlite` file directly while the server is running -- you may get a corrupt copy if there is an active WAL.

**Cold backup (server stopped):**

```bash
# Stop the server first
sudo systemctl stop context-shaper

# Copy all three files
cp data/db.sqlite data/db.sqlite-wal data/db.sqlite-shm /backup/

# Or just the main file after WAL is checkpointed
sqlite3 data/db.sqlite "PRAGMA wal_checkpoint(TRUNCATE);"
cp data/db.sqlite /backup/
```

### Storage estimates

- Row data is stored compressed (zlib). Typical compression ratio is 2-4x for JSON text.
- Snapshot rows are also stored compressed (full row copies for diff support).
- FTS5 index adds roughly 30-50% overhead on the indexed fields.

For a dataset with 10,000 rows averaging 500 bytes each:
- Raw: ~5 MB
- Compressed rows: ~1.5 MB
- With 2 snapshots: ~4.5 MB
- With FTS on 2 fields: ~6.5 MB

---

## Reverse Proxy (nginx)

For external access, put nginx in front:

```nginx
server {
    listen 443 ssl;
    server_name mcp.example.com;

    ssl_certificate     /etc/letsencrypt/live/mcp.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/mcp.example.com/privkey.pem;

    location /mcp {
        proxy_pass http://127.0.0.1:8000/mcp;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;

        # Required for streamable HTTP transport
        proxy_buffering off;
        proxy_cache off;
    }
}
```

Add HTTP Basic Auth or OAuth2 at the proxy layer as needed. Context Shaper v0 does not implement its own authentication.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `cursor signature mismatch` errors | HMAC key changed between server restarts | Use a persistent `CS_HMAC_KEY` or `CS_HMAC_KEY_FILE` |
| `database is locked` errors | Long-running write blocking reads | Increase `busy_timeout` or reduce ingest chunk size |
| Slow ingest | Large payload or many FTS fields | Reduce `fts_fields` list; use `max_bytes` to limit payload size |
| Missing `-wal` file after restart | SQLite checkpointed on clean shutdown | Normal behavior -- WAL is recreated on next write |
| `ModuleNotFoundError: context_shaper` | Package not installed | Run `pip install -e .` from the project root |
