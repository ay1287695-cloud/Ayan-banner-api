import io
import os
import re
import asyncio
import base64
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, Response, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image, ImageDraw, ImageFont

# ================= ADJUSTMENT SETTINGS =================
AVATAR_ZOOM = 1.26
AVATAR_SHIFT_Y = 0
AVATAR_SHIFT_X = 0

BANNER_START_X = 0.25
BANNER_START_Y = 0.29
BANNER_END_X = 0.81
BANNER_END_Y = 0.65
# =======================================================

INFO_API_URL = os.environ.get("INFO_API_URL", "https://ayan-ob55-info.vercel.app/info").strip()

BASE64 = "aHR0cHM6Ly9jZG4uanNkZWxpdnIubmV0L2doL1NoYWhHQ3JlYXRvci9pY29uQG1haW4vUE5H"
ICON_CDN_URL = base64.b64decode(BASE64).decode("utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FONT_BOLD_PATH = os.path.join(BASE_DIR, "arial_unicode_bold.otf")
FONT_REGULAR_PATH = os.path.join(BASE_DIR, "NotoSansCherokee.ttf")

HTTP_TIMEOUT = httpx.Timeout(connect=6.0, read=15.0, write=10.0, pool=10.0)
LANCZOS_FILTER = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS

app = FastAPI(title="Ayan Banner API (OB56)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ================= FONT LOADER =================
def load_font(size: int, bold: bool = False):
    candidates = [FONT_BOLD_PATH, FONT_REGULAR_PATH] if bold else [FONT_REGULAR_PATH, FONT_BOLD_PATH]
    for path in candidates:
        try:
            if os.path.exists(path):
                return ImageFont.truetype(path, size)
        except Exception:
            pass
    return ImageFont.load_default()


def _clean_render_text(t: Any) -> str:
    s = re.sub(r"[\uE000-\uF8FF]", "", str(t or ""))
    return s.strip()


# ================= DATA EXTRACTION =================
def _pick_val(sources: List[Dict[str, Any]], keys: List[str], default: Any = None):
    for src in sources:
        if not isinstance(src, dict):
            continue
        for k in keys:
            if k in src and src[k] not in (None, ""):
                return src[k]
        lower_map = {str(sk).lower(): sv for sk, sv in src.items()}
        for k in keys:
            val = lower_map.get(k.lower())
            if val not in (None, ""):
                return val
    return default


def _deep_find_key(obj: Any, keys: List[str], depth: int = 0):
    if depth > 5:
        return None
    if isinstance(obj, dict):
        lower_map = {str(k).lower(): v for k, v in obj.items()}
        for k in keys:
            v = lower_map.get(k.lower())
            if v not in (None, "", 0) and not isinstance(v, (dict, list)):
                return v
        for v in obj.values():
            if isinstance(v, (dict, list)):
                res = _deep_find_key(v, keys, depth + 1)
                if res not in (None, "", 0):
                    return res
    elif isinstance(obj, list):
        for item in obj:
            res = _deep_find_key(item, keys, depth + 1)
            if res not in (None, "", 0):
                return res
    return None


def _extract_player_data(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}

    payload = raw
    for wrap_key in ("data", "result", "player", "response"):
        sub = raw.get(wrap_key)
        if isinstance(sub, dict) and sub:
            payload = sub
            break

    basic_keys = ("BasicInformation", "basicInfo", "basic_info", "AccountInfo", "accountInfo", "playerInfo", "info")
    profile_keys = ("profileInfo", "ProfileInfo", "socialInfo", "equipped", "EquippedItems")

    basic_sources: List[Dict[str, Any]] = []
    for k in basic_keys:
        if isinstance(payload.get(k), dict):
            basic_sources.append(payload[k])
    for k in profile_keys:
        if isinstance(payload.get(k), dict):
            basic_sources.append(payload[k])
    basic_sources.append(payload)
    if payload is not raw:
        basic_sources.append(raw)

    name = _pick_val(basic_sources, ["Name", "AccountName", "nickname", "nick", "playerName", "name"], "")
    level = _pick_val(basic_sources, ["Level", "AccountLevel", "level", "lvl"], None)
    avatar_id = _pick_val(basic_sources, ["AvatarId", "AccountAvatarId", "headPic", "avatarId", "avatar_id", "avatar", "head_pic"], 0)
    banner_id = _pick_val(basic_sources, ["BannerId", "AccountBannerId", "bannerId", "banner_id", "banner", "bannerPic"], 0)
    pin_id = _pick_val(basic_sources, ["PinId", "pinId", "pin_id", "pin"], 0)
    if not pin_id:
        pin_id = _deep_find_key(raw, ["PinId", "pinId", "pin_id"]) or 0

    # Free Fire ID rule: 901... = Banner, 902... = Avatar
    av_s = str(avatar_id or "").strip()
    bn_s = str(banner_id or "").strip()
    if (av_s.startswith("901") and bn_s.startswith("902")) or (av_s.startswith("901") and not bn_s.startswith("901")) or (bn_s.startswith("902") and not av_s.startswith("902")):
        avatar_id, banner_id = banner_id, avatar_id

    avatar_url = _pick_val(basic_sources, ["avatarUrl", "avatar_url", "headPicUrl"], "")
    banner_url = _pick_val(basic_sources, ["bannerUrl", "banner_url", "bannerPicUrl"], "")
    pin_url = _pick_val(basic_sources, ["pinUrl", "pin_url"], "")

    if not name and level is None and not avatar_id and not banner_id:
        return {}

    return {
        "AccountName": _clean_render_text(name) or "Unknown",
        "AccountLevel": str(level if level is not None else "0"),
        "AvatarId": avatar_id or 0,
        "BannerId": banner_id or 0,
        "PinId": pin_id or 0,
        "AvatarUrl": str(avatar_url or ""),
        "BannerUrl": str(banner_url or ""),
        "PinUrl": str(pin_url or ""),
    }


# ================= HTTP FETCHERS =================
async def fetch_info(client: httpx.AsyncClient, uid: str, region: Optional[str] = None, retries: int = 3) -> Dict[str, Any]:
    params: Dict[str, str] = {"uid": str(uid).strip()}
    if region:
        params["region"] = str(region).strip().upper()

    last_err = "Unknown error"
    for attempt in range(1, retries + 1):
        try:
            resp = await client.get(INFO_API_URL, params=params)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and str(data.get("status", "")).lower() == "error":
                    raise HTTPException(status_code=404, detail=data.get("error") or "Account not found")
                if isinstance(data, dict) and data.get("error") and not any(
                    k in data for k in ("BasicInformation", "basicInfo", "AccountInfo", "nickname", "Name", "data")
                ):
                    raise HTTPException(status_code=404, detail=str(data.get("error")))
                return data
            if resp.status_code in (400, 404):
                raise HTTPException(status_code=404, detail=f"Account not found (HTTP {resp.status_code})")
            last_err = f"Info API HTTP {resp.status_code}"
        except HTTPException:
            raise
        except httpx.TimeoutException:
            last_err = "Info API timeout"
        except httpx.RequestError as e:
            last_err = f"Info API request failed: {e}"
        except ValueError:
            last_err = "Info API returned invalid JSON"

        if attempt < retries:
            await asyncio.sleep(0.5 * attempt)

    raise HTTPException(status_code=502, detail=last_err)


async def fetch_image_bytes(client: httpx.AsyncClient, item_id: Any, direct_url: str = "") -> Optional[bytes]:
    urls: List[str] = []
    if direct_url and str(direct_url).startswith("http"):
        urls.append(str(direct_url))
    sid = str(item_id or "").strip()
    if sid and sid != "0" and sid.lower() != "none":
        urls.append(f"{ICON_CDN_URL}/{sid}.png")

    for url in urls:
        try:
            resp = await client.get(url, timeout=httpx.Timeout(6.0, connect=3.0))
            if resp.status_code == 200 and resp.content and len(resp.content) > 50:
                return resp.content
        except Exception:
            pass
    return None


def bytes_to_image(img_bytes: Optional[bytes]) -> Image.Image:
    if img_bytes:
        try:
            return Image.open(io.BytesIO(img_bytes)).convert("RGBA")
        except Exception:
            pass
    return Image.new("RGBA", (100, 100), (0, 0, 0, 0))


# ================= IMAGE PROCESS =================
def process_banner_image(
    data: Dict[str, Any],
    avatar_bytes: Optional[bytes],
    banner_bytes: Optional[bytes],
) -> io.BytesIO:
    avatar_img = bytes_to_image(avatar_bytes)
    banner_img = bytes_to_image(banner_bytes)

    level = str(data.get("AccountLevel", "0"))
    name = _clean_render_text(data.get("AccountName", "Unknown")) or "Unknown"

    TARGET_HEIGHT = 400

    # Avatar crop
    zoom_size = int(TARGET_HEIGHT * AVATAR_ZOOM)
    avatar_img = avatar_img.resize((zoom_size, zoom_size), LANCZOS_FILTER)

    center_x = zoom_size // 2
    center_y = zoom_size // 2
    half_target = TARGET_HEIGHT // 2

    left = center_x - half_target - AVATAR_SHIFT_X
    top = center_y - half_target - AVATAR_SHIFT_Y
    right = left + TARGET_HEIGHT
    bottom = top + TARGET_HEIGHT

    avatar_img = avatar_img.crop((left, top, right, bottom))
    av_w, _ = avatar_img.size

    # Banner crop
    b_w, b_h = banner_img.size
    if b_w > 50 and b_h > 50:
        banner_img = banner_img.rotate(3, expand=True)
        b_w, b_h = banner_img.size

        crop_left = b_w * BANNER_START_X
        crop_top = b_h * BANNER_START_Y
        crop_right = b_w * BANNER_END_X
        crop_bottom = b_h * BANNER_END_Y
        banner_img = banner_img.crop((crop_left, crop_top, crop_right, crop_bottom))

    b_w, b_h = banner_img.size
    new_banner_w = max(600, int(TARGET_HEIGHT * (b_w / b_h) * 2) if b_h else 800)
    banner_img = banner_img.resize((new_banner_w, TARGET_HEIGHT), LANCZOS_FILTER)

    final_w = av_w + new_banner_w
    combined = Image.new("RGBA", (final_w, TARGET_HEIGHT), (18, 22, 32, 255))

    combined.paste(avatar_img, (0, 0), avatar_img)
    combined.paste(banner_img, (av_w, 0), banner_img)

    draw = ImageDraw.Draw(combined)

    def fit_font(text_val: str, start_size: int, min_size: int, max_w: int):
        sz = start_size
        fnt = load_font(sz, bold=True)
        while sz > min_size and text_val:
            try:
                box = draw.textbbox((0, 0), text_val, font=fnt)
                if (box[2] - box[0]) <= max_w:
                    break
            except Exception:
                break
            sz -= 8
            fnt = load_font(sz, bold=True)
        return fnt

    max_text_w = max(200, new_banner_w - 90)
    font_large = fit_font(name, 125, 65, max_text_w)
    font_level = load_font(50, bold=True)

    def safe_text(draw_obj, x, y, text, font, stroke=4):
        if not text:
            return
        try:
            draw_obj.text((x, y), text, font=font, fill="white", stroke_width=stroke, stroke_fill="black")
        except TypeError:
            for dx in range(-stroke, stroke + 1):
                for dy in range(-stroke, stroke + 1):
                    draw_obj.text((x + dx, y + dy), text, font=font, fill="black")
            draw_obj.text((x, y), text, font=font, fill="white")

    # Name centered cleanly on banner (no guild)
    try:
        nb = draw.textbbox((0, 0), name, font=font_large)
        name_y = max(40, (TARGET_HEIGHT - (nb[3] - nb[1])) // 2 - 20)
    except Exception:
        name_y = 115
    safe_text(draw, av_w + 65, name_y, name, font_large, stroke=4)

    lvl_text = f"Lvl.{level}"
    bbox = draw.textbbox((0, 0), lvl_text, font=font_level)
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]

    draw.rectangle(
        [final_w - w - 60, TARGET_HEIGHT - h - 50, final_w, TARGET_HEIGHT],
        fill="black",
    )
    draw.text(
        (final_w - w - 30, TARGET_HEIGHT - h - 40),
        lvl_text,
        font=font_level,
        fill="white",
    )

    img_io = io.BytesIO()
    combined.save(img_io, "PNG")
    img_io.seek(0)
    return img_io


def process_mini_image(pin_bytes: bytes) -> io.BytesIO:
    pin_img = Image.open(io.BytesIO(pin_bytes)).convert("RGBA")
    if pin_img.width < 200 or pin_img.height < 200:
        pin_img = pin_img.resize((256, 256), LANCZOS_FILTER)
    img_io = io.BytesIO()
    pin_img.save(img_io, "PNG")
    img_io.seek(0)
    return img_io


# ================= ROUTES =================
@app.get("/")
async def home():
    return {
        "status": "Banner API Running (OB56)",
        "info_api": INFO_API_URL,
        "endpoints": {
            "full_banner": "/banner?uid=UID",
            "mini_banner": "/mini?uid=UID",
            "debug": "/debug?uid=UID",
        },
    }


@app.get("/debug")
async def debug_info(uid: str = Query(...), region: Optional[str] = Query(None)):
    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}, timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
        raw = await fetch_info(client, uid, region=region)
    parsed = _extract_player_data(raw)
    return {"parsed": parsed, "raw": raw}


@app.get("/mini")
async def get_mini_banner(uid: str = Query(...), region: Optional[str] = Query(None)):
    uid_clean = str(uid or "").strip()
    if not uid_clean or not uid_clean.isdigit():
        raise HTTPException(status_code=400, detail="Valid numeric UID required")

    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}, timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
        raw = await fetch_info(client, uid_clean, region=region)
        banner_data = _extract_player_data(raw)
        if not banner_data:
            raise HTTPException(status_code=404, detail="Account not found")

        pin_id = banner_data.get("PinId")
        pin_url = banner_data.get("PinUrl", "")
        if (not pin_id or str(pin_id) == "0") and not pin_url:
            raise HTTPException(status_code=404, detail="No mini banner (Pin) equipped on this UID")

        pin_bytes = await fetch_image_bytes(client, pin_id, pin_url)
        if not pin_bytes:
            raise HTTPException(status_code=404, detail="Mini banner image not found")

    try:
        img_io = await asyncio.to_thread(process_mini_image, pin_bytes)
    except Exception:
        raise HTTPException(status_code=500, detail="Invalid mini banner image")

    return Response(
        content=img_io.getvalue(),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=300"},
    )


@app.get("/banner")
@app.get("/shappno-banner")
async def get_banner(uid: str = Query(...), region: Optional[str] = Query(None)):
    uid_clean = str(uid or "").strip()
    if not uid_clean or not uid_clean.isdigit():
        raise HTTPException(status_code=400, detail="Valid numeric UID required")

    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}, timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
        raw = await fetch_info(client, uid_clean, region=region)
        banner_data = _extract_player_data(raw)
        if not banner_data:
            raise HTTPException(status_code=404, detail="Account not found in Info API response")

        avatar, banner = await asyncio.gather(
            fetch_image_bytes(client, banner_data.get("AvatarId"), banner_data.get("AvatarUrl", "")),
            fetch_image_bytes(client, banner_data.get("BannerId"), banner_data.get("BannerUrl", "")),
        )

    img_io = await asyncio.to_thread(process_banner_image, banner_data, avatar, banner)

    return Response(
        content=img_io.getvalue(),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=300"},
    )