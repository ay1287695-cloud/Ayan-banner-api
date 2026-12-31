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

# Prime 8 Base Canvas & Asset Alignment
PRIME8_CANVAS = 500
PRIME8_AV_SIZE = 396
PRIME8_AV_X = 52
PRIME8_AV_Y = 56
PRIME8_BADGE_WIDTH = 148
PRIME8_BADGE_X = 336
PRIME8_BADGE_Y = 20

# Prime 8 Banner & Name Alignment
PRIME8_BANNER_OFFSET_Y = 38     # ব্যানার ওপর থেকে মিনি ব্যানারের সমান নিচে নামবে
PRIME8_BANNER_HEIGHT = 330       # ব্যানারের উচ্চতা
PRIME8_NAME_FONT_SIZE = 88       # নামের ফন্ট সাইজ
PRIME8_NAME_SHIFT_X = 100        # নাম হালকা ডানে সরানোর মাপ
PRIME8_NAME_OFFSET_Y = 32        # নাম নরমালের মতো ওপরের দিকে বসানোর মাপ
# =======================================================

# Exact Prime Level total points thresholds
PRIME_THRESHOLDS = [
    (8, 200000),
    (7, 120000),
    (6, 60000),
    (5, 30000),
    (4, 10000),
    (3, 3000),
    (2, 1000),
    (1, 100),
]

INFO_API_URL = os.environ.get("INFO_API_URL", "https://ayan-ob55-info.vercel.app/info").strip()

