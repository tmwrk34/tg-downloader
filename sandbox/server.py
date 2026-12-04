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
import shutil
import signal
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HOST = os.getenv("SANDBOX_HOST", "0.0.0.0")
PORT = int(os.getenv("SANDBOX_PORT", "8090"))
MAX_TIMEOUT = 15
DEFAULT_TIMEOUT = 12
MAX_CODE_CHARS = 20000
MAX_OUTPUT_CHARS = 6000
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def _set_posix_limits(cpu_seconds: int) -> None:
    """Apply resource limits inside the child process on Linux/POSIX."""
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (20 * 1024 * 1024, 20 * 1024 * 1024))
    except Exception:
        pass


def execute_code(code: str, timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Execute Python code in an isolated temp directory subprocess and collect outputs + images."""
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
    work_dir = Path(tempfile.mkdtemp(prefix="run_"))
    script_path = work_dir / "_script.py"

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
            [sys.executable, "-I", str(script_path)],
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

        # Collect generated image files from the working directory
        images: list[dict[str, str]] = []
        for path in sorted(work_dir.iterdir()):
            if not path.is_file() or path.name == "_script.py":
                continue
            if path.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            size = path.stat().st_size
            if 0 < size <= MAX_IMAGE_BYTES:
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
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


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
        if self.path.rstrip("/") == "/health":
            self._send_json(200, {"status": "ok"})
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        if self.path.rstrip("/") != "/execute":
            self._send_json(404, {"error": "Not found"})
            return

        try:
            content_len = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return

        if content_len <= 0 or content_len > MAX_CODE_CHARS * 4:
            self._send_json(400, {"error": "Invalid request body size"})
            return

        try:
            body = self.rfile.read(content_len)
            data = json.loads(body.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "Malformed JSON payload"})
            return

        code = str(data.get("code") or "")
        timeout = data.get("timeout", DEFAULT_TIMEOUT)
        try:
            timeout_int = int(timeout)
        except (TypeError, ValueError):
            timeout_int = DEFAULT_TIMEOUT

        result = execute_code(code=code, timeout=timeout_int)
        self._send_json(200, result)


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), SandboxHandler)
    print(f"Python sandbox listening on {HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
