"""Show images in the terminal. didder (vendor/didder, GPL-3, github.com/makew0rld/didder) resizes each image and dithers it
onto the exact xterm-256 palette; the UI then draws two pixels per character cell with '▀' (top = text colour,
bottom = background). Renders are cached in .cache/img/ per image + size; no LLM involved."""
import hashlib
import json
import platform
import struct
import subprocess
import zlib
from pathlib import Path

HERE = Path(__file__).parent
# bundled build is linux x86-64; elsewhere (Termux on ARM, where a self-built didder gets no arguments) Pillow does it
DIDDER = HERE / "vendor" / "didder" / "didder" if platform.machine() in ("x86_64", "AMD64") else None
CACHE = HERE / ".cache" / "img"
LEVELS = [0, 95, 135, 175, 215, 255]
XTERM = {**{(LEVELS[r], LEVELS[g], LEVELS[b]): 16 + 36 * r + 6 * g + b for r in range(6) for g in range(6) for b in range(6)},
         **{(v, v, v): 232 + i for i, v in enumerate(range(8, 248, 10))}}  # colour -> xterm index (16..255)
PALETTE = " ".join("%02x%02x%02x" % c for c in XTERM)


def nearest(rgb):
    """Fallback for any pixel didder didn't snap exactly to the palette."""
    return min(XTERM.items(), key=lambda kv: sum((a - b) ** 2 for a, b in zip(kv[0], rgb)))[1]


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", head[16:24])


def decode_png(data):
    """Minimal PNG decoder (8-bit RGB / RGBA / paletted, not interlaced) -> rows of (r, g, b)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, plte = 8, b"", None
    while pos < len(data):
        n, typ = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif typ == b"PLTE":
            plte = [tuple(body[i:i + 3]) for i in range(0, len(body), 3)]
        elif typ == b"IDAT":
            idat += body
    if depth != 8 or interlace or ctype not in (2, 3, 6):
        raise ValueError(f"unsupported PNG (depth {depth}, type {ctype}, interlace {interlace})")
    bpp = {2: 3, 3: 1, 6: 4}[ctype]
    raw, stride = zlib.decompress(idat), w * bpp
    prev, rows, i = bytearray(stride), [], 0
    for _ in range(h):
        f, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b = prev[x]
            c = prev[x - bpp] if x >= bpp else 0
            if f == 1:
                line[x] = (line[x] + a) & 255
            elif f == 2:
                line[x] = (line[x] + b) & 255
            elif f == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        prev = line
        rows.append([plte[line[x]] if ctype == 3 else tuple(line[x * bpp:x * bpp + 3]) for x in range(w)])
    return rows


def pillow_pixels(path, width, lift):
    """didder's job with Pillow (`pkg install python-pillow` on Termux): resize to `width`, snap to the xterm palette.
    lift = portraits: a little brightness/contrast and Floyd-Steinberg dithering (didder's is lighter); else undithered."""
    try:
        from PIL import Image, ImageEnhance
    except ImportError:
        raise FileNotFoundError("no didder or Pillow") from None
    im = Image.open(path).convert("RGB")
    im = im.resize((width, max(1, round(im.height * width / im.width))), Image.LANCZOS)
    if lift:
        im = ImageEnhance.Contrast(ImageEnhance.Brightness(im).enhance(1.1)).enhance(1.15)
    pal = Image.new("P", (1, 1))
    pal.putpalette([c for rgb in XTERM for c in rgb] + [0] * (768 - 3 * len(XTERM)))
    im = im.quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG if lift else Image.Dither.NONE).convert("RGB")
    data = list(im.getdata())
    return [data[y * width:(y + 1) * width] for y in range(im.height)]


def render(path, w, h, fill=False, crisp=False, smooth=False):
    """Image -> h rows (at most) of w cells (at most); each cell is [top, bottom] xterm-256 colour (-1 = none).
    crisp=True: small art like the dice - no dithering, no colour lift, black background drawn transparent (-1).
    fill=True: use the full width and crop the extra height (a little above centre, where faces are).
    smooth=True: busy pictures shrunk a lot (the zoomed map) - render 4x larger undithered and average 4x4 blocks, so fine
    detail blends instead of turning into speckle."""
    path = Path(path)
    key = hashlib.sha1(f"{path.resolve()}|{path.stat().st_mtime_ns}|{w}x{h}{'f' if fill else ''}{'c' if crisp else ''}{'s' if smooth else ''}".encode()).hexdigest()[:16]
    cached = CACHE / f"{key}.json"
    if cached.exists():
        return json.loads(cached.read_text())
    size = png_size(path)
    pw = w if fill or not size else max(1, min(w, round(2 * h * size[0] / size[1])))  # cells are ~1:2, so 2 pixels per cell vertically
    k = 4 if smooth else 1
    if not DIDDER:
        px = pillow_pixels(path, pw * k, lift=not (crisp or smooth))
    else:
        px = decode_png(subprocess.run([str(DIDDER), "-i", str(path), "-o", "-", "-x", str(pw * k), "-p", PALETTE,
                          # tuned by eye on the portraits: light dithering, a little lift for dark paintings
                          *(["--strength", "0%"] if crisp or smooth else ["--strength", "25%", "--brightness", "10%", "--contrast", "15%"]),
                          "edm", "--serpentine", "FloydSteinberg"], capture_output=True, check=True, timeout=60).stdout)
    if smooth:
        px = [[tuple(sum(px[y + j][x + i][c] for j in range(k) for i in range(k)) // (k * k) for c in range(3))
               for x in range(0, len(px[0]) - k + 1, k)] for y in range(0, len(px) - k + 1, k)]
    cut = max(0, len(px) - 2 * h) // 3 if fill else 0
    px = px[cut: cut + 2 * h]
    near = {}
    col = lambda rgb: -1 if crisp and max(rgb) < 24 else XTERM.get(rgb) or near.get(rgb) or near.setdefault(rgb, nearest(rgb))
    cells = [[[col(px[y][x]), col(px[y + 1][x]) if y + 1 < len(px) else -1] for x in range(len(px[0]))]
             for y in range(0, len(px), 2)]
    CACHE.mkdir(parents=True, exist_ok=True)
    cached.write_text(json.dumps(cells))
    return cells
