"""Build a 1080x1920 (9:16) thumbnail: a footage frame, darkened, with a big hook title."""
from PIL import Image, ImageDraw, ImageFont

W, H = 1080, 1920
FONT_PATHS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVuSans-Bold.ttf"]


def _font(size: int):
    for p in FONT_PATHS:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=font) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _centered(draw, y, text, font, fill):
    w = draw.textlength(text, font=font)
    draw.text(((W - w) / 2, y), text, font=font, fill=fill, stroke_width=8, stroke_fill=(0, 0, 0))


def make_thumbnail(base_path, title: str, out_path, handle: str = "@dailyfactsgiven") -> None:
    img = Image.open(base_path).convert("RGB")
    scale = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * scale) + 1, int(img.height * scale) + 1))
    left, top = (img.width - W) // 2, (img.height - H) // 2
    img = img.crop((left, top, left + W, top + H))
    img = Image.blend(img, Image.new("RGB", (W, H), (0, 0, 0)), 0.38)  # darken for legibility

    d = ImageDraw.Draw(img)
    text = title.replace("#Shorts", "").strip().upper()
    size = 130
    while True:
        f = _font(size)
        lines = _wrap(d, text, f, W - 180)
        if len(lines) <= 5 or size <= 60:
            break
        size -= 10

    line_h = int(size * 1.22)
    block_h = line_h * len(lines)
    y = (H - block_h) // 2
    _centered(d, y - 190, "DID YOU KNOW?", _font(80), (255, 214, 0))
    for i, line in enumerate(lines):
        _centered(d, y + i * line_h, line, f, (255, 255, 255))
    _centered(d, H - 420, handle, _font(54), (255, 255, 255))
    img.save(out_path, "JPEG", quality=90)
