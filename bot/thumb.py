"""Panel thumbnail composition.

Flow: a global *template* image (operator supplied via file/env/DB or a built-in
fallback) plus each user's Telegram profile photo → an avatar placed in a
circular cut-out → a square crop used as the inline-query thumbnail.
"""
import io
import os
import time
from pathlib import Path

DEFAULT_CIRCLE = "0.17,0.5,0.37"
DEFAULT_THUMB_SIZE = 512

_CACHE_TTL = 300
_THUMB_CACHE = {}     # user_id -> (bytes, ts)
_FILEID_CACHE = {}    # user_id -> (file_id, ts)
_AVATAR_CACHE = {}    # user_id -> (bytes, ts)
_URL_THUMBS = {}      # token -> bytes (served over HTTP for thumbnail_url)

_TEMPLATE = {"data": None, "circle": None, "ts": 0.0}
_PUSHED = {"data": None, "circle": None}
_TEMPLATE_TTL = 600


def _parse_circle(circle):
    try:
        cx, cy, r = [float(v) for v in (circle or DEFAULT_CIRCLE).split(",")]
        if not (0 <= cx <= 1 and 0 <= cy <= 1 and 0 < r <= 0.5):
            raise ValueError
        return cx, cy, r
    except Exception:
        cx, cy, r = [float(v) for v in DEFAULT_CIRCLE.split(",")]
        return cx, cy, r


def _ttl_ok(item):
    if not item:
        return None
    data, ts = item
    if time.time() - ts > _CACHE_TTL:
        return None
    return data


# ---------------------------------------------------------------- avatar ----
def set_avatar(user_id, data):
    if data:
        _AVATAR_CACHE[user_id] = (bytes(data), time.time())


def get_avatar(user_id):
    return _ttl_ok(_AVATAR_CACHE.get(user_id))


# ------------------------------------------------------------ thumbnail -----
def set_thumb(user_id, data):
    if data:
        _THUMB_CACHE[user_id] = (bytes(data), time.time())


def get_thumb(user_id):
    return _ttl_ok(_THUMB_CACHE.get(user_id))


def cached_file_id(user_id):
    return _ttl_ok(_FILEID_CACHE.get(user_id))


def set_file_id(user_id, file_id):
    if file_id:
        _FILEID_CACHE[user_id] = (file_id, time.time())


def invalidate(user_id=None):
    if user_id is None:
        _THUMB_CACHE.clear()
        _FILEID_CACHE.clear()
        _AVATAR_CACHE.clear()
        _URL_THUMBS.clear()
    else:
        _THUMB_CACHE.pop(user_id, None)
        _FILEID_CACHE.pop(user_id, None)
        _AVATAR_CACHE.pop(user_id, None)
        tok = thumb_token(user_id)
        _URL_THUMBS.pop(tok, None)


def thumb_token(user_id):
    import hashlib
    return hashlib.sha1(f"thumb:{user_id}".encode()).hexdigest()[:24]


def public_base_url():
    for key in ("PANEL_PUBLIC_URL", "RENDER_EXTERNAL_URL", "SELF_URL"):
        v = (os.getenv(key) or "").strip()
        if v.startswith("http"):
            return v.rstrip("/")
    return None


def register_url_thumb(user_id, data):
    """Store composed bytes for HTTP serving; returns the URL (or None)."""
    base = public_base_url()
    if not base or not data:
        return None
    tok = thumb_token(user_id)
    _URL_THUMBS[tok] = bytes(data)
    return f"{base}/thumb/{tok}.jpg"


def get_url_thumb(tok):
    return _URL_THUMBS.get(tok)


_URL_BY_USER = {}  # user_id -> (url, ts)


def set_url_for_user(user_id, url):
    if url:
        _URL_BY_USER[user_id] = (url, time.time())


def get_url_for_user(user_id):
    item = _URL_BY_USER.get(user_id)
    if not item:
        return None
    url, ts = item
    if time.time() - ts > _CACHE_TTL:
        _URL_BY_USER.pop(user_id, None)
        return None
    # only return the URL if the bytes are still being served
    tok = thumb_token(user_id)
    if tok not in _URL_THUMBS:
        _URL_BY_USER.pop(user_id, None)
        return None
    return url


# ------------------------------------------------------------- template -----
def _read_template_file():
    candidates = []
    env_path = (os.getenv("PANEL_TEMPLATE_PATH") or "").strip()
    if env_path:
        candidates.append(env_path)
    base = Path(__file__).resolve().parent.parent / "assets"
    for name in ("panel_template.jpg", "panel_template.jpeg",
                 "panel_template.png", "panel_template.webp"):
        candidates.append(str(base / name))
    for path in candidates:
        try:
            if path and os.path.isfile(path):
                with open(path, "rb") as f:
                    return f.read()
        except Exception:
            continue
    return None


def push_template(data, circle=None):
    """Install a template at runtime (e.g. pushed from a selfbot).

    Only invalidates thumbnail/file_id caches. The avatar cache is kept so we
    don't re-download every user's profile photo on every inline query."""
    if not data:
        return
    data = bytes(data)
    circle = circle or DEFAULT_CIRCLE
    same = (_PUSHED.get("data") == data and _PUSHED.get("circle") == circle)
    _PUSHED["data"] = data
    _PUSHED["circle"] = circle
    if same and _TEMPLATE.get("data") is not None:
        return
    _TEMPLATE["ts"] = 0.0  # force reload on next read
    _THUMB_CACHE.clear()
    _FILEID_CACHE.clear()


