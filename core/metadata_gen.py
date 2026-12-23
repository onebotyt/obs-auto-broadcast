"""Metadata & thumbnail generator for manual OBS starts and fallbacks.

When you tell Antigravity to "start streaming", Antigravity itself generates the
title, description, tags, and thumbnail image (passed straight to go_live.py).
This module provides:
  1. Optional Gemini API fallback when you click Start Streaming manually in OBS.
  2. Clean template fallback + Pillow 1280x720 thumbnail renderer (<2 MB JPEG).
"""

from __future__ import annotations

import json
import textwrap
from datetime import datetime
from pathlib import Path
from typing import Any

from core.config import PROJECT_ROOT


def _load_bold_font(size: int) -> Any:
    """Pick a crisp bold font on Windows, macOS, or Linux."""
    from PIL import ImageFont

    candidates = [
        # Windows
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/impact.ttf",
        # Linux
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        # macOS
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ]
    for font_path in candidates:
        if Path(font_path).exists():
            try:
                return ImageFont.truetype(font_path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def render_styled_thumbnail(
    title: str,
    output_path: str | Path,
    category: str | None = None,
    background_image: str | Path | None = None,
) -> Path:
    """Render a bold 1280x720 JPEG thumbnail (<2 MB) using Pillow."""
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

    width, height = 1280, 720
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    bg_path = Path(background_image) if background_image else None
    if bg_path and bg_path.exists():
        base = Image.open(bg_path).convert("RGB")
        # Cover-crop to 16:9
        src_ratio = base.width / max(base.height, 1)
        tgt_ratio = width / height
        if src_ratio > tgt_ratio:
            new_w = int(base.height * tgt_ratio)
            left = (base.width - new_w) // 2
            base = base.crop((left, 0, left + new_w, base.height))
        else:
            new_h = int(base.width / tgt_ratio)
            top = (base.height - new_h) // 2
            base = base.crop((0, top, base.width, top + new_h))
        base = base.resize((width, height), Image.Resampling.LANCZOS)
        base = ImageEnhance.Brightness(base).enhance(0.68)
        base = ImageEnhance.Contrast(base).enhance(1.15)
        base = base.filter(ImageFilter.GaussianBlur(radius=1.2))
    else:
        # High-contrast modern gradient backdrop
        base = Image.new("RGB", (width, height), (15, 20, 38))
        px = base.load()
        for y in range(height):
            t = y / (height - 1)
            for x in range(0, width, 4):
                s = x / (width - 1)
                r = int(14 + 78 * s * (1 - 0.35 * t))
                g = int(18 + 26 * (1 - t) + 18 * s)
                b = int(42 + 95 * (1 - s * 0.5) + 30 * t)
                px[x, y] = (r, g, b)
                if x + 1 < width:
                    px[x + 1, y] = (r, g, b)
                if x + 2 < width:
                    px[x + 2, y] = (r, g, b)
                if x + 3 < width:
                    px[x + 3, y] = (r, g, b)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Dark vignette strip on bottom-left for strong text readability
    for y in range(height):
        alpha = int(185 * max(0.0, (y - height * 0.25) / (height * 0.75)))
        draw.line([(0, y), (width, y)], fill=(8, 10, 18, alpha))

    # Accent side bar
    draw.rectangle([48, 52, 60, height - 52], fill=(255, 62, 62, 240))

    # LIVE badge (dynamically sized for consistent padding across OS fonts)
    badge_font = _load_bold_font(34)
    live_bbox = draw.textbbox((0, 0), "LIVE", font=badge_font)
    live_w = live_bbox[2] - live_bbox[0]
    live_h = live_bbox[3] - live_bbox[1]
    badge_x1, badge_y1 = 88, 60
    badge_y2 = 114
    badge_x2 = badge_x1 + 20 + 18 + 12 + live_w + 22
    badge_cy = (badge_y1 + badge_y2) // 2
    draw.rounded_rectangle([badge_x1, badge_y1, badge_x2, badge_y2], radius=10, fill=(235, 40, 40, 255))
    draw.ellipse([badge_x1 + 20, badge_cy - 9, badge_x1 + 38, badge_cy + 9], fill=(255, 255, 255, 255))
    draw.text((badge_x1 + 50, badge_cy - live_h // 2 - live_bbox[1]), "LIVE", font=badge_font, fill=(255, 255, 255, 255))

    # Category pill
    if category:
        cat_text = category.strip().upper()[:28]
        cat_font = _load_bold_font(26)
        bbox = draw.textbbox((0, 0), cat_text, font=cat_font)
        cat_h = bbox[3] - bbox[1]
        pill_x1 = badge_x2 + 20
        pill_w = (bbox[2] - bbox[0]) + 44
        pill_y1, pill_y2 = 64, 110
        pill_cy = (pill_y1 + pill_y2) // 2
        draw.rounded_rectangle([pill_x1, pill_y1, pill_x1 + pill_w, pill_y2], radius=10, fill=(20, 26, 46, 215))
        draw.text((pill_x1 + 22, pill_cy - cat_h // 2 - bbox[1]), cat_text, font=cat_font, fill=(130, 215, 255, 255))

    # Wrapped main headline
    clean_title = title.strip()
    if len(clean_title) > 72:
        clean_title = clean_title[:69].rstrip() + "..."
    wrapped = textwrap.wrap(clean_title, width=22)[:4]
    title_font_size = 78 if len(wrapped) <= 2 else (66 if len(wrapped) == 3 else 56)
    title_font = _load_bold_font(title_font_size)

    line_height = int(title_font_size * 1.18)
    total_h = line_height * len(wrapped)
    y_cursor = height - total_h - 86

    for line in wrapped:
        # Subtle drop shadow
        draw.text((92, y_cursor + 5), line, font=title_font, fill=(0, 0, 0, 210))
        draw.text((88, y_cursor), line, font=title_font, fill=(255, 255, 255, 255))
        y_cursor += line_height

    combined = Image.alpha_composite(base.convert("RGBA"), overlay).convert("RGB")
    combined.save(out, format="JPEG", quality=90, optimize=True)
    return out


def generate_with_gemini(
    api_key: str,
    model: str,
    topic: str,
    scene_name: str,
    category: str,
) -> dict[str, Any]:
    """Generate title, description, tags, and category using Gemini API."""
    from google import genai

    client = genai.Client(api_key=api_key)
    prompt = (
        f"You are a livestream producer. Generate catchy, high-CTR metadata for a live stream starting right now.\n"
        f"Topic/hint: {topic}\n"
        f"Current OBS scene: {scene_name}\n"
        f"Default category: {category}\n\n"
        f"Return STRICT JSON only with keys:\n"
        f'- "title": punchy title under 90 chars\n'
        f'- "description": engaging 2-4 sentence description with a short call to action and 3 hashtags\n'
        f'- "category": best matching game/stream category name\n'
        f'- "tags": array of 5-8 short alphanumeric tags (no spaces, no #)'
    )
    response = client.models.generate_content(model=model, contents=prompt)
    raw = (response.text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:].strip()
    return json.loads(raw)


def generate_fallback_metadata(
    cfg: dict[str, Any],
    scene_name: str = "Main",
    topic: str | None = None,
    screenshot_path: str | Path | None = None,
) -> dict[str, Any]:
    """Generate title, description, tags, category, and thumbnail for manual OBS starts."""
    defaults = cfg.get("defaults", {})
    fb = cfg.get("manual_stream_fallback", {})
    ai_cfg = cfg.get("ai", {})

    date_str = datetime.now().strftime("%b %d, %Y")
    effective_topic = (topic or scene_name or defaults.get("category") or "Live Stream").strip()
    category = defaults.get("category", "Just Chatting")
    tags = list(defaults.get("tags", ["live", "stream"]))

    title = fb.get("title_template", "LIVE: {topic} ({date})").format(
        topic=effective_topic, date=date_str, scene=scene_name
    )
    description = fb.get(
        "description_template",
        "Welcome to the live stream! Today: {topic}\nDate: {date}",
    ).format(topic=effective_topic, date=date_str, scene=scene_name)

    api_key = (ai_cfg.get("gemini_api_key") or "").strip()
    if fb.get("use_gemini") and api_key:
        try:
            ai_meta = generate_with_gemini(
                api_key=api_key,
                model=fb.get("gemini_model", "gemini-2.5-flash"),
                topic=effective_topic,
                scene_name=scene_name,
                category=category,
            )
            title = str(ai_meta.get("title") or title)
            description = str(ai_meta.get("description") or description)
            category = str(ai_meta.get("category") or category)
            if isinstance(ai_meta.get("tags"), list) and ai_meta["tags"]:
                tags = [str(t) for t in ai_meta["tags"]]
        except Exception as exc:
            # Never block going live if AI call fails
            print(f"[obs-auto-broadcast] Gemini fallback failed, using template: {exc}")

    thumb_dir = Path(defaults.get("thumbnail_dir", "output/thumbnails"))
    if not thumb_dir.is_absolute():
        thumb_dir = PROJECT_ROOT / thumb_dir
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    thumb_path = render_styled_thumbnail(
        title=title,
        output_path=thumb_dir / f"thumb_{stamp}.jpg",
        category=category,
        background_image=screenshot_path,
    )

    return {
        "title": title,
        "description": description,
        "category": category,
        "tags": tags,
        "thumbnail_path": str(thumb_path),
    }
