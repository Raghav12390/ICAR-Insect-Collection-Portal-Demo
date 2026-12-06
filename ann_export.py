"""Annotation helpers that do not depend on Flask: draw boxes onto a photo and build COCO / YOLO / CSV files.

Boxes are stored in the database as fractions of the image (x, y, w, h between 0 and 1, from the top-left corner of
the photo as it looks on screen, i.e. after the camera's rotation flag has been applied).
"""
import io
from datetime import datetime

FONT_FILES = ("DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf", "arial.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf")


def image_size(path):
    """(width, height) of a photo as it looks on screen (EXIF rotation applied). (0, 0) if it cannot be read."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
            try:
                if im.getexif().get(0x0112, 1) in (5, 6, 7, 8):
                    w, h = h, w
            except Exception:
                pass
            return w, h
    except Exception:
        return 0, 0


def _rgb(color):
    c = (color or "#ffcc00").lstrip("#")
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (255, 204, 0)


def _font(size):
    from PIL import ImageFont
    for f in FONT_FILES:
        try:
            return ImageFont.truetype(f, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def render_annotated(path, boxes, show_labels=True, quality=92):
    """Return a JPEG (BytesIO) of the full-resolution photo with the boxes and labels drawn on it."""
    from PIL import Image, ImageOps, ImageDraw
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")
    W, H = im.size
    big = max(W, H)
    lw = max(2, round(big / 450))
    fs = max(14, round(big / 55))
    font = _font(fs)
    d = ImageDraw.Draw(im)
    for b in boxes:
        col = _rgb(b.get("color"))
        x0, y0 = b["x"] * W, b["y"] * H
        x1, y1 = x0 + b["w"] * W, y0 + b["h"] * H
        d.rectangle([x0, y0, x1, y1], outline=col, width=lw)
        if not show_labels or not b.get("label"):
            continue
        text = str(b["label"])
        l, t, r, bt = d.textbbox((0, 0), text, font=font)
        tw, th = r - l, bt - t
        pad = max(2, fs // 6)
        ty0 = y0 - th - 2 * pad
        if ty0 < 0:                                  # no room above the box: put the tag inside its top edge
            ty0 = y0
        d.rectangle([x0, ty0, x0 + tw + 2 * pad, ty0 + th + 2 * pad], fill=col)
        lum = 0.299 * col[0] + 0.587 * col[1] + 0.114 * col[2]
        d.text((x0 + pad - l, ty0 + pad - t), text, font=font, fill=(0, 0, 0) if lum > 150 else (255, 255, 255))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality, optimize=True)
    out.seek(0)
    return out


def _px(b, W, H):
    x0, y0 = b["x"] * W, b["y"] * H
    return x0, y0, b["w"] * W, b["h"] * H


def build_coco(entries, classes):
    """entries: [{id, file_name, width, height, boxes:[{label,x,y,w,h}]}]   classes: [name, ...]  -> COCO dict."""
    cat = {n.lower(): i + 1 for i, n in enumerate(classes)}
    images, anns = [], []
    for e in entries:
        images.append({"id": e["id"], "file_name": e["file_name"], "width": e["width"], "height": e["height"]})
        for b in e["boxes"]:
            c = cat.get(str(b["label"]).lower())
            if not c:
                continue
            x, y, w, h = _px(b, e["width"], e["height"])
            anns.append({"id": len(anns) + 1, "image_id": e["id"], "category_id": c,
                         "bbox": [round(x, 2), round(y, 2), round(w, 2), round(h, 2)],
                         "area": round(w * h, 2), "iscrowd": 0})
    return {"info": {"description": "Pest & Plant Image Lab annotations", "date_created": datetime.now().isoformat(timespec="seconds")},
            "images": images, "annotations": anns,
            "categories": [{"id": i + 1, "name": n} for i, n in enumerate(classes)]}


def build_yolo(boxes, classes):
    """YOLO label file text: 'class_index cx cy w h' per line, all values between 0 and 1."""
    idx = {n.lower(): i for i, n in enumerate(classes)}
    lines = []
    for b in boxes:
        i = idx.get(str(b["label"]).lower())
        if i is None:
            continue
        lines.append(f"{i} {b['x'] + b['w'] / 2:.6f} {b['y'] + b['h'] / 2:.6f} {b['w']:.6f} {b['h']:.6f}")
    return "\n".join(lines) + ("\n" if lines else "")


def csv_rows(entries):
    """Rows for a CSV with pixel coordinates (top-left origin)."""
    head = ["serial_no", "file", "image_width", "image_height", "label", "x_min", "y_min", "x_max", "y_max",
            "box_width", "box_height", "annotator", "created_at"]
    rows = []
    for e in entries:
        for b in e["boxes"]:
            x, y, w, h = _px(b, e["width"], e["height"])
            rows.append([e["serial_no"], e["file_name"], e["width"], e["height"], b["label"],
                         round(x), round(y), round(x + w), round(y + h), round(w), round(h),
                         b.get("by", ""), b.get("created_at", "")])
    return head, rows
