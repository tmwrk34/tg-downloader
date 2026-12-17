# tg-downloader

All-in-one self-hosted Telegram bot built with **aiogram 3**, **yt-dlp** (+ **Deno** EJS & **curl_cffi**), **Munito AI** (LLM, Vision, STT), **Mem0 + Qdrant**, **SearXNG**, **Shazam**, **Microsoft Edge Neural TTS**, a pure-Python **2.5D LivLiv** animated avatar renderer, an isolated **Python + Sculta 3D** sandbox, and a **Texas Hold'em Telegram Mini App** — tuned to run cleanly on a Raspberry Pi 5 via Docker Compose.

---

## System Architecture

```mermaid
flowchart TD
    subgraph Clients["Telegram Clients"]
        TG["Telegram Groups & DMs"]
        TWA["Telegram Mini App (Poker WebView)"]
    end

    subgraph Host["Raspberry Pi 5 Host"]
        NGX["Nginx Reverse Proxy\npoker.chipilab.space (TLS / WSS)"]
    end

    subgraph Compose["Docker Compose Stack"]
        subgraph Bot["tg-downloader (Python 3.13, appuser 1000)"]
            DI["AppContainer (container.py)"]
            MW["WhitelistMiddleware\n(Chat Whitelist + Poker DM Deeplink)"]
            RTR["aiogram 3 Routers\n(base, ai*, logs, shazam, stt, downloader*,\nsubscriptions, cookies, games, dice, quote, chatter)"]
            SVC["Domain Service Packages\nservices/{ai, memory, media, voice, quotes, games}"]
            WEB["GamesWebServer (aiohttp :8080)\nREST + WebSockets + Modular Poker Mini App"]
            DI --> MW --> RTR --> SVC
            WEB --> SVC
        end

        TAPI["telegram-bot-api (2GB Local Mode)\nShared bot_api_data volume"]
        SX["SearXNG (:8080)\nSelf-hosted Web & Image Search"]
        SBX["python-sandbox (:8090)\nIsolated internal:true network\nPython 3.13 + Rust Sculta 3D"]
    end

    subgraph Storage["Persistent Storage (./data)"]
        SQL["SQLite WAL Databases\n(cache, dl_extras, memory, chatter, ai)"]
        QD["Embedded Qdrant\n(Mem0 Vector Store)"]
        CK["Netscape cookies.txt\n(Unified per-domain merge)"]
    end

    subgraph External["External APIs & Media Sources"]
        MUN["Munito AI API\n(LLM, Vision, STT, Translation)"]
        EDGE["Microsoft Edge Neural TTS"]
        MEDIA["YouTube, TikTok, Instagram, X,\nReddit, Pinterest, SoundCloud, etc."]
    end

    TG <-->|"Bot API (up to 2GB)"| TAPI <--> Bot
    TWA <-->|"HTTPS / WSS"| NGX -->|"127.0.0.1:8088"| WEB
    SVC <--> SX
    SVC <-->|"No egress / read-only"| SBX
    SVC <--> SQL
    SVC <--> QD
    SVC <--> CK
    SVC <--> MUN
    SVC <--> EDGE
    SVC <--> MEDIA
```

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

### 🎬 Media Downloader, Subscriptions & 2GB Uploads
- **Platforms (16+)**: **TikTok** (videos, shortlinks, photo slideshows + audio, `curl_cffi` Chrome TLS), **Instagram** (Reels, Posts, Carousels, Stories with unified `/cookies` manager), **YouTube** (Shorts, quality/MP3 picker, `/ytclip` time-range clips, `/ytsubs` subtitles, `/ytsummary` AI recap, Deno + `yt-dlp-ejs`), **Pinterest**, **X/Twitter**, **Reddit**, **Threads**, **Bluesky**, **SoundCloud**, **Bandcamp**, **Twitch Clips**, **Streamable**, **Imgur**, **Coub**, **Vimeo**, and **Facebook Reels**.
- **Creator Subscriptions (`/sub`, `/unsub`, `/subs_list`, AI tool `manage_subscriptions`)**: Auto-polls YouTube Atom RSS feeds and TikTok profiles (3-tier fallback: `yt-dlp` → `curl_cffi` HTML/`secUid` → TikWM API). Supports replying `/sub` to any link, short prefixes (`tt @user`, `yt @channel`), or asking `@bot подпишись`.
- **Interactive Media Tools**: Post-download buttons (`🎵 Audio`, `🗜 Compress`, `🔁 GIF`, `📝 Transcript`), repeat-link guard, quiet auto-delete mode (`/dlsettings`), chat download stats (`/dlstats`), and inline `@bot <url>` delivery.
- **2GB Mode & Fast Cache**: Bundled local `telegram-bot-api` server lifts Telegram's 50 MB limit to **2000 MB**; L1 LRU + SQLite WAL `file_id` cache, singleflight deduplication, and Raspberry Pi concurrency caps (`MAX_CONCURRENT_DOWNLOADS=2`, `MAX_CONCURRENT_TRANSCODES=1`).

