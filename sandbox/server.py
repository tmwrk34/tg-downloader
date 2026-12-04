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
MAX_MODEL_BYTES = 15 * 1024 * 1024
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_FORMA_FORMATS = {"stl", "glb", "obj", "step", "3mf"}
FORMA_BIN = os.getenv("FORMA_BIN", "forma")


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


def get_forma_spec() -> dict[str, Any]:
    """Return the compact Forma language reference via `forma spec`."""
    forma_exe = shutil.which(FORMA_BIN)
    if not forma_exe:
        return {"ok": False, "error": "Forma binary is not installed in this sandbox."}
    try:
        proc = subprocess.run(
            [forma_exe, "spec"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or "forma spec failed").strip()}
        return {"ok": True, "spec": proc.stdout.strip()}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to run forma spec: {exc}"}


def execute_forma(
    script: str,
    output_format: str = "stl",
    filename: str = "model",
    include_blueprint: bool = False,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Evaluate a `.forma` 3D modeling script and return rendered PNG preview + 3D model file(s)."""
    cleaned_script = (script or "").strip()
    if not cleaned_script:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": "Empty Forma script provided.",
            "images": [],
            "files": [],
        }
    if len(cleaned_script) > MAX_CODE_CHARS:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": f"Forma script exceeds max length ({MAX_CODE_CHARS} chars).",
            "images": [],
            "files": [],
        }

    forma_exe = shutil.which(FORMA_BIN)
    if not forma_exe:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": "Forma binary is not installed in this sandbox.",
            "images": [],
            "files": [],
        }

    fmt = (output_format or "stl").strip().lower().lstrip(".")
    if fmt not in ALLOWED_FORMA_FORMATS:
        fmt = "stl"

    safe_stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", (filename or "model").strip()).strip("_") or "model"
    safe_stem = safe_stem[:48]
    eff_timeout = max(1, min(int(timeout or DEFAULT_TIMEOUT), MAX_TIMEOUT))

    work_dir = Path(tempfile.mkdtemp(prefix="forma_"))
    script_path = work_dir / f"{safe_stem}.forma"
    model_path = work_dir / f"{safe_stem}.{fmt}"
    preview_path = work_dir / f"{safe_stem}_preview.png"
    blueprint_path = work_dir / f"{safe_stem}_blueprint.svg"

    try:
        script_path.write_text(cleaned_script, encoding="utf-8")
        cmd = [
            forma_exe,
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
            "stderr": f"Forma evaluation timed out after {eff_timeout}s.",
            "timed_out": True,
            "images": [],
            "files": [],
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
        path = self.path.rstrip("/")
        if path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        if path == "/forma/spec":
            self._send_json(200, get_forma_spec())
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        path = self.path.rstrip("/")
        if path not in ("/execute", "/forma/eval"):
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

        timeout = data.get("timeout", DEFAULT_TIMEOUT)
        try:
            timeout_int = int(timeout)
        except (TypeError, ValueError):
            timeout_int = DEFAULT_TIMEOUT

        if path == "/execute":
            code = str(data.get("code") or "")
            result = execute_code(code=code, timeout=timeout_int)
        else:
            result = execute_forma(
                script=str(data.get("script") or ""),
                output_format=str(data.get("format") or "stl"),
                filename=str(data.get("filename") or "model"),
                include_blueprint=bool(data.get("include_blueprint", False)),
                timeout=timeout_int,
            )
        self._send_json(200, result)


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), SandboxHandler)
    print(f"Python sandbox listening on {HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
