"""
Pure-Python 2.5D LivLiv (`.livliv`) Layered Character Rig & Procedural Animation Engine.

Loads official `.livliv` character archives (ZIP bundles containing `model.json` and
layered RGBA WebP textures) and renders expressive, audio-reactive 384x384 Telegram
video notes with:
- True multi-layer 2.5D depth parallax (`back_hair`, `body`, `face`, `eyes`, `irises`,
  `mouth`, `expressions`, `brows`, `side_hair`, `front_hair`, `accessories`)
- Second-order spring-damper physics for head tilt/nod, breathing, and hair secondary motion
- 5-viseme audio lip-sync (`closed`, `half`, `open`, `round`, `wide`) driven by RMS + ZCR
- Eye gaze saccades clipped inside `eye_L_mask` / `eye_R_mask` + natural double-blinks
- Layered facial expressions (`neutral`, `smile`, `shy`, `angry`, `sad`)

Characters: LivLiv (livliv.ai)
"""

from __future__ import annotations

import io
import json
import math
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageChops

VALID_EMOTIONS: tuple[str, ...] = ("neutral", "smile", "shy", "angry", "sad")

_SMILE_RE = re.compile(
    r"(?:ахах|хаха|хехе|лол|кек|ржу|круто|клас|супер|ура|дякую|люблю|чудово|вітаю|браво|"
    r"haha|hehe|lol|lmao|awesome|nice|great|thanks|love|[😄😁😊😂🤣😉😍🥳✨🎉❤️🔥]|\)\)+)",
    re.IGNORECASE,
)
_ANGRY_RE = re.compile(
    r"(?:бісить|злий|злюсь|чорт|блін|капець|нафіг|тупий|ненавиджу|горить|якого біса|"
    r"що за|wtf|angry|mad|hate|annoyed|stupid|[😠😡🤬💢😤]|!{2,})",
    re.IGNORECASE,
)
_SAD_RE = re.compile(
    r"(?:сумно|жаль|шкода|вибач|пробач|плачу|втомив|втомилась|депрес|біда|ой ні|"
    r"sorry|sad|unfortunately|tired|sigh|[😢😭😔😞💔🥺]|\(\(+)",
    re.IGNORECASE,
)
_SHY_RE = re.compile(
    r"(?:сором|ніловко|уву|uwu|няш|мілаш|комплімент|червонію|кхм|ну таке|емм|"
    r"shy|blush|embarrassed|cute|flattered|[😳🫣👉👈💕🌸])",
    re.IGNORECASE,
)


def detect_emotion_from_text(text: str) -> str:
    """Infer a LivLiv facial expression from spoken text, emojis, and punctuation."""
    raw = (text or "").strip()
    if not raw:
        return "neutral"

    # Explicit emotion scores so strongest cue wins
    scores = {
        "angry": len(_ANGRY_RE.findall(raw)),
        "sad": len(_SAD_RE.findall(raw)),
        "shy": len(_SHY_RE.findall(raw)),
        "smile": len(_SMILE_RE.findall(raw)),
    }
    # ALL-CAPS shouting boosts angry slightly
    alpha = [c for c in raw if c.isalpha()]
    if len(alpha) >= 8 and sum(1 for c in alpha if c.isupper()) / len(alpha) > 0.7:
        scores["angry"] += 2

    best_emotion = max(scores, key=lambda k: scores[k])
    if scores[best_emotion] > 0:
        return best_emotion
    return "neutral"


class Spring1D:
    """Critically/under-damped second-order spring oscillator for organic motion."""

    __slots__ = ("value", "velocity", "stiffness", "damping")

    def __init__(self, stiffness: float, damping: float, initial: float = 0.0) -> None:
        self.value = initial
        self.velocity = 0.0
        self.stiffness = stiffness
        self.damping = damping

    def step(self, target: float, dt: float) -> float:
        # Sub-step twice for numerical stability at 24 fps even with stiff springs
        sub_dt = dt * 0.5
        for _ in range(2):
            accel = -self.stiffness * (self.value - target) - self.damping * self.velocity
            self.velocity += accel * sub_dt
            self.value += self.velocity * sub_dt
        return self.value


@dataclass
class ScaledLayer:
    layer_id: str
    group: str
    role: str | None
    depth: float
    x: float
    y: float
    image: Image.Image
    mask: Image.Image | None = None
    frames: list[Image.Image] | None = None
    talk_image: Image.Image | None = None
    brow_image: Image.Image | None = None
    expression: str | None = None
    gaze_range: tuple[float, float] = (0.0, 0.0)