def get_template():
    """Return (template_bytes, circle). Never returns (None, None)."""
    now = time.time()
    if _TEMPLATE["data"] and (now - _TEMPLATE["ts"]) < _TEMPLATE_TTL:
        return _TEMPLATE["data"], _TEMPLATE["circle"]

    env_circle = (os.getenv("PANEL_CIRCLE") or "").strip() or None
    data = _read_template_file()
    circle = None
    if data is None and _PUSHED["data"]:
        data = _PUSHED["data"]
        circle = _PUSHED["circle"]
    if data is None:
        data = draw_default_template()
        circle = DEFAULT_CIRCLE

    circle = env_circle or circle or DEFAULT_CIRCLE
    _TEMPLATE.update(data=data, circle=circle, ts=now)
    return data, circle


def draw_default_template(width=2048, height=768, circle=DEFAULT_CIRCLE):
    """Built-in dark neon banner used when no template file is present."""
    from PIL import Image, ImageDraw

    cx_f, cy_f, r_f = _parse_circle(circle)
    cx, cy = int(width * cx_f), int(height * cy_f)
    R = max(8, int(min(width, height) * r_f))

    img = Image.new("RGB", (width, height), (6, 6, 14))
    d = ImageDraw.Draw(img)
    for y in range(height):
        t = y / max(1, height - 1)
        d.line(
            [(0, y), (width, y)],
            fill=(int(10 + 6 * (1 - t)), int(8 + 4 * (1 - t)), int(30 + 34 * (1 - t))),
        )

    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for mult, alpha in ((1.75, 22), (1.55, 34), (1.32, 52), (1.12, 80)):
        rr = int(R * mult)
        gd.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=(120, 45, 255, alpha))
    img = Image.alpha_composite(img.convert("RGBA"), glow).convert("RGB")

    d = ImageDraw.Draw(img)
    d.ellipse((cx - R, cy - R, cx + R, cy + R),
              outline=(165, 95, 255), width=max(2, R // 55))
    ring = int(R * 1.05)
    d.ellipse((cx - ring, cy - ring, cx + ring, cy + ring),
              outline=(90, 165, 255), width=max(1, R // 130))

    # decorative accents (top-right / bottom-left), matching the reference look
    accent = (140, 80, 255)
    for i in range(4):
        x = width - int(width * 0.06) - i * int(width * 0.022)
        d.line([(x, int(height * 0.06)), (x + int(width * 0.012), int(height * 0.06))],
               fill=accent, width=max(2, height // 120))
    for i in range(4):
        x = int(width * 0.06) + i * int(width * 0.022)
        d.line([(x, int(height * 0.94)), (x + int(width * 0.012), int(height * 0.94))],
               fill=accent, width=max(2, height // 120))

    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


# ----------------------------------------------------------- composition ----
def _square_crop(img, circle, size=DEFAULT_THUMB_SIZE, margin=1.12):
    from PIL import Image
    W, H = img.size
    cx_f, cy_f, r_f = _parse_circle(circle)
    cx, cy = int(W * cx_f), int(H * cy_f)
    R = max(1, int(min(W, H) * r_f))
    side = min(int(2 * R * margin), W, H)
    side = max(side, 16)
    left = max(0, min(W - side, cx - side // 2))
    top = max(0, min(H - side, cy - side // 2))
    return img.crop((left, top, left + side, top + side)).resize(
        (size, size), Image.LANCZOS
    )


def compose_thumb(template_bytes, avatar_bytes, circle, size=DEFAULT_THUMB_SIZE):
    """Return a square JPEG thumbnail of the avatar inside the template's ring."""
    from PIL import Image, ImageDraw

    tmpl = Image.open(io.BytesIO(template_bytes)).convert("RGBA")
    W, H = tmpl.size
    cx_f, cy_f, r_f = _parse_circle(circle)
    cx, cy = int(W * cx_f), int(H * cy_f)
    R = max(1, int(min(W, H) * r_f))

    av = None
    if avatar_bytes:
        try:
            av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
        except Exception:
            av = None
    if av is None:
        av = Image.new("RGBA", (2 * R, 2 * R), (34, 34, 40, 255))

    side = min(av.width, av.height)
    av = av.crop((
        (av.width - side) // 2,
        (av.height - side) // 2,
        (av.width + side) // 2,
        (av.height + side) // 2,
    )).resize((2 * R, 2 * R), Image.LANCZOS)

    mask = Image.new("L", (2 * R, 2 * R), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, 2 * R - 1, 2 * R - 1), fill=255)

    px, py = cx - R, cy - R
    tmpl.paste(av, (px, py), mask)

    try:
        ring = max(2, R // 45)
        ImageDraw.Draw(tmpl).ellipse(
            (px, py, px + 2 * R, py + 2 * R),
            outline=(255, 255, 255, 190), width=ring,
        )
    except Exception:
        pass

    square = _square_crop(tmpl, circle, size=size)
    out = io.BytesIO()
    square.convert("RGB").save(out, format="JPEG", quality=90)
    return out.getvalue()
