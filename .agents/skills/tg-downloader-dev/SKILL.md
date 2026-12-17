---
name: tg-downloader-dev
description: >-
  Project-specific architecture, feature playbooks, testing checklists, and
  Raspberry Pi 5 production debugging guide for the tg-downloader (Bard-Bot)
  codebase. Use whenever adding commands/routers, media platform downloaders,
  Munito AI tools, LivLiv voice/video-note features, SQLite WAL services, or
  Tavern Games / Poker Mini-App updates in this repository.
---

# `tg-downloader` Development & Operations Skill

Use this skill alongside root `AGENTS.md` whenever implementing features, refactoring modules, or diagnosing production issues in `tg-downloader`.

For real-world Raspberry Pi 5 production pitfalls and fixes (readonly SQLite in Docker, TikTok TLS/user-ID blocks, Munito 502s, Local Bot API 2 GB mode, self-hosted runner backups), read [references/production-pitfalls.md](./references/production-pitfalls.md).

---

## 1. Playbook: Adding or Modifying a Bot Command / Router

1. **Create or pick a focused router** in `handlers/<domain>.py` (do not bloat `handlers/ai.py` or `handlers/downloader_extras.py`).
2. **Access services** via `from utils.proxy import bot_proxy as bot` (or `ctx: AppContainer` from `dp.workflow_data["ctx"]`) and send replies via `safe_reply` from `utils/responses.py`.
3. **Respect unified chat language**: User-facing strings in Tavern chat handlers must be in **Russian** (escape dynamic values with `html.escape(...)` when `parse_mode="HTML"`). Add convenient RU/UK/EN command aliases in `Command(...)` if appropriate.
4. **Admin-only commands**: Guard destructive or room/config-mutating commands (e.g., `/poker_reset`, `/sub`, `/unsub`, `/cookies`) with `await is_chat_admin(message.bot, chat_id, user_id)` from `filters/admin.py`.
5. **Register the router in `handlers/__init__.py`**:
   - Insert it **BEFORE `ai_router`** in `router.include_routers(...)` (`ai_router` has the catch-all fallback listener and must remain last).
   - Export it in `handlers/__init__.py` `__all__`.
6. **Callback buttons**: Keep `callback_data` strictly `<= 64` UTF-8 bytes (ASCII prefix + short ID/token).
7. **Update `/help` manual**: If the command is user-facing, update `HELP_MANUAL_HTML` in `handlers/base.py`.

---

## 2. Playbook: Adding or Updating Media Downloaders (`yt-dlp`)

1. **Choose the right platform module** under `downloader/platforms/`:
   - Dedicated complex platforms: `youtube.py`, `tiktok.py`, `instagram.py`, `pinterest.py`.
   - Grouped adapters: `social.py` (Twitter/X, Bluesky, Threads, Facebook), `reddit.py`, `music.py` (SoundCloud, Bandcamp), `video_hosts.py` (Imgur, Vimeo), `generic.py` (fallback/Twitch/Streamable/Coub).
   - Shared helpers belong in `downloader/platforms/base.py`; register URL matchers in `downloader/platforms/registry.py`.
2. **Raspberry Pi 5 transcoding rule**:
   - Prefer pre-encoded H.264/AAC formats and lossless remux (`-c copy -movflags +faststart`).
   - Always acquire `bot.worker_limiter` (`MediaWorkerLimiter` in `services/media/worker.py`) around downloads and any FFmpeg transcodes so Pi 5 RAM/CPU never spikes into OOM.
3. **Cookies & anti-bot resilience**:
   - Resolve `data/cookies.txt` exclusively via `resolve_cookies_path()` from `utils/cookies.py`.
   - Keep `deno` (`yt-dlp-ejs`) compatibility for YouTube challenges and `curl_cffi` (`impersonate="chrome"`) fallback for TikTok/Cloudflare TLS blocks.
4. **Cache & extras integration**:
   - Reuse Telegram `file_id` via `MediaCache` (`services/media/cache.py`) and record shares/repost checks via `DownloaderExtrasService` (`services/media/dl_extras.py`).

