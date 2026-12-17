from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
from aiogram import Bot
from aiogram.types import Message, PhotoSize
from PIL import Image, ImageDraw, ImageOps

logger = logging.getLogger(__name__)

MAX_VISION_VIDEO_BYTES = 25 * 1024 * 1024
MAX_VISION_AUDIO_BYTES = 20 * 1024 * 1024


def select_optimal_photo(photos: list[PhotoSize]) -> PhotoSize:
    """
    Select the optimal PhotoSize for vision LLM inference.
    Prefers standard dimensions (<= 1280px) to prevent multi-megabyte payloads
    and long inference timeouts on mobile/broadband connections.
    """
    if not photos:
        raise ValueError("Photo list is empty")
    if len(photos) <= 2:
        return photos[-1]
    suitable = [p for p in photos if max(getattr(p, "width", 0), getattr(p, "height", 0)) <= 1280]
    if suitable:
        return max(suitable, key=lambda p: max(getattr(p, "width", 0), getattr(p, "height", 0)))
    return photos[-2]


def _resolve_local_bot_api_url() -> str | None:
    """Resolve LOCAL_BOT_API_URL from bot config (__main__ or bot module) or environment."""
    for mod_name in ("bot", "__main__"):
        mod = sys.modules.get(mod_name)
        cfg = getattr(mod, "config", None) if mod else None
        url = getattr(cfg, "local_bot_api_url", None) if cfg else None
        if isinstance(url, str) and url.strip():
            return url.strip()
    env_url = os.getenv("LOCAL_BOT_API_URL", "").strip()
    return env_url or None


def _extract_relative_bot_api_path(file_path: str, token: str) -> str:
    """Strip local Bot API directory prefix (e.g. /var/lib/telegram-bot-api/<token>/) to get relative path."""
    token_marker = f"{token}/"
    if token and token_marker in file_path:
        return file_path.split(token_marker, 1)[1].lstrip("/")
    rel_path = file_path.lstrip("/")
    for marker in (
        "photos/",
        "documents/",
        "video/",
        "videos/",
        "animations/",
        "voice/",
        "video_notes/",
        "music/",
        "audio/",
    ):
        if marker in rel_path:
            return rel_path[rel_path.index(marker) :]
    return rel_path


async def download_telegram_file_id(active_bot: Bot, file_id: str) -> bytes | None:
    """Download any Telegram file bytes safely by file_id, supporting direct local filesystem access and HTTP fallback."""
    try:
        file_info = await active_bot.get_file(file_id)
        if not file_info.file_path:
            return None

        # 1. Direct local file check (e.g. shared volume with local telegram-bot-api)
        try:
            local_candidate = Path(file_info.file_path)
            if local_candidate.is_file():
                return local_candidate.read_bytes()
        except (PermissionError, OSError) as perm_err:
            logger.warning("Direct local file read failed due to permissions/OS: %s", perm_err)

        # 2. Try standard aiogram download
        try:
            file_io = await active_bot.download(file_info)
            if file_io:
                return file_io.getvalue() if hasattr(file_io, "getvalue") else file_io.read()
        except Exception as dl_err:
            logger.debug("Standard bot.download failed: %s", dl_err)

        # 3. If running with local_bot_api, extract relative path from absolute path
        local_url = _resolve_local_bot_api_url()
        if local_url:
            rel_path = _extract_relative_bot_api_path(file_info.file_path, active_bot.token)
            download_url = f"{local_url.rstrip('/')}/file/bot{active_bot.token}/{rel_path}"
            async with aiohttp.ClientSession() as session:
                async with session.get(download_url) as resp:
                    if resp.status == 200:
                        return await resp.read()
                    logger.warning(
                        "Local bot API file fetch returned %s for %s", resp.status, download_url
                    )
    except Exception as e:
        logger.warning("Failed to download file_id %s: %s", file_id, e)
    return None


async def download_telegram_photo(active_bot: Bot, photo: PhotoSize) -> bytes | None:
    """Download photo bytes safely, supporting direct local filesystem access and HTTP fallback."""
    return await download_telegram_file_id(active_bot, photo.file_id)