@dataclass
class LivLivRig:
    """Pre-scaled, ready-to-render 2.5D `.livliv` character rig."""

    name: str
    model_id: str
    viewport_size: int
    scale: float
    view_left: float
    view_top: float
    head_pivot: tuple[float, float]
    layers: list[ScaledLayer]
    preview_webp: bytes
    backdrop: Image.Image


def _make_backdrop(
    size: int,
    inner_rgb: tuple[int, int, int],
    outer_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
) -> Image.Image:
    """Generate a smooth atmospheric radial gradient + soft bokeh backdrop."""
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    cx, cy = size * 0.5, size * 0.42
    dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / (size * 0.65)
    t = np.clip(dist, 0.0, 1.0)[..., None]

    inner = np.array(inner_rgb, dtype=np.float32)
    outer = np.array(outer_rgb, dtype=np.float32)
    rgb = inner * (1.0 - t) + outer * t

    # Add 3 soft ambient bokeh orbs for depth behind the character
    orbs = [
        (size * 0.18, size * 0.24, size * 0.22, 0.22),
        (size * 0.84, size * 0.28, size * 0.20, 0.18),
        (size * 0.78, size * 0.78, size * 0.24, 0.14),
    ]
    accent = np.array(accent_rgb, dtype=np.float32)
    for ox, oy, rad, alpha in orbs:
        d = np.sqrt((xx - ox) ** 2 + (yy - oy) ** 2) / rad
        glow = np.clip(1.0 - d * d, 0.0, 1.0)[..., None] * alpha
        rgb = rgb * (1.0 - glow) + accent * glow

    arr = np.clip(rgb, 0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB").convert("RGBA")


def _load_rgba_scaled(
    zf: zipfile.ZipFile,
    tex_path: str,
    target_w: int,
    target_h: int,
) -> Image.Image:
    raw = zf.read(tex_path)
    with Image.open(io.BytesIO(raw)) as img:
        rgba = img.convert("RGBA")
        w = max(1, target_w)
        h = max(1, target_h)
        if rgba.size != (w, h):
            rgba = rgba.resize((w, h), Image.Resampling.LANCZOS)
        return rgba


def _load_mask_scaled(
    zf: zipfile.ZipFile,
    mask_path: str,
    target_w: int,
    target_h: int,
) -> Image.Image:
    raw = zf.read(mask_path)
    with Image.open(io.BytesIO(raw)) as img:
        # LivLiv eye masks store the clip region in alpha or luminance
        rgba = img.convert("RGBA")
        w = max(1, target_w)
        h = max(1, target_h)
        if rgba.size != (w, h):
            rgba = rgba.resize((w, h), Image.Resampling.LANCZOS)
        alpha = rgba.getchannel("A")
        # If alpha is fully opaque, fall back to grayscale luminance
        extrema = alpha.getextrema()
        if extrema == (255, 255):
            return rgba.convert("L")
        return alpha


def load_livliv_rig(
    archive_path: Path,
    *,
    viewport_size: int = 384,
    backdrop_colors: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]] = (
        (46, 26, 68),
        (16, 11, 26),
        (185, 95, 255),
    ),
) -> LivLivRig:
    """Load a `.livliv` ZIP archive and pre-scale all RGBA layers for fast 24fps compositing."""
    with zipfile.ZipFile(archive_path, "r") as zf:
        model: dict[str, Any] = json.loads(zf.read("model.json"))
        preview_webp = zf.read(model.get("files", {}).get("avatar", "avatar.webp"))

        anchors = model.get("anchors", {})
        head = anchors.get("head", {"cx": 512, "cy": 360, "rx": 150, "ry": 200})
        head_cx = float(head["cx"])
        head_cy = float(head["cy"])
        head_ry = float(head["ry"])
        neck_y = float(anchors.get("neck_y", head_cy + head_ry))

        # Frame the character nicely inside the Telegram circle (head + upper shoulders)
        view_size = max(head_ry * 3.85, 700.0)
        scale = viewport_size / view_size
        view_left = head_cx - view_size * 0.5
        view_top = max(-18.0, head_cy - view_size * 0.42)

        scaled_layers: list[ScaledLayer] = []
        for entry in model.get("layers", []):
            tex = entry.get("texture")
            if not tex:
                continue
            lx = float(entry.get("x", 0))
            ly = float(entry.get("y", 0))
            lw = float(entry.get("w", 0))
            lh = float(entry.get("h", 0))
            if lw <= 0 or lh <= 0:
                continue

            tw = max(1, int(round(lw * scale)))
            th = max(1, int(round(lh * scale)))
            sx = (lx - view_left) * scale
            sy = (ly - view_top) * scale

            img = _load_rgba_scaled(zf, tex, tw, th)
            mask = (
                _load_mask_scaled(zf, entry["mask"], tw, th)
                if entry.get("mask") and entry["mask"] in zf.namelist()
                else None
            )

            frames: list[Image.Image] | None = None
            if entry.get("frames"):
                frames = [
                    _load_rgba_scaled(zf, fp, tw, th)
                    for fp in entry["frames"]
                    if fp in zf.namelist()
                ]

            talk_img = (
                _load_rgba_scaled(zf, entry["talk"], tw, th)
                if entry.get("talk") and entry["talk"] in zf.namelist()
                else None
            )
            brow_img = (
                _load_rgba_scaled(zf, entry["brow_tex"], tw, th)
                if entry.get("brow_tex") and entry["brow_tex"] in zf.namelist()
                else None
            )

            rng = entry.get("range")
            gaze_range = (
                (float(rng[0]) * scale, float(rng[1]) * scale)
                if isinstance(rng, list) and len(rng) == 2
                else (0.0, 0.0)
            )

            scaled_layers.append(
                ScaledLayer(
                    layer_id=str(entry.get("id", "")),
                    group=str(entry.get("group", "head")),
                    role=entry.get("role"),
                    depth=float(entry.get("depth", 0.0)),
                    x=sx,
                    y=sy,
                    image=img,
                    mask=mask,
                    frames=frames,
                    talk_image=talk_img,
                    brow_image=brow_img,
                    expression=entry.get("expression"),
                    gaze_range=gaze_range,
                )
            )

    head_pivot = ((head_cx - view_left) * scale, (neck_y - view_top) * scale)
    backdrop = _make_backdrop(viewport_size, *backdrop_colors)
    return LivLivRig(
        name=str(model.get("name", archive_path.stem)),
        model_id=archive_path.stem,
        viewport_size=viewport_size,
        scale=scale,
        view_left=view_left,
        view_top=view_top,
        head_pivot=head_pivot,
        layers=scaled_layers,
        preview_webp=preview_webp,
        backdrop=backdrop,
    )


