"""
Isolated Python Execution Sandbox HTTP Microservice.

Designed to run inside a hardened Docker container (`internal: true` network,
`read_only: true`, `tmpfs: /tmp`, `cap_drop: ALL`, `mem_limit: 256m`, `pids_limit: 32`)
with zero internet access and zero host secrets.

Endpoints:
- GET /health -> {"status": "ok"}
- POST /execute -> {"code": "...", "timeout": 12}
  Returns:
  {
    "ok": bool,
    "exit_code": int | None,
    "stdout": str,
    "stderr": str,
    "timed_out": bool,
    "images": [{"filename": "chart.png", "data_b64": "..."}]
  }
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HOST = os.getenv("SANDBOX_HOST", "0.0.0.0")
PORT = int(os.getenv("SANDBOX_PORT", "8090"))
MAX_CONCURRENT_EXECS = 2
_EXEC_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_EXECS)
MAX_TIMEOUT = 45
DEFAULT_TIMEOUT = 25
MAX_CODE_CHARS = 60000
MAX_OUTPUT_CHARS = 6000
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_MODEL_BYTES = 20 * 1024 * 1024
SESSION_TTL_SECONDS = max(60, int(os.getenv("SANDBOX_SESSION_TTL", "86400") or "86400"))
SESSIONS_ROOT = Path(
    os.getenv("SANDBOX_SESSIONS_DIR") or (Path(tempfile.gettempdir()) / "sessions")
)
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_SCULTA_FORMATS = {"stl", "glb", "obj", "step", "3mf"}
ALLOWED_FORMA_FORMATS = ALLOWED_SCULTA_FORMATS
SCULTA_BIN = os.getenv("SCULTA_BIN") or os.getenv("FORMA_BIN") or "sculta"


def _sanitize_session_id(session_id: str | None) -> str | None:
    if not session_id:
        return None
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(session_id).strip()).strip("_")
    return cleaned[:64] if cleaned else None


def _prune_stale_sessions() -> None:
    """Delete session workspaces idle longer than SESSION_TTL_SECONDS."""
    if not SESSIONS_ROOT.is_dir():
        return
    now = time.time()
    for entry in SESSIONS_ROOT.iterdir():
        if not entry.is_dir():
            continue
        try:
            age = now - entry.stat().st_mtime
            if age > SESSION_TTL_SECONDS:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue


def _resolve_workspace(session_id: str | None) -> tuple[Path, bool]:
    """Return `(work_dir, should_cleanup)` — persistent if session_id is given, ephemeral otherwise."""
    _prune_stale_sessions()
    safe_sid = _sanitize_session_id(session_id)
    if safe_sid:
        SESSIONS_ROOT.mkdir(parents=True, exist_ok=True)
        work_dir = SESSIONS_ROOT / safe_sid
        work_dir.mkdir(parents=True, exist_ok=True)
        os.utime(work_dir, None)
        return work_dir, False
    return Path(tempfile.mkdtemp(prefix="run_")), True


def reset_session(session_id: str | None) -> dict[str, Any]:
    """Explicitly clear a persistent session workspace."""
    safe_sid = _sanitize_session_id(session_id)
    if not safe_sid:
        return {"ok": False, "error": "Missing or invalid session_id."}
    target = SESSIONS_ROOT / safe_sid
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
        return {"ok": True, "status": "cleared", "session_id": safe_sid}
    return {"ok": True, "status": "already_empty", "session_id": safe_sid}


def upload_session_file(
    session_id: str | None,
    filename: str,
    data_b64: str,
) -> dict[str, Any]:
    """Save a base64-encoded input file (e.g. user photo) into a persistent session workspace."""
    safe_sid = _sanitize_session_id(session_id)
    if not safe_sid:
        return {"ok": False, "error": "Missing or invalid session_id."}
    clean_name = Path(str(filename or "input_image.jpg")).name
    clean_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", clean_name).strip("._") or "input_image.jpg"
    clean_name = clean_name[:64]

    try:
        raw = base64.b64decode(data_b64)
    except Exception:
        return {"ok": False, "error": "Invalid base64 payload."}
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return {"ok": False, "error": "File is empty or exceeds max size."}

    work_dir, _ = _resolve_workspace(safe_sid)
    target = work_dir / clean_name
    target.write_bytes(raw)
    os.utime(work_dir, None)
    return {"ok": True, "filename": clean_name, "size": len(raw)}


def _set_posix_limits(cpu_seconds: int) -> None:
    """Apply resource limits inside the child process on Linux/POSIX."""
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 2))
        resource.setrlimit(resource.RLIMIT_FSIZE, (50 * 1024 * 1024, 50 * 1024 * 1024))
    except Exception:
        pass


def execute_code(
    code: str,
    timeout: int = DEFAULT_TIMEOUT,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Execute Python code in an isolated (optionally session-persistent) workspace and collect outputs + new images."""
    cleaned_code = (code or "").strip()
    if not cleaned_code:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": "Empty code provided.",
            "timed_out": False,
            "images": [],
        }

    if len(cleaned_code) > MAX_CODE_CHARS:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": f"Code exceeds maximum allowed length ({MAX_CODE_CHARS} chars).",
            "timed_out": False,
            "images": [],
        }

    eff_timeout = max(1, min(int(timeout or DEFAULT_TIMEOUT), MAX_TIMEOUT))
    if not _EXEC_SEMAPHORE.acquire(timeout=15):
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": "Sandbox is busy executing other tasks. Please retry in a moment.",
            "timed_out": False,
            "images": [],
        }

    work_dir, should_cleanup = _resolve_workspace(session_id)
    script_path = work_dir / "_script.py"
    call_start = time.time() - 0.05

    try:
        script_path.write_text(cleaned_code, encoding="utf-8")

        clean_env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(work_dir),
            "TMPDIR": str(work_dir),
            "TEMP": str(work_dir),
            "TMP": str(work_dir),
            "PYTHONUNBUFFERED": "1",
            "MPLBACKEND": "Agg",
            "MPLCONFIGDIR": str(work_dir / ".mpl"),
        }

        popen_kwargs: dict[str, Any] = {
            "cwd": str(work_dir),
            "env": clean_env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
            popen_kwargs["preexec_fn"] = lambda: _set_posix_limits(eff_timeout)

        proc = subprocess.Popen(
            [sys.executable, "-B", "-s", "-E", str(script_path)],
            **popen_kwargs,
        )

        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=eff_timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                proc.kill()
            stdout, stderr = proc.communicate()

        stdout = (stdout or "")[:MAX_OUTPUT_CHARS]
        stderr = (stderr or "")[:MAX_OUTPUT_CHARS]
        if timed_out:
            stderr = (stderr + f"\nExecution timed out after {eff_timeout}s.").strip()

        # Collect only images created or updated during THIS execution
        images: list[dict[str, str]] = []
        workspace_files: list[str] = []
        for path in sorted(work_dir.iterdir()):
            if not path.is_file() or path.name == "_script.py":
                continue
            workspace_files.append(path.name)
            if path.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            st = path.stat()
            if st.st_mtime < call_start:
                continue
            if 0 < st.st_size <= MAX_IMAGE_BYTES:
                data_b64 = base64.b64encode(path.read_bytes()).decode("ascii")
                images.append({"filename": path.name, "data_b64": data_b64})
                if len(images) >= MAX_IMAGES:
                    break

        return {
            "ok": (proc.returncode == 0 and not timed_out),
            "exit_code": proc.returncode,
            "stdout": stdout.strip(),
            "stderr": stderr.strip(),
            "timed_out": timed_out,
            "images": images,
            "workspace_files": workspace_files[:30],
        }
    finally:
        _EXEC_SEMAPHORE.release()
        if should_cleanup:
            shutil.rmtree(work_dir, ignore_errors=True)
        elif work_dir.is_dir():
            os.utime(work_dir, None)


def get_sculta_spec() -> dict[str, Any]:
    """Return the compact Sculta language reference via `sculta spec`."""
    sculta_exe = shutil.which(SCULTA_BIN) or shutil.which("forma")
    if not sculta_exe:
        return {"ok": False, "error": "Sculta binary is not installed in this sandbox."}
    try:
        proc = subprocess.run(
            [sculta_exe, "spec"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or "sculta spec failed").strip()}
        return {"ok": True, "spec": proc.stdout.strip()}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to run sculta spec: {exc}"}


def execute_sculta(
    script: str,
    output_format: str = "stl",
    filename: str = "model",
    include_blueprint: bool = False,
    timeout: int = DEFAULT_TIMEOUT,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Evaluate a `.sculta` 3D modeling script and return rendered PNG preview + 3D model file(s)."""
    cleaned_script = (script or "").strip()
    if not cleaned_script:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": "Empty Sculta script provided.",
            "images": [],
            "files": [],
        }
    if len(cleaned_script) > MAX_CODE_CHARS:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": f"Sculta script exceeds max length ({MAX_CODE_CHARS} chars).",
            "images": [],
            "files": [],
        }

    sculta_exe = shutil.which(SCULTA_BIN) or shutil.which("forma")
    if not sculta_exe:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": "Sculta binary is not installed in this sandbox.",
            "images": [],
            "files": [],
        }

    fmt = (output_format or "stl").strip().lower().lstrip(".")
    if fmt not in ALLOWED_SCULTA_FORMATS:
        fmt = "stl"

    safe_stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", (filename or "model").strip()).strip("_") or "model"
    safe_stem = safe_stem[:48]
    eff_timeout = max(1, min(int(timeout or DEFAULT_TIMEOUT), MAX_TIMEOUT))
    if not _EXEC_SEMAPHORE.acquire(timeout=15):
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": "Sandbox is busy executing other tasks. Please retry in a moment.",
            "timed_out": False,
            "images": [],
            "files": [],
        }

    work_dir, should_cleanup = _resolve_workspace(session_id)
    script_path = work_dir / f"{safe_stem}.sculta"
    model_path = work_dir / f"{safe_stem}.{fmt}"
    preview_path = work_dir / f"{safe_stem}_preview.png"
    blueprint_path = work_dir / f"{safe_stem}_blueprint.svg"

    try:
        script_path.write_text(cleaned_script, encoding="utf-8")
        cmd = [
            sculta_exe,
            "eval",
            "--strict",
            "--out",
            str(model_path),
            "--render",
            str(preview_path),
        ]
        if include_blueprint:
            cmd.extend(["--draw", str(blueprint_path)])
        cmd.append(str(script_path))

        proc = subprocess.run(
            cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=eff_timeout,
        )

        stdout = (proc.stdout or "")[:MAX_OUTPUT_CHARS].strip()
        stderr = (proc.stderr or "")[:MAX_OUTPUT_CHARS].strip()

        images: list[dict[str, str]] = []
        if preview_path.is_file() and 0 < preview_path.stat().st_size <= MAX_IMAGE_BYTES:
            images.append(
                {
                    "filename": preview_path.name,
                    "data_b64": base64.b64encode(preview_path.read_bytes()).decode("ascii"),
                }
            )

        files: list[dict[str, str]] = []
        if model_path.is_file() and 0 < model_path.stat().st_size <= MAX_MODEL_BYTES:
            files.append(
                {
                    "filename": model_path.name,
                    "data_b64": base64.b64encode(model_path.read_bytes()).decode("ascii"),
                }
            )
        if (
            include_blueprint
            and blueprint_path.is_file()
            and 0 < blueprint_path.stat().st_size <= MAX_MODEL_BYTES
        ):
            files.append(
                {
                    "filename": blueprint_path.name,
                    "data_b64": base64.b64encode(blueprint_path.read_bytes()).decode("ascii"),
                }
            )

        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "timed_out": False,
            "images": images,
            "files": files,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": f"Sculta evaluation timed out after {eff_timeout}s.",
            "timed_out": True,
            "images": [],
            "files": [],
        }
    finally:
        _EXEC_SEMAPHORE.release()
        if should_cleanup:
            shutil.rmtree(work_dir, ignore_errors=True)
        elif work_dir.is_dir():
            os.utime(work_dir, None)


# Backwards-compatible aliases
get_forma_spec = get_sculta_spec
execute_forma = execute_sculta


class SandboxHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        path = self.path.rstrip("/")
        if path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        if path in ("/sculta/spec", "/forma/spec"):
            self._send_json(200, get_sculta_spec())
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        path = self.path.rstrip("/")
        if path not in ("/execute", "/sculta/eval", "/forma/eval", "/reset", "/upload"):
            self._send_json(404, {"error": "Not found"})
            return

        try:
            content_len = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return

        max_body = MAX_IMAGE_BYTES * 2 if path == "/upload" else MAX_CODE_CHARS * 4
        if content_len <= 0 or content_len > max_body:
            self._send_json(400, {"error": "Invalid request body size"})
            return

        try:
            body = self.rfile.read(content_len)
            data = json.loads(body.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "Malformed JSON payload"})
            return

        session_id = data.get("session_id")
        if path == "/reset":
            self._send_json(200, reset_session(session_id))
            return
        if path == "/upload":
            self._send_json(
                200,
                upload_session_file(
                    session_id=session_id,
                    filename=str(data.get("filename") or "input_image.jpg"),
                    data_b64=str(data.get("data_b64") or ""),
                ),
            )
            return

        timeout = data.get("timeout", DEFAULT_TIMEOUT)
        try:
            timeout_int = int(timeout)
        except (TypeError, ValueError):
            timeout_int = DEFAULT_TIMEOUT

        if path == "/execute":
            code = str(data.get("code") or "")
            result = execute_code(code=code, timeout=timeout_int, session_id=session_id)
        else:
            result = execute_sculta(
                script=str(data.get("script") or ""),
                output_format=str(data.get("format") or "stl"),
                filename=str(data.get("filename") or "model"),
                include_blueprint=bool(data.get("include_blueprint", False)),
                timeout=timeout_int,
                session_id=session_id,
            )
        self._send_json(200, result)


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), SandboxHandler)
    print(f"Python sandbox listening on {HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
