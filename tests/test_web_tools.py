from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.web_tools import WebToolsService, validate_public_url


class _MockResponse:
    def __init__(self, status: int = 200, json_data=None, text_data: str = ""):
        self.status = status
        self._json = json_data
        self._text = text_data

    async def json(self, content_type=None):
        return self._json

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _MockSession:
    def __init__(self, response: _MockResponse):
        self._response = response

    def get(self, *args, **kwargs):
        return self._response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


@pytest.mark.asyncio
async def test_validate_public_url_blocks_internal_and_invalid():
    for bad in [
        "",
        "ftp://example.com/file",
        "file:///etc/passwd",
        "http://localhost:8080/search",
        "http://127.0.0.1:8081/secret",
        "http://192.168.1.1/admin",
        "http://10.0.0.5/",
        "http://searxng:8080/search",
        "http://telegram-bot-api:8081/",
        "http://service.internal/api",
    ]:
        ok, reason = await validate_public_url(bad)
        assert not ok, f"Expected {bad} to be blocked"
        assert reason


@pytest.mark.asyncio
async def test_validate_public_url_allows_public_ip():
    ok, reason = await validate_public_url("https://93.184.216.34/page")
    assert ok
    assert reason == ""


@pytest.mark.asyncio
async def test_web_search_parses_searxng_json():
    svc = WebToolsService(searxng_url="http://searxng:8080")
    payload = {
        "results": [
            {
                "title": "Python 3.13 Release",
                "url": "https://python.org/3.13",
                "content": "Official release notes for Python 3.13.",
                "publishedDate": "2026-10-01",
            },
            {
                "title": "Duplicate URL",
                "url": "https://python.org/3.13",
                "content": "Should be deduplicated.",
            },
            {
                "title": "Another Result",
                "url": "https://example.com/news",
                "content": "Summary snippet.",
            },
        ],
        "infoboxes": [{"infobox": "Python", "content": "High-level programming language."}],
    }
    mock_session = _MockSession(_MockResponse(status=200, json_data=payload))

    with patch("services.web_tools.aiohttp.ClientSession", return_value=mock_session):
        res = await svc.web_search("python 3.13", max_results=5)

    assert "error" not in res
    assert res["result_count"] == 2
    assert res["results"][0]["title"] == "Python 3.13 Release"
    assert res["results"][0]["published"] == "2026-10-01"
    assert res["infoboxes"][0]["title"] == "Python"


@pytest.mark.asyncio
async def test_web_search_handles_http_error():
    svc = WebToolsService(searxng_url="http://searxng:8080")
    mock_session = _MockSession(_MockResponse(status=502, text_data="Bad Gateway"))

    with patch("services.web_tools.aiohttp.ClientSession", return_value=mock_session):
        res = await svc.web_search("test query")

    assert "error" in res
    assert "502" in res["error"]


@pytest.mark.asyncio
async def test_fetch_url_tier1_success_and_truncation():
    svc = WebToolsService(max_fetch_chars=1200)
    long_article = "Paragraph content. " * 200

    with (
        patch("services.web_tools.validate_public_url", new=AsyncMock(return_value=(True, ""))),
        patch.object(
            svc,
            "_fetch_tier1_trafilatura",
            new=AsyncMock(return_value=(long_article, None, ["https://example.com/photo.jpg"])),
        ),
    ):
        res = await svc.fetch_url("https://example.com/article")

    assert res["source"] == "trafilatura"
    assert res["truncated"] is True
    assert "Content truncated at 1200 characters" in res["content"]
    assert res["images"] == ["https://example.com/photo.jpg"]


@pytest.mark.asyncio
async def test_fetch_url_falls_back_to_jina_on_tier1_failure():
    svc = WebToolsService()

    with (
        patch("services.web_tools.validate_public_url", new=AsyncMock(return_value=(True, ""))),
        patch.object(
            svc,
            "_fetch_tier1_trafilatura",
            new=AsyncMock(return_value=(None, "HTTP 403", [])),
        ),
        patch.object(
            svc,
            "_fetch_tier2_jina",
            new=AsyncMock(
                return_value=("# Clean Markdown Title\n\nBody text from Jina.", None, [])
            ),
        ),
    ):
        res = await svc.fetch_url("https://example.com/protected")

    assert res["source"] == "jina_reader"
    assert "Clean Markdown Title" in res["content"]


@pytest.mark.asyncio
async def test_fetch_url_prefers_jina_for_reddit():
    svc = WebToolsService()
    tier1_mock = AsyncMock(return_value=("unused", None, []))
    tier2_mock = AsyncMock(
        return_value=(
            "# Reddit Thread\n\nCool side project details.",
            None,
            ["https://i.redd.it/example123.jpg"],
        )
    )

    with (
        patch("services.web_tools.validate_public_url", new=AsyncMock(return_value=(True, ""))),
        patch.object(svc, "_fetch_tier1_trafilatura", new=tier1_mock),
        patch.object(svc, "_fetch_tier2_jina", new=tier2_mock),
    ):
        res = await svc.fetch_url("https://www.reddit.com/r/SideProject/s/F3rzrMDKeM")

    assert res["source"] == "jina_reader"
    tier2_mock.assert_awaited_once()
    tier1_mock.assert_not_awaited()
    assert "Cool side project" in res["content"]
    assert res["images"] == ["https://i.redd.it/example123.jpg"]


@pytest.mark.asyncio
async def test_search_images_parses_searxng_images():
    svc = WebToolsService(searxng_url="http://searxng:8080")
    payload = {
        "results": [
            {
                "title": "Cool Spheres",
                "img_src": "https://cdn.example.com/spheres.jpg",
                "url": "https://example.com/post",
                "resolution": "1920x1080",
            },
            {
                "title": "Favicon Skip",
                "img_src": "https://example.com/favicon.ico",
                "url": "https://example.com/",
            },
        ]
    }
    mock_session = _MockSession(_MockResponse(status=200, json_data=payload))

    with patch("services.web_tools.aiohttp.ClientSession", return_value=mock_session):
        res = await svc.search_images("massive spheres", max_results=5)

    assert "error" not in res
    assert res["result_count"] == 1
    assert res["images"][0]["image_url"] == "https://cdn.example.com/spheres.jpg"
    assert res["images"][0]["resolution"] == "1920x1080"


@pytest.mark.asyncio
async def test_fetch_url_blocks_ssrf_before_network():
    svc = WebToolsService()
    tier1_mock = MagicMock()
    with patch.object(svc, "_fetch_tier1_trafilatura", new=tier1_mock):
        res = await svc.fetch_url("http://127.0.0.1:8080/secret")
    assert "error" in res
    tier1_mock.assert_not_called()
