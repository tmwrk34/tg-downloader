"""
Async HTTP Client for the Isolated Python Execution Sandbox.

Calls the `python-sandbox` Docker microservice over the internal `sandbox_net`
network, decodes any generated images (PNG/JPG/WEBP), and returns structured
stdout/stderr output for the AI agent.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

DEFAULT_PYTHON_SANDBOX_URL = "http://python-sandbox:8090"
DEFAULT_SANDBOX_HTTP_TIMEOUT = 55.0


class PythonSandboxClient:
    """Async client for executing Python code inside the isolated `python-sandbox` container."""

    def __init__(
        self,
        sandbox_url: str | None = None,
        http_timeout: float = DEFAULT_SANDBOX_HTTP_TIMEOUT,
    ) -> None:
        self.sandbox_url = (sandbox_url or DEFAULT_PYTHON_SANDBOX_URL).strip().rstrip("/")
        self.http_timeout = http_timeout
        self._session: aiohttp.ClientSession | None = None

    @contextlib.asynccontextmanager
    async def _client_session(
        self, timeout: aiohttp.ClientTimeout
    ) -> AsyncIterator[aiohttp.ClientSession]:
        """Reuse a pooled aiohttp ClientSession in production; stay per-call in pytest for mock compatibility."""
        if "PYTEST_CURRENT_TEST" in os.environ:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                yield session
            return
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(limit=8, ttl_dns_cache=300)
            self._session = aiohttp.ClientSession(connector=connector)
        yield self._session

    async def aclose(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    async def execute_python(
        self,
        code: str,
        timeout: int = 25,
        session_id: str | None = None,
    ) -> tuple[dict[str, Any], list[tuple[bytes, str]]]:
        """
        Execute Python code in the sandbox (optionally preserving files across calls via `session_id`).

        Returns `(tool_output_dict, decoded_images)` where `decoded_images` is a list
        of `(image_bytes, filename)` tuples ready to upload to Telegram.
        """
        cleaned = (code or "").strip()
        if not cleaned:
            return {"ok": False, "error": "Code cannot be empty."}, []

        eff_timeout = max(1, min(int(timeout or 25), 45))
        endpoint = f"{self.sandbox_url}/execute"
        client_timeout = aiohttp.ClientTimeout(total=max(self.http_timeout, eff_timeout + 10.0))
        req_payload: dict[str, Any] = {"code": cleaned, "timeout": eff_timeout}
        if session_id:
            req_payload["session_id"] = session_id

        try:
            async with self._client_session(client_timeout) as session:
                async with session.post(
                    endpoint,
                    json=req_payload,
                    headers={"Content-Type": "application/json"},
                    timeout=client_timeout,
                ) as resp:
                    if resp.status != 200:
                        body = (await resp.text())[:300]
                        return {
                            "ok": False,
                            "error": f"Python sandbox returned HTTP {resp.status}: {body}",
                        }, []
                    data = await resp.json(content_type=None)
        except TimeoutError:
            return {"ok": False, "error": "Python sandbox request timed out."}, []
        except aiohttp.ClientError as exc:
            logger.warning("Python sandbox unreachable (%s): %s", endpoint, exc)
            return {
                "ok": False,
                "error": f"Python sandbox ({self.sandbox_url}) is unreachable: {exc}",
            }, []
        except Exception as exc:
            logger.exception("Unexpected error calling python sandbox")
            return {"ok": False, "error": f"Python sandbox error: {exc}"}, []

        decoded_images: list[tuple[bytes, str]] = []
        image_names: list[str] = []
        for item in (data.get("images") or [])[:4]:
            b64 = item.get("data_b64")
            fname = str(item.get("filename") or "plot.png").strip()
            if not b64:
                continue
            try:
                raw = base64.b64decode(b64)
                if raw:
                    decoded_images.append((raw, fname))
                    image_names.append(fname)
            except Exception:
                continue

        tool_output: dict[str, Any] = {
            "ok": bool(data.get("ok")),
            "exit_code": data.get("exit_code"),
            "stdout": str(data.get("stdout") or ""),
            "stderr": str(data.get("stderr") or ""),
            "timed_out": bool(data.get("timed_out")),
        }
        if data.get("workspace_files"):
            tool_output["workspace_files"] = data["workspace_files"]
        if image_names:
            tool_output["generated_images"] = image_names
            tool_output["note"] = (
                "Generated image(s) have been automatically attached to be sent as Telegram photo(s)."
            )
        return tool_output, decoded_images

    async def reset_workspace(self, session_id: str) -> dict[str, Any]:
        """Explicitly clear a persistent session workspace in the sandbox."""
        endpoint = f"{self.sandbox_url}/reset"
        client_timeout = aiohttp.ClientTimeout(total=10.0)
        try:
            async with self._client_session(client_timeout) as session:
                async with session.post(
                    endpoint,
                    json={"session_id": session_id},
                    headers={"Content-Type": "application/json"},
                    timeout=client_timeout,
                ) as resp:
                    if resp.status != 200:
                        return {"ok": False, "error": f"Sandbox reset HTTP {resp.status}"}
                    return await resp.json(content_type=None)
        except Exception as exc:
            return {"ok": False, "error": f"Failed to reset sandbox workspace: {exc}"}

    async def upload_file(
        self,
        session_id: str,
        filename: str,
        raw_bytes: bytes,
    ) -> str | None:
        """Upload a binary file (e.g. user photo) into the chat's persistent sandbox workspace."""
        if not raw_bytes:
            return None
        endpoint = f"{self.sandbox_url}/upload"
        client_timeout = aiohttp.ClientTimeout(total=15.0)
        payload = {
            "session_id": session_id,
            "filename": filename,
            "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
        }
        try:
            async with self._client_session(client_timeout) as session:
                async with session.post(
                    endpoint,
                    json=payload,
                    headers={"Content-Type": "application/json"},
                    timeout=client_timeout,
                ) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json(content_type=None)
                    if data.get("ok"):
                        return str(data.get("filename") or filename)
        except Exception as exc:
            logger.debug("Failed to upload file to sandbox (%s): %s", endpoint, exc)
        return None

    async def get_sculta_spec(self) -> dict[str, Any]:
        """Fetch the compact Sculta 3D DSL language reference from the sandbox."""
        endpoint = f"{self.sandbox_url}/sculta/spec"
        client_timeout = aiohttp.ClientTimeout(total=10.0)
        try:
            async with self._client_session(client_timeout) as session:
                async with session.get(endpoint, timeout=client_timeout) as resp:
                    if resp.status != 200:
                        return {"ok": False, "error": f"Sculta spec HTTP {resp.status}"}
                    return await resp.json(content_type=None)
        except Exception as exc:
            return {"ok": False, "error": f"Failed to reach Sculta spec endpoint: {exc}"}

    async def get_forma_spec(self) -> dict[str, Any]:
        """Backwards-compatible alias for `get_sculta_spec`."""
        return await self.get_sculta_spec()

    async def execute_sculta(
        self,
        script: str,
        output_format: str = "stl",
        filename: str = "model",
        include_blueprint: bool = False,
        timeout: int = 25,
        session_id: str | None = None,
    ) -> tuple[dict[str, Any], list[tuple[bytes, str]], list[tuple[bytes, str]]]:
        """
        Evaluate a `.sculta` 3D script in the sandbox.

        Returns `(tool_output_dict, decoded_preview_images, decoded_model_files)`.
        """
        cleaned = (script or "").strip()
        if not cleaned:
            return {"ok": False, "error": "Sculta script cannot be empty."}, [], []

        eff_timeout = max(1, min(int(timeout or 25), 45))
        endpoint = f"{self.sandbox_url}/sculta/eval"
        client_timeout = aiohttp.ClientTimeout(total=max(self.http_timeout, eff_timeout + 10.0))

        payload: dict[str, Any] = {
            "script": cleaned,
            "format": (output_format or "stl").strip().lower(),
            "filename": (filename or "model").strip(),
            "include_blueprint": bool(include_blueprint),
            "timeout": eff_timeout,
        }
        if session_id:
            payload["session_id"] = session_id

        try:
            async with self._client_session(client_timeout) as session:
                async with session.post(
                    endpoint,
                    json=payload,
                    headers={"Content-Type": "application/json"},
                    timeout=client_timeout,
                ) as resp:
                    if resp.status != 200:
                        body = (await resp.text())[:300]
                        return (
                            {
                                "ok": False,
                                "error": f"Sculta sandbox returned HTTP {resp.status}: {body}",
                            },
                            [],
                            [],
                        )
                    data = await resp.json(content_type=None)
        except TimeoutError:
            return {"ok": False, "error": "Sculta evaluation timed out."}, [], []
        except aiohttp.ClientError as exc:
            logger.warning("Sculta sandbox unreachable (%s): %s", endpoint, exc)
            return (
                {
                    "ok": False,
                    "error": f"Sculta sandbox ({self.sandbox_url}) is unreachable: {exc}",
                },
                [],
                [],
            )
        except Exception as exc:
            logger.exception("Unexpected error calling Sculta sandbox")
            return {"ok": False, "error": f"Sculta sandbox error: {exc}"}, [], []

        decoded_images: list[tuple[bytes, str]] = []
        image_names: list[str] = []
        for item in (data.get("images") or [])[:4]:
            b64 = item.get("data_b64")
            fname = str(item.get("filename") or "preview.png").strip()
            if not b64:
                continue
            try:
                raw = base64.b64decode(b64)
                if raw:
                    decoded_images.append((raw, fname))
                    image_names.append(fname)
            except Exception:
                continue

        decoded_files: list[tuple[bytes, str]] = []
        file_names: list[str] = []
        for item in (data.get("files") or [])[:4]:
            b64 = item.get("data_b64")
            fname = str(item.get("filename") or "model.stl").strip()
            if not b64:
                continue
            try:
                raw = base64.b64decode(b64)
                if raw:
                    decoded_files.append((raw, fname))
                    file_names.append(fname)
            except Exception:
                continue

        tool_output: dict[str, Any] = {
            "ok": bool(data.get("ok")),
            "exit_code": data.get("exit_code"),
            "stdout": str(data.get("stdout") or ""),
            "stderr": str(data.get("stderr") or ""),
            "timed_out": bool(data.get("timed_out")),
        }
        if image_names:
            tool_output["preview_images"] = image_names
        if file_names:
            tool_output["generated_files"] = file_names
            tool_output["note"] = (
                "The 4-view PNG preview and 3D model file(s) have been automatically attached "
                "and will be sent directly to the Telegram chat."
            )
        return tool_output, decoded_images, decoded_files

    async def execute_forma(
        self,
        script: str,
        output_format: str = "stl",
        filename: str = "model",
        include_blueprint: bool = False,
        timeout: int = 25,
        session_id: str | None = None,
    ) -> tuple[dict[str, Any], list[tuple[bytes, str]], list[tuple[bytes, str]]]:
        """Backwards-compatible alias for `execute_sculta`."""
        return await self.execute_sculta(
            script=script,
            output_format=output_format,
            filename=filename,
            include_blueprint=include_blueprint,
            timeout=timeout,
            session_id=session_id,
        )
