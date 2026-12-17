from __future__ import annotations

import base64
import json
from unittest.mock import AsyncMock, patch

import pytest

from sandbox.server import execute_code, reset_session, upload_session_file
from services.munito import AI_TOOLS, MunitoAIService
from services.sandbox_client import PythonSandboxClient
from utils.telegram_media import extract_video_storyboard_sync


def test_ai_tools_includes_run_python():
    names = {t["function"]["name"] for t in AI_TOOLS}
    assert "run_python" in names
    assert "sculta_spec" in names
    assert "generate_3d_model" in names
    assert "reset_sandbox" in names


def test_sandbox_execute_code_math_and_stdout():
    res = execute_code("print(2 ** 10 + 24)", timeout=5)
    assert res["ok"] is True
    assert res["exit_code"] == 0
    assert res["stdout"] == "1048"
    assert res["timed_out"] is False


def test_sandbox_execute_code_does_not_leak_host_secrets(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "SUPER_SECRET_BOT_TOKEN")
    monkeypatch.setenv("MUNITO_API_KEY", "SUPER_SECRET_API_KEY")
    res = execute_code(
        "import os; print(os.getenv('BOT_TOKEN', 'NONE'), os.getenv('MUNITO_API_KEY', 'NONE'))",
        timeout=5,
    )
    assert res["ok"] is True
    assert res["stdout"] == "NONE NONE"


def test_sandbox_execute_code_timeout():
    res = execute_code("import time; time.sleep(5)", timeout=1)
    assert res["ok"] is False
    assert res["timed_out"] is True
    assert "timed out" in res["stderr"].lower()


def test_sandbox_execute_code_captures_generated_png():
    code = (
        "from PIL import Image\n"
        "img = Image.new('RGB', (32, 32), color=(255, 0, 0))\n"
        "img.save('red_square.png')\n"
        "print('saved')\n"
    )
    res = execute_code(code, timeout=8)
    assert res["ok"] is True
    assert res["stdout"] == "saved"
    assert len(res["images"]) == 1
    assert res["images"][0]["filename"] == "red_square.png"
    raw = base64.b64decode(res["images"][0]["data_b64"])
    assert raw.startswith(b"\x89PNG")


def test_sandbox_execute_code_captures_animated_gif():
    code = (
        "from PIL import Image\n"
        "f1 = Image.new('RGB', (16, 16), color=(255, 0, 0))\n"
        "f2 = Image.new('RGB', (16, 16), color=(0, 0, 255))\n"
        "f1.save('spin.gif', save_all=True, append_images=[f2], duration=100, loop=0)\n"
        "print('gif_ok')\n"
    )
    res = execute_code(code, timeout=8)
    assert res["ok"] is True
    assert res["stdout"] == "gif_ok"
    assert len(res["images"]) == 1
    assert res["images"][0]["filename"] == "spin.gif"
    raw = base64.b64decode(res["images"][0]["data_b64"])
    assert raw.startswith(b"GIF8")


@pytest.mark.asyncio
async def test_sandbox_client_decodes_images():
    client = PythonSandboxClient(sandbox_url="http://python-sandbox:8090")
    fake_png = b"\x89PNG\r\n\x1a\nfake"
    payload = {
        "ok": True,
        "exit_code": 0,
        "stdout": "42",
        "stderr": "",
        "timed_out": False,
        "images": [{"filename": "chart.png", "data_b64": base64.b64encode(fake_png).decode()}],
    }

    class _MockResp:
        status = 200

        async def json(self, content_type=None):
            return payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _MockSession:
        def post(self, *args, **kwargs):
            return _MockResp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    with patch("services.sandbox_client.aiohttp.ClientSession", return_value=_MockSession()):
        out, imgs = await client.execute_python("print(42)")

    assert out["ok"] is True
    assert out["stdout"] == "42"
    assert out["generated_images"] == ["chart.png"]
    assert imgs == [(fake_png, "chart.png")]


@pytest.mark.asyncio
async def test_munito_executes_run_python_and_attaches_images():
    svc = MunitoAIService(api_key="test-key", db_path=":memory:")
    messages: list[dict] = []
    attached: list[dict] = []
    fake_png = b"\x89PNG\r\n\x1a\nplot"

    with patch.object(
        svc.sandbox_client,
        "execute_python",
        new=AsyncMock(
            return_value=(
                {"ok": True, "exit_code": 0, "stdout": "done", "generated_images": ["plot.png"]},
                [(fake_png, "plot.png")],
            )
        ),
    ):
        await svc._execute_tool_calls(
            [
                {
                    "id": "call_py",
                    "function": {
                        "name": "run_python",
                        "arguments": json.dumps({"code": "print('done')"}),
                    },
                }
            ],
            messages,
            chat_id=-1001,
            attached_images=attached,
        )

    assert len(messages) == 1
    assert messages[0]["name"] == "run_python"
    assert "done" in messages[0]["content"]
    assert attached == [{"bytes": fake_png, "filename": "plot.png", "caption": ""}]
    svc.close()


