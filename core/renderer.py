"""Embed ROI polygon, vehicle bounding boxes, class labels, and density HUD onto video frames."""

from __future__ import annotations

from functools import lru_cache
import math
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont

from core.roi import (
    CLASS_COLORS_RGB,
    CLASS_LABELS,
    CLASS_ORDER,
    FrameMetrics,
)


@lru_cache(maxsize=16)
def _load_font(size: int) -> tuple[ImageFont.ImageFont, bool]:
    """Load a Unicode-capable TrueType font when available; return (font, supports_vi)."""
    candidates = (
        Path(r"C:\Windows\Fonts\segoeuib.ttf"),
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path(r"C:\Windows\Fonts\arialbd.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    )
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size), True
            except OSError:
                continue
    return ImageFont.load_default(), False


def _format_timestamp(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds < 0.0:
        seconds = 0.0
    tenths = round(seconds * 10)
    mins, rem_tenths = divmod(tenths, 600)
    secs = rem_tenths / 10.0
    return f"{mins:02d}:{secs:04.1f}"


def _density_color(occupancy: float) -> tuple[int, int, int]:
    if occupancy < 0.20:
        return (46, 213, 115)   # Green - light
    if occupancy < 0.45:
        return (255, 193, 7)    # Amber - moderate
    return (255, 82, 82)        # Red - heavy


def render_frame(
    image: Image.Image,
    polygon: Sequence[Sequence[float]],
    metrics: FrameMetrics,
    target_width: int = 960,
    show_outside: bool = True,
) -> Image.Image:
    """Return a new RGB image with ROI polygon, vehicle boxes/labels, and density HUD embedded."""
    w = min(int(target_width), image.width)
    w = max(320, w // 2 * 2)
    h = max(180, round(image.height * w / image.width) // 2 * 2)

    base = image.resize((w, h), Image.Resampling.BILINEAR).convert("RGBA")
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)

    scale = max(0.75, min(1.35, w / 960.0))
    font_title, _ = _load_font(max(13, round(15 * scale)))
    font_body, _ = _load_font(max(11, round(13 * scale)))
    font_tag, _ = _load_font(max(10, round(12 * scale)))
    labels = CLASS_LABELS

    # 1. Draw translucent ROI polygon + crisp emerald border.
    poly_px = [(x * (w - 1), y * (h - 1)) for x, y in polygon]
    draw_ov.polygon(poly_px, fill=(0, 230, 170, 42))
    closed_poly = poly_px + [poly_px[0]]
    draw_ov.line(closed_poly, fill=(0, 235, 175, 225), width=max(2, round(2.5 * scale)))

    # Small "ROI" badge near the top-most vertex.
    top_pt = min(poly_px, key=lambda p: (p[1], p[0]))
    rx = max(4, min(w - 52, int(top_pt[0])))
    ry = max(4, int(top_pt[1]) - round(20 * scale))
    draw_ov.rounded_rectangle(
        (rx, ry, rx + round(44 * scale), ry + round(18 * scale)),
        radius=4,
        fill=(0, 160, 120, 215),
    )
    draw_ov.text((rx + 7, ry + 2), "ROI", fill=(255, 255, 255, 255), font=font_tag)

    # 2. Draw vehicle bounding boxes (outside first so inside-ROI boxes stay on top).
    ordered = sorted(
        metrics.detections,
        key=lambda d: (d.in_roi, d.confidence if math.isfinite(d.confidence) else -1.0),
    )
    for det in ordered:
        if not det.in_roi and not show_outside:
            continue
        if len(det.bbox) != 4:
            continue
        bx1, by1, bx2, by2 = det.bbox
        if (
            not all(math.isfinite(float(v)) for v in (bx1, by1, bx2, by2))
            or bx2 <= bx1
            or by2 <= by1
        ):
            continue
        color = CLASS_COLORS_RGB.get(det.label, (255, 255, 255))
        x1 = bx1 * (w - 1)
        y1 = by1 * (h - 1)
        x2 = bx2 * (w - 1)
        y2 = by2 * (h - 1)

        if det.in_roi:
            line_w = max(2, round(2.5 * scale))
            draw_ov.rectangle(
                (x1, y1, x2, y2),
                outline=(*color, 255),
                fill=(*color, 24),
                width=line_w,
            )
            # Bottom-center anchor dot confirming ROI membership.
            cx, cy = (x1 + x2) * 0.5, y2
            r = max(2, round(3 * scale))
            draw_ov.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(*color, 255))

            tag_text = f"{labels.get(det.label, det.label)} #{det.track_id}"
            tb = draw_ov.textbbox((0, 0), tag_text, font=font_tag)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            tx = max(0, min(w - tw - 8, int(x1)))
            ty = max(0, int(y1) - th - 6)
            draw_ov.rectangle(
                (tx, ty, tx + tw + 8, ty + th + 4),
                fill=(*color, 230),
            )
            draw_ov.text((tx + 4, ty + 1), tag_text, fill=(15, 18, 24, 255), font=font_tag)
        else:
            # Subtle box for vehicles outside ROI.
            draw_ov.rectangle((x1, y1, x2, y2), outline=(*color, 130), width=1)
            tag_text = labels.get(det.label, det.label)
            tb = draw_ov.textbbox((0, 0), tag_text, font=font_tag)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            tx = max(0, min(w - tw - 6, int(x1)))
            ty = max(0, int(y1) - th - 4)
            draw_ov.rectangle((tx, ty, tx + tw + 6, ty + th + 2), fill=(18, 22, 30, 150))
            draw_ov.text((tx + 3, ty), tag_text, fill=(*color, 200), font=font_tag)

    # 3. Draw HUD panel (top-left) showing density %, instantaneous ROI counts, and unique counts.
    pad = round(10 * scale)
    panel_w = round(276 * scale)
    row_h = round(20 * scale)
    panel_h = pad * 2 + round(54 * scale) + row_h * (len(CLASS_ORDER) + 2)
    px1, py1 = pad, pad
    px2, py2 = px1 + panel_w, py1 + panel_h

    draw_ov.rounded_rectangle(
        (px1, py1, px2, py2),
        radius=round(10 * scale),
        fill=(12, 17, 26, 205),
        outline=(255, 255, 255, 45),
        width=1,
    )

    y_cur = py1 + pad
    raw_occ = float(metrics.occupancy)
    occupancy = max(0.0, min(1.0, raw_occ)) if math.isfinite(raw_occ) else 0.0
    pct = occupancy * 100.0
    dens_rgb = _density_color(occupancy)
    header_lbl = "ROI Density"
    draw_ov.text(
        (px1 + pad, y_cur),
        f"{header_lbl}: {pct:4.1f}%",
        fill=(*dens_rgb, 255),
        font=font_title,
    )
    ts_str = _format_timestamp(metrics.timestamp_sec)
    ts_box = draw_ov.textbbox((0, 0), ts_str, font=font_body)
    draw_ov.text(
        (px2 - pad - (ts_box[2] - ts_box[0]), y_cur + 1),
        ts_str,
        fill=(195, 208, 224, 240),
        font=font_body,
    )

    # Density bar.
    bar_y = y_cur + round(23 * scale)
    bar_h = round(8 * scale)
    bar_w = panel_w - pad * 2
    draw_ov.rounded_rectangle(
        (px1 + pad, bar_y, px1 + pad + bar_w, bar_y + bar_h),
        radius=4,
        fill=(255, 255, 255, 36),
    )
    fill_w = max(0, min(bar_w, round(bar_w * occupancy)))
    if fill_w > 0:
        draw_ov.rounded_rectangle(
            (px1 + pad, bar_y, px1 + pad + fill_w, bar_y + bar_h),
            radius=4,
            fill=(*dens_rgb, 240),
        )

    # Column headers.
    y_cur = bar_y + bar_h + round(10 * scale)
    col_in_x = px1 + round(154 * scale)
    col_tot_x = px1 + round(218 * scale)
    draw_ov.text(
        (px1 + pad, y_cur),
        "Class",
        fill=(155, 170, 190, 230),
        font=font_tag,
    )
    draw_ov.text(
        (col_in_x, y_cur),
        "In ROI",
        fill=(155, 170, 190, 230),
        font=font_tag,
    )
    draw_ov.text(
        (col_tot_x, y_cur),
        "Passed",
        fill=(155, 170, 190, 230),
        font=font_tag,
    )
    y_cur += row_h
    draw_ov.line(
        (px1 + pad, y_cur - 3, px2 - pad, y_cur - 3),
        fill=(255, 255, 255, 38),
        width=1,
    )

    # Per-class rows.
    for cls in CLASS_ORDER:
        rgb = CLASS_COLORS_RGB[cls]
        dot_r = max(3, round(4 * scale))
        dot_y = y_cur + round(7 * scale)
        draw_ov.ellipse(
            (px1 + pad, dot_y - dot_r, px1 + pad + dot_r * 2, dot_y + dot_r),
            fill=(*rgb, 255),
        )
        draw_ov.text(
            (px1 + pad + dot_r * 2 + 6, y_cur),
            labels[cls],
            fill=(238, 244, 250, 255),
            font=font_body,
        )
        draw_ov.text(
            (col_in_x + 12, y_cur),
            str(metrics.in_roi_counts.get(cls, 0)),
            fill=(255, 255, 255, 255),
            font=font_body,
        )
        draw_ov.text(
            (col_tot_x + 10, y_cur),
            str(metrics.unique_counts.get(cls, 0)),
            fill=(170, 230, 210, 255),
            font=font_body,
        )
        y_cur += row_h

    # Total footer row.
    draw_ov.line(
        (px1 + pad, y_cur - 2, px2 - pad, y_cur - 2),
        fill=(255, 255, 255, 55),
        width=1,
    )
    y_cur += 2
    draw_ov.text(
        (px1 + pad, y_cur),
        "TOTAL",
        fill=(255, 255, 255, 255),
        font=font_title,
    )
    draw_ov.text(
        (col_in_x + 12, y_cur),
        str(metrics.in_roi_total),
        fill=(*dens_rgb, 255),
        font=font_title,
    )
    draw_ov.text(
        (col_tot_x + 10, y_cur),
        str(metrics.unique_total),
        fill=(0, 235, 175, 255),
        font=font_title,
    )

    return Image.alpha_composite(base, overlay).convert("RGB")