### 🎵 Shazam & 🎙 Speech-to-Text (`/shazam`, `/stt`)
- **Shazam (`/shazam`, AI tool `identify_music`)**: Identifies music from any replied video, circle, voice, or audio file — or searches by track/lyrics and delivers MP3 audio.
- **Speech-to-Text (`/stt [lang]`)**: Transcribes voice notes, video circles, videos, and audio via Munito STT with optional instant target-language translation (`/stt ua`, `/stt en`, `/stt ru`, etc.).

### 📜 Parchment Quote Generator (`/q`)
- Renders 1792×2400 medieval parchment scrolls with dynamic calligraphy, normal-map paper wear, and a **3D molten wax seal** engraved from the author's avatar (or replied photo).
- **Shortcuts & Modifiers**: Backgrounds `d` (Dagger), `b` (Basic), `a` (Arrow), `e` (Ell), `o` (Fired); layout `s` (no seal), `f` (no dropcap), `sf` (plain letter); trailing `-` hides author (e.g., `/qsfd -`).

### 🎲 D&D Dice, 🖼 Inline Search, 🃏 Poker Mini-App & 🎭 Markov Chatterbot
- **Dice (`/roll`, `/dmroll`, inline `@bot 2d6+3`)**: Full tabletop notation (`4d6kh3`, `2d20kl1`, Cyrillic `2д20`/`2к6п3`), natural language triggers, secret DM rolls, and crit badges.
- **Inline Image & GIF Search**: Type `@bot img <query>` or `@bot gif <query>` in any chat to search and send images/GIFs via local SearXNG.
- **Tavern Games (`/games`, `/poker`, `/poker_reset`)**: Real-time 6-max Texas Hold'em Telegram Mini App (`services/games/`, `webapp/poker/`) with Direct Link group launch, auto-sit, Ready-up system, live per-turn countdown timers, flying chips & card animations, pro raise sheet, and RU/EN language toggle.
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
| `/shazam` `[query]` | Identify song from replied media or search & download MP3 |
| `/stt` `[lang]` | Transcribe replied voice/circle/video/audio (optional target language, e.g. `/stt ua`) |
| `/sub` / `/unsub` / `/subs_list` | Subscribe chat to YouTube/TikTok creators (reply to link or pass handle/URL) |
| `/ytclip` / `/ytsubs` / `/ytsummary` | Download YouTube time-range clip, extract subtitles, or generate AI recap |
| `/dlstats` / `/dlsettings` / `/cookies` | Download statistics, quiet/repeat settings, and unified Netscape cookies manager |
| `/games` / `/poker` / `/poker_reset` | Launch Texas Hold'em Poker Mini App or reset stuck room (admin) |
| `/chatter` | Configure Markov chatterbot per chat |
| `/help` / `/ping` / `/id` | Manual, latency check, and chat ID lookup |

---

## Project Layout

```text
tg-downloader/
├── bot.py                  # Entry point: AppContainer bootstrap, routers, polling
├── container.py            # Typed AppContainer DI wiring & build_container()
├── config.py               # Typed environment config & validation
├── docker-compose.yml      # 4 services: bot, telegram-bot-api, searxng, python-sandbox
├── Dockerfile              # BuildKit-cached bot image (Python 3.13, uv, ffmpeg, nodejs)
├── assets/avatars/livliv/  # LivLiv 2.5D character rigs (k02.livliv Elio, v05.livliv Lilith)
├── prompts/                # Factory system_prompt.txt
├── searxng/                # Local SearXNG settings.yml (JSON enabled, safesearch=0)
├── sandbox/                # Hardened offline Python 3.13 + Rust Sculta 3D microservice
├── handlers/               # Focused aiogram 3 routers (base, quote, dice, games, chatter,
│                           # subscriptions, cookies, downloader_extras, downloader,
│                           # ai_memory, ai_prompt, ai_voice, logs, shazam, stt, ai)
├── downloader/             # yt-dlp core + platforms/ (tiktok, instagram, youtube, pinterest,
│                           # social, reddit, music, video_hosts, generic)
├── services/               # Domain-grouped packages:
│                           #   ai/{client,schemas,storage,tools} • munito_ui, web_tools, sandbox_client
│                           #   memory/{models,embedder,dossiers,manager,mem0,style_profiler}
│                           #   media/{cache,worker,dl_extras,subscriptions,shazam}
│                           #   voice/{tts,avatar_renderer,livliv_rig}
│                           #   quotes/{generator,wax_seal}
│                           #   games/{poker,server}, dice, chatter
├── webapp/poker/           # Texas Hold'em Telegram Mini-App (index.html, style.css,
│                           # app.js + ES modules js/{i18n,fx,timer,raise}.js)
├── filters/ middlewares/ utils/
└── tests/                  # pytest async test suite (339+ tests)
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
| `WEBAPP_PUBLIC_URL` / `WEBAPP_SHORT_NAME` | — | Public HTTPS URL & BotFather Direct Link short name for the Poker Mini App |
| `LOG_CHAT_IDS` / `ALERT_CHAT_ID` | — | Optional per-chat conversation logger & admin alert chat ID |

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
