from __future__ import annotations

import asyncio
import io
import logging
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import aiohttp
from aiogram import Bot
from aiogram.types import Message, PhotoSize
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

MAX_VISION_VIDEO_BYTES = 25 * 1024 * 1024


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
        bot_mod = sys.modules.get("bot")
        cfg = getattr(bot_mod, "config", None)
        local_url = getattr(cfg, "local_bot_api_url", None) if cfg else None
        if local_url:
            rel_path = file_info.file_path.lstrip("/")
            for marker in (
                "photos/",
                "documents/",
                "video/",
                "videos/",
                "animations/",
                "voice/",
                "video_notes/",
            ):
                if marker in rel_path:
                    rel_path = rel_path[rel_path.index(marker) :]
                    break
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
    bot_mod = sys.modules.get("bot")
    cfg = getattr(bot_mod, "config", None)
    local_url = getattr(cfg, "local_bot_api_url", None) if cfg else None
    if local_url:
        rel_path = file_info.file_path.lstrip("/")
        for marker in (
            "photos/",
            "documents/",
            "video/",
            "videos/",
            "animations/",
            "voice/",
            "video_notes/",
        ):
            if marker in rel_path:
                rel_path = rel_path[rel_path.index(marker) :]
                break
        download_url = f"{local_url.rstrip('/')}/file/bot{active_bot.token}/{rel_path}"
        async with aiohttp.ClientSession() as session:
            async with session.get(download_url) as resp:
                if resp.status == 200:
                    data = await resp.read()
                    if data:
                        await asyncio.to_thread(dest.write_bytes, data)
                        return True
    return False


def _stitch_frames_grid(frames: list[Image.Image], tile_width: int = 440) -> bytes | None:
    """Stitch 1-6 PIL frames into a clean chronological JPEG storyboard grid."""
    if not frames:
        return None
    if len(frames) == 1:
        img = frames[0].convert("RGB")
        img.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return buf.getvalue()

    cols = 2 if len(frames) <= 4 else 3
    rows = (len(frames) + cols - 1) // cols

    # Normalize all tiles to the same aspect ratio based on first frame
    w0, h0 = frames[0].size
    tile_h = max(120, min(640, int(tile_width * (h0 / max(w0, 1)))))
    pad = 4
    grid_w = cols * tile_width + (cols + 1) * pad
    grid_h = rows * tile_h + (rows + 1) * pad

    canvas = Image.new("RGB", (grid_w, grid_h), color=(18, 18, 18))
    for idx, frame in enumerate(frames):
        r = idx // cols
        c = idx % cols
        fitted = ImageOps.fit(
            frame.convert("RGB"),
            (tile_width, tile_h),
            method=Image.Resampling.LANCZOS,
        )
        canvas.paste(fitted, (pad + c * (tile_width + pad), pad + r * (tile_h + pad)))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _extract_pil_animation_frames(media_bytes: bytes, max_frames: int = 6) -> list[Image.Image]:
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


def extract_video_storyboard_sync(
    media_bytes: bytes,
    *,
    max_frames: int = 6,
    tile_width: int = 440,
) -> bytes | None:
    """
    Extract evenly-spaced chronological keyframes from a video/GIF into a single JPEG grid.
    Uses ffmpeg when available, with a pure-Pillow fallback for animated GIF/WebP.
    """
    if not media_bytes:
        return None

    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin:
        pil_frames = _extract_pil_animation_frames(media_bytes, max_frames=max_frames)
        return _stitch_frames_grid(pil_frames, tile_width=tile_width)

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

        target_frames = 4 if (0 < duration <= 6.0) else max_frames
        if duration > 0.5:
            fps = max(0.05, target_frames / duration)
            vf = f"fps={fps:.4f},scale={tile_width}:-2"
        else:
            vf = f"scale={tile_width}:-2"

        out_pattern = str(work_dir / "frame_%02d.jpg")
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-i",
                str(in_path),
                "-vf",
                vf,
                "-frames:v",
                str(target_frames),
                "-q:v",
                "4",
                out_pattern,
            ],
            capture_output=True,
            timeout=20,
        )

        frame_paths = sorted(work_dir.glob("frame_*.jpg"))
        if proc.returncode == 0 and frame_paths:
            pil_frames: list[Image.Image] = []
            for fp in frame_paths[:max_frames]:
                with Image.open(fp) as im:
                    pil_frames.append(im.convert("RGB").copy())
            return _stitch_frames_grid(pil_frames, tile_width=tile_width)
    except Exception as exc:
        logger.debug("ffmpeg storyboard extraction failed: %s", exc)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    # Fallback to Pillow for GIF/WebP if ffmpeg failed
    pil_frames = _extract_pil_animation_frames(media_bytes, max_frames=max_frames)
    return _stitch_frames_grid(pil_frames, tile_width=tile_width)


async def extract_message_visual_media(
    active_bot: Bot,
    target: Message,
) -> tuple[bytes | None, str | None]:
    """
    Extract vision-ready JPEG bytes and an optional media description note from a Telegram Message.
    Supports photos, GIFs (animations), videos, and video notes (round videos).
    """
    if isinstance(target.photo, list) and target.photo:
        optimal = select_optimal_photo(target.photo)
        data = await download_telegram_photo(active_bot, optimal)
        return data, None

    media_obj = None
    media_label = ""
    if isinstance(getattr(target.animation, "file_id", None), str):
        media_obj = target.animation
        media_label = (
            "[Attached GIF animation — storyboard of chronological frames "
            "arranged left-to-right, top-to-bottom]"
        )
    elif isinstance(getattr(target.video, "file_id", None), str):
        media_obj = target.video
        media_label = (
            "[Attached video — storyboard of chronological frames "
            "arranged left-to-right, top-to-bottom]"
        )
    elif isinstance(getattr(target.video_note, "file_id", None), str):
        media_obj = target.video_note
        media_label = (
            "[Attached round video note — storyboard of chronological frames "
            "arranged left-to-right, top-to-bottom]"
        )

    if media_obj is None:
        return None, None

    raw_size = getattr(media_obj, "file_size", None)
    file_size = raw_size if isinstance(raw_size, int) else 0
    if file_size <= MAX_VISION_VIDEO_BYTES:
        raw_bytes = await download_telegram_file_id(active_bot, media_obj.file_id)
        if raw_bytes:
            storyboard = await asyncio.to_thread(extract_video_storyboard_sync, raw_bytes)
            if storyboard:
                return storyboard, media_label

    # Fallback to Telegram's built-in thumbnail if video is huge or frame extraction failed
    thumb = getattr(media_obj, "thumbnail", None)
    if isinstance(getattr(thumb, "file_id", None), str):
        thumb_bytes = await download_telegram_file_id(active_bot, thumb.file_id)
        if thumb_bytes:
            return thumb_bytes, "[Attached video/GIF thumbnail preview]"

    return None, None
