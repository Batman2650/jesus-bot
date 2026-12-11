"""Panel thumbnail composition: paste user avatar into a circle on a user template."""
import io
import time

_THUMB_CACHE = {}     # user_id -> (bytes, ts)   composed thumbnails
_FILEID_CACHE = {}    # user_id -> (file_id, ts)  pre-uploaded thumbnail
_TEMPLATE_CACHE = {}  # user_id -> (bytes, ts)    raw template photo
_CIRCLE_CACHE = {}    # user_id -> (str, ts)
_AVATAR_CACHE = {}    # user_id -> (bytes, ts)
_CACHE_TTL = 300      # seconds


def set_template(user_id, data, circle):
    _TEMPLATE_CACHE[user_id] = (bytes(data), time.time())
    _CIRCLE_CACHE[user_id] = (circle or "0.5,0.5,0.28", time.time())
    # New template/circle → previous composed thumbnail is stale
    _THUMB_CACHE.pop(user_id, None)
    _FILEID_CACHE.pop(user_id, None)


def get_template(user_id):
    item = _TEMPLATE_CACHE.get(user_id)
    if not item:
        return None, None
    data, ts = item
    if time.time() - ts > _CACHE_TTL:
        _TEMPLATE_CACHE.pop(user_id, None)
        return None, None
    circle = _CIRCLE_CACHE.get(user_id, ("0.5,0.5,0.28", ts))[0]
    return data, circle


def set_avatar(user_id, data):
    _AVATAR_CACHE[user_id] = (bytes(data), time.time())


def get_avatar(user_id):
    item = _AVATAR_CACHE.get(user_id)
    if not item:
        return None
    data, ts = item
    if time.time() - ts > _CACHE_TTL:
        _AVATAR_CACHE.pop(user_id, None)
        return None
    return data


def stash_thumb(user_id, data):
    if data:
        _THUMB_CACHE[user_id] = (bytes(data), time.time())


def pop_fresh_thumb(user_id):
    item = _THUMB_CACHE.get(user_id)
    if not item:
        return None
    data, ts = item
    if time.time() - ts > _CACHE_TTL:
        _THUMB_CACHE.pop(user_id, None)
        return None
    return data


def cached_file_id(user_id):
    item = _FILEID_CACHE.get(user_id)
    if not item:
        return None
    fid, ts = item
    if time.time() - ts > _CACHE_TTL:
        _FILEID_CACHE.pop(user_id, None)
        return None
    return fid


def set_file_id(user_id, file_id):
    if file_id:
        _FILEID_CACHE[user_id] = (file_id, time.time())


def compose_thumb(template_bytes, avatar_bytes, circle):
    """Compose `avatar_bytes` into a circular cut-out of `template_bytes`.

    circle = 'cx,cy,r' as fractions of template width/height.
    Returns JPEG bytes.
    """
    from PIL import Image, ImageDraw
    tmpl = Image.open(io.BytesIO(template_bytes)).convert("RGBA")
    W, H = tmpl.size
    try:
        cx_f, cy_f, r_f = [float(x) for x in (circle or "0.5,0.5,0.28").split(",")]
    except Exception:
        cx_f, cy_f, r_f = 0.5, 0.5, 0.28
    R = max(1, int(min(W, H) * r_f))

    av = None
    if avatar_bytes:
        try:
            av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
        except Exception:
            av = None
    if av is None:
        av = Image.new("RGBA", (2 * R, 2 * R), (36, 36, 36, 255))

    side = min(av.width, av.height)
    av = av.crop((
        (av.width - side) // 2,
        (av.height - side) // 2,
        (av.width + side) // 2,
        (av.height + side) // 2,
    ))
    av = av.resize((2 * R, 2 * R), Image.LANCZOS)

    mask = Image.new("L", (2 * R, 2 * R), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, 2 * R - 1, 2 * R - 1), fill=255)

    px = int(W * cx_f) - R
    py = int(H * cy_f) - R
    tmpl.paste(av, (px, py), mask)

    try:
        ring = max(2, R // 40)
        ImageDraw.Draw(tmpl).ellipse(
            (px, py, px + 2 * R, py + 2 * R),
            outline=(255, 255, 255, 200), width=ring,
        )
    except Exception:
        pass

    out = io.BytesIO()
    tmpl.convert("RGB").save(out, format="JPEG", quality=88)
    return out.getvalue()
