"""Image side of the ship kit: turns big rendered frames into a ship sheet.

Everything here is plain Python plus numpy (Blender ships numpy), so it is
testable without Blender: `blender -b --python-exit-code 1 --python
test_shipsheet.py`, or `python3 test_shipsheet.py` where numpy is installed.

The sheet layout is the one spec page `ship-visual` gives pack sheets, and the
same as the stock ship sheets:

- 40 frames, 10 columns by 4 rows; frame n is at column n % 10, row n // 10;
- frame 0 points the nose straight up, each next frame turns 9 degrees
  clockwise (as seen on screen);
- every frame is frame_width x frame_height (8 to 1024 pixels), so the image
  is exactly 10 * frame_width wide and 4 * frame_height high;
- PNG with real alpha. Pack sheets are drawn with their alpha; nothing is
  keyed. Opaque pixels are still kept off pure black, so the same sheet also
  works where black is the transparent key (LVZ `shipN` sheets).

The roll sheet is the layout of the classic roll files (`wbroll.bm2`,
`jvroll.bm2`, ...: 360 x 1440 for 36-pixel frames): the ship banked at 10
roll angles, ROLL_ANGLES in order (left 45, 36, 27, 18, 9, then right 9 to
45), each a block of the 40 headings in the layout above, the blocks stacked
top to bottom: 10 columns by 40 rows of frames. The flat ship is not in it;
it is the main sheet.

A skin (spec page `ship-visual`, "Skins") is a sheet a zone gives one player
without changing the ship. Its frames are the stock 36 x 36 pixels, and every
frame (of its roll sheet too) has at least SKIN_MIN_OPAQUE opaque pixels whose
centre is at most SKIN_MAX_OFFSET pixels from the frame's centre, so a skin
can't hide a ship or move where it seems to be.
"""
import hashlib
import os
import struct
import zlib

import numpy as np

FRAMES = 40
COLUMNS = 10
ROWS = 4
DEGREES_PER_FRAME = 360 / FRAMES
MIN_FRAME, MAX_FRAME = 8, 1024
# Roll angles of the classic roll files, in their order; negative is a roll
# to the left (left wing down), positive to the right.
ROLL_ANGLES = (-45, -36, -27, -18, -9, 9, 18, 27, 36, 45)


# --- colour ---------------------------------------------------------------


def srgb_to_linear(c):
    c = np.asarray(c, dtype=np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c):
    c = np.clip(np.asarray(c, dtype=np.float64), 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def parse_colour(text):
    """'#3070ff', '3070ff' or '48,112,255' -> (r, g, b) bytes."""
    t = text.strip().lstrip("#")
    if "," in t:
        parts = [int(p) for p in t.split(",")]
    elif len(t) == 6:
        parts = [int(t[i : i + 2], 16) for i in (0, 2, 4)]
    elif len(t) == 3:
        parts = [int(ch * 2, 16) for ch in t]
    else:
        raise ValueError(f"not a colour: {text!r}")
    if len(parts) != 3 or not all(0 <= p <= 255 for p in parts):
        raise ValueError(f"not a colour: {text!r}")
    return tuple(parts)


def parse_tint(text):
    """One team tint: 'red=#e04040', '#e04040' or 'blue=64,112,255'
    -> (name, (r, g, b)). An unnamed colour is named by its hex value."""
    name, colour = (text.split("=", 1) if "=" in text else (None, text))
    rgb = parse_colour(colour)
    name = (name or "%02x%02x%02x" % rgb).strip().lower()
    if not name or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for c in name):
        raise ValueError(f"tint name {name!r}: use a-z, 0-9, - or _")
    return name, rgb


# --- downscaling -----------------------------------------------------------


