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


def _affine_move_rotate(
    img: Image.Image,
    dx: float,
    dy: float,
    angle_deg: float,
    pivot: tuple[float, float],
) -> Image.Image:
    """
    Apply sub-pixel translation `(dx, dy)` and rotation `angle_deg` around `pivot`
    in a single bilinear affine pass (eliminates integer-pixel stepping/jitter).
    """
    if abs(dx) < 1e-3 and abs(dy) < 1e-3 and abs(angle_deg) < 1e-3:
        return img

    rad = math.radians(-angle_deg)  # PIL rotate is CCW; inverse map uses -angle
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    px, py = pivot

    # Inverse mapping: dst(x, y) -> src(x', y')
    # Rotate around (px + dx, py + dy) back to (px, py)
    cx = px + dx
    cy = py + dy
    a = cos_a
    b = sin_a
    c = px - a * cx - b * cy
    d = -sin_a
    e = cos_a
    f = py - d * cx - e * cy

    return img.transform(
        img.size,
        Image.Transform.AFFINE,
        (a, b, c, d, e, f),
        resample=Image.Resampling.BILINEAR,
    )


def _blend_alpha(img: Image.Image, weight: float) -> Image.Image:
    """Return a copy of `img` with its alpha channel scaled by `weight` in `[0.0, 1.0]`."""
    if weight >= 0.995:
        return img
    out = img.copy()
    alpha = out.getchannel("A").point(lambda v: int(v * weight))
    out.putalpha(alpha)
    return out


