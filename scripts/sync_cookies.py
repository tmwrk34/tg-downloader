#!/usr/bin/env python3
"""
Export ONLY media-platform cookies from your local desktop browser (Firefox, Brave,
Chrome, Chromium, Vivaldi, Edge, Opera) in Netscape `cookies.txt` format, and
optionally push them straight to your Raspberry Pi via SSH (`scp`) — zero browser
extensions required and zero unrelated (banking/email) cookies exported.

Examples:
    # 1. Export filtered cookies to ./cookies.txt (then send to bot in PM with /cookies)
    uv run python scripts/sync_cookies.py --browser firefox

    # 2. One-command sync directly to Raspberry Pi (can be put in a weekly systemd timer)
    uv run python scripts/sync_cookies.py --browser chrome --ssh pi@raspberrypi:~/actions-runner/_work/tg-downloader/tg-downloader/data/cookies.txt
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

MEDIA_DOMAINS: tuple[str, ...] = (
    "youtube.com",
    "youtu.be",
    "google.com",
    "instagram.com",
    "tiktok.com",
    "x.com",
    "twitter.com",
    "reddit.com",
    "facebook.com",
    "fb.com",
    "threads.net",
    "threads.com",
    "bsky.app",
    "soundcloud.com",
    "bandcamp.com",
    "twitch.tv",
    "vimeo.com",
    "pinterest.com",
)


def _matches_media_domain(domain: str) -> bool:
    d = domain.strip().lower().lstrip(".")
    return any(d == target or d.endswith(f".{target}") for target in MEDIA_DOMAINS)


def export_browser_cookies(browser: str, profile: str | None = None) -> tuple[str, Counter[str]]:
    """Extract Netscape cookies from local browser using yt-dlp's built-in reader."""
    from yt_dlp.cookies import extract_cookies_from_browser

    jar = extract_cookies_from_browser(browser, profile=profile)
    lines = [
        "# Netscape HTTP Cookie File",
        f"# Exported by scripts/sync_cookies.py from {browser} (media domains only)",
    ]
    counts: Counter[str] = Counter()

    for cookie in jar:
        dom = cookie.domain or ""
        if not _matches_media_domain(dom):
            continue
        include_sub = "TRUE" if dom.startswith(".") else "FALSE"
        secure = "TRUE" if cookie.secure else "FALSE"
        expires = str(int(cookie.expires)) if cookie.expires else "0"
        path = cookie.path or "/"
        name = cookie.name or ""
        value = cookie.value or ""
        lines.append(f"{dom}\t{include_sub}\t{path}\t{secure}\t{expires}\t{name}\t{value}")

        base = ".".join(dom.lstrip(".").split(".")[-2:])
        counts[base] += 1

    return "\n".join(lines) + "\n", counts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export media-platform cookies from local browser for tg-downloader."
    )
    parser.add_argument(
        "--browser",
        "-b",
        required=True,
        help="Browser name: firefox, chrome, chromium, brave, vivaldi, edge, opera, safari",
    )
    parser.add_argument(
        "--profile",
        "-p",
        default=None,
        help="Optional browser profile name or path",
    )
    parser.add_argument(
        "--out",
        "-o",
        default="cookies.txt",
        help="Output file path (default: ./cookies.txt)",
    )
    parser.add_argument(
        "--ssh",
        default=None,
        help="Optional scp destination (e.g. user@pi:/path/to/tg-downloader/data/cookies.txt)",
    )
    args = parser.parse_args()

    try:
        content, counts = export_browser_cookies(args.browser, profile=args.profile)
    except Exception as exc:
        print(f"Failed to read cookies from '{args.browser}': {exc}", file=sys.stderr)
        return 1

    total = sum(counts.values())
    if total == 0:
        print(
            f"No media-platform cookies found in '{args.browser}'. "
            "Make sure you are logged into YouTube/Instagram in that browser.",
            file=sys.stderr,
        )
        return 1

    if args.ssh:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as tmp:
            os.fchmod(tmp.fileno(), 0o600)
            tmp.write(content)
            tmp_path = Path(tmp.name)
        try:
            subprocess.run(["scp", str(tmp_path), args.ssh], check=True)
            print(f"Synced {total} cookies to {args.ssh}")
        finally:
            tmp_path.unlink(missing_ok=True)
    else:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
        os.chmod(out_path, 0o600)
        print(f"Saved {total} cookies to {out_path.resolve()} (chmod 600)")

    for dom, cnt in counts.most_common():
        print(f"  - {dom}: {cnt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