async def download_telegram_file_to_path(
    active_bot: Bot,
    file_id: str,
    dest: Path,
) -> bool:
    """
    Download a Telegram file by `file_id` directly to `dest`.
    Supports local Telegram Bot API shared volume (`/var/lib/telegram-bot-api/...`) via
    zero-RAM `shutil.copy2`, falling back to `bot.download()` and relative-path HTTP fetch.
    """
    file_info = await active_bot.get_file(file_id)
    if not file_info.file_path:
        return False

    # 1. Direct local filesystem copy (local telegram-bot-api shared volume)
    try:
        local_candidate = Path(file_info.file_path)
        if local_candidate.is_file():
            await asyncio.to_thread(shutil.copy2, local_candidate, dest)
            return dest.is_file() and dest.stat().st_size > 0
    except (PermissionError, OSError) as exc:
        logger.debug("Direct local file copy failed for %s: %s", file_info.file_path, exc)

    # 2. Standard aiogram download (works with cloud Telegram Bot API)
    try:
        await active_bot.download(file_info, destination=dest)
        if dest.is_file() and dest.stat().st_size > 0:
            return True
    except Exception as dl_err:
        logger.debug("Standard bot.download to path failed: %s", dl_err)

    # 3. Local Bot API HTTP fallback using relative path
    local_url = _resolve_local_bot_api_url()
    if local_url:
        rel_path = _extract_relative_bot_api_path(file_info.file_path, active_bot.token)
        download_url = f"{local_url.rstrip('/')}/file/bot{active_bot.token}/{rel_path}"
        async with aiohttp.ClientSession() as session:
            async with session.get(download_url) as resp:
                if resp.status == 200:
                    data = await resp.read()
                    if data:
                        await asyncio.to_thread(dest.write_bytes, data)
                        return True
    return False


def _format_timestamp(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    mins, secs = divmod(total, 60)
    return f"{mins}:{secs:02d}"


def _stitch_frames_grid(
    frames: list[Image.Image],
    tile_width: int = 400,
    timestamps: list[float] | None = None,
) -> bytes | None:
    """Stitch 1-12 PIL frames into a clean chronological JPEG storyboard grid with optional timestamps."""
    if not frames:
        return None
    if len(frames) == 1:
        img = frames[0].convert("RGB")
        img.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return buf.getvalue()

    n = len(frames)
    if n <= 4:
        cols = 2
    elif n <= 9:
        cols = 3
    else:
        cols = 4
    rows = (n + cols - 1) // cols

    # Normalize all tiles to the same aspect ratio based on first frame
    w0, h0 = frames[0].size
    tile_h = max(120, min(520, int(tile_width * (h0 / max(w0, 1)))))
    pad = 4
    grid_w = cols * tile_width + (cols + 1) * pad
    grid_h = rows * tile_h + (rows + 1) * pad

    canvas = Image.new("RGB", (grid_w, grid_h), color=(18, 18, 18))
    draw = ImageDraw.Draw(canvas)
    for idx, frame in enumerate(frames):
        r = idx // cols
        c = idx % cols
        fitted = ImageOps.fit(
            frame.convert("RGB"),
            (tile_width, tile_h),
            method=Image.Resampling.LANCZOS,
        )
        x0 = pad + c * (tile_width + pad)
        y0 = pad + r * (tile_h + pad)
        canvas.paste(fitted, (x0, y0))

        # Overlay frame number / timestamp badge in top-left corner for Vision clarity
        if timestamps and idx < len(timestamps):
            label = f"#{idx + 1} {_format_timestamp(timestamps[idx])}"
        else:
            label = f"#{idx + 1}"
        badge_w = 10 + len(label) * 7
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + badge_w, y0 + 22], fill=(0, 0, 0))
        draw.text((x0 + 8, y0 + 7), label, fill=(255, 255, 255))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _extract_pil_animation_frames(media_bytes: bytes, max_frames: int = 9) -> list[Image.Image]:
    """Fallback frame extractor using Pillow for animated GIF/WebP files."""
    frames: list[Image.Image] = []
    try:
        with Image.open(io.BytesIO(media_bytes)) as img:
            n_frames = getattr(img, "n_frames", 1)
            if n_frames <= 1:
                frames.append(img.copy())
                return frames
            count = min(max_frames, n_frames)
            indices = [int(i * (n_frames - 1) / max(count - 1, 1)) for i in range(count)]
            for idx in indices:
                img.seek(idx)
                frames.append(img.convert("RGB").copy())
    except Exception:
        return []
    return frames


def _compute_video_chunk_plan(duration_sec: float) -> tuple[int, int]:
    """
    Choose `(num_chunks, frames_per_chunk)` adaptively based on video duration:
    - <= 15s: 1 chunk x 9 frames (9 frames)
    - 15-35s: 2 chunks x 9 frames (18 frames)
    - 35-90s: 3 chunks x 9 frames (27 frames)
    - > 90s:  4 chunks x 9 frames (36 frames)
    """
    if duration_sec <= 15.0:
        return 1, 9
    if duration_sec <= 35.0:
        return 2, 9
    if duration_sec <= 90.0:
        return 3, 9
    return 4, 9


