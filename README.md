# tg-downloader

All-in-one self-hosted Telegram bot built with **aiogram 3**, **yt-dlp**, **Munito AI**, **Mem0 + Qdrant**, **SearXNG**, **Microsoft Edge Neural TTS**, a pure-Python **2.5D LivLiv** animated avatar renderer, and an isolated **Python + Sculta 3D** sandbox — tuned to run cleanly on a Raspberry Pi via Docker Compose.

---

## Key Features

### 🤖 AI Assistant, Live Web Research & Music
- **Natural Group Companion**: Tag `@bard_taverna_bot <prompt>` (or reply to any message/media). Speaks the user's language automatically without forced boilerplate.
- **Live Internet & Proactive Verification**:
  - `web_search` & `search_images` via self-hosted **SearXNG** (`safesearch=0`, zero API quotas).
  - `fetch_url` two-tier reader: `curl-cffi` + `trafilatura` Markdown extraction with automatic fallback to `r.jina.ai` for Reddit/SPA pages, SSRF guard, and `<img>` extraction.
  - `attach_image` downloads and sends up to 4 images directly to Telegram; injects `<current_datetime>` so the bot proactively verifies news, releases, prices, and rates.
  - `send_audio` searches and downloads MP3 tracks via `yt-dlp` (with concurrency guard) and delivers playable Telegram audio with artist/title metadata.
- **Multimodal Vision & Visual Memory**:
  - Analyzes **photos**, **GIFs**, **videos**, and **round video notes** (extracts chronological `ffmpeg` storyboard frames into a single vision grid, with thumbnail fallback for >25 MB files).
  - Automatically routes vision requests to vision-capable models and saves concise visual descriptions into long-term memory across sessions.
- **4-Layer Local Memory & Living Style**:
  1. **Short-term history** (`ai_chat_history` in SQLite).
  2. **Mem0 + embedded Qdrant** (`./data/qdrant`, zero extra DB container) — background fact extraction & deduplication split by personal user (`user_id`) and shared group (`chat_id`).
  3. **Hybrid SQLite Archive** (FTS5 BM25 + 384-d embeddings) for explicit lore, member dossiers, and alias merging.
  4. **Living Style Profiler** — observes real chat banter (ignoring bot replies) and periodically updates `<chat_style_profile>` (slang, tone, punctuation, running memes).
- **Dynamic Tool Loop**: Iterates up to **60 rounds** (`MUNITO_MAX_TOOL_ROUNDS`) with a 3-repeat stall guard, adjustable reasoning effort (`low` / `medium` / `high`), `flex`→`standard` automatic fallback, and on-the-fly model switching.

### 🎙 Neural Voice Synthesis & 🎥 2.5D Animated Video Notes
- **Neural TTS (`/voice`, AI tool `send_voice`)**: Powered by `edge-tts` + in-memory `ffmpeg` OGG/Opus transcoding (zero local ML model footprint).
  - Interactive `/voice` carousel with live voice previews (`⬅️ Назад` / `✅ Прийняти` / `Далі ➡️`) across 8 curated voices (Ukrainian Ostap & Polina, Multilingual Neural Andrew/Emma/Brian/Ava/William, and Svetlana).
  - Direct speech mode: `/voice <text>` speaks immediately in the chat's selected default voice.
- **2.5D Animated Video Circles (`/circle`, `/avatar`, AI tool `send_video_note`)**:
  - Pure-Python 30 FPS 384×384 MP4 renderer powered by **LivLiv `.livliv` multi-layer character rigs** (**🤵 Elio** `k02.livliv` & **😈 Lilith** `v05.livliv`) — zero headless browser overhead.
  - Features critically-damped spring-damper physics (head/hair secondary motion), sub-pixel bilinear affine transforms, continuous linear crossfaded 5-viseme lip-sync, eye gaze saccades, smooth 6-frame blinking, and 5 layered expressions (`neutral`, `smile`, `shy`, `angry`, `sad`) auto-detected from text or chosen explicitly (`/circle smile <text>`).

### 🐍 Isolated Python Sandbox & 🧊 Sculta 3D CAD
- Runs in a dedicated hardened container (`python-sandbox`) on an **`internal: true`** Docker network (**no internet, no secrets**, `read_only: true`, `cap_drop: ALL`, `256 MB tmpfs`, `512 MB RAM`).
- **Persistent Per-Chat Sessions**: Files persist across tool calls for **15 minutes** (auto-pruned by TTL, or cleared manually via `reset_sandbox`) so the bot can build complex scripts and 3D models incrementally.
- **`run_python`**: Python 3.13 with `numpy`, `pillow`, `matplotlib`, and the `sculta` CLI. Any new `.png`/`.jpg`/`.gif` saved during execution is automatically sent to Telegram (GIFs play as looping animations).
- **`sculta_spec` & `generate_3d_model`**: Native ~1.7 MB Rust **Sculta** CAD engine (`wrong-nebula/sculta`, formerly Forma) — compiles `.sculta` scripts into `.stl`, `.glb`, `.obj`, `.step`, or `.3mf` files, renders a 4-view studio PNG preview (no GPU required), and generates optional SVG blueprints.

