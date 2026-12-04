"""
Web Search & URL Fetching Tools for Munito AI Agent.

Provides:
1. `web_search`: Queries self-hosted SearXNG JSON API (lightweight, free, unlimited).
2. `fetch_url`: Two-tier URL content reader:
   - Tier 1 (fast): `curl_cffi` (Chrome TLS impersonation) + `trafilatura` Markdown extraction.
   - Tier 2 (fallback for JS/SPA/Reddit/403): `https://r.jina.ai/<url>` Markdown reader.
   - Built-in SSRF protection (blocks localhost, private IPs, Docker internal hostnames)
     and strict output character cap to protect the LLM context window.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from typing import Any
from urllib.parse import urlparse

import aiohttp
import trafilatura
from curl_cffi.requests import AsyncSession as CurlAsyncSession

logger = logging.getLogger(__name__)

DEFAULT_SEARXNG_URL = "http://searxng:8080"
DEFAULT_MAX_FETCH_CHARS = 8000
DEFAULT_FETCH_TIMEOUT = 20.0
DEFAULT_SEARCH_TIMEOUT = 15.0

# Domains that heavily rely on JS or block raw scrapers — prefer Jina Reader directly or on short extract
_JS_HEAVY_DOMAINS = (
    "reddit.com",
    "old.reddit.com",
    "redd.it",
    "x.com",
    "twitter.com",
)

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "searxng",
        "telegram-bot-api",
        "bot",
        "metadata.google.internal",
        "169.254.169.254",
    }
)


def _is_ip_blocked(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def validate_public_url(url: str) -> tuple[bool, str]:
    """Validate URL scheme and verify it does not resolve to private/internal addresses (SSRF guard)."""
    cleaned = (url or "").strip()
    if not cleaned:
        return False, "Empty URL."

    try:
        parsed = urlparse(cleaned)
    except Exception:
        return False, "Malformed URL."

    if parsed.scheme not in ("http", "https"):
        return False, f"Unsupported URL scheme '{parsed.scheme}'. Only http and https are allowed."

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        return False, "URL is missing a hostname."

    if (
        hostname in _BLOCKED_HOSTNAMES
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
        or hostname.endswith(".localhost")
    ):
        return False, f"Access to internal host '{hostname}' is blocked."

    # Direct IP check
    try:
        ipaddress.ip_address(hostname)
        if _is_ip_blocked(hostname):
            return False, f"Access to private/internal IP '{hostname}' is blocked."
        return True, ""
    except ValueError:
        pass

    # DNS resolution check (run off event loop)
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, hostname, None, proto=socket.IPPROTO_TCP
        )
    except socket.gaierror:
        return False, f"Could not resolve hostname '{hostname}'."
    except Exception as exc:
        logger.debug("DNS resolution failed for %s: %s", hostname, exc)
        return False, f"DNS resolution error for '{hostname}'."

    if not infos:
        return False, f"No IP addresses resolved for '{hostname}'."

    for info in infos:
        sockaddr = info[4]
        if sockaddr and _is_ip_blocked(str(sockaddr[0])):
            return False, f"Host '{hostname}' resolves to a private/internal IP and is blocked."

    return True, ""


def _truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    cleaned = (text or "").strip()
    if len(cleaned) <= max_chars:
        return cleaned, False
    truncated = cleaned[:max_chars].rstrip()
    return (
        f"{truncated}\n\n[... Content truncated at {max_chars} characters to fit context window ...]",
        True,
    )


class WebToolsService:
    """Async web search (SearXNG) and two-tier URL reader (`curl_cffi` + `trafilatura` -> `r.jina.ai`)."""

    def __init__(
        self,
        searxng_url: str | None = None,
        max_fetch_chars: int = DEFAULT_MAX_FETCH_CHARS,
        search_timeout: float = DEFAULT_SEARCH_TIMEOUT,
        fetch_timeout: float = DEFAULT_FETCH_TIMEOUT,
    ) -> None:
        raw_url = (searxng_url or DEFAULT_SEARXNG_URL).strip().rstrip("/")
        self.searxng_url = raw_url
        self.max_fetch_chars = max(1000, int(max_fetch_chars))
        self.search_timeout = search_timeout
        self.fetch_timeout = fetch_timeout

    async def web_search(
        self,
        query: str,
        max_results: int = 5,
        categories: str = "general",
        language: str = "auto",
    ) -> dict[str, Any]:
        """Query SearXNG JSON API and return compact structured results."""
        q = (query or "").strip()
        if not q:
            return {"error": "Search query cannot be empty."}

        limit = max(1, min(int(max_results or 5), 10))
        params: dict[str, str] = {
            "q": q,
            "format": "json",
            "categories": categories or "general",
        }
        if language and language != "auto":
            params["language"] = language

        search_endpoint = f"{self.searxng_url}/search"
        timeout = aiohttp.ClientTimeout(total=self.search_timeout)

        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    search_endpoint,
                    params=params,
                    headers={"Accept": "application/json", "User-Agent": "BardTavernaBot/1.0"},
                ) as resp:
                    if resp.status != 200:
                        body = (await resp.text())[:300]
                        logger.warning("SearXNG HTTP %d: %s", resp.status, body)
                        return {
                            "error": f"SearXNG search failed with HTTP {resp.status}.",
                            "query": q,
                        }
                    data = await resp.json(content_type=None)
        except TimeoutError:
            logger.warning("SearXNG search timed out for query: %s", q)
            return {"error": "Web search timed out. Try a simpler query.", "query": q}
        except aiohttp.ClientError as exc:
            logger.warning("SearXNG connection error (%s): %s", search_endpoint, exc)
            return {
                "error": f"Search engine ({self.searxng_url}) is unreachable: {exc}",
                "query": q,
            }
        except Exception as exc:
            logger.exception("Unexpected error during web_search")
            return {"error": f"Web search failed: {exc}", "query": q}

        raw_results = data.get("results") or []
        results: list[dict[str, str]] = []
        seen_urls: set[str] = set()

        for item in raw_results:
            url = str(item.get("url") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            title = str(item.get("title") or "").strip()
            snippet = str(item.get("content") or "").strip()
            if len(snippet) > 350:
                snippet = snippet[:347].rstrip() + "..."
            entry: dict[str, str] = {
                "title": title,
                "url": url,
                "snippet": snippet,
            }
            pub = item.get("publishedDate")
            if pub:
                entry["published"] = str(pub)
            results.append(entry)
            if len(results) >= limit:
                break

        infoboxes = []
        for box in (data.get("infoboxes") or [])[:2]:
            box_content = str(box.get("content") or "").strip()
            if box_content:
                infoboxes.append(
                    {
                        "title": str(box.get("infobox") or "").strip(),
                        "content": box_content[:500],
                    }
                )

        response: dict[str, Any] = {
            "query": q,
            "result_count": len(results),
            "results": results,
        }
        if infoboxes:
            response["infoboxes"] = infoboxes
        return response

    async def _fetch_tier1_trafilatura(self, url: str) -> tuple[str | None, str | None]:
        """Tier 1: Fetch HTML with curl_cffi Chrome impersonation and extract Markdown via trafilatura."""
        try:
            async with CurlAsyncSession(impersonate="chrome", timeout=self.fetch_timeout) as s:
                resp = await s.get(
                    url,
                    allow_redirects=True,
                    headers={"Accept-Language": "uk,ru;q=0.9,en-US;q=0.8,en;q=0.7"},
                )
                if resp.status_code >= 400:
                    return None, f"HTTP {resp.status_code}"
                content_type = (resp.headers.get("content-type") or "").lower()
                if "text/plain" in content_type or "application/json" in content_type:
                    return resp.text, None
                html_text = resp.text
        except Exception as exc:
            return None, str(exc)

        if not html_text or len(html_text.strip()) < 50:
            return None, "Empty HTML response"

        extracted = await asyncio.to_thread(
            trafilatura.extract,
            html_text,
            url=url,
            output_format="markdown",
            include_links=True,
            include_comments=False,
            favor_recall=True,
        )
        if not extracted or len(extracted.strip()) < 120:
            return None, "Insufficient extracted text"
        return extracted.strip(), None

    async def _fetch_tier2_jina(self, url: str) -> tuple[str | None, str | None]:
        """Tier 2 fallback: Use Jina Reader (`https://r.jina.ai/<url>`) for JS-rendered/SPA/Reddit pages."""
        jina_url = f"https://r.jina.ai/{url}"
        timeout = aiohttp.ClientTimeout(total=self.fetch_timeout)
        headers = {
            "Accept": "text/markdown",
            "X-Return-Format": "markdown",
            "User-Agent": "BardTavernaBot/1.0",
        }
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(jina_url, headers=headers) as resp:
                    if resp.status >= 400:
                        return None, f"Jina Reader HTTP {resp.status}"
                    text = await resp.text()
                    if not text or len(text.strip()) < 40:
                        return None, "Jina Reader returned empty content"
                    return text.strip(), None
        except Exception as exc:
            return None, f"Jina Reader error: {exc}"

    async def fetch_url(self, url: str, max_chars: int | None = None) -> dict[str, Any]:
        """Fetch and extract clean Markdown from a public URL using two-tier extraction."""
        cleaned_url = (url or "").strip()
        is_valid, err_reason = await validate_public_url(cleaned_url)
        if not is_valid:
            return {"url": cleaned_url, "error": err_reason}

        limit = max(1000, int(max_chars or self.max_fetch_chars))
        hostname = (urlparse(cleaned_url).hostname or "").lower()
        prefer_jina = any(
            hostname == dom or hostname.endswith(f".{dom}") for dom in _JS_HEAVY_DOMAINS
        )

        text: str | None = None
        source = ""
        tier1_err: str | None = None
        tier2_err: str | None = None

        if prefer_jina:
            text, tier2_err = await self._fetch_tier2_jina(cleaned_url)
            if text:
                source = "jina_reader"
            else:
                text, tier1_err = await self._fetch_tier1_trafilatura(cleaned_url)
                if text:
                    source = "trafilatura"
        else:
            text, tier1_err = await self._fetch_tier1_trafilatura(cleaned_url)
            if text:
                source = "trafilatura"
            else:
                logger.info(
                    "Tier 1 fetch_url failed for %s (%s), falling back to Jina Reader",
                    cleaned_url,
                    tier1_err,
                )
                text, tier2_err = await self._fetch_tier2_jina(cleaned_url)
                if text:
                    source = "jina_reader"

        if not text:
            return {
                "url": cleaned_url,
                "error": (
                    f"Failed to extract readable content from URL "
                    f"(tier1: {tier1_err or 'n/a'}, tier2: {tier2_err or 'n/a'})."
                ),
            }

        final_text, was_truncated = _truncate_text(text, limit)
        return {
            "url": cleaned_url,
            "source": source,
            "truncated": was_truncated,
            "char_count": len(final_text),
            "content": final_text,
        }
