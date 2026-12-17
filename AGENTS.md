# AGENTS.md — `tg-downloader` ("Bard-Bot") Engineering Rules

Project-wide rules and architectural invariants for AI coding agents working in `tg-downloader`. For step-by-step feature playbooks and Raspberry Pi 5 troubleshooting, activate the workspace skill `.agents/skills/tg-downloader-dev/SKILL.md`.

---

## 1. Target Hardware & Resource Constraints (Raspberry Pi 5, 4 GB RAM)
- **Host environment**: Raspberry Pi 5 (`aarch64`, 4× Cortex-A76, 4 GB RAM, NVMe SSD, Debian 12) sharing RAM with ~13 other containers (Pi-hole, WireGuard, Jellyfin, Servarr stack, ForgeMini).
- **No hardware H.264/H.265 encoder on Pi 5**: Always prefer compatible H.264/AAC streams from `yt-dlp` and lossless remuxing (`ffmpeg -c copy -movflags +faststart`). Restrict software `libx264` encoding to short clips, video notes (`<=60s`), or explicit compression actions serialized via `MediaWorkerLimiter` (`max_concurrent_transcodes=1`).
- **Lean runtime**: Do not add heavyweight persistent daemons (PostgreSQL, Redis, Celery, local PyTorch/LLM servers). Subprocesses (`yt-dlp`, `ffmpeg`, `deno`) must run on demand and exit immediately.
- **Avoid unnecessary `sandbox/` edits**: Modifying `sandbox/` triggers a multi-minute Rust `sculta` compilation on the Pi 5 self-hosted runner during deploy.

## 2. Architecture & Module Boundaries
- **DI & Backwards Compatibility**:
  - Core services are wired in `container.py` (`AppContainer`, `build_container(config)`) and injected into `dp.workflow_data["ctx"]`.
  - `bot.py` re-exports service bindings (`downloader_core`, `platform_registry`, `media_cache`, `dl_extras`, `chatter_service`, `chat_logger`, `munito_service`, `worker_limiter`, `games_web_server`) for `from utils.proxy import bot_proxy as bot` and test `patch("bot.<attr>")` compatibility. Preserve `bot.__all__` when refactoring.
- **Domain Packages (No God-Files — keep modules focused and <500 LOC)**:
  - `handlers/` — thin `aiogram 3` routers (`base`, `quote`, `dice`, `games`, `chatter`, `subscriptions`, `cookies`, `downloader_extras`, `downloader`, `ai_memory`, `ai_prompt`, `ai_voice`, `logs`, `shazam`, `stt`, `ai`).
  - `downloader/` — `core.py` + `platforms/{base,registry,tiktok,instagram,youtube,pinterest,social,reddit,music,video_hosts,generic}.py`.
  - `services/ai/` (`client`, `schemas`, `storage`, `tools`) + `munito.py`, `munito_ui.py`, `web_tools.py`, `sandbox_client.py`.
  - `services/memory/` (`models`, `embedder`, `dossiers`, `manager`, `mem0`, `style_profiler`).
  - `services/media/` (`cache`, `worker`, `dl_extras`, `subscriptions`, `shazam`).
  - `services/voice/` (`tts`, `avatar_renderer`, `livliv_rig` using `assets/avatars/livliv/{k02,v05}.livliv`).
  - `services/quotes/` (`generator`, `wax_seal`) and `services/games/` (`poker`, `server`).
- **Router Order Invariant (`handlers/__init__.py`)**:
  - `ai_router` **MUST always be registered LAST** in `main_router.include_routers(...)`. It contains the catch-all message/mention/chatter listener (`chatter_message_listener`) that will swallow commands registered after it.

## 3. SQLite WAL, Cookies & Docker Permissions
- **SQLite services**: Must inherit from `SQLiteWALService` (`services/db_base.py`), resolve paths via `resolve_db_path(env_var, filename, marker)`, guard connection ops with `with self._lock:`, and wrap sync DB calls in `await asyncio.to_thread(...)`.
- **Prevent `readonly database` errors**: In WAL mode, SQLite creates `-wal` and `-shm` files alongside the `.db` file. Inside Docker, the bot runs as `appuser` (`UID 1000`); `./data` on the host (and any mounted DB parent directory) must be writable by `UID 1000`.
- **Cookies API**: Always use `resolve_cookies_path()`, `save_cookies_text()`, `get_cookies_stats()`, and `clear_cookies_file()` from `utils/cookies.py` (never invent non-existent helpers).

## 4. Localization, Telegram UX & Mini-Apps
- **Language conventions**:
  - **Bot replies in Tavern chats**: Unified **Russian** (keep bilingual RU/UK/EN command aliases such as `/stt`, `/текст`, `/sub`, `/подписаться`, `/підписатись` where applicable).
  - **Mini-Apps (`webapp/poker/js/i18n.js`)**: **RU / EN** toggle.
  - **Repository docs (`README.md`, `docs/*.md`)**: **English**.
- **Whitelist & Direct Link Mini-Apps**: `WhitelistMiddleware` (`middlewares/whitelist.py`) blocks non-admin DMs except `/start poker_...` deeplinks. Group Mini-App buttons should prefer Direct Link format (`https://t.me/<bot>/<short_name>?startapp=chat_<id>`) when `WEBAPP_SHORT_NAME` is configured.
- **Telegram limits & quirks**:
  - `callback_data` max size is **64 bytes** UTF-8 (Cyrillic = 2 bytes/char) — use short ASCII keys.
  - Replies with partial quotes still attach the target message on `message.reply_to_message`; check `voice`, `video_note`, `audio`, `video`, and audio/video `document` MIME types.
- **Poker Mini-App ES Modules & Cache Busting**:
  - `webapp/poker/index.html` loads `app.js` as `<script type="module">` and uses inline `onclick`/`oninput`/`onchange` attributes; every inline handler must be attached to `window` in `app.js`.
  - Whenever `webapp/poker/` assets change, **bump `?v=N` in all 4 places**: `webapp/poker/index.html`, `webapp/poker/app.js` (`./js/*.js?v=N`), `services/games/server.py`, and `handlers/{games,base}.py`.

## 5. Verification, Git Hooks & Auto-Deploy Discipline
- **Tooling**: Use the project virtualenv (`uv` / Python 3.13) — never global `pip`.
- **Mandatory pre-commit checks**:
  1. If JS changed: `node --check webapp/poker/app.js webapp/poker/js/*.js`
  2. Lint & format: `.venv/bin/ruff check . && .venv/bin/ruff format --check .`
  3. Full test suite: `.venv/bin/pytest -q`
- **Git hooks (`.githooks/`)**:
  - `commit-msg` enforces `^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)(\([a-zA-Z0-9_-]+\))?: .{1,72}$` — single scope token (no commas/slashes), `<=72` chars subject, **no trailing period**.
  - `pre-push` enforces `<type>/([0-9]+-)?[a-z0-9._-]+` for non-`main` branches.
- **Push = Production Deploy**: Pushing to `origin main` triggers `.github/workflows/deploy.yml` on the live Raspberry Pi 5 self-hosted runner. Never push unverified code to `main`.