### 🎬 Media Downloader & 2GB Uploads
- **Platforms**: **TikTok** (videos, shortlinks, photo slideshows + audio), **Instagram** (Reels, Posts, Carousels with Netscape cookie auth), **YouTube** (instant Shorts, quality/MP3 picker for videos), and **Pinterest** (images, videos, idea pins, `pin.it` shortlinks).
- **2GB Mode**: Bundled local `telegram-bot-api` server lifts Telegram's 50 MB limit to **2000 MB** when `TELEGRAM_API_ID` & `TELEGRAM_API_HASH` are configured.
- **Fast Cache & Bounded Workers**: Two-tier `file_id` cache (L1 LRU + SQLite WAL) for <200 ms redelivery, singleflight URL deduplication, and asyncio semaphores (`MAX_CONCURRENT_DOWNLOADS=2`, `MAX_CONCURRENT_TRANSCODES=1`) to protect Raspberry Pi resources.

### 📜 Parchment Quote Generator (`/q`)
- Renders 1792×2400 medieval parchment scrolls with dynamic calligraphy, normal-map paper wear, and a **3D molten wax seal** engraved from the author's avatar (or replied photo).
- **Shortcuts & Modifiers**: Backgrounds `d` (Dagger), `b` (Basic), `a` (Arrow), `e` (Ell), `o` (Fired); layout `s` (no seal), `f` (no dropcap), `sf` (plain letter); trailing `-` hides author (e.g., `/qsfd -`).

### 🎲 D&D Dice, 🖼 Inline Search, 🃏 Poker Mini-App & 🎭 Markov Chatterbot
- **Dice (`/roll`, `/dmroll`, inline `@bot 2d6+3`)**: Full tabletop notation (`4d6kh3`, `2d20kl1`, Cyrillic `2д20`/`2к6п3`), natural language triggers, secret DM rolls, and crit badges.
- **Inline Image & GIF Search**: Type `@bot img <query>` or `@bot gif <query>` in any chat to search and send images/GIFs via local SearXNG.
- **Tavern Games (`/games`, `/poker`)**: Built-in Texas Hold'em Poker Telegram Mini-App (`services/games/`, `webapp/poker/`).
- **Markov Chatterbot (`/chatter`)**: Zero-CPU per-chat passive learner with configurable reply/reaction chance and cooldown.

### 🔒 Security
- **Whitelist Middleware**: Drops all messages outside `ALLOWED_CHAT_IDS`.
- **Admin Guards**: `/ai`, `/chatter`, `/prompt`, `/voice` (picker), `/avatar`, and `/memory clear` are restricted to chat admins.
- **SSRF & Sandbox Isolation**: `fetch_url` blocks private/internal IPs & Docker hostnames; `python-sandbox` has zero network egress and zero access to `.env` or `./data`.

---

## Commands Quick Reference

| Command | Description |
|---|---|
| `@bot <prompt>` | Ask AI assistant (text, URLs, photos, GIFs, videos, MP3s, voices, circles, 3D, Python) |
| `/ai` | Interactive AI settings (model, reasoning effort, context size/mode, stats) |
| `/voice` `[text]` | Open interactive voice preview picker, or speak `<text>` immediately |
| `/avatar` | Choose 2.5D character rig (Elio / Lilith) for animated video notes |
| `/circle` `[emotion] <text>` | Render 30 FPS animated 2.5D video circle (`neutral`, `smile`, `shy`, `angry`, `sad`) |
| `/memory [search\|remember\|dossier\|clear]` | Inspect or manage long-term memory and user dossiers |
| `/prompt [set\|reset]` | View, customize, or reset the persistent system prompt |
| `/q` / `/quote` `[text]` | Generate parchment quote scroll (supports `/qd`, `/qs`, `/qf`, `/qsfd -`) |
| `/roll` / `/dmroll` `[expr]` | Public or secret tabletop RPG dice rolls |
| `@bot img\|gif <query>` | Inline image and GIF search via SearXNG |
| `/games` / `/poker` | Launch Tavern Games Hub & Texas Hold'em Poker Mini-App |
| `/chatter` | Configure Markov chatterbot per chat |
| `/help` / `/ping` / `/id` | Manual, latency check, and chat ID lookup |