def downscale(rgba, factor):
    """Area-average an (H, W, 4) float sRGB straight-alpha image by an integer
    factor, the right way for pixel art: in linear light, weighted by alpha,
    so dark fringes don't creep in from the transparent background.
    Returns float sRGB straight alpha, (H/f, W/f, 4)."""
    rgba = np.asarray(rgba, dtype=np.float64)
    h, w, _ = rgba.shape
    if h % factor or w % factor:
        raise ValueError(f"{w}x{h} is not a multiple of {factor}")
    a = rgba[..., 3:4]
    lin = srgb_to_linear(rgba[..., :3]) * a
    def pool(x):
        return x.reshape(h // factor, factor, w // factor, factor, -1).mean(axis=(1, 3))
    a_s = pool(a)
    c_s = pool(lin)
    with np.errstate(invalid="ignore", divide="ignore"):
        c = np.where(a_s > 1e-6, c_s / np.maximum(a_s, 1e-6), 0.0)
    return np.concatenate([linear_to_srgb(c), a_s], axis=-1)


def finish_alpha(rgba, mode="crisp", threshold=0.5):
    """Alpha for small sprites. 'crisp': every pixel fully opaque or fully
    clear (the classic look, no grey halo on any background). 'soft': keep
    the smooth edge. Returns a uint8 (H, W, 4) array; opaque pixels are never
    pure black (see the module note)."""
    out = np.clip(np.round(np.asarray(rgba) * 255), 0, 255).astype(np.uint8)
    if mode == "crisp":
        on = rgba[..., 3] >= threshold
        out[..., 3] = np.where(on, 255, 0)
    elif mode != "soft":
        raise ValueError(f"alpha mode {mode!r}")
    clear = out[..., 3] == 0
    out[clear, :3] = 0
    black = (~clear) & (out[..., :3].max(axis=-1) == 0)
    out[black, :3] = 1
    return out


def outline(frame, rgb):
    """Clear pixels next to (4-neighbour) a solid one take colour `rgb`, so
    the ship reads against any background. Needs room at the frame edge:
    keep --fill below 1."""
    solid = frame[..., 3] > 0
    near = np.zeros_like(solid)
    near[1:] |= solid[:-1]
    near[:-1] |= solid[1:]
    near[:, 1:] |= solid[:, :-1]
    near[:, :-1] |= solid[:, 1:]
    edge = near & ~solid
    out = frame.copy()
    out[edge, :3] = [max(1, c) if i == 0 and max(rgb) == 0 else c for i, c in enumerate(rgb)]
    out[edge, 3] = 255
    return out


# --- palette ---------------------------------------------------------------


def reduce_palette(frames, colours, iterations=12):
    """Reduce opaque pixels of all frames to at most `colours` colours, shared
    by every frame so the ship doesn't shimmer as it turns. Deterministic
    k-means in linear light, seeded from a luminance-sorted spread.
    `frames` is a list of uint8 (H, W, 4); returns new arrays."""
    if colours <= 0:
        return frames
    stack = np.concatenate([f.reshape(-1, 4) for f in frames])
    opaque = stack[stack[:, 3] > 0][:, :3]
    uniq = np.unique(opaque, axis=0)
    if len(uniq) <= colours:
        return frames
    pts = srgb_to_linear(uniq / 255.0)
    # weight each unique colour by how often it appears
    keys = uniq[:, 0].astype(np.int64) << 16 | uniq[:, 1].astype(np.int64) << 8 | uniq[:, 2]
    allk = opaque[:, 0].astype(np.int64) << 16 | opaque[:, 1].astype(np.int64) << 8 | opaque[:, 2]
    counts = np.bincount(np.searchsorted(keys, allk), minlength=len(uniq)).astype(np.float64)
    lum = pts @ np.array([0.2126, 0.7152, 0.0722])
    order = np.argsort(lum, kind="stable")
    centres = pts[order[np.linspace(0, len(order) - 1, colours).round().astype(int)]].copy()
    for _ in range(iterations):
        d = ((pts[:, None, :] - centres[None, :, :]) ** 2).sum(-1)
        near = d.argmin(1)
        for k in range(colours):
            m = near == k
            if m.any():
                centres[k] = (pts[m] * counts[m, None]).sum(0) / counts[m].sum()
    d = ((pts[:, None, :] - centres[None, :, :]) ** 2).sum(-1)
    mapped = np.round(linear_to_srgb(centres[d.argmin(1)]) * 255).astype(np.uint8)
    mapped[mapped.max(axis=1) == 0] = 1
    out = []
    for f in frames:
        g = f.copy()
        flat = g.reshape(-1, 4)
        on = flat[:, 3] > 0
        k = flat[on, 0].astype(np.int64) << 16 | flat[on, 1].astype(np.int64) << 8 | flat[on, 2]
        flat[on, :3] = mapped[np.searchsorted(keys, k)]
        out.append(g)
    return out


# --- sheet -----------------------------------------------------------------


def frame_cell(n):
    """(column, row) of frame n in the sheet."""
    return n % COLUMNS, n // COLUMNS


def frame_degrees(n):
    """Clockwise screen angle of frame n from nose-up."""
    return n * DEGREES_PER_FRAME


def assemble(frames):
    """40 uint8 (h, w, 4) frames -> the (4h, 10w, 4) sheet."""
    if len(frames) != FRAMES:
        raise ValueError(f"need {FRAMES} frames, got {len(frames)}")
    h, w, _ = frames[0].shape
    if not (MIN_FRAME <= w <= MAX_FRAME and MIN_FRAME <= h <= MAX_FRAME):
        raise ValueError(f"frame {w}x{h} is outside {MIN_FRAME}-{MAX_FRAME}")
    sheet = np.zeros((h * ROWS, w * COLUMNS, 4), dtype=np.uint8)
    for n, f in enumerate(frames):
        if f.shape != (h, w, 4):
            raise ValueError(f"frame {n} is {f.shape}, not {(h, w, 4)}")
        c, r = frame_cell(n)
        sheet[r * h : (r + 1) * h, c * w : (c + 1) * w] = f
    return sheet


def assemble_roll(blocks):
    """10 blocks (one per ROLL_ANGLES entry) of 40 frames -> the roll sheet,
    (40h, 10w, 4)."""
    if len(blocks) != len(ROLL_ANGLES):
        raise ValueError(f"need {len(ROLL_ANGLES)} roll blocks, got {len(blocks)}")
    return np.concatenate([assemble(b) for b in blocks], axis=0)


def split_roll(sheet):
    """The roll sheet back into its 10 blocks of 40 frames."""
    h = sheet.shape[0] // len(ROLL_ANGLES)
    return [split(sheet[i * h : (i + 1) * h]) for i in range(len(ROLL_ANGLES))]


def split(sheet):
    """The sheet back into its 40 frames."""
    h, w = sheet.shape[0] // ROWS, sheet.shape[1] // COLUMNS
    return [
        sheet[r * h : (r + 1) * h, c * w : (c + 1) * w]
        for c, r in (frame_cell(n) for n in range(FRAMES))
    ]


# --- files -----------------------------------------------------------------


def png_bytes(rgba):
    """uint8 (H, W, 4) -> PNG bytes. Same pixels, same bytes."""
    rgba = np.ascontiguousarray(rgba, dtype=np.uint8)
    h, w, _ = rgba.shape

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def read_png(data):
    """PNG bytes (8-bit RGBA, RGB, grey, grey+alpha or palette; not
    interlaced) -> uint8 (H, W, 4). Enough for what png_bytes, Blender and the
    generation services write."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, ihdr, plte, trns = 8, b"", None, None, None
    while pos < len(data):
        (n,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + n]
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        elif kind == b"PLTE":
            plte = body
        elif kind == b"tRNS":
            trns = body
        pos += 12 + n
    w, h, depth, ctype, _, _, interlace = ihdr
    if depth != 8 or ctype not in (0, 2, 3, 4, 6) or interlace:
        raise ValueError("only 8-bit, non-interlaced PNGs")
    if ctype == 3 and plte is None:
        raise ValueError("palette PNG without a palette")
    ch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    raw = np.frombuffer(zlib.decompress(idat), dtype=np.uint8).reshape(h, 1 + w * ch)
    out = np.zeros((h, w * ch), dtype=np.int32)
    prev = np.zeros(w * ch, dtype=np.int32)
    for y in range(h):
        f, line = raw[y, 0], raw[y, 1:].astype(np.int32)
        cur = np.zeros(w * ch, dtype=np.int32)
        if f == 0:
            cur = line
        elif f == 2:
            cur = (line + prev) & 255
        else:
            for x in range(w * ch):
                a = cur[x - ch] if x >= ch else 0
                b = prev[x]
                c = prev[x - ch] if x >= ch else 0
                if f == 1:
                    p = a
                elif f == 3:
                    p = (a + b) // 2
                else:
                    pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                    p = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                cur[x] = (line[x] + p) & 255
        out[y] = cur
        prev = cur
    img = out.reshape(h, w, ch).astype(np.uint8)
    if ctype == 3:
        pal = np.zeros((256, 4), np.uint8)
        pal[..., 3] = 255
        colours = np.frombuffer(plte, np.uint8)[: 768].reshape(-1, 3)
        pal[: len(colours), :3] = colours
        if trns:
            pal[: len(trns), 3] = np.frombuffer(trns, np.uint8)[:256]
        return pal[img[..., 0]]
    if ctype in (0, 4):
        grey = np.repeat(img[..., :1], 3, axis=-1)
        alpha = img[..., 1:2] if ctype == 4 else np.full((h, w, 1), 255, np.uint8)
        return np.concatenate([grey, alpha], axis=-1)
    if ch == 3:
        img = np.concatenate([img, np.full((h, w, 1), 255, np.uint8)], axis=-1)
    return img


def write_png(path, rgba):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as f:
        f.write(png_bytes(rgba))


# --- preview GIF -------------------------------------------------------------


def _lzw(indices, min_code):
    """GIF LZW of a list of palette indices -> sub-blocked bytes."""
    clear, end = 1 << min_code, (1 << min_code) + 1
    size = min_code + 1
    table = {(i,): i for i in range(clear)}
    nxt = end + 1
    bits, nbits, out = 0, 0, bytearray()

    def emit(code):
        nonlocal bits, nbits
        bits |= code << nbits
        nbits += size
        while nbits >= 8:
            out.append(bits & 255)
            bits >>= 8
            nbits -= 8

    emit(clear)
    cur = ()
    for px in indices:
        cand = cur + (px,)
        if cand in table:
            cur = cand
            continue
        emit(table[cur])
        if nxt < 4096:
            table[cand] = nxt
            nxt += 1
            if nxt > (1 << size) and size < 12:
                size += 1
        else:
            emit(clear)
            table = {(i,): i for i in range(clear)}
            nxt, size = end + 1, min_code + 1
        cur = (px,)
    if cur:
        emit(table[cur])
    emit(end)
    if nbits:
        out.append(bits & 255)
    blocks = bytearray()
    for i in range(0, len(out), 255):
        part = out[i : i + 255]
        blocks.append(len(part))
        blocks += part
    blocks.append(0)
    return bytes(blocks)


def gif_bytes(frames, background=(12, 14, 24), scale=3, delay_cs=5):
    """Looping GIF of the 40 frames turning, on a dark space background,
    each pixel scaled up `scale` times (nearest neighbour: you see the real
    pixels). Palette: a fixed 6x7x6 colour cube plus the background."""
    levels = (np.array([6, 7, 6]) - 1)
    pal = [tuple(background)]
    for r in range(6):
        for g in range(7):
            for b in range(6):
                pal.append((round(r * 255 / 5), round(g * 255 / 6), round(b * 255 / 5)))
    pal += [(0, 0, 0)] * (256 - len(pal))
    h, w = frames[0].shape[:2]
    H, W = h * scale, w * scale
    bg = np.array(background, dtype=np.float64)
    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", W, H, 0xF7, 0, 0)
    out += bytes(c for rgb in pal for c in rgb)
    out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
    for f in frames:
        a = f[..., 3:4].astype(np.float64) / 255
        rgb = f[..., :3] * a + bg * (1 - a)
        q = np.round(rgb / 255 * levels).astype(int)
        idx = 1 + q[..., 0] * 42 + q[..., 1] * 6 + q[..., 2]
        idx[f[..., 3] == 0] = 0
        idx = np.repeat(np.repeat(idx, scale, 0), scale, 1)
        out += b"\x21\xf9\x04\x00" + struct.pack("<H", delay_cs) + b"\x00\x00"
        out += b"\x2c" + struct.pack("<HHHHB", 0, 0, W, H, 0)
        out += b"\x08" + _lzw(idx.ravel().tolist(), 8)
    out += b"\x3b"
    return bytes(out)


def write_gif(path, frames, **kw):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as f:
        f.write(gif_bytes(frames, **kw))


# --- pack --------------------------------------------------------------------


def _toml_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


# Most frame width or height a pack sheet's roll image may have (spec page
# ship-visual, "Roll images").
ROLL_FRAME_MAX = 64

# Skin sheets (spec page ship-visual, "Skins").
SKIN_FRAME = 36
SKIN_MIN_OPAQUE = 200
SKIN_MAX_OFFSET = 5.0
SHIP_NAMES = ("warbird", "javelin", "spider", "leviathan", "terrier", "weasel",
              "lancaster", "shark")


def parse_ships(text):
    """Ships 0-7 from names or numbers 0-7, separated by spaces or commas:
    'warbird javelin' or '0,1'."""
    ships = []
    for word in text.replace(",", " ").split():
        w = word.lower()
        if w in SHIP_NAMES:
            s = SHIP_NAMES.index(w)
        elif w.isdigit() and int(w) < 8:
            s = int(w)
        else:
            raise ValueError(f"{word!r} is not a ship: use a name (warbird ... shark) or 0-7")
        if s not in ships:
            ships.append(s)
    if not ships:
        raise ValueError("no ships given")
    return ships


def frame_stats(image, fw, fh):
    """(fewest opaque pixels in any frame, largest distance of any frame's
    opaque centre from the frame's centre) for an RGBA image cut into fw x fh
    frames; opaque is alpha 128 or more, and a pixel counts at its centre."""
    h, w = image.shape[:2]
    if w % fw or h % fh:
        raise ValueError(f"{w}x{h} is not a whole number of {fw}x{fh} frames")
    alpha = image[..., 3] >= 128
    ys, xs = np.mgrid[0:fh, 0:fw] + 0.5
    fewest, furthest = None, 0.0
    for top in range(0, h, fh):
        for left in range(0, w, fw):
            a = alpha[top:top + fh, left:left + fw]
            n = int(a.sum())
            fewest = n if fewest is None else min(fewest, n)
            if n == 0:
                furthest = float("inf")
                continue
            off = float(np.hypot(xs[a].mean() - fw / 2, ys[a].mean() - fh / 2))
            furthest = max(furthest, off)
    return fewest, furthest


def skin_problems(sheet, roll=None):
    """Why `sheet` (and its roll sheet) can't be a skin, as sentences; empty
    when it can."""
    fh, fw = sheet.shape[0] // ROWS, sheet.shape[1] // COLUMNS
    if (fw, fh) != (SKIN_FRAME, SKIN_FRAME) or sheet.shape[:2] != (fh * ROWS, fw * COLUMNS):
        return [f"a skin needs {SKIN_FRAME} x {SKIN_FRAME} frames (a 360 x 144 sheet); "
                f"this one is {sheet.shape[1]} x {sheet.shape[0]}"]
    out = []
    for what, image in (("sheet", sheet), ("roll sheet", roll)):
        if image is None:
            continue
        fewest, furthest = frame_stats(image, fw, fh)
        if fewest < SKIN_MIN_OPAQUE:
            out.append(f"the {what} has a frame with {fewest} opaque pixels; a skin needs "
                       f"{SKIN_MIN_OPAQUE} in every frame (try a larger --fill)")
        if furthest > SKIN_MAX_OFFSET:
            out.append(f"the {what} has a frame whose ship is {furthest:.1f} px off centre; a "
                       f"skin may be at most {SKIN_MAX_OFFSET:g}")
    return out


def write_pack(pack_dir, pack_id, sheets, name=None, version="1.0.0",
               description=None, authors=("Open SubSpace contributors",),
               license_id=None):
    """Writes an asset-only pack folder: manifest.toml with one [[ship_sheet]]
    per sheet and the [files] SHA-256 table, plus assets/ships/<file>.png.
    `sheets` is a list of (id, file_stem, uint8 sheet), (id, file_stem,
    sheet, roll sheet or None) or (id, file_stem, sheet, roll sheet or None,
    extras); a roll sheet is written as assets/ships/<file>-roll.png and named
    by the sheet's roll_asset. `extras` is a dict that may hold `name` (1-32
    characters) and `skin_ships` (ships 0-7: the sheet is a skin, and must
    keep the skin rules). `oss-pack pack <pack_dir>` then makes the zip a zone
    serves."""
    sheets = [tuple(s) + (None,) * (5 - len(s)) for s in sheets]
    for sid, stem, sheet, roll, extras in sheets:
        extras = extras or {}
        sheet_name = extras.get("name")
        if sheet_name is not None and not 1 <= len(sheet_name) <= 32:
            raise ValueError(f"sheet {sid}: a name has 1-32 characters")
        ships = extras.get("skin_ships")
        if ships is not None:
            if not ships or len(set(ships)) != len(ships) or any(
                    not isinstance(s, int) or not 0 <= s <= 7 for s in ships):
                raise ValueError(f"sheet {sid}: skin_ships is a list of distinct ships 0-7")
            problems = skin_problems(sheet, roll)
            if problems:
                raise ValueError(f"sheet {sid}: " + "; ".join(problems))
        if not 1 <= sid <= 65535:
            raise ValueError(f"sheet id {sid} is outside 1-65535")
        if not stem or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for c in stem):
            raise ValueError(f"file name {stem!r}: lower-case letters, digits, . _ - only")
        if roll is not None:
            fh, fw = sheet.shape[0] // ROWS, sheet.shape[1] // COLUMNS
            if roll.shape[:2] != (fh * ROWS * len(ROLL_ANGLES), fw * COLUMNS):
                raise ValueError(f"sheet {sid}: the roll sheet is not 10 blocks of its frames")
            if max(fw, fh) > ROLL_FRAME_MAX:
                raise ValueError(f"sheet {sid}: roll images need frames of {ROLL_FRAME_MAX} px or less")
    files = {}
    blocks = []
    def put(rel, image):
        data = png_bytes(image)
        path = os.path.join(pack_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        files[rel] = hashlib.sha256(data).hexdigest()

    for sid, stem, sheet, roll, extras in sheets:
        extras = extras or {}
        rel = f"assets/ships/{stem}.png"
        put(rel, sheet)
        fh, fw = sheet.shape[0] // ROWS, sheet.shape[1] // COLUMNS
        block = (f"[[ship_sheet]]\nid = {sid}\nasset = {_toml_str(rel)}\n"
                 f"frame_width = {fw}\nframe_height = {fh}\n")
        if roll is not None:
            roll_rel = f"assets/ships/{stem}-roll.png"
            put(roll_rel, roll)
            block += f"roll_asset = {_toml_str(roll_rel)}\n"
        if extras.get("skin_ships") is not None:
            block += "skin_ships = [" + ", ".join(str(s) for s in extras["skin_ships"]) + "]\n"
        if extras.get("name") is not None:
            block += f"name = {_toml_str(extras['name'])}\n"
        blocks.append(block)
    name = name or pack_id
    description = description or f"Ship sheets made with the ship kit: {len(sheets)} sheet(s)."
    lines = [
        f"pack_id = {_toml_str(pack_id)}",
        f"version = {_toml_str(version)}",
        "api_version = 1",
        f"name = {_toml_str(name[:64])}",
        f"description = {_toml_str(description[:280])}",
        "authors = [" + ", ".join(_toml_str(a) for a in authors) + "]",
    ]
    if license_id:
        lines.append(f"license = {_toml_str(license_id)}")
    text = "\n".join(lines) + "\n\n" + "\n".join(blocks) + "\n[files]\n"
    text += "".join(f"{_toml_str(k)} = {_toml_str(v)}\n" for k, v in sorted(files.items()))
    with open(os.path.join(pack_dir, "manifest.toml"), "w", encoding="utf-8") as f:
        f.write(text)
    return files
