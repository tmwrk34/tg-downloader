from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from downloader.core import MediaDownloaderCore
from downloader.models import DownloadedMedia, MediaMetadata

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
REDDIT_USER_AGENT = "tg-downloader/1.0 (self-hosted telegram bot)"


def curl_fetch_sync(url: str, *, accept: str = "*/*", timeout: int = 20) -> tuple[int, bytes, str]:
    """Fetch URL with Chrome TLS fingerprint via curl_cffi to bypass bot/datacenter 403s."""
    from curl_cffi import requests as cffi_requests

    resp = cffi_requests.get(
        url,
        impersonate="chrome",
        headers={"Accept": accept, "Accept-Language": "en-US,en;q=0.9"},
        timeout=timeout,
        allow_redirects=True,
    )
    return int(resp.status_code), bytes(resp.content), str(resp.url)


def guess_extension(url: str, default: str = ".jpg") -> str:
    lower = url.split("?", 1)[0].lower()
    for ext in (".mp4", ".webm", ".png", ".webp", ".gif", ".jpeg", ".jpg"):
        if lower.endswith(ext):
            return ext
    for ext in (".mp4", ".png", ".webp", ".gif", ".jpeg", ".jpg"):
        if ext in lower:
            return ext
    return default


def build_downloaded_media(
    *,
    items: list[tuple[str, Path]],
    temp_dir: Path,
    title: str,
    artist: str | None = None,
    source_url: str | None = None,
    width: int | None = None,
    height: int | None = None,
    duration: int | None = None,
) -> DownloadedMedia:
    """Build a valid DownloadedMedia from one or more downloaded `(kind, path)` pairs."""
    total_size = sum(p.stat().st_size for _, p in items if p.exists())
    if len(items) == 1:
        return DownloadedMedia(
            filepath=items[0][1],
            title=title,
            artist=artist,
            duration=duration,
            width=width,
            height=height,
            filesize=total_size,
            temp_dir=temp_dir,
            is_gallery=False,
            source_url=source_url,
        )
    return DownloadedMedia(
        filepath=items[0][1],
        title=title,
        artist=artist,
        duration=duration,
        filesize=total_size,
        temp_dir=temp_dir,
        is_gallery=True,
        gallery_items=items,
        source_url=source_url,
    )


class BasePlatformService(ABC):
    """Abstract base class for platform-specific media download adapters."""

    def __init__(self, core: MediaDownloaderCore) -> None:
        self.core = core

    @property
    @abstractmethod
    def platform_name(self) -> str:
        """Normalized platform name (e.g. 'tiktok', 'instagram', 'youtube')."""
        ...

    @abstractmethod
    def is_supported(self, url: str) -> bool:
        """Check whether the given URL is supported by this adapter."""
        ...

    @abstractmethod
    def get_ytdl_options(self) -> dict[str, Any]:
        """Return platform-specific yt-dlp configuration options."""
        ...

    async def extract_metadata(
        self,
        url: str,
        extra_opts: dict[str, Any] | None = None,
    ) -> MediaMetadata:
        """Extract metadata applying platform-specific options."""
        opts = self.get_ytdl_options()
        if extra_opts:
            opts.update(extra_opts)
        return await self.core.extract_metadata(url, custom_opts=opts)

    async def download(
        self,
        url: str,
        extra_opts: dict[str, Any] | None = None,
    ) -> DownloadedMedia:
        """Download media applying platform-specific options."""
        opts = self.get_ytdl_options()
        if extra_opts:
            opts.update(extra_opts)
        return await self.core.download(url, custom_opts=opts)