class RigAnimator:
    """
    Stateful procedural 2.5D animator driving a `LivLivRig` across frames using:
    - Critically-damped spring-damper physics (silky head yaw/pitch/roll + hair inertia)
    - Sub-pixel bilinear affine transforms (zero 1px stepping jitter)
    - Continuous linear crossfaded 5-viseme lip-sync (zero frame-to-frame mouth flicker)
    - Smooth 6-frame bell-curve blinking & crossfaded facial expressions (zero eye strobing)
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

        # Critically-damped springs (ζ ≈ 1.0) for fluid, cinema-smooth motion
        self.head_yaw = Spring1D(stiffness=18.0, damping=8.5)
        self.head_pitch = Spring1D(stiffness=24.0, damping=9.8)
        self.head_roll = Spring1D(stiffness=16.0, damping=8.0)
        self.brow_lift = Spring1D(stiffness=32.0, damping=11.0)
        self.gaze_x = Spring1D(stiffness=45.0, damping=13.5)
        self.gaze_y = Spring1D(stiffness=45.0, damping=13.5)

        # Hair secondary-motion springs (gentle inertia follow-through)
        self.hair_front_x = Spring1D(stiffness=36.0, damping=10.5)
        self.hair_front_y = Spring1D(stiffness=36.0, damping=10.5)
        self.hair_back_x = Spring1D(stiffness=22.0, damping=8.0)
        self.hair_back_y = Spring1D(stiffness=22.0, damping=8.0)

        # Smooth continuous mouth & expression state (prevents snapping/flicker)
        self._mouth_open = 0.0
        self._smooth_zcr = 0.45
        self._vowel_shape = 2  # 2 = open ('а'), 3 = round ('о/у')
        self._vowel_hold_frames = 0
        self._expr_weight = 1.0 if self.emotion in ("shy", "angry", "sad") else 0.0

        # Calm, natural gaze & blink timers
        self._gaze_target = (0.0, 0.0)
        self._next_saccade_t = 1.4
        self._next_blink_t = 3.2
        self._blink_step = -1  # -1 = idle, 0..5 = smooth 6-frame blink curve
        self._tilt_sign = 1.0

        # Index eye layers for iris clipping
        self._eye_layers: dict[str, ScaledLayer] = {
            layer.layer_id: layer for layer in rig.layers if layer.role in ("eye_L", "eye_R")
        }

    def _compute_mouth_frame(
        self,
        frames: list[Image.Image],
        loud: float,
        zcr: float,
    ) -> Image.Image:
        """
        Produce a linearly interpolated mouth sprite from `mouth_f0..f4` so opening and
        closing transitions smoothly across frames instead of snapping/flickering.
        """
        # Smooth continuous mouth openness in [0.0, 1.0]
        target_open = max(0.0, min(1.0, (loud - 0.06) / 0.72))
        alpha = 0.34 if target_open > self._mouth_open else 0.22
        self._mouth_open += alpha * (target_open - self._mouth_open)

        # Heavily smoothed spectral ZCR with hysteresis to hold vowel shape steadily
        self._smooth_zcr += 0.16 * (zcr - self._smooth_zcr)
        if self._vowel_hold_frames > 0:
            self._vowel_hold_frames -= 1
        elif self._mouth_open > 0.22:
            if self._smooth_zcr < 0.30 and self._vowel_shape != 3:
                self._vowel_shape = 3  # round ('о'/'у')
                self._vowel_hold_frames = 5
            elif self._smooth_zcr > 0.38 and self._vowel_shape != 2:
                self._vowel_shape = 2  # open ('а'/'е')
                self._vowel_hold_frames = 5

        n = len(frames)
        if n < 3:
            return frames[0]

        closed_img = frames[0]
        half_img = frames[1]
        peak_idx = min(self._vowel_shape, n - 1)
        peak_img = frames[peak_idx]

        m = self._mouth_open
        if m <= 0.04:
            return closed_img
        if m < 0.38:
            frac = (m - 0.04) / 0.34
            return Image.blend(closed_img, half_img, frac)
        if m < 0.96:
            frac = (m - 0.38) / 0.58
            return Image.blend(half_img, peak_img, frac)
        return peak_img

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

        # 1. Gentle emphasis impulses on major stressed syllables (no jerky twitching)
        if onset > 0.26:
            self._tilt_sign = -self._tilt_sign if (frame_idx % 4 == 0) else self._tilt_sign
            self.head_pitch.velocity += min(9.5, onset * 16.0)
            self.head_roll.velocity += self._tilt_sign * min(7.0, onset * 12.0)
            self.brow_lift.velocity += min(12.0, onset * 20.0)
            self._gaze_target = (0.0, -0.04)

        # 2. Fluid organic sway + emotion posture bias
        emotion_roll_bias = {
            "smile": 1.0,
            "shy": -2.2,
            "angry": -1.0,
            "sad": 1.8,
            "neutral": 0.0,
        }[self.emotion]
        emotion_pitch_bias = {
            "smile": -0.8,
            "shy": 1.8,
            "angry": 1.2,
            "sad": 2.4,
            "neutral": 0.0,
        }[self.emotion]

        yaw_target = (
            math.sin(t * 0.72) * 2.6 + math.sin(t * 1.45) * 1.2 + math.sin(t * 2.1) * loud * 1.4
        )
        pitch_target = emotion_pitch_bias + math.sin(t * 1.15) * 1.4 - loud * 2.4
        roll_target = (
            emotion_roll_bias + math.sin(t * 0.62 + 0.5) * 1.7 + math.sin(t * 1.65) * loud * 1.4
        )
        brow_target = (
            loud * 1.8
            + (1.0 if self.emotion == "smile" else 0.0)
            + (-0.9 if self.emotion == "angry" else 0.0)
        )

        # 3. Calm, natural eye saccades every 1.8–3.2s
        if t >= self._next_saccade_t:
            phase = math.sin(frame_idx * 1.31 + 0.4)
            phase2 = math.cos(frame_idx * 1.97 + 0.9)
            if loud > 0.22:
                self._gaze_target = (phase * 0.30, phase2 * 0.14)
            else:
                self._gaze_target = (phase * 0.52, phase2 * 0.22)
            self._next_saccade_t = t + 1.8 + 1.4 * abs(math.sin(frame_idx * 0.73))

        # 4. Smooth 6-frame bell-curve blink every 3.6–5.2s (never flickers!)
        blink_curve = (0.35, 0.85, 1.0, 1.0, 0.65, 0.25)
        if self._blink_step >= 0:
            blink_weight = blink_curve[self._blink_step]
            self._blink_step += 1
            if self._blink_step >= len(blink_curve):
                self._blink_step = -1
        elif t >= self._next_blink_t and loud < 0.75:
            self._blink_step = 0
            blink_weight = blink_curve[0]
            self._next_blink_t = t + 3.6 + 1.6 * abs(math.cos(frame_idx * 0.31))
        else:
            blink_weight = 0.0

        # 5. Smooth continuous expression weight (NO loudness-triggered eye strobing!)
        if self.emotion == "smile":
            # Gentle periodic smile windows (1.1s smile every 4.2s) with smooth crossfade
            target_expr = 1.0 if (t % 4.2) < 1.1 else 0.0
        elif self.emotion != "neutral":
            target_expr = 1.0
        else:
            target_expr = 0.0
        self._expr_weight += 0.16 * (target_expr - self._expr_weight)
        expr_w = self._expr_weight

        # 6. Advance all springs
        yaw = self.head_yaw.step(yaw_target, self.dt)
        pitch = self.head_pitch.step(pitch_target, self.dt)
        roll_deg = max(-4.0, min(4.0, self.head_roll.step(roll_target, self.dt)))
        brow_dy = max(-2.0, min(2.4, self.brow_lift.step(brow_target, self.dt)))
        gx = max(-1.0, min(1.0, self.gaze_x.step(self._gaze_target[0], self.dt)))
        gy = max(-1.0, min(1.0, self.gaze_y.step(self._gaze_target[1], self.dt)))

        head_tx = max(-2.4, min(2.4, yaw * 0.34))
        head_ty = max(-3.0, min(2.4, pitch * 0.38))

        wind_x = math.sin(t * 1.25) * 0.9 + math.sin(t * 2.5) * 0.3
        hf_x = max(-1.6, min(1.6, self.hair_front_x.step(yaw * 0.14 + wind_x * 0.3, self.dt)))
        hf_y = max(-1.0, min(1.0, self.hair_front_y.step(pitch * 0.12, self.dt)))
        hb_x = max(-2.0, min(2.0, self.hair_back_x.step(-yaw * 0.16 + wind_x * 0.55, self.dt)))
        hb_y = max(-1.4, min(1.4, self.hair_back_y.step(-pitch * 0.12, self.dt)))

        breath_y = math.sin(t * 1.55) * 1.6 - loud * 0.9
        body_x = max(-1.4, min(1.4, yaw * 0.14))

        # 7. Composite layers onto back_canvas, body_canvas, and head_canvas
        canvas = rig.backdrop.copy()
        back_canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        body_canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        head_canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

        # Pre-compute eye open/closed sub-buffers so blinks crossfade smoothly
        open_eyes_canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        closed_eyes_canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        eyes_flushed = False
        has_back_hair = False
        has_body = False
        expr_drew_brows = False

        def _flush_eyes() -> None:
            nonlocal eyes_flushed
            if eyes_flushed:
                return
            eyes_flushed = True
            # Base eyes fade out smoothly as expression overlay fades in
            base_vis = 1.0 - expr_w
            if base_vis <= 0.01:
                return
            open_w = base_vis * (1.0 - blink_weight)
            closed_w = base_vis * blink_weight
            if open_w > 0.01:
                head_canvas.alpha_composite(_blend_alpha(open_eyes_canvas, open_w))
            if closed_w > 0.01:
                head_canvas.alpha_composite(_blend_alpha(closed_eyes_canvas, closed_w))

        for layer in rig.layers:
            if layer.group == "hair_back":
                _paste_rgba_safe(back_canvas, layer.image, layer.x, layer.y)
                has_back_hair = True
                continue

            if layer.group == "body":
                _paste_rgba_safe(body_canvas, layer.image, layer.x, layer.y)
                has_body = True
                continue

            if layer.role in ("lid_L", "lid_R"):
                if blink_weight > 0.01 and expr_w < 0.99:
                    _paste_rgba_safe(closed_eyes_canvas, layer.image, layer.x, layer.y)
                continue

            if layer.role in ("eye_L", "eye_R"):
                if blink_weight < 0.99 and expr_w < 0.99:
                    _paste_rgba_safe(open_eyes_canvas, layer.image, layer.x, layer.y)
                continue

            if layer.role in ("iris_L", "iris_R"):
                if blink_weight < 0.99 and expr_w < 0.99:
                    eye_key = "eye_L" if layer.role == "iris_L" else "eye_R"
                    eye_layer = self._eye_layers.get(eye_key)
                    ix = layer.x + gx * layer.gaze_range[0]
                    iy = layer.y + gy * layer.gaze_range[1]
                    if eye_layer is not None:
                        _paste_clipped_iris(
                            open_eyes_canvas,
                            layer.image,
                            ix,
                            iy,
                            eye_layer,
                            eye_layer.x,
                            eye_layer.y,
                        )
                    else:
                        _paste_rgba_safe(open_eyes_canvas, layer.image, ix, iy)
                continue

            if layer.role == "mouth":
                _flush_eyes()
                m_img = (
                    self._compute_mouth_frame(layer.frames, loud, zcr)
                    if layer.frames
                    else layer.image
                )
                _paste_rgba_safe(head_canvas, m_img, layer.x, layer.y)
                continue

            if layer.role == "expr":
                _flush_eyes()
                if expr_w > 0.01 and layer.expression == self.emotion:
                    # Always use talk_image (mouth cutout) so linear mouth stays visible!
                    img = layer.talk_image if layer.talk_image is not None else layer.image
                    _paste_rgba_safe(head_canvas, _blend_alpha(img, expr_w), layer.x, layer.y)
                    if layer.brow_image is not None:
                        _paste_rgba_safe(
                            head_canvas,
                            _blend_alpha(layer.brow_image, expr_w),
                            layer.x,
                            layer.y - brow_dy,
                        )
                        if expr_w > 0.98:
                            expr_drew_brows = True
                continue

            if layer.role == "expr_brows":
                if expr_w > 0.01 and layer.expression == self.emotion and not expr_drew_brows:
                    _paste_rgba_safe(
                        head_canvas,
                        _blend_alpha(layer.image, expr_w),
                        layer.x,
                        layer.y - brow_dy,
                    )
                    if expr_w > 0.98:
                        expr_drew_brows = True
                continue

            if layer.layer_id == "brows":
                base_brow_w = 1.0 - expr_w if expr_w > 0.01 else 1.0
                if not expr_drew_brows and base_brow_w > 0.01:
                    _paste_rgba_safe(
                        head_canvas,
                        _blend_alpha(layer.image, base_brow_w),
                        layer.x,
                        layer.y - brow_dy,
                    )
                continue

            if layer.group in ("hair_front", "hair_side"):
                _flush_eyes()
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

        _flush_eyes()

        # 8. Composite with single-pass sub-pixel bilinear affine transforms (zero pixel-stepping!)
        if has_back_hair:
            back_xformed = _affine_move_rotate(
                back_canvas,
                body_x + head_tx * 0.9 + hb_x,
                breath_y + head_ty * 0.9 + hb_y,
                roll_deg * 0.85,
                rig.head_pivot,
            )
            canvas.alpha_composite(back_xformed)

        if has_body:
            body_xformed = _affine_move_rotate(
                body_canvas,
                body_x,
                breath_y,
                0.0,
                rig.head_pivot,
            )
            canvas.alpha_composite(body_xformed)

        head_xformed = _affine_move_rotate(
            head_canvas,
            body_x + head_tx,
            breath_y + head_ty,
            roll_deg,
            rig.head_pivot,
        )
        canvas.alpha_composite(head_xformed)

        return canvas.convert("RGB")