@pytest.mark.asyncio
async def test_munito_executes_sculta_3d_model_and_attaches_preview_and_file():
    svc = MunitoAIService(api_key="test-key", db_path=":memory:")
    messages: list[dict] = []
    attached_images: list[dict] = []
    attached_files: list[dict] = []
    fake_png = b"\x89PNG\r\n\x1a\npreview"
    fake_stl = b"solid flange\nendsolid flange\n"

    with (
        patch.object(
            svc.sandbox_client,
            "get_sculta_spec",
            new=AsyncMock(return_value={"ok": True, "spec": "box(w, d, h) | cut(cyl(r, h))"}),
        ),
        patch.object(
            svc.sandbox_client,
            "execute_sculta",
            new=AsyncMock(
                return_value=(
                    {
                        "ok": True,
                        "exit_code": 0,
                        "stdout": "watertight=true",
                        "preview_images": ["flange_preview.png"],
                        "generated_files": ["flange.stl"],
                    },
                    [(fake_png, "flange_preview.png")],
                    [(fake_stl, "flange.stl")],
                )
            ),
        ),
    ):
        await svc._execute_tool_calls(
            [
                {
                    "id": "call_spec",
                    "function": {"name": "sculta_spec", "arguments": "{}"},
                },
                {
                    "id": "call_3d",
                    "function": {
                        "name": "generate_3d_model",
                        "arguments": json.dumps(
                            {
                                "script": "flange = box(4, 2, 0.4) | cut(cyl(0.5, 1))",
                                "output_format": "stl",
                                "filename": "flange",
                            }
                        ),
                    },
                },
            ],
            messages,
            chat_id=-1001,
            attached_images=attached_images,
            attached_files=attached_files,
        )

    assert len(messages) == 2
    assert messages[0]["name"] == "sculta_spec"
    assert "box(" in messages[0]["content"]
    assert messages[1]["name"] == "generate_3d_model"
    assert "flange.stl" in messages[1]["content"]
    assert attached_images == [{"bytes": fake_png, "filename": "flange_preview.png", "caption": ""}]
    assert attached_files == [{"bytes": fake_stl, "filename": "flange.stl"}]
    svc.close()


def test_extract_video_storyboard_from_animated_gif():
    import io

    from PIL import Image

    frames = [
        Image.new("RGB", (64, 64), color=(255, 0, 0)),
        Image.new("RGB", (64, 64), color=(0, 255, 0)),
        Image.new("RGB", (64, 64), color=(0, 0, 255)),
        Image.new("RGB", (64, 64), color=(255, 255, 0)),
    ]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    gif_bytes = buf.getvalue()

    storyboard = extract_video_storyboard_sync(gif_bytes)
    assert storyboard is not None
    assert storyboard.startswith(b"\xff\xd8")  # JPEG magic bytes
    with Image.open(io.BytesIO(storyboard)) as grid:
        assert grid.width > 400
        assert grid.height > 400


def test_sandbox_persistent_session_and_reset():
    sid = "test_persist_session_123"
    reset_session(sid)
    try:
        r1 = execute_code("open('part1.txt', 'w').write('hello_forma')", timeout=5, session_id=sid)
        assert r1["ok"] is True
        assert "part1.txt" in r1["workspace_files"]

        r2 = execute_code("print(open('part1.txt').read() + '_step2')", timeout=5, session_id=sid)
        assert r2["ok"] is True
        assert r2["stdout"] == "hello_forma_step2"

        cleared = reset_session(sid)
        assert cleared["ok"] is True
        assert cleared["status"] == "cleared"

        r3 = execute_code(
            "import os; print(os.path.exists('part1.txt'))", timeout=5, session_id=sid
        )
        assert r3["ok"] is True
        assert r3["stdout"] == "False"
    finally:
        reset_session(sid)


def test_sandbox_upload_image_readable_in_python():
    import io

    from PIL import Image

    sid = "test_upload_img_session"
    reset_session(sid)
    try:
        img = Image.new("RGB", (40, 20), color=(10, 200, 30))
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        up = upload_session_file(sid, "input_image.jpg", b64)
        assert up["ok"] is True
        assert up["filename"] == "input_image.jpg"

        res = execute_code(
            "from PIL import Image; im = Image.open('input_image.jpg'); print(im.size)",
            timeout=5,
            session_id=sid,
        )
        assert res["ok"] is True
        assert res["stdout"] == "(40, 20)"
    finally:
        reset_session(sid)


def test_sandbox_persistent_session_multifile_import():
    sid = "test_multifile_import_session"
    reset_session(sid)
    try:
        r1 = execute_code(
            "open('helper_mod.py', 'w').write('def greet(x):\\n    return f\"hi_{x}\"\\n')",
            timeout=5,
            session_id=sid,
        )
        assert r1["ok"] is True
        assert "helper_mod.py" in r1["workspace_files"]

        r2 = execute_code(
            "import helper_mod\nprint(helper_mod.greet('bard'))",
            timeout=5,
            session_id=sid,
        )
        assert r2["ok"] is True
        assert r2["stdout"] == "hi_bard"
    finally:
        reset_session(sid)