def extract_video_storyboards_sync(
    media_bytes: bytes,
    *,
    max_chunks: int = 4,
    tile_width: int = 380,
) -> list[bytes]:
    """
    Extract evenly-spaced chronological keyframes from a video/GIF and split them into
    1–4 adaptive 3x3 JPEG storyboard chunks (9–36 total frames) with timestamp badges.
    """
    if not media_bytes:
        return []

    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin:
        pil_frames = _extract_pil_animation_frames(media_bytes, max_frames=9)
        grid = _stitch_frames_grid(pil_frames, tile_width=tile_width)
        return [grid] if grid else []

    work_dir = Path(tempfile.mkdtemp(prefix="vstory_"))
    in_path = work_dir / "input.media"
    try:
        in_path.write_bytes(media_bytes)

        duration = 0.0
        if ffprobe_bin:
            try:
                probe = subprocess.run(
                    [
                        ffprobe_bin,
                        "-v",
                        "error",
                        "-show_entries",
                        "format=duration",
                        "-of",
                        "default=noprint_wrappers=1:nokey=1",
                        str(in_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=8,
                )
                if probe.returncode == 0 and probe.stdout.strip():
                    duration = max(0.0, float(probe.stdout.strip()))
            except Exception:
                duration = 0.0

        num_chunks, per_chunk = _compute_video_chunk_plan(duration)
        num_chunks = max(1, min(num_chunks, max_chunks))
        total_frames = num_chunks * per_chunk

        if duration > 0.4:
            fps = max(0.05, total_frames / duration)
            vf = f"fps={fps:.4f},scale={tile_width}:-2"
        else:
            vf = f"scale={tile_width}:-2"

        out_pattern = str(work_dir / "frame_%03d.jpg")
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-i",
                str(in_path),
                "-vf",
                vf,
                "-frames:v",
                str(total_frames),
                "-q:v",
                "4",
                out_pattern,
            ],
            capture_output=True,
            timeout=30,
        )

        frame_paths = sorted(work_dir.glob("frame_*.jpg"))
        if proc.returncode == 0 and frame_paths:
            pil_frames: list[Image.Image] = []
            for fp in frame_paths[:total_frames]:
                with Image.open(fp) as im:
                    pil_frames.append(im.convert("RGB").copy())

            all_timestamps: list[float] | None = None
            if duration > 0.4 and len(pil_frames) > 1:
                step = duration / len(pil_frames)
                all_timestamps = [i * step for i in range(len(pil_frames))]

            chunks: list[bytes] = []
            for start in range(0, len(pil_frames), per_chunk):
                slice_frames = pil_frames[start : start + per_chunk]
                slice_ts = (
                    all_timestamps[start : start + per_chunk]
                    if all_timestamps is not None
                    else None
                )
                grid = _stitch_frames_grid(
                    slice_frames,
                    tile_width=tile_width,
                    timestamps=slice_ts,
                )
                if grid:
                    chunks.append(grid)
            if chunks:
                return chunks
    except Exception as exc:
        logger.debug("ffmpeg storyboard extraction failed: %s", exc)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    # Fallback to Pillow for GIF/WebP if ffmpeg failed
    pil_frames = _extract_pil_animation_frames(media_bytes, max_frames=9)
    grid = _stitch_frames_grid(pil_frames, tile_width=tile_width)
    return [grid] if grid else []


def extract_video_storyboard_sync(
    media_bytes: bytes,
    *,
    max_frames: int = 12,
    tile_width: int = 400,
) -> bytes | None:
    """Backwards-compatible helper returning the first JPEG storyboard chunk."""
    chunks = extract_video_storyboards_sync(media_bytes, max_chunks=1, tile_width=tile_width)
    return chunks[0] if chunks else None


def extract_audio_track_sync(
    media_bytes: bytes,
    *,
    max_duration: int = 45,
) -> bytes | None:
    """
    Extract an MP3 audio track (up to `max_duration` seconds) from video/audio/voice bytes
    using ffmpeg. Returns None if the media has no audio stream.
    """
    if not media_bytes:
        return None
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return None

    work_dir = Path(tempfile.mkdtemp(prefix="vaudio_"))
    in_path = work_dir / "input.media"
    out_path = work_dir / "audio.mp3"
    try:
        in_path.write_bytes(media_bytes)
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-i",
                str(in_path),
                "-t",
                str(max_duration),
                "-vn",
                "-acodec",
                "libmp3lame",
                "-ar",
                "44100",
                "-b:a",
                "128k",
                str(out_path),
            ],
            capture_output=True,
            timeout=20,
        )
        if proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 1024:
            return out_path.read_bytes()
    except Exception as exc:
        logger.debug("ffmpeg audio extraction failed: %s", exc)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return None


