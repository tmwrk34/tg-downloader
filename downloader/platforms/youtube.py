import asyncio
import html
import re
import tempfile
from pathlib import Path
from typing import Any

from downloader.models import MediaMetadata
from downloader.platforms.base import BasePlatformService
from filters.patterns import MEDIA_PATTERNS, Platform

_TIME_PART_RE = re.compile(r"^(?:(\d{1,2}):)?(\d{1,2}):(\d{2})$|^(\d+(?:\.\d+)?)$")
_VTT_TAG_RE = re.compile(r"<[^>]+>")
_VTT_TIMESTAMP_RE = re.compile(r"(\d{2}:)?\d{2}:\d{2}\.\d{3}\s*-->\s*(\d{2}:)?\d{2}:\d{2}\.\d{3}")


def parse_timestamp_seconds(raw: str) -> float | None:
    """Parse `HH:MM:SS`, `MM:SS`, or raw seconds into float seconds."""
    s = (raw or "").strip()
    m = _TIME_PART_RE.match(s)
    if not m:
        return None
    if m.group(4) is not None:
        return float(m.group(4))
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2))
    seconds = int(m.group(3))
    if minutes >= 60 or seconds >= 60:
        return None
    return float(hours * 3600 + minutes * 60 + seconds)


def parse_time_range(spec: str, max_clip_seconds: float = 900.0) -> tuple[float, float] | None:
    """Parse `1:20-1:45` (or `80-105`) into `(start_sec, end_sec)`."""
    if not spec or "-" not in spec:
        return None
    parts = spec.strip().split("-", 1)
    if len(parts) != 2:
        return None
    start = parse_timestamp_seconds(parts[0])
    end = parse_timestamp_seconds(parts[1])
    if start is None or end is None or end <= start:
        return None
    if (end - start) > max_clip_seconds:
        return None
    return start, end


def vtt_to_srt_and_text(vtt_content: str) -> tuple[str, str]:
    """Convert WebVTT subtitles to standard `.srt` and deduplicated plain text."""
    lines = vtt_content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    srt_blocks: list[str] = []
    plain_lines: list[str] = []
    idx = 0
    block_num = 1
    n = len(lines)

    while idx < n:
        line = lines[idx].strip()
        if _VTT_TIMESTAMP_RE.search(line):
            ts_line = line.split(" ", 3)
            # Normalize `MM:SS.mmm` -> `00:MM:SS,mmm` and `.` -> `,`
            raw_ts = line.split(" align:")[0].split(" position:")[0].strip()
            parts = [p.strip() for p in raw_ts.split("-->")]
            if len(parts) == 2:
                norm_parts = []
                for p in parts:
                    p_clean = p.split()[0].replace(".", ",")
                    if p_clean.count(":") == 1:
                        p_clean = f"00:{p_clean}"
                    norm_parts.append(p_clean)
                ts_formatted = f"{norm_parts[0]} --> {norm_parts[1]}"
            else:
                ts_formatted = " ".join(ts_line).replace(".", ",")

            idx += 1
            text_lines: list[str] = []
            while idx < n and lines[idx].strip():
                cleaned = html.unescape(_VTT_TAG_RE.sub("", lines[idx])).strip()
                if cleaned:
                    text_lines.append(cleaned)
                idx += 1

            if text_lines:
                srt_blocks.append(f"{block_num}\n{ts_formatted}\n" + "\n".join(text_lines))
                block_num += 1
                for tl in text_lines:
                    if not plain_lines or plain_lines[-1] != tl:
                        plain_lines.append(tl)
        else:
            idx += 1

    return "\n\n".join(srt_blocks) + ("\n" if srt_blocks else ""), "\n".join(plain_lines)