---

## 3. Playbook: Adding Munito AI Tools, Memory, Sandbox, or Voice/Avatars

1. **Adding an LLM tool**:
   - Define the OpenAI-compatible JSON schema in `services/ai/schemas.py` (`AI_TOOLS`).
   - Implement execution dispatch in `services/ai/tools.py` (and web/sandbox helpers in `services/web_tools.py` or `services/sandbox_client.py`).
   - **Naming note**: The Rust 3D CAD binary in `sandbox/` is named **`sculta`** (renamed from legacy `forma` — never re-add `forma` aliases).
2. **Memory & profiles (`services/memory/`)**:
   - Vector/fact extraction lives in `services/memory/{models,embedder,dossiers,manager,mem0,style_profiler}.py`.
   - Keep `Mem0` background LLM calls batched/throttled so active group chats do not flood the upstream API.
3. **Voice & LivLiv 2.5D video circles (`services/voice/`)**:
   - Edge-TTS synthesis: `services/voice/tts.py`.
   - 2.5D animated circles: `services/voice/livliv_rig.py` + `services/voice/avatar_renderer.py` using rigs in `assets/avatars/livliv/` (`k02.livliv` Elio for male voices, `v05.livliv` Lilith for female voices). Note `AVATARS_ROOT` resolves relative to repository root (`Path(__file__).resolve().parent.parent.parent / "assets" / "avatars"`).

---

## 4. Playbook: Updating Tavern Games & Poker Mini-App

1. **Backend**:
   - Game state & Texas Hold'em engine (including blinds, street check-around rules, per-turn action timers, admin table reset): `services/games/poker.py`.
   - `aiohttp` REST + WebSocket + static server (`:8080` inside container → `127.0.0.1:8088` on host → `https://poker.chipilab.space`): `services/games/server.py`.
   - Adding a new game (e.g., Roulette): mount it as a new route/mode under `services/games/` + `webapp/<game>/` on the **same** `GamesWebServer` and domain — no new BotFather app or domain is required when routing via `?startapp=<game>_chat_<id>` or in-app hub switcher.
2. **Frontend ES Modules (`webapp/poker/`)**:
   - Entry orchestrator: `webapp/poker/app.js` (`<script type="module">`).
   - Focused modules: `webapp/poker/js/{i18n.js,fx.js,timer.js,raise.js}`.
   - Any function referenced in `webapp/poker/index.html` `onclick`/`oninput`/`onchange` **must** be assigned to `window.<fn>` in `app.js`.
   - Keep both `ru` and `en` dictionaries in `webapp/poker/js/i18n.js` synchronized whenever adding UI keys.
3. **4-Place Cache-Busting Checklist (Mandatory on Frontend Edits)**:
   Increment `?v=N` identically in:
   - `webapp/poker/index.html` (`style.css?v=N` and `app.js?v=N`)
   - `webapp/poker/app.js` (`./js/*.js?v=N` imports)
   - `services/games/server.py` (redirect/versioned asset URLs)
   - `handlers/games.py` and `handlers/base.py` (WebApp launch URLs)

---

## 5. Verification & Release Checklist

Run all checks inside the workspace before committing:

```bash
# 1. Validate Mini-App ES module syntax (when webapp/ changed)
node --check webapp/poker/app.js webapp/poker/js/*.js

# 2. Auto-fix & verify Ruff lint + formatting (enforced by .githooks/pre-commit)
.venv/bin/ruff check --fix .
.venv/bin/ruff format .
.venv/bin/ruff check .
.venv/bin/ruff format --check .

# 3. Run full async pytest suite (must stay 100% green; update patch() targets if modules moved!)
.venv/bin/pytest -q
```

When committing:
- Follow `.githooks/commit-msg`: `<type>(<scope>): <subject>` (single scope without commas, `<=72` chars, no trailing dot).
- Remember that `git push origin main` triggers live production deployment on the Raspberry Pi 5 runner.
