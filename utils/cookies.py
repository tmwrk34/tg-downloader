"""
Unified Netscape `cookies.txt` Manager for all `yt-dlp` downloaders
(YouTube, Instagram, TikTok, X/Twitter, Reddit, Facebook, SoundCloud, etc.).

Supports:
- Netscape HTTP Cookie File validation (7 tab-separated columns).
- Smart per-domain merging: uploading fresh YouTube cookies replaces only YouTube
  domains while preserving existing Instagram/X/TikTok cookies.
- Atomic writes with `0o600` permissions.
"""

from __future__ import annotations

import os
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

NETSCAPE_HEADER = "# Netscape HTTP Cookie File\n# Managed via tg-downloader /cookies\n"
MAX_COOKIES_FILE_BYTES = 2 * 1024 * 1024  # 2 MB safety cap


@dataclass(frozen=True)
class CookieFileStats:
    path: Path
    exists: bool
    total_cookies: int
    domain_counts: list[tuple[str, int]]
    mtime: float | None = None


def resolve_cookies_path() -> Path:
    """Resolve the writable persistent `data/cookies.txt` path."""
    env_file = os.getenv("COOKIES_FILE")
    if env_file and env_file.strip():
        return Path(env_file.strip())

    docker_data = Path("/app/data")
    if docker_data.is_dir():
        return docker_data / "cookies.txt"

    local_data = Path("./data")
    local_data.mkdir(parents=True, exist_ok=True)
    return local_data / "cookies.txt"


def _normalize_domain(raw_domain: str) -> str:
    d = raw_domain.strip().lower()
    if d.startswith("#httponly_"):
        d = d[len("#httponly_") :]
    return d.lstrip(".")


def _base_domain(domain: str) -> str:
    """Collapse subdomains (`www.youtube.com`, `m.youtube.com`) to `youtube.com` for reporting."""
    parts = [p for p in domain.split(".") if p]
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return domain


def parse_netscape_cookies(raw_text: str) -> list[tuple[str, str]]:
    """
    Parse Netscape `cookies.txt` lines into `[(normalized_domain, raw_line), ...]`.
    Validates that each non-comment line has 7 tab-separated fields.
    """
    parsed: list[tuple[str, str]] = []
    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip("\r\n")
        stripped = line.strip()
        if not stripped:
            continue
        # Netscape format allows `#HttpOnly_.domain.com\t...` as a valid cookie line
        if stripped.startswith("#") and not stripped.lower().startswith("#httponly_"):
            continue
        cols = line.split("\t")
        if len(cols) < 7:
            continue
        domain = _normalize_domain(cols[0])
        if not domain or "." not in domain:
            continue
        parsed.append((domain, line))
    return parsed


def _write_atomic_secure(path: Path, content: str) -> None:
    """Write `cookies.txt` atomically with `0o600` permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".cookies_", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def save_cookies_text(
    raw_text: str,
    *,
    mode: str = "merge",
    path: Path | None = None,
) -> CookieFileStats:
    """
    Validate and save Netscape cookies into `data/cookies.txt`.

    - `mode="merge"` (default): replaces cookies for the base domains present in `raw_text`,
      while preserving existing cookies for all other platforms/domains.
    - `mode="replace"`: replaces the entire file with `raw_text`.
    """
    new_entries = parse_netscape_cookies(raw_text)
    if not new_entries:
        raise ValueError(
            "Файл не містить валідних Netscape cookies (потрібно 7 колонок через Tab, "
            "експортованих напр. через 'Get cookies.txt LOCALLY')."
        )

    target = path or resolve_cookies_path()
    final_lines: list[str] = []

    if mode == "merge" and target.is_file():
        incoming_bases = {_base_domain(dom) for dom, _ in new_entries}
        existing_text = target.read_text(encoding="utf-8", errors="replace")
        for dom, line in parse_netscape_cookies(existing_text):
            if _base_domain(dom) not in incoming_bases:
                final_lines.append(line)

    final_lines.extend(line for _, line in new_entries)
    output = NETSCAPE_HEADER + "\n".join(final_lines) + "\n"
    _write_atomic_secure(target, output)
    return get_cookies_stats(target)


def clear_cookies_file(path: Path | None = None) -> bool:
    target = path or resolve_cookies_path()
    if target.is_file():
        target.unlink()
        return True
    return False


def get_cookies_stats(path: Path | None = None) -> CookieFileStats:
    target = path or resolve_cookies_path()
    if not target.is_file():
        return CookieFileStats(path=target, exists=False, total_cookies=0, domain_counts=[])

    raw = target.read_text(encoding="utf-8", errors="replace")
    entries = parse_netscape_cookies(raw)
    counts = Counter(_base_domain(dom) for dom, _ in entries)
    mtime = target.stat().st_mtime
    return CookieFileStats(
        path=target,
        exists=True,
        total_cookies=len(entries),
        domain_counts=counts.most_common(15),
        mtime=mtime,
    )