def _paste_rgba(
    canvas: Image.Image,
    layer_img: Image.Image,
    x: float,
    y: float,
) -> None:
    """Fast alpha-composite of an RGBA sprite onto `canvas` at `(x, y)`."""
    ix = int(round(x))
    iy = int(round(y))
    canvas.alpha_composite(layer_img, dest=(ix, iy))


def _paste_rgba_safe(
    canvas: Image.Image,
    layer_img: Image.Image,
    x: float,
    y: float,
) -> None:
    """Alpha-composite an RGBA sprite onto `canvas`, clipping cleanly if partially off-canvas."""
    ix = int(round(x))
    iy = int(round(y))
    cw, ch = canvas.size
    lw, lh = layer_img.size

    src_x0 = max(0, -ix)
    src_y0 = max(0, -iy)
    src_x1 = min(lw, cw - ix)
    src_y1 = min(lh, ch - iy)
    if src_x1 <= src_x0 or src_y1 <= src_y0:
        return

    dst_x = max(0, ix)
    dst_y = max(0, iy)
    if src_x0 == 0 and src_y0 == 0 and src_x1 == lw and src_y1 == lh:
        canvas.alpha_composite(layer_img, dest=(dst_x, dst_y))
    else:
        canvas.alpha_composite(
            layer_img,
            dest=(dst_x, dst_y),
            source=(src_x0, src_y0, src_x1, src_y1),
        )


def _paste_clipped_iris(
    canvas: Image.Image,
    iris_img: Image.Image,
    iris_x: float,
    iris_y: float,
    eye_layer: ScaledLayer,
    eye_x: float,
    eye_y: float,
) -> None:
    """Composite iris shifted by gaze inside the eye's clip mask so it never spills onto skin."""
    if eye_layer.mask is None:
        _paste_rgba_safe(canvas, iris_img, iris_x, iris_y)
        return

    ew, eh = eye_layer.image.size
    temp = Image.new("RGBA", (ew, eh), (0, 0, 0, 0))
    rel_x = iris_x - eye_x
    rel_y = iris_y - eye_y
    _paste_rgba_safe(temp, iris_img, rel_x, rel_y)

    # Intersect iris alpha with eye clip mask
    iris_alpha = temp.getchannel("A")
    clipped_alpha = ImageChops.multiply(iris_alpha, eye_layer.mask)
    temp.putalpha(clipped_alpha)
    _paste_rgba_safe(canvas, temp, eye_x, eye_y)