class YouTubeService(BasePlatformService):
    """Platform adapter for YouTube Videos, Shorts, and Audio."""

    @staticmethod
    def extract_video_id(url: str) -> str | None:
        """Extract the 11-character YouTube video ID from various URL formats."""
        match = re.search(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([a-zA-Z0-9_-]{11})", url)
        return match.group(1) if match else None

    @staticmethod
    def is_short(url: str) -> bool:
        """Check whether the given YouTube URL points directly to a Short."""
        return "/shorts/" in url

    @staticmethod
    def is_music(url: str) -> bool:
        """Check whether the given YouTube URL points to YouTube Music (`music.youtube.com`)."""
        return bool(re.match(r"^https?://music\.youtube\.com/", (url or "").strip(), re.IGNORECASE))

    @property
    def platform_name(self) -> str:
        return "youtube"

    def is_supported(self, url: str) -> bool:
        pattern = MEDIA_PATTERNS.get(Platform.YOUTUBE)
        return bool(pattern and pattern.search(url))

    def get_ytdl_options(self) -> dict[str, Any]:
        return {
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best",
            "merge_output_format": "mp4",
        }

    def get_format_options(self, quality: str) -> dict[str, Any]:
        """Return yt-dlp options tailored for specific video resolution or audio extraction."""
        if quality == "audio":
            return {
                "format": "bestaudio/best",
                "writethumbnail": True,
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    },
                    {
                        "key": "FFmpegThumbnailsConvertor",
                        "format": "jpg",
                    },
                    {
                        "key": "FFmpegMetadata",
                        "add_metadata": True,
                    },
                    {
                        "key": "EmbedThumbnail",
                        "already_have_thumbnail": True,
                    },
                ],
            }
        elif quality == "1080":
            return {
                "format": "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080][ext=mp4]/best",
                "merge_output_format": "mp4",
            }
        elif quality == "720":
            return {
                "format": "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720][ext=mp4]/best",
                "merge_output_format": "mp4",
            }
        elif quality == "360":
            return {
                "format": "bestvideo[height<=360][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=360]+bestaudio/best[height<=360][ext=mp4]/best",
                "merge_output_format": "mp4",
            }
        return self.get_ytdl_options()

    def estimate_format_size(self, meta: MediaMetadata, quality: str) -> int | None:
        """Estimate payload size in bytes for a given quality using format list or duration bitrates."""
        if quality == "audio":
            if meta.duration:
                # 192 kbps audio estimate
                return int(192 * 1024 / 8 * meta.duration)
            return None

        target_h = 1080 if quality == "1080" else (720 if quality == "720" else 360)

        # Check if matching video format reports exact/approximate filesize
        matching_v_sizes = [
            f.get("filesize") or f.get("filesize_approx")
            for f in meta.formats
            if f.get("height") and f.get("height") <= target_h and f.get("vcodec") != "none"
        ]
        valid_sizes = [s for s in matching_v_sizes if s]
        if valid_sizes:
            v_size = max(valid_sizes)
            a_size = int(128 * 1024 / 8 * (meta.duration or 0))
            return v_size + a_size

        # Fallback based on typical resolution bitrates
        bitrates_kbps = {"1080": 3500, "720": 1500, "360": 500}
        if meta.duration:
            total_kbps = bitrates_kbps.get(quality, 1500) + 128
            return int(total_kbps * 1000 / 8 * meta.duration)

        return None

    def build_section_options(
        self,
        start_sec: float,
        end_sec: float,
        quality: str = "720",
    ) -> dict[str, Any]:
        """Build yt-dlp options to download ONLY `[start_sec, end_sec]` via `--download-sections`."""
        from yt_dlp.utils import download_range_func

        opts = self.get_format_options(quality)
        opts["download_ranges"] = download_range_func(None, [(start_sec, end_sec)])
        opts["force_keyframes_at_cuts"] = True
        return opts

    async def fetch_subtitles(
        self,
        url: str,
        languages: tuple[str, ...] = ("uk", "ru", "en"),
    ) -> tuple[str, str, str, str] | None:
        """
        Download YouTube subtitles (manual preferred, auto-captions fallback).
        Returns `(title, lang, srt_text, plain_text)` or `None` if unavailable.
        """
        import yt_dlp

        def _sync_fetch() -> tuple[str, str, str, str] | None:
            with tempfile.TemporaryDirectory(prefix="yt_subs_") as tmp:
                tmp_dir = Path(tmp)
                ydl_opts: dict[str, Any] = {
                    "skip_download": True,
                    "writesubtitles": True,
                    "writeautomaticsub": True,
                    "subtitleslangs": list(languages),
                    "subtitlesformat": "vtt/srt/best",
                    "outtmpl": str(tmp_dir / "%(id)s.%(ext)s"),
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                }
                cookie_file = self.core._get_cookie_file()
                if cookie_file:
                    ydl_opts["cookiefile"] = cookie_file
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=True) or {}
                    title = str(info.get("title") or "YouTube Video")

                # Pick best matching subtitle file in preferred language order
                sub_files = list(tmp_dir.glob("*.vtt")) + list(tmp_dir.glob("*.srt"))
                if not sub_files:
                    return None

                chosen: Path | None = None
                chosen_lang = "auto"
                for lang in languages:
                    for sf in sub_files:
                        if f".{lang}." in sf.name.lower() or sf.name.lower().endswith(
                            f".{lang}.vtt"
                        ):
                            chosen = sf
                            chosen_lang = lang
                            break
                    if chosen is not None:
                        break
                if chosen is None:
                    chosen = sub_files[0]
                    parts = chosen.stem.split(".")
                    chosen_lang = parts[-1] if len(parts) > 1 else "auto"

                raw = chosen.read_text(encoding="utf-8", errors="replace")
                if chosen.suffix.lower() == ".vtt":
                    srt_text, plain_text = vtt_to_srt_and_text(raw)
                else:
                    srt_text = raw
                    _, plain_text = vtt_to_srt_and_text(raw.replace(",", "."))
                if not plain_text.strip():
                    return None
                return title, chosen_lang, srt_text, plain_text

        return await asyncio.to_thread(_sync_fetch)
