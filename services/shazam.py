"""
Music Recognition (Shazam) Service via `shazamio`.

Identifies songs from raw audio or video-extracted audio bytes without requiring
any external API keys. Automatically retries from the middle of longer clips if
the intro has silence or dialogue.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from shazamio import Shazam

logger = logging.getLogger(__name__)

_TS_MMSS_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_TS_SEC_RE = re.compile(r"^(\d+(?:\.\d+)?)s?$", re.IGNORECASE)


def parse_timestamp_arg(raw: str) -> float | None:
    """Parse '0:20', '1:05', '15', or '15s' into seconds; returns None if not a timestamp."""
    text = (raw or "").strip()
    if not text:
        return None
    m = _TS_MMSS_RE.match(text)
    if m:
        return int(m.group(1)) * 60.0 + int(m.group(2))
    m2 = _TS_SEC_RE.match(text)
    if m2:
        return float(m2.group(1))
    return None


def _slice_audio_clip_sync(
    audio_bytes: bytes,
    start_sec: float = 0.0,
    duration_sec: float = 12.0,
) -> tuple[bytes | None, float]:
    """
    Slice a clean MP3 clip of `duration_sec` starting at `start_sec` using ffmpeg.
    Returns `(clip_bytes, total_duration_seconds)`.
    """
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin:
        return audio_bytes, 0.0

    work_dir = Path(tempfile.mkdtemp(prefix="shazam_"))
    in_path = work_dir / "input.media"
    out_path = work_dir / "clip.mp3"
    try:
        in_path.write_bytes(audio_bytes)
        total_dur = 0.0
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
                    total_dur = max(0.0, float(probe.stdout.strip()))
            except Exception:
                total_dur = 0.0

        cmd = [
            ffmpeg_bin,
            "-y",
            "-ss",
            f"{max(0.0, start_sec):.2f}",
            "-i",
            str(in_path),
            "-t",
            f"{duration_sec:.2f}",
            "-vn",
            "-acodec",
            "libmp3lame",
            "-ar",
            "44100",
            "-b:a",
            "128k",
            str(out_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=15)
        if proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 1024:
            return out_path.read_bytes(), total_dur
    except Exception as exc:
        logger.debug("ffmpeg audio slice failed: %s", exc)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    return None, 0.0


def _parse_shazam_response(data: dict[str, Any]) -> dict[str, Any] | None:
    """Extract clean track metadata from a Shazam API response dict."""
    track = data.get("track") if isinstance(data, dict) else None
    if not isinstance(track, dict) or not track.get("title"):
        return None

    result: dict[str, Any] = {
        "matched": True,
        "title": str(track.get("title") or "").strip(),
        "artist": str(track.get("subtitle") or "").strip(),
    }

    genres = track.get("genres") or {}
    if isinstance(genres, dict) and genres.get("primary"):
        result["genre"] = str(genres["primary"])

    if track.get("url"):
        result["shazam_url"] = str(track["url"])

    images = track.get("images") or {}
    if isinstance(images, dict):
        cover = images.get("coverarthq") or images.get("coverart")
        if cover:
            result["cover_url"] = str(cover)

    # Extract album, release year, and optional lyrics snippet from sections
    for section in track.get("sections") or []:
        if not isinstance(section, dict):
            continue
        sec_type = str(section.get("type") or "").upper()
        if sec_type == "SONG":
            for meta in section.get("metadata") or []:
                if not isinstance(meta, dict):
                    continue
                mtitle = str(meta.get("title") or "").lower()
                mtext = str(meta.get("text") or "").strip()
                if not mtext:
                    continue
                if "album" in mtitle:
                    result["album"] = mtext
                elif "released" in mtitle or "year" in mtitle:
                    result["year"] = mtext
        elif sec_type == "LYRICS":
            lines = section.get("text") or []
            if isinstance(lines, list) and lines:
                snippet = " / ".join(str(x).strip() for x in lines[:6] if str(x).strip())
                if snippet:
                    result["lyrics_snippet"] = snippet[:280]

    return result


async def identify_track_from_bytes(
    audio_bytes: bytes,
    start_offset_sec: float = 0.0,
) -> dict[str, Any]:
    """
    Recognize music from raw audio/video bytes using Shazam (`shazamio`).
    If no match is found at `start_offset_sec` and the audio is longer than 16s,
    automatically retries from the middle of the track.
    """
    if not audio_bytes:
        return {"matched": False, "error": "No audio data available to identify."}

    clip1, total_dur = await asyncio.to_thread(
        _slice_audio_clip_sync, audio_bytes, max(0.0, start_offset_sec), 12.0
    )
    sample = clip1 or audio_bytes

    shazam = Shazam()
    try:
        raw = await shazam.recognize(sample)
        parsed = _parse_shazam_response(raw)
        if parsed:
            return parsed

        # Retry from the middle of the clip if the intro had talking/silence
        if start_offset_sec <= 1.0 and total_dur >= 16.0:
            mid_offset = max(6.0, (total_dur / 2.0) - 6.0)
            clip2, _ = await asyncio.to_thread(
                _slice_audio_clip_sync, audio_bytes, mid_offset, 12.0
            )
            if clip2:
                raw2 = await shazam.recognize(clip2)
                parsed2 = _parse_shazam_response(raw2)
                if parsed2:
                    parsed2["matched_at_seconds"] = round(mid_offset, 1)
                    return parsed2

        return {
            "matched": False,
            "message": "Shazam could not recognize any music track in this audio.",
        }
    except Exception as exc:
        logger.warning("Shazam recognition failed: %s", exc)
        return {"matched": False, "error": f"Shazam recognition error: {exc}"}


async def search_tracks_by_query(
    query: str,
    limit: int = 5,
) -> dict[str, Any]:
    """Search for music tracks by title, artist, or lyrics via Shazam / iTunes index."""
    cleaned = (query or "").strip()
    if not cleaned:
        return {"matched": False, "error": "Search query cannot be empty."}

    cap = max(1, min(int(limit or 5), 10))
    shazam = Shazam()
    try:
        raw_tracks = await shazam.search_tracks_via_itunes(cleaned, limit=cap)
        tracks: list[dict[str, Any]] = []
        for item in raw_tracks or []:
            parsed = _parse_shazam_response({"track": item})
            if parsed:
                tracks.append(parsed)
        if not tracks:
            return {
                "matched": False,
                "query": cleaned,
                "message": f"No Shazam tracks found for '{cleaned}'.",
            }
        return {
            "matched": True,
            "query": cleaned,
            "result_count": len(tracks),
            "tracks": tracks,
        }
    except Exception as exc:
        logger.warning("Shazam text search failed for '%s': %s", cleaned, exc)
        return {"matched": False, "query": cleaned, "error": f"Shazam search error: {exc}"}


def format_shazam_track_html(track: dict[str, Any]) -> str:
    """Format a recognized or searched Shazam track dict into a clean Telegram HTML card."""
    title = html.escape(str(track.get("title") or "Unknown Track"))
    artist = html.escape(str(track.get("artist") or "Unknown Artist"))
    lines = [f"🎵 <b>{artist} — {title}</b>"]

    meta_parts: list[str] = []
    if track.get("album"):
        meta_parts.append(f"💿 {html.escape(str(track['album']))}")
    if track.get("year"):
        meta_parts.append(f"📅 {html.escape(str(track['year']))}")
    if track.get("genre"):
        meta_parts.append(f"🏷 {html.escape(str(track['genre']))}")
    if meta_parts:
        lines.append(" • ".join(meta_parts))

    if track.get("matched_at_seconds"):
        lines.append(f"⏱ Розпізнано з {track['matched_at_seconds']} с")

    if track.get("shazam_url"):
        url = html.escape(str(track["shazam_url"]))
        lines.append(f'🔗 <a href="{url}">Відкрити в Shazam</a>')

    if track.get("lyrics_snippet"):
        snippet = html.escape(str(track["lyrics_snippet"]))
        lines.append(f"\n<i>«{snippet}»</i>")

    return "\n".join(lines)