@contextlib.asynccontextmanager
async def _transcode_slot() -> AsyncIterator[None]:
    """Acquire a shared CPU transcode slot from `bot.worker_limiter` when available."""
    bot_mod = sys.modules.get("bot")
    limiter = getattr(bot_mod, "worker_limiter", None)
    acquire = getattr(limiter, "acquire_transcode", None)
    if callable(acquire):
        async with acquire():
            yield
        return
    yield


async def extract_message_media_multi(
    active_bot: Bot,
    target: Message,
) -> tuple[list[bytes], str | None, bytes | None, str | None]:
    """
    Unified media extractor returning `(image_chunks, media_note, audio_bytes, audio_filename)`.
    Downloads the underlying Telegram file at most once and splits longer videos into
    multiple chronological 3x3 timestamped storyboard images (up to 4 chunks = 36 frames).
    """
    if isinstance(target.photo, list) and target.photo:
        optimal = select_optimal_photo(target.photo)
        data = await download_telegram_photo(active_bot, optimal)
        return ([data] if data else []), None, None, None

    audio_obj = None
    audio_fname = "input_audio.mp3"
    audio_note = ""
    if isinstance(getattr(target.audio, "file_id", None), str):
        audio_obj = target.audio
        orig_name = getattr(audio_obj, "file_name", None)
        audio_fname = orig_name if isinstance(orig_name, str) and orig_name else "input_audio.mp3"
        audio_note = "[Attached audio file]"
    elif isinstance(getattr(target.voice, "file_id", None), str):
        audio_obj = target.voice
        audio_fname = "input_voice.ogg"
        audio_note = "[Attached voice message]"

    if audio_obj is not None:
        raw_size = getattr(audio_obj, "file_size", None)
        file_size = raw_size if isinstance(raw_size, int) else 0
        if file_size <= MAX_VISION_AUDIO_BYTES:
            raw_bytes = await download_telegram_file_id(active_bot, audio_obj.file_id)
            if raw_bytes:
                return [], audio_note, raw_bytes, audio_fname
        return [], None, None, None

    media_obj = None
    media_kind = ""
    has_potential_audio = False
    if isinstance(getattr(target.animation, "file_id", None), str):
        media_obj = target.animation
        media_kind = "GIF animation"
    elif isinstance(getattr(target.video, "file_id", None), str):
        media_obj = target.video
        has_potential_audio = True
        media_kind = "video"
    elif isinstance(getattr(target.video_note, "file_id", None), str):
        media_obj = target.video_note
        has_potential_audio = True
        media_kind = "round video note"

    if media_obj is None:
        return [], None, None, None

    raw_size = getattr(media_obj, "file_size", None)
    file_size = raw_size if isinstance(raw_size, int) else 0
    chunks: list[bytes] = []
    audio_bytes: bytes | None = None
    if file_size <= MAX_VISION_VIDEO_BYTES:
        raw_bytes = await download_telegram_file_id(active_bot, media_obj.file_id)
        if raw_bytes:
            async with _transcode_slot():
                chunks = await asyncio.to_thread(extract_video_storyboards_sync, raw_bytes)
                if has_potential_audio:
                    audio_bytes = await asyncio.to_thread(extract_audio_track_sync, raw_bytes)
            if chunks:
                n_chunks = len(chunks)
                note = (
                    f"[Attached {media_kind} — split into {n_chunks} chronological 3x3 "
                    f"timestamped storyboard chunk(s) (~{n_chunks * 9} frames total), "
                    f"ordered left-to-right, top-to-bottom]"
                )
                if audio_bytes:
                    note += " + audio track extracted"
                return chunks, note, audio_bytes, ("video_audio.mp3" if audio_bytes else None)
            if audio_bytes:
                return (
                    [],
                    f"[Audio track extracted from {media_kind}]",
                    audio_bytes,
                    "video_audio.mp3",
                )

    thumb = getattr(media_obj, "thumbnail", None)
    if isinstance(getattr(thumb, "file_id", None), str):
        thumb_bytes = await download_telegram_file_id(active_bot, thumb.file_id)
        if thumb_bytes:
            return [thumb_bytes], "[Attached video/GIF thumbnail preview]", None, None

    return [], None, None, None


async def extract_message_media(
    active_bot: Bot,
    target: Message,
) -> tuple[bytes | None, str | None, bytes | None, str | None]:
    """Backwards-compatible helper returning `(primary_image, media_note, audio_bytes, audio_filename)`."""
    chunks, note, audio_bytes, audio_fname = await extract_message_media_multi(active_bot, target)
    return (chunks[0] if chunks else None), note, audio_bytes, audio_fname


async def extract_message_visual_media(
    active_bot: Bot,
    target: Message,
) -> tuple[bytes | None, str | None]:
    """Backwards-compatible helper returning only `(image_bytes, media_note)`."""
    img, note, _, _ = await extract_message_media(active_bot, target)
    return img, note