---

## Project Layout

```text
tg-downloader/
├── bot.py                  # Entry point: services, middleware, routers, polling
├── config.py               # Typed environment config & validation
├── docker-compose.yml      # 4 services: bot, telegram-bot-api, searxng, python-sandbox
├── Dockerfile              # BuildKit-cached bot image (Python 3.13, uv, ffmpeg, nodejs)
├── assets/avatars/livliv/  # LivLiv 2.5D character rigs (k02.livliv Elio, v05.livliv Lilith)
├── prompts/                # Factory system_prompt.txt
├── searxng/                # Local SearXNG settings.yml (JSON enabled, safesearch=0)
├── sandbox/                # Hardened offline Python 3.13 + Rust Sculta 3D microservice
├── handlers/               # aiogram 3 routers (ai, ai_memory, ai_prompt, ai_voice,
│                           # downloader, dice, quote, chatter, games, base)
├── downloader/             # yt-dlp core + platform modules (tiktok, instagram, youtube, pinterest)
├── services/               # ai/{client,storage,tools}, munito, tts, avatar_renderer, livliv_rig,
│                           # mem0_memory, memory, style_profiler, web_tools, sandbox_client,
│                           # cache, worker, dice, chatter, quote_generator, games
├── webapp/poker/           # Texas Hold'em Telegram Mini-App frontend
├── filters/ middlewares/ utils/
└── tests/                  # pytest async test suite (287+ tests)
```

For deeper architecture notes, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Deployment & Local Development

### Docker Compose (Recommended)
```bash
cp .env.example .env
# Fill in BOT_TOKEN, ALLOWED_CHAT_IDS, and optional MUNITO_API_KEY / TELEGRAM_API_*
chmod 600 .env
DOCKER_BUILDKIT=1 docker compose up -d --build
```

### Local Development ([uv](https://github.com/astral-sh/uv))
```bash
uv sync
cp .env.example .env
uv run python bot.py
```

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `BOT_TOKEN` | *required* | Telegram bot token from `@BotFather` |
| `ALLOWED_CHAT_IDS` | *required* | Comma-separated whitelisted user/group IDs |
| `TELEGRAM_API_ID` / `HASH` | — | Enables 2 GB local Telegram Bot API mode |
| `LOCAL_BOT_API_URL` | `http://telegram-bot-api:8081` | Local Bot API server URL |
| `INSTAGRAM_COOKIES` / `COOKIES_FILE` | — | Netscape cookies for authenticated Instagram downloads |
| `MAX_CONCURRENT_DOWNLOADS` / `TRANSCODES` | `2` / `1` | Concurrency caps for Raspberry Pi stability |
| `MUNITO_API_KEY` | — | API key for Munito AI assistant |
| `MUNITO_MODEL` | `deepseek-ai/deepseek-v4.1-flash-1017` | Default LLM/Vision model |
| `MUNITO_BASE_URL` | `https://api.munito.ai/inference/v1` | OpenAI-compatible inference base URL |
| `MUNITO_SERVICE_TIER` | `flex` | Munito service tier (`flex` with automatic `standard` fallback on 503) |
| `MUNITO_SYSTEM_PROMPT` | `prompts/system_prompt.txt` | Optional env override for system prompt |
| `MUNITO_MAX_TOOL_ROUNDS` | `60` | Hard cap on agentic tool-calling rounds (`1–60`) |
| `SEARXNG_URL` | `http://searxng:8080` | Self-hosted SearXNG endpoint |
| `PYTHON_SANDBOX_URL` | `http://python-sandbox:8090` | Isolated Python + Sculta 3D sandbox endpoint |
| `MEM0_ENABLED` / `MEM0_QDRANT_PATH` | `true` / `./data/qdrant` | Local Mem0 + embedded Qdrant storage |

---

## CI/CD & Testing

GitHub Actions runs Ruff linting, formatting checks, and `pytest` (with `ffmpeg`) on every push (`.github/workflows/ci.yml`), and auto-deploys `main` to a self-hosted Raspberry Pi runner via `.github/workflows/deploy.yml` using Docker BuildKit cache mounts and selective `bot`-only rebuilds (~25s code-only deploys).

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

---

## Credits & Attribution

- **Characters: LivLiv (livliv.ai)** — Elio (`k02.livliv`) and Lilith (`v05.livliv`) 2.5D character rigs used under the [LivLiv Featured Characters License 1.1](https://livliv.ai/licenses/samples).
- **Sculta 3D CAD** — [wrong-nebula/sculta](https://github.com/wrong-nebula/sculta) (formerly Forma).