BASE64 = "aHR0cHM6Ly9jZG4uanNkZWxpdnIubmV0L2doL1NoYWhHQ3JlYXRvci9pY29uQG1haW4vUE5H"
ICON_CDN_URL = base64.b64decode(BASE64).decode("utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRAMES_DIR = os.path.join(BASE_DIR, "frames")
PRIME8_FRAME_PATH = os.path.join(FRAMES_DIR, "prime8_frame.png")
PRIME8_BADGE_PATH = os.path.join(FRAMES_DIR, "prime8_badge.png")

FONT_BOLD_PATH = os.path.join(BASE_DIR, "arial_unicode_bold.otf")
FONT_REGULAR_PATH = os.path.join(BASE_DIR, "NotoSansCherokee.ttf")

HTTP_TIMEOUT = httpx.Timeout(connect=6.0, read=15.0, write=10.0, pool=10.0)
LANCZOS_FILTER = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS

app = FastAPI(title="Ayan Banner API (OB56 + Prime 8)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ================= FONT & TEXT HELPERS =================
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


def _to_int(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    if isinstance(val, int):
        return val
    s = re.sub(r"[^\d]", "", str(val))
    return int(s) if s else 0


def _calc_prime_level(prime_level_raw: int, prime_points: int) -> int:
    pts_lvl = 0
    if prime_points > 0:
        for lvl, req in PRIME_THRESHOLDS:
            if prime_points >= req:
                pts_lvl = lvl
                break
    raw_lvl = prime_level_raw if (1 <= prime_level_raw <= 8) else 0
    return max(pts_lvl, raw_lvl)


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

    # Extract REAL Prime Level from raw_all_fields["1"]["76"]["2"]
    prime_level_raw = 0
    prime_points = 0
    raw_tree = raw.get("raw_all_fields") if isinstance(raw.get("raw_all_fields"), dict) else {}
    raw_basic = raw_tree.get("1") if isinstance(raw_tree.get("1"), dict) else {}
    raw_f76 = raw_basic.get("76") if isinstance(raw_basic.get("76"), dict) else {}
    has_real_f76 = "2" in raw_f76
    if has_real_f76:
        prime_level_raw = _to_int(raw_f76.get("2"))

    for p_key in ("prime_info", "primeInfo", "PrimeInfo"):
        p_obj = payload.get(p_key) or raw.get(p_key)
        if isinstance(p_obj, dict):
            if not has_real_f76:
                prime_level_raw = _to_int(_pick_val([p_obj], ["prime_level", "primeLevel", "level", "prime"], 0))
            prime_points = _to_int(_pick_val([p_obj], ["prime_points", "primePoints", "points", "point"], 0))
            break

    prime_level = prime_level_raw if has_real_f76 else _calc_prime_level(prime_level_raw, prime_points)
    is_prime8 = bool(prime_level >= 8)

    # Free Fire ID rule: 901... = Banner, 902... = Avatar
    av_s = str(avatar_id or "").strip()
    bn_s = str(banner_id or "").strip()
    if (av_s.startswith("901") and bn_s.startswith("902")) or (av_s.startswith("901") and not bn_s.startswith("901")) or (bn_s.startswith("902") and not av_s.startswith("902")):
        avatar_id, banner_id = banner_id, avatar_id

    avatar_url = _pick_val(basic_sources, ["avatarUrl", "avatar_url", "headPicUrl"], "")
    banner_url = _pick_val(basic_sources, ["bannerUrl", "banner_url", "bannerPicUrl"], "")

    if not name and level is None and not avatar_id and not banner_id:
        return {}

    return {
        "AccountName": _clean_render_text(name) or "Unknown",
        "AccountLevel": str(level if level is not None else "0"),
        "PrimeLevel": prime_level,
        "PrimePoints": prime_points,
        "IsPrime8": is_prime8,
        "AvatarId": avatar_id or 0,
        "BannerId": banner_id or 0,
        "AvatarUrl": str(avatar_url or ""),
        "BannerUrl": str(banner_url or ""),
    }


# ================= HTTP FETCHERS =================
async def fetch_info(client: httpx.AsyncClient, uid: str, region: Optional[str] = None, retries: int = 3) -> Dict[str, Any]:
    params: Dict[str, str] = {"uid": str(uid).strip(), "raw": "1"}
    if region:
        r_clean = str(region).strip().upper()
        params["region"] = r_clean
        params["server"] = r_clean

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


def _crop_avatar_square(avatar_bytes: Optional[bytes], target_height: int = 400) -> Image.Image:
    avatar_img = bytes_to_image(avatar_bytes)
    zoom_size = int(target_height * AVATAR_ZOOM)
    avatar_img = avatar_img.resize((zoom_size, zoom_size), LANCZOS_FILTER)

    center_x = zoom_size // 2
    center_y = zoom_size // 2
    half_target = target_height // 2

    left = center_x - half_target - AVATAR_SHIFT_X
    top = center_y - half_target - AVATAR_SHIFT_Y
    right = left + target_height
    bottom = top + target_height

    return avatar_img.crop((left, top, right, bottom))


def _compose_prime8_avatar(avatar_bytes: Optional[bytes], canvas_size: int = 500, for_banner: bool = False) -> Image.Image:
    S = PRIME8_CANVAS
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 1. Avatar inside frame
    av = _crop_avatar_square(avatar_bytes, PRIME8_AV_SIZE)
    canvas.paste(av, (PRIME8_AV_X, PRIME8_AV_Y), av)

    # 2. Frame overlay
    if os.path.exists(PRIME8_FRAME_PATH):
        frame_img = Image.open(PRIME8_FRAME_PATH).convert("RGBA").resize((S, S), LANCZOS_FILTER)
        canvas = Image.alpha_composite(canvas, frame_img)

    # 3. Badge overlay
    if os.path.exists(PRIME8_BADGE_PATH):
        badge_img = Image.open(PRIME8_BADGE_PATH).convert("RGBA")
        alpha_bbox = badge_img.getchannel("A").getbbox()
        if alpha_bbox:
            badge_img = badge_img.crop(alpha_bbox)
        bw = PRIME8_BADGE_WIDTH
        bh = max(1, int(bw * (badge_img.height / badge_img.width)))
        badge_img = badge_img.resize((bw, bh), LANCZOS_FILTER)
        badge_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        badge_layer.paste(badge_img, (PRIME8_BADGE_X, PRIME8_BADGE_Y), badge_img)
        canvas = Image.alpha_composite(canvas, badge_layer)

    # /mini রিকোয়েস্টে ফুল আন-ক্রপড ফ্রেম যাবে
    if not for_banner:
        if canvas_size != S:
            return canvas.resize((canvas_size, canvas_size), LANCZOS_FILTER)
        return canvas

    # /banner রিকোয়েস্টে ফ্রেমের চারপাশের অপ্রয়োজনীয় স্বচ্ছ অংশ বাদ দিয়ে উচ্চতা সমান করবে
    bbox = canvas.getchannel("A").getbbox()
    if bbox:
        pad = 2
        b_left = max(0, bbox[0] - pad)
        b_top = max(0, bbox[1] - pad)
        b_right = min(S, bbox[2] + pad)
        b_bottom = min(S, bbox[3] + pad)
        trimmed = canvas.crop((b_left, b_top, b_right, b_bottom))
    else:
        trimmed = canvas

    t_w, t_h = trimmed.size
    scale = canvas_size / float(t_h) if t_h else 1.0
    out_w = max(1, int(t_w * scale))
    out_h = canvas_size

    return trimmed.resize((out_w, out_h), LANCZOS_FILTER)


# ================= IMAGE PROCESS =================
def process_banner_image(
    data: Dict[str, Any],
    avatar_bytes: Optional[bytes],
    banner_bytes: Optional[bytes],
) -> io.BytesIO:
    TARGET_HEIGHT = 400
    is_prime8 = bool(data.get("IsPrime8"))

    banner_img = bytes_to_image(banner_bytes)
    level = str(data.get("AccountLevel", "0"))
    name = _clean_render_text(data.get("AccountName", "Unknown")) or "Unknown"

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

    if is_prime8 and os.path.exists(PRIME8_FRAME_PATH):
        avatar_img = _compose_prime8_avatar(avatar_bytes, TARGET_HEIGHT, for_banner=True)
        av_w, _ = avatar_img.size

        banner_offset_y = PRIME8_BANNER_OFFSET_Y
        banner_h = PRIME8_BANNER_HEIGHT
        new_banner_w = max(600, int(banner_h * (b_w / b_h) * 2) if b_h else 800)
        banner_img = banner_img.resize((new_banner_w, banner_h), LANCZOS_FILTER)

        banner_overlap = 35
        banner_paste_x = max(0, av_w - banner_overlap)
        final_w = banner_paste_x + new_banner_w

        # সলিড ব্ল্যাক ব্যাকগ্রাউন্ড
        combined = Image.new("RGBA", (final_w, TARGET_HEIGHT), (0, 0, 0, 255))

        # ১. ব্যানার পেস্ট
        combined.paste(banner_img, (banner_paste_x, banner_offset_y))
        # ২. ফ্রেমসহ সম্পূর্ণ মিনি ব্যানার উপরে পেস্ট
        combined.paste(avatar_img, (0, 0), avatar_img)

        # ✅ নাম হালকা ডানে এবং নরমাল ব্যানারের মতো ওপরে প্লেস করা হলো
        text_x = banner_paste_x + PRIME8_NAME_SHIFT_X
        name_y = banner_offset_y + PRIME8_NAME_OFFSET_Y
        name_font_size = PRIME8_NAME_FONT_SIZE
        lvl_box_y = banner_offset_y + banner_h
    else:
        new_banner_w = max(600, int(TARGET_HEIGHT * (b_w / b_h) * 2) if b_h else 800)
        banner_img = banner_img.resize((new_banner_w, TARGET_HEIGHT), LANCZOS_FILTER)

        avatar_img = _crop_avatar_square(avatar_bytes, TARGET_HEIGHT)
        av_w, _ = avatar_img.size
        final_w = av_w + new_banner_w
        combined = Image.new("RGBA", (final_w, TARGET_HEIGHT), (0, 0, 0, 255))
        combined.paste(avatar_img, (0, 0), avatar_img)
        combined.paste(banner_img, (av_w, 0), banner_img)

        text_x = av_w + 65
        name_y = 40
        name_font_size = 105
        lvl_box_y = TARGET_HEIGHT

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
            sz -= 6
            fnt = load_font(sz, bold=True)
        return fnt

    max_text_w = max(200, new_banner_w - 130)
    font_large = fit_font(name, name_font_size, 45, max_text_w)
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

    safe_text(draw, text_x, name_y, name, font_large, stroke=4)

    lvl_text = f"Lvl.{level}"
    bbox = draw.textbbox((0, 0), lvl_text, font=font_level)
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]

    draw.rectangle(
        [final_w - w - 60, lvl_box_y - h - 35, final_w, lvl_box_y],
        fill="black",
    )
    draw.text(
        (final_w - w - 30, lvl_box_y - h - 25),
        lvl_text,
        font=font_level,
        fill="white",
    )

    img_io = io.BytesIO()
    combined.save(img_io, "PNG")
    img_io.seek(0)
    return img_io


def process_mini_image(avatar_bytes: bytes, is_prime8: bool = False) -> io.BytesIO:
    if is_prime8 and os.path.exists(PRIME8_FRAME_PATH):
        out_img = _compose_prime8_avatar(avatar_bytes, PRIME8_CANVAS, for_banner=False)
    else:
        out_img = _crop_avatar_square(avatar_bytes, 400)
    img_io = io.BytesIO()
    out_img.save(img_io, "PNG")
    img_io.seek(0)
    return img_io


# ================= ROUTES =================
@app.get("/")
async def home():
    return {
        "status": "Banner API Running (OB56 + Prime 8)",
        "info_api": INFO_API_URL,
        "prime8_assets": {
            "frame": os.path.exists(PRIME8_FRAME_PATH),
            "badge": os.path.exists(PRIME8_BADGE_PATH),
        },
        "endpoints": {
            "full_banner": "/banner?uid=UID",
            "mini_avatar": "/mini?uid=UID",
            "debug": "/debug?uid=UID",
        },
    }


@app.get("/debug")
async def debug_info(uid: str = Query(...), region: Optional[str] = Query(None)):
    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}, timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
        raw = await fetch_info(client, uid, region=region)
    parsed = _extract_player_data(raw)
    return {
        "parsed": parsed,
        "prime8_assets": {
            "frame": os.path.exists(PRIME8_FRAME_PATH),
            "badge": os.path.exists(PRIME8_BADGE_PATH),
        },
        "raw": raw,
    }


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

        avatar_bytes = await fetch_image_bytes(client, banner_data.get("AvatarId"), banner_data.get("AvatarUrl", ""))
        if not avatar_bytes:
            raise HTTPException(status_code=404, detail="Avatar image not found")

    try:
        img_io = await asyncio.to_thread(process_mini_image, avatar_bytes, bool(banner_data.get("IsPrime8")))
    except Exception:
        raise HTTPException(status_code=500, detail="Invalid avatar image")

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