class RigAnimator:
    """
    Stateful procedural 2.5D animator driving a `LivLivRig` across frames using:
    - Second-order spring-damper physics (head yaw/pitch/roll + front/back hair inertia)
    - Speech onset detection (emphasis nods, head tilts, eyebrow raises)
    - Natural eye saccades + double-blinks
    - 5-viseme lip-sync (`closed`, `half`, `open`, `round`, `wide`)
    - Layered facial expressions (`neutral`, `smile`, `shy`, `angry`, `sad`)
    """

    def __init__(
        self,
        rig: LivLivRig,
        *,
        fps: int = 24,
        emotion: str = "neutral",
    ) -> None:
        self.rig = rig
        self.fps = fps
        self.dt = 1.0 / float(fps)
        self.emotion = emotion if emotion in VALID_EMOTIONS else "neutral"

        # Springs for organic motion
        self.head_yaw = Spring1D(stiffness=42.0, damping=9.5)
        self.head_pitch = Spring1D(stiffness=55.0, damping=10.0)
        self.head_roll = Spring1D(stiffness=34.0, damping=8.0)
        self.brow_lift = Spring1D(stiffness=75.0, damping=12.0)
        self.gaze_x = Spring1D(stiffness=110.0, damping=16.0)
        self.gaze_y = Spring1D(stiffness=110.0, damping=16.0)

        # Hair secondary-motion springs (slower stiffness = visible bounce & follow-through)
        self.hair_front_x = Spring1D(stiffness=78.0, damping=8.5)
        self.hair_front_y = Spring1D(stiffness=78.0, damping=8.5)
        self.hair_back_x = Spring1D(stiffness=36.0, damping=5.2)
        self.hair_back_y = Spring1D(stiffness=36.0, damping=5.2)

        # Deterministic pseudo-random state for natural saccades & blinks
        self._gaze_target = (0.0, 0.0)
        self._next_saccade_t = 0.8
        self._next_blink_t = 1.9
        self._blink_frames_left = 0
        self._double_blink_pending = False
        self._tilt_sign = 1.0

        # Index eye layers for iris clipping
        self._eye_layers: dict[str, ScaledLayer] = {
            layer.layer_id: layer for layer in rig.layers if layer.role in ("eye_L", "eye_R")
        }

    def _select_viseme(self, loud: float, zcr: float, frame_idx: int) -> int:
        """Map `(loudness, zero_crossing_rate)` to LivLiv's 5 mouth visemes."""
        if loud < 0.10:
            return 0  # closed
        if loud < 0.24:
            return 1  # half
        if loud < 0.48:
            if zcr < 0.34:
                return 3  # round ('о'/'у')
            if zcr > 0.72:
                return 4  # wide ('і'/'с')
            return 1 if (frame_idx % 4 == 0) else 2  # half / open
        # Strong vowel peak: big expressive 'open' ('а') or 'round' ('о'/'у')
        if zcr < 0.30:
            return 3  # round
        if zcr > 0.78:
            return 4  # wide
        return 2  # open

    def render_frame(
        self,
        frame_idx: int,
        loud: float,
        onset: float,
        zcr: float,
    ) -> Image.Image:
        """Advance physics by 1 frame and return the composited 384x384 RGB frame."""
        t = frame_idx * self.dt
        rig = self.rig
        size = rig.viewport_size

        # 1. Emphasis impulses on stressed syllables (speech onset peaks)
        if onset > 0.18:
            self._tilt_sign = -self._tilt_sign if (frame_idx % 3 == 0) else self._tilt_sign
            self.head_pitch.velocity += min(18.0, onset * 34.0)
            self.head_roll.velocity += self._tilt_sign * min(14.0, onset * 24.0)
            self.brow_lift.velocity += min(24.0, onset * 45.0)
            # Snap gaze back to camera on emphasized words
            self._gaze_target = (0.0, -0.08)

        # 2. Organic idle sway + emotion-specific posture bias (tightly coupled to neck pivot)
        emotion_roll_bias = {
            "smile": 1.2,
            "shy": -2.4,
            "angry": -1.0,
            "sad": 2.0,
            "neutral": 0.0,
        }[self.emotion]
        emotion_pitch_bias = {
            "smile": -1.0,
            "shy": 2.2,
            "angry": 1.5,
            "sad": 2.8,
            "neutral": 0.0,
        }[self.emotion]

        yaw_target = (
            math.sin(t * 0.85) * 3.0 + math.sin(t * 1.9) * 1.5 + math.sin(t * 3.1) * loud * 2.2
        )
        pitch_target = emotion_pitch_bias + math.sin(t * 1.4) * 1.6 - loud * 3.2
        roll_target = (
            emotion_roll_bias + math.sin(t * 0.72 + 0.6) * 1.9 + math.sin(t * 2.15) * loud * 2.0
        )
        brow_target = (
            loud * 2.2
            + (1.2 if self.emotion == "smile" else 0.0)
            + (-1.0 if self.emotion == "angry" else 0.0)
        )

        # 3. Eye saccades (natural glances every 1.1–2.4s)
        if t >= self._next_saccade_t:
            phase = math.sin(frame_idx * 1.73 + 0.5)
            phase2 = math.cos(frame_idx * 2.41 + 1.1)
            if loud > 0.25:
                # Mostly eye-contact while speaking, subtle horizontal glance
                self._gaze_target = (phase * 0.42, phase2 * 0.22)
            else:
                # Slightly wider thinking glance during pauses
                self._gaze_target = (phase * 0.75, phase2 * 0.35)
            self._next_saccade_t = t + 1.15 + 0.9 * abs(math.sin(frame_idx * 0.91))

        # 4. Natural blinking (with occasional double-blink)
        if self._blink_frames_left > 0:
            self._blink_frames_left -= 1
            is_blinking = True
            if self._blink_frames_left == 0 and self._double_blink_pending:
                self._double_blink_pending = False
                self._next_blink_t = t + 0.22
        elif t >= self._next_blink_t and loud < 0.65:
            self._blink_frames_left = 3  # ~125ms blink
            is_blinking = True
            self._double_blink_pending = frame_idx % 5 == 0
            self._next_blink_t = t + 2.4 + 1.6 * abs(math.cos(frame_idx * 0.37))
        else:
            is_blinking = False

        # 5. Advance all springs & clamp offsets tightly so layers NEVER detach
        yaw = self.head_yaw.step(yaw_target, self.dt)
        pitch = self.head_pitch.step(pitch_target, self.dt)
        roll_deg = max(-4.5, min(4.5, self.head_roll.step(roll_target, self.dt)))
        brow_dy = max(-2.2, min(2.8, self.brow_lift.step(brow_target, self.dt)))
        gx = max(-1.0, min(1.0, self.gaze_x.step(self._gaze_target[0], self.dt)))
        gy = max(-1.0, min(1.0, self.gaze_y.step(self._gaze_target[1], self.dt)))

        # Subtle, neck-locked head shift relative to shoulders
        head_tx = max(-2.5, min(2.5, yaw * 0.35))
        head_ty = max(-3.2, min(2.6, pitch * 0.40))

        # Gentle hair secondary motion (tightly clamped so hair stays glued to skull)
        wind_x = math.sin(t * 1.65) * 1.1 + math.sin(t * 3.3) * 0.4
        hf_x = max(-1.8, min(1.8, self.hair_front_x.step(yaw * 0.16 + wind_x * 0.35, self.dt)))
        hf_y = max(-1.2, min(1.2, self.hair_front_y.step(pitch * 0.14, self.dt)))
        hb_x = max(-2.2, min(2.2, self.hair_back_x.step(-yaw * 0.18 + wind_x * 0.65, self.dt)))
        hb_y = max(-1.6, min(1.6, self.hair_back_y.step(-pitch * 0.14, self.dt)))

        # Breathing body motion
        breath_y = math.sin(t * 1.85) * 1.8 - loud * 1.2
        body_x = max(-1.5, min(1.5, yaw * 0.15))

        viseme = self._select_viseme(loud, zcr, frame_idx)

        # Dynamic expression pulsing:
        # `smile` closes the eyes, so pulse it on opening/beats instead of freezing eyes shut all clip.
        if self.emotion == "smile":
            cycle = t % 3.2
            use_expr = (cycle < 0.75) or (loud > 0.78)
        else:
            use_expr = self.emotion != "neutral"

        # 6. Composite backdrop + back_hair (locked to head tilt!) + body + head
        canvas = rig.backdrop.copy()
        back_canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        head_canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

        # Track whether an active expression already drew custom brows
        expr_drew_brows = False
        has_back_hair = False

        for layer in rig.layers:
            # --- Back hair (drawn on back_canvas so it tilts WITH the head behind the body) ---
            if layer.group == "hair_back":
                _paste_rgba_safe(
                    back_canvas,
                    layer.image,
                    layer.x + hb_x,
                    layer.y + hb_y,
                )
                has_back_hair = True
                continue

            if layer.group == "body":
                if has_back_hair:
                    if abs(roll_deg) > 0.08:
                        back_canvas = back_canvas.rotate(
                            roll_deg * 0.85,
                            resample=Image.Resampling.BILINEAR,
                            center=rig.head_pivot,
                        )
                    _paste_rgba_safe(
                        canvas,
                        back_canvas,
                        body_x + head_tx * 0.9,
                        breath_y + head_ty * 0.9,
                    )
                    has_back_hair = False
                _paste_rgba_safe(canvas, layer.image, layer.x + body_x, layer.y + breath_y)
                continue

            # --- Head / Face / Hair layers (drawn on head_canvas so whole head tilts together) ---
            if layer.role == "expr":
                if use_expr and layer.expression == self.emotion:
                    img = layer.talk_image if (viseme >= 1 and layer.talk_image) else layer.image
                    _paste_rgba_safe(head_canvas, img, layer.x, layer.y)
                    if layer.brow_image is not None:
                        _paste_rgba_safe(head_canvas, layer.brow_image, layer.x, layer.y - brow_dy)
                        expr_drew_brows = True
                continue

            if layer.role == "expr_brows":
                if use_expr and layer.expression == self.emotion and not expr_drew_brows:
                    _paste_rgba_safe(head_canvas, layer.image, layer.x, layer.y - brow_dy)
                    expr_drew_brows = True
                continue

            # Base eye & mouth layers: skip base eyes when an active expression overlay replaces them
            if layer.role in ("lid_L", "lid_R"):
                if not use_expr and is_blinking:
                    _paste_rgba_safe(head_canvas, layer.image, layer.x, layer.y)
                continue

            if layer.role in ("eye_L", "eye_R"):
                if not use_expr and not is_blinking:
                    _paste_rgba_safe(head_canvas, layer.image, layer.x, layer.y)
                continue

            if layer.role in ("iris_L", "iris_R"):
                if not use_expr and not is_blinking:
                    eye_key = "eye_L" if layer.role == "iris_L" else "eye_R"
                    eye_layer = self._eye_layers.get(eye_key)
                    ix = layer.x + gx * layer.gaze_range[0]
                    iy = layer.y + gy * layer.gaze_range[1]
                    if eye_layer is not None:
                        _paste_clipped_iris(
                            head_canvas,
                            layer.image,
                            ix,
                            iy,
                            eye_layer,
                            eye_layer.x,
                            eye_layer.y,
                        )
                    else:
                        _paste_rgba_safe(head_canvas, layer.image, ix, iy)
                continue

            if layer.role == "mouth":
                if layer.frames:
                    m_idx = max(0, min(viseme, len(layer.frames) - 1))
                    m_img = layer.frames[m_idx]
                else:
                    m_img = layer.image
                # Keep mouth strictly anchored to face (mouth_f*.webp includes nose/chin blend)
                _paste_rgba_safe(head_canvas, m_img, layer.x, layer.y)
                continue

            if layer.layer_id == "brows":
                if not expr_drew_brows:
                    _paste_rgba_safe(head_canvas, layer.image, layer.x, layer.y - brow_dy)
                continue

            if layer.group in ("hair_front", "hair_side"):
                # Subtle bang sway anchored cleanly to the head
                _paste_rgba_safe(head_canvas, layer.image, layer.x + hf_x, layer.y + hf_y)
                continue

            if layer.group == "hair_inner":
                _paste_rgba_safe(
                    head_canvas,
                    layer.image,
                    layer.x + hb_x * 0.25,
                    layer.y + hb_y * 0.25,
                )
                continue

            # Face, neck_shadow, eye_L/R_skin, accessories
            _paste_rgba_safe(head_canvas, layer.image, layer.x, layer.y)

        # 7. Apply smooth head tilt around neck pivot + tight 2.5D head translation
        if abs(roll_deg) > 0.08:
            head_canvas = head_canvas.rotate(
                roll_deg,
                resample=Image.Resampling.BILINEAR,
                center=rig.head_pivot,
            )

        _paste_rgba_safe(
            canvas,
            head_canvas,
            body_x + head_tx,
            breath_y + head_ty,
        )

        return canvas.convert("RGB")
