# Production Pitfalls & Raspberry Pi 5 Host Reference

Lessons learned from running `tg-downloader` in production on the Raspberry Pi 5 (4 GB RAM, NVMe SSD, Debian 12).

---

## 1. `sqlite3.OperationalError: attempt to write a readonly database`
- **Root Cause**: Inside Docker, `tg-downloader` runs as non-root `appuser` (`UID 1000`). SQLite in WAL mode (`PRAGMA journal_mode=WAL`) requires write access not only to `data/<name>.db`, **but also to the `./data` directory itself** in order to create `-wal` and `-shm` files. If `./data` on the host is owned by `root` or `nobody` (or created by Docker before `mkdir -p data`), opens succeed on existing files or read queries, then crash on the first `INSERT`/`UPDATE`.
- **Prevention**:
  - Always inherit from `SQLiteWALService` (`services/db_base.py`) and use `resolve_db_path(env_var, default_filename, test_marker)`, which actively probes write access on `data/` with a marker file and falls back safely if `data/` is unwritable.
  - In `deploy.yml` / host setup, ensure `data/` is owned/writable by UID `1000`.
  - When archiving `data/` in CI backups (`deploy.yml`), root-owned files created by third-party libraries (e.g., `data/mem0/config.json`) can cause host `tar` `Permission denied` — `deploy.yml` uses `docker run --rm -v "${PWD}/data:/src:ro" ... python:3.13-slim-bookworm tar ...` to snapshot cleanly without `sudo`.

## 2. TikTok TLS Handshake & Profile Subscription Failures
- **Symptom 1**: `[vm.tiktok] Unable to download webpage: [SSL: TLSV1_ALERT_INTERNAL_ERROR]`.
  - **Fix**: TikTok/CDN blocks standard Python/OpenSSL TLS fingerprints. Use `curl_cffi` browser TLS impersonation (`impersonate="chrome"`) and up-to-date `yt-dlp` (maintained nightly in `utils/maintenance.py` / container rebuilds).
- **Symptom 2**: `[tiktok:user] Unable to extract secondary user ID` during `/sub`.
  - **Fix**: `services/media/subscriptions.py` implements multi-step fallbacks (normalizing `@handle`, typo domains, reply-to-link extraction, HTML/JSON profile scraping, `cookies.txt` via `resolve_cookies_path()`, and graceful fallback registration so `/sub` still succeeds even when TikTok blocks anonymous `tiktok:user` listing).

## 3. Munito Upstream `HTTP 502` (`Generation failed before the first token`)
- **Root Cause**: Transient upstream errors from the OpenAI-compatible Munito gateway before streaming/first token generation, especially on tool-call follow-up turns.
- **Prevention**: Preserve exponential backoff retries on `502`/`503`/`504` in `services/ai/client.py` and surface concise, non-crashing error messages to the user.

## 4. Telegram Reply-with-Quote & `/stt` Media Detection
- **Symptom**: Replying `/stt` to a voice message while highlighting/quoting text or forwarding voice-like documents failed media detection.
- **Prevention**: In `handlers/stt.py` (`_has_transcribable_media`), always inspect `voice`, `video_note`, `audio`, `video`, and `document` (`mime_type` starting with `audio/` or `video/`) on `message.reply_to_message`, and support target-language translation arguments (e.g., `/stt ua`, `/stt en`, `/stt ru`).

## 5. WhitelistMiddleware vs. Group Mini-Apps
- **Root Cause**: `WhitelistMiddleware` (`middlewares/whitelist.py`) restricts private DMs to `admin_user_ids` (plus explicit `/start poker_...` deeplinks). Non-whitelisted group members clicking a standard `t.me/<bot>?start=...` button can get blocked in DMs.
- **Fix**: Support Telegram Direct Link Mini-Apps (`https://t.me/<bot>/<WEBAPP_SHORT_NAME>?startapp=chat_<id>`) in `handlers/games.py` so the WebView opens **directly over the group chat** in one tap without entering DMs.

## 6. Local Telegram Bot API (2 GB Mode) & Disk Hygiene
- `telegram-bot-api` (`aiogram/telegram-bot-api:10.5`) shares `bot_api_data:/var/lib/telegram-bot-api` and `bot_downloads:/app/downloads` with `tg-downloader` (`group_add: ["101"]` + `umask 0022` / `chmod g+rX,o+rX` in `docker-compose.yml`).
- `bot.py` connects with `TelegramAPIServer.from_base(config.local_bot_api_url, is_local=False)` and runs `utils/maintenance.py` (`maintenance_loop`) to prune expired `media_cache.db` entries, stale `bot_api_data` files, and poll creator subscriptions.

## 7. Host Reverse Proxy & Ports (Raspberry Pi 5)
- `tg-downloader` binds `127.0.0.1:8088:8080` on the host (`GamesWebServer` + `/api/health` + `/ws/poker`).
- Host Nginx proxies `https://poker.chipilab.space` (reference config in `docs/nginx-poker.chipilab.space.conf`) with WebSocket upgrade headers (`Upgrade`, `Connection "upgrade"`) to `http://127.0.0.1:8088`.
