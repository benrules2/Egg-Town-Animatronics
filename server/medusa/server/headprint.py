"""Printing a new head for the config page: the face, cut out of its photo
and sized to glue onto cardboard, plus the eye strip that rolls behind its eye
window.

The eye strip is one rectangle of four frames, wrapped round a toilet roll
tube that turns 90 degrees per frame, so each frame is a quarter of the tube's
circumference tall. That sets the scale of the whole print: the face's eye
window is one frame tall at 100% head size, or shorter for a smaller head, with
the frame's edges stretched to fill the rest of its quarter turn. From the top: a spare surprised frame (the servo
never reaches it), surprised, open, closed, then a glue tab. Open is in the
middle so blinking and surprise are each a quarter turn from rest. The open frame is the photo's own eye window;
closed and surprised are made from it with an image-editing model (through
OpenRouter), so they match the face.

Needs OPENROUTER_API_KEY (generating) and Pillow.
"""

import base64
import io
import json
import logging
import math
import os

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage
from scipy.cluster.vq import kmeans2

log = logging.getLogger("robo-stub")

IMAGE_MODEL = "google/gemini-3.1-flash-image"
# The edit is done on a 3:2 crop around the eye window, so the model sees the
# whole upper face, then the window is cut back out of the result.
EDIT_SIZE = (1536, 1024)
EDIT_TIMEOUT_S = 240

EXPRESSIONS = {
    "closed": "both eyes gently closed, as in a relaxed blink (for a person, eyelids and lashes "
              "visible; for a carved pumpkin, the eye holes become thin closed slits)",
    "surprised": "eyes wide open in astonishment (for a person, eyebrows raised high and whites "
                 "showing all around the irises; for a carved pumpkin, big round eye holes)",
}
# There's no mask, so the prompt has to keep everything else where it is: the
# eye window is cut out of the result at the same place. Not just people: "the
# person has..." got a jack-o'-lantern refused, as with the cutout.
EDIT_PROMPT = ("Edit this photo so the face has {expression}. The face may be a person's, an "
               "animal's, a mask, a jack-o'-lantern, a puppet or a toy: keep it the same kind of "
               "thing, in its own material and style. Change only the eyes and brows. Keep the exact "
               "same framing, crop, zoom, head position, face shape, surface, lighting and background, "
               "so the edited photo lines up pixel for pixel with this one. Photorealistic. "
               "Reply with the edited image only.")

# Not just people: for "this person's head" a jack-o'-lantern came back as text
# describing the cutout, with no image.
CUTOUT_PROMPT = ("Cut out just the head of the main subject in this photo, whatever it is: a person, "
                 "an animal, a mask, a jack-o'-lantern, a puppet, a toy or any character with a face. "
                 "For a person: hair, face and ears, down to the chin, with no neck or shoulders; for "
                 "anything else, the whole head or face object (a pumpkin with its stem). Put it on a "
                 "plain pure white background. Keep its face, expression, features, colours and "
                 "texture exactly as they are in the photo; don't beautify or change them. Centred, "
                 "filling most of the frame, with a small white margin all round; don't crop any of it. "
                 "Reply with the edited image only.")
CUTOUT_RETRY = " Return the image itself, not a description of it."
CUTOUT_FALLBACK_NOTE = ("The model wouldn't cut this one out, so the background was removed "
                        "without it: check the edges, or use the original.")
# The fallback: colours (k-means) that are common round the photo's edge are background.
FALLBACK_SIZE = 640
FALLBACK_COLOURS = 8
FALLBACK_EDGE = 0.04      # the edge band, as a fraction of the shorter side
FALLBACK_EDGE_SHARE = 0.08  # a colour this much of the edge band is background

DPI = 300
PAPER_MM = {"letter": (215.9, 279.4), "a4": (210.0, 297.0)}
MARGIN_MM = 7
LABEL_MM = 16      # left of the strip, for frame labels; also the gap to the face
CUTOUT_MARGIN = 0.06  # white added round the cutout, as the model crops tight
GLUE_TAB_MM = 8    # on the end of the strip, under the other end once rolled
TUBE_MM = (20, 80)
HEAD_SCALE = (0.5, 1.0)
SCALE_BAR_MM = 50
# The face plate: a fixed front (134 x 175 mm) with an eye hole and a notch in
# its bottom edge where the jaw drops. Printing for it, the photo's eye window
# is the hole's shape and lands on it, which sets the scale; the face prints
# whole, the jaw left in it.
PLATE_MM = (134.0, 175.0)
PLATE_WINDOW_MM = (85.4, 25.4)    # the eye hole, centred across
PLATE_WINDOW_BOTTOM_MM = 85.2     # its bottom edge, up from the plate's
PLATE_JAW_MM = (73.0, 28.0)       # the notch, centred on the bottom edge
PLATE_ASPECT_SLACK = 0.04         # the page rounds the window to whole pixels


class NoImage(ValueError):
    """The image model answered in words only."""


def decode(b64: str) -> Image.Image:
    """A base64 image (data URL or bare) on white, as RGB."""
    if "," in b64[:100]:
        b64 = b64.split(",", 1)[1]
    try:
        img = Image.open(io.BytesIO(base64.b64decode(b64)))
        img.load()
    except Exception as e:
        raise ValueError(f"couldn't read that image: {e}") from None
    img = img.convert("RGBA")
    flat = Image.new("RGBA", img.size, "white")
    flat.alpha_composite(img)
    return flat.convert("RGB")


def encode(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def head_bounds(img: Image.Image) -> tuple[int, int, int, int]:
    """Box around everything that isn't (near) white background."""
    ink = img.convert("L").point(lambda v: 255 if v < 235 else 0)
    box = ink.getbbox()
    if not box:
        raise ValueError("the image is blank")
    return box


def check_window(img: Image.Image, window) -> tuple[int, int, int, int]:
    try:
        x0, y0, x1, y1 = (int(round(float(v))) for v in window)
    except (TypeError, ValueError):
        raise ValueError("bad eye window") from None
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(img.width, x1), min(img.height, y1)
    if x1 - x0 < 20 or y1 - y0 < 10:
        raise ValueError("the eye window is too small")
    return x0, y0, x1, y1


def _edit(img: Image.Image, prompt: str, aspect: str) -> Image.Image:
    """The image as edited by the model, as RGB."""
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        raise ValueError("this needs OPENROUTER_API_KEY set on the server")
    r = requests.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": IMAGE_MODEL, "modalities": ["image", "text"],
              "image_config": {"aspect_ratio": aspect},
              "messages": [{"role": "user", "content": [
                  {"type": "text", "text": prompt},
                  {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encode(img)}},
              ]}]},
        timeout=EDIT_TIMEOUT_S)
    try:
        reply = r.json()
    except ValueError:
        raise ValueError(f"OpenRouter: {r.status_code} {r.text[:200]}") from None
    if not r.ok or "error" in reply:
        raise ValueError(f"OpenRouter: {reply.get('error', {}).get('message') or r.status_code}")
    images = reply["choices"][0]["message"].get("images") or []
    if not images:
        said = (reply["choices"][0]["message"].get("content") or "").strip()[:200]
        raise NoImage("the model didn't return an image" + (f": {said}" if said else ""))
    return decode(images[0]["image_url"]["url"])


def _remove_background(img: Image.Image) -> Image.Image:
    """Best effort without the model: colours common round the photo's edge are
    background; the biggest central blob left, holes filled (a pumpkin's carved
    eyes are dark, like the night behind it), is the head. On white, cropped."""
    small = img.copy()
    small.thumbnail((FALLBACK_SIZE, FALLBACK_SIZE), Image.LANCZOS)
    px = np.asarray(small, dtype=np.float64)
    h, w, _ = px.shape
    _, labels = kmeans2(px.reshape(-1, 3), FALLBACK_COLOURS, minit="++", seed=0)
    labels = labels.reshape(h, w)
    band = max(2, round(min(h, w) * FALLBACK_EDGE))
    edge = np.zeros((h, w), bool)
    edge[:band], edge[-band:], edge[:, :band], edge[:, -band:] = True, True, True, True
    counts = np.bincount(labels[edge], minlength=FALLBACK_COLOURS) / edge.sum()
    head = ~np.isin(labels, np.flatnonzero(counts >= FALLBACK_EDGE_SHARE))
    head = ndimage.binary_opening(head, iterations=2)
    blobs, n = ndimage.label(head)
    if not n:
        raise ValueError("couldn't find a head in that photo")
    # A big blob near the middle; one running off the photo's edge is the floor,
    # a table or a wall more often than a head (the porch step beat the pumpkin).
    ys, xs = np.mgrid[:h, :w]
    centrality = np.clip(1 - 2 * np.hypot((ys - h / 2) / h, (xs - w / 2) / w), 0, 1) ** 2
    score = ndimage.sum(centrality, blobs, range(1, n + 1))
    score[np.unique(blobs[edge & (blobs > 0)]) - 1] *= 0.2
    mask = ndimage.binary_fill_holes(blobs == 1 + int(np.argmax(score)))
    mask = ndimage.binary_closing(mask, iterations=3)
    alpha = Image.fromarray((mask * 255).astype(np.uint8)).resize(img.size, Image.LANCZOS)
    out = Image.new("RGB", img.size, "white")
    out.paste(img, mask=alpha)
    return out.crop(alpha.getbbox())


def cutout(photo_b64: str) -> dict:
    """Just the head from any photo, on white: {"image": base64 PNG, "note"}.
    The note says when the model wouldn't do it and the background was removed
    without it."""
    img = decode(photo_b64)
    log.info("print: cutting out a head from a %dx%d photo", *img.size)
    # Big phone photos only cost upload time; the model works smaller anyway.
    img.thumbnail((1600, 1600), Image.LANCZOS)
    note = ""
    try:
        try:
            out = _edit(img, CUTOUT_PROMPT, "3:4")
        except NoImage as e:
            log.info("print: no cutout came back (%s); asking again", e)
            out = _edit(img, CUTOUT_PROMPT + CUTOUT_RETRY, "3:4")
    except ValueError as e:
        log.warning("print: the model's cutout failed (%s); removing the background without it", e)
        out, note = _remove_background(img), CUTOUT_FALLBACK_NOTE
    pad = round(max(out.size) * CUTOUT_MARGIN)
    framed = Image.new("RGB", (out.width + 2 * pad, out.height + 2 * pad), "white")
    framed.paste(out, (pad, pad))
    return {"image": encode(framed), "note": note}


def generate(head_b64: str, window, expression: str) -> str:
    """The eye window of the head photo with a new expression, as base64 PNG."""
    if expression not in EXPRESSIONS:
        raise ValueError(f"unknown expression {expression!r}")
    img = decode(head_b64)
    log.info("print: generating %s eyes", expression)
    x0, y0, x1, y1 = check_window(img, window)
    w, h = x1 - x0, y1 - y0

    # A 3:2 crop centred on the window with room around it; off-image parts are white.
    aspect = EDIT_SIZE[0] / EDIT_SIZE[1]
    cw = max(w * 1.2, h * 2.2 * aspect)
    ch = cw / aspect
    cx0, cy0 = (x0 + x1) / 2 - cw / 2, (y0 + y1) / 2 - ch / 2
    scale = EDIT_SIZE[0] / cw
    context = img.transform(EDIT_SIZE, Image.AFFINE, (1 / scale, 0, cx0, 0, 1 / scale, cy0),
                            resample=Image.BICUBIC, fillcolor="white")
    win = (round((x0 - cx0) * scale), round((y0 - cy0) * scale),
           round((x1 - cx0) * scale), round((y1 - cy0) * scale))

    prompt = EDIT_PROMPT.format(expression=EXPRESSIONS[expression])
    try:
        out = _edit(context, prompt, "3:2")
    except NoImage as e:
        log.info("print: no %s eyes came back (%s); asking again", expression, e)
        out = _edit(context, prompt + CUTOUT_RETRY, "3:2")
    if out.size != EDIT_SIZE:
        out = out.resize(EDIT_SIZE, Image.LANCZOS)
    return encode(out.crop(win))


# --- The print ---

def _px(mm: float) -> int:
    return round(mm / 25.4 * DPI)


def _font(mm: float):
    return ImageFont.load_default(size=_px(mm))


def _dashed_rect(draw: ImageDraw.ImageDraw, box, dash: int, width: int, fill):
    x0, y0, x1, y1 = box
    for (ax, ay, bx, by) in ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)):
        length = max(abs(bx - ax), abs(by - ay))
        for s in range(0, length, dash * 2):
            e = min(s + dash, length)
            draw.line((ax + (bx - ax) * s / length, ay + (by - ay) * s / length,
                       ax + (bx - ax) * e / length, ay + (by - ay) * e / length), fill=fill, width=width)


def _scale_bar(draw: ImageDraw.ImageDraw, page_h: int):
    """A 50mm ruler at the bottom, to check the printer didn't scale the page."""
    x, y = _px(MARGIN_MM), page_h - _px(MARGIN_MM)
    draw.line((x, y, x + _px(SCALE_BAR_MM), y), fill="black", width=_px(0.3))
    for t in (0, SCALE_BAR_MM):
        draw.line((x + _px(t), y - _px(2), x + _px(t), y), fill="black", width=_px(0.3))
    draw.text((x + _px(SCALE_BAR_MM + 3), y), f"{SCALE_BAR_MM} mm: measure this. Print at 100% / Actual size.",
              fill="black", font=_font(3), anchor="ls")


def plate_box(window) -> tuple[float, float, float, float, float]:
    """For the face plate: mm per photo pixel, and the plate's corners in the
    photo, given the eye window there (the hole's shape)."""
    x0, y0, x1, y1 = window
    want = PLATE_WINDOW_MM[0] / PLATE_WINDOW_MM[1]
    if abs((x1 - x0) / (y1 - y0) / want - 1) > PLATE_ASPECT_SLACK:
        raise ValueError("the eye window isn't the face plate's shape: choose the face plate on the "
                         "eye window step, and generate the eyes again")
    mm = PLATE_WINDOW_MM[0] / (x1 - x0)
    left = (PLATE_MM[0] - PLATE_WINDOW_MM[0]) / 2
    top = PLATE_MM[1] - PLATE_WINDOW_BOTTOM_MM - PLATE_WINDOW_MM[1]
    px0, py0 = x0 - left / mm, y0 - top / mm
    return mm, px0, py0, px0 + PLATE_MM[0] / mm, py0 + PLATE_MM[1] / mm


# Fitting a face to the plate: the plate's eye hole sets the scale, so a face
# whose mouth isn't the plate's distance below its eyes (a jack-o'-lantern's
# sat 15 mm too high) leaves the jaw notch on plain chin. The face is stretched
# (or squashed) between the eye hole and its mouth so the mouth opens on the
# notch's top edge. Drawing the plate on and asking the image model to redraw
# the face to it moved nothing, and copied the guide lines in; a vision model
# finds the mouth well (within 5 px of a hand mark), and code does the stretch.
MOUTH_MODEL = "google/gemini-3.8-flash"
MOUTH_PROMPT = ("Find the mouth of the face in this image (a person's lips, or a carved or drawn mouth). "
                "Give the line where the mouth opens (between the lips, or the middle of a carved or "
                "drawn mouth) as y scaled 0-1000 from the top of the image. "
                'JSON only: {"open_y": 0}')
FIT_STRETCH = (0.6, 2.0)  # beyond these the face is too far from the plate's shape


def find_mouth(img: Image.Image) -> float:
    """Where the face's mouth opens, as a y in pixels (a vision model)."""
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        raise ValueError("this needs OPENROUTER_API_KEY set on the server")
    r = requests.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": MOUTH_MODEL, "messages": [{"role": "user", "content": [
            {"type": "text", "text": MOUTH_PROMPT},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encode(img)}}]}]},
        timeout=EDIT_TIMEOUT_S)
    try:
        said = r.json()["choices"][0]["message"]["content"]
        return float(json.loads(said[said.index("{"):said.rindex("}") + 1])["open_y"]) * img.height / 1000
    except (ValueError, KeyError, IndexError, TypeError):
        raise ValueError(f"couldn't find the mouth ({r.status_code}): set the mouth line by hand") from None


def fit_plate(head_b64: str, window, mouth_y: float | None = None) -> dict:
    """The head stretched between the eye window and the mouth so the mouth
    opens on the plate's jaw hinge: {"image": base64 PNG, "mouth_y": where the
    mouth was found}. Everything down to the window's bottom is untouched (so
    eyes already generated still fit); below the mouth just moves down or up."""
    img = decode(head_b64)
    window = check_window(img, window)
    mm, _, _, _, plate_bottom = plate_box(window)
    hinge = plate_bottom - PLATE_JAW_MM[1] / mm
    mouth = find_mouth(img) if mouth_y is None else float(mouth_y)
    eyes = window[3]
    if mouth <= eyes + 5:
        raise ValueError("the mouth is up in the eye window: move the window up over the eyes")
    stretch = (hinge - eyes) / (mouth - eyes)
    log.info("print: fitting to the plate, mouth at %.0f, hinge at %.0f (x%.2f)", mouth, hinge, stretch)
    if not FIT_STRETCH[0] <= stretch <= FIT_STRETCH[1]:
        raise ValueError(f"the face would need stretching x{stretch:.1f} between the eyes and mouth: "
                         "widen or narrow the eye window first")
    px = np.asarray(img, dtype=np.float32)
    shift = hinge - mouth
    rows = np.arange(round(img.height + shift), dtype=np.float32)
    src = np.interp(rows, [0, eyes, hinge, img.height + shift], [0, eyes, mouth, img.height])
    lo = np.clip(np.floor(src).astype(int), 0, img.height - 1)
    hi = np.minimum(lo + 1, img.height - 1)
    f = (src - lo)[:, None, None]
    out = Image.fromarray((px[lo] * (1 - f) + px[hi] * f).clip(0, 255).astype(np.uint8))
    return {"image": encode(out), "mouth_y": mouth}


def squeeze_to_plate(img: Image.Image, bounds, window, mm: float, plate_at) -> Image.Image:
    """The photo's piece for the plate (photo pixels, white past its edges),
    with none of the head cut off: what's past the plate's edges is squeezed
    in. The eye window and the stretch down to the jaw notch's top keep their
    size, so the eyes stay on the hole and the mouth on the notch; only the
    head around them (a stem, a chin, the sides) gets squashed."""
    left, top, right, bottom = plate_at
    hinge = bottom - PLATE_JAW_MM[1] / mm
    # Cuts across and down: plate edge (or the head's, past it), the middle, the far edge.
    src_x = [min(bounds[0], left), window[0], window[2], max(bounds[2], right)]
    src_y = [min(bounds[1], top), window[1], hinge, max(bounds[3], bottom)]
    to_x = [left, window[0], window[2], right]
    to_y = [top, window[1], hinge, bottom]
    out = Image.new("RGB", (round(right - left), round(bottom - top)), "white")
    for i in range(3):
        for j in range(3):
            box = (src_x[i], src_y[j], src_x[i + 1], src_y[j + 1])
            size = (round(to_x[i + 1] - left) - round(to_x[i] - left),
                    round(to_y[j + 1] - top) - round(to_y[j] - top))
            if min(size) < 1 or box[2] <= box[0] or box[3] <= box[1]:
                continue
            pad = Image.new("RGB", (max(1, round(box[2] - box[0])), max(1, round(box[3] - box[1]))), "white")
            pad.paste(img, (-round(box[0]), -round(box[1])))
            out.paste(pad.resize(size, Image.LANCZOS), (round(to_x[i] - left), round(to_y[j] - top)))
    return out


def make_pdf(body: dict) -> bytes:
    """The face and the eye strip, at the scale the tube sets (or, for the
    face plate, its eye hole does): the face on one page and the strip on the
    next, each centred (side by side, they were cramped and awkward to cut out)."""
    img = decode(body.get("image", ""))
    window = check_window(img, body.get("window"))
    frames = body.get("frames") or {}
    if not all(frames.get(k) for k in EXPRESSIONS):
        raise ValueError("generate (or upload) the closed and surprised eyes first")
    paper = PAPER_MM.get(body.get("paper", "letter"))
    if not paper:
        raise ValueError("paper: letter or a4")
    tube_mm = float(body.get("tube_mm", 0))
    if not TUBE_MM[0] <= tube_mm <= TUBE_MM[1]:
        raise ValueError(f"tube diameter must be {TUBE_MM[0]}..{TUBE_MM[1]} mm")
    plate = body.get("fit") == "plate"
    mark_window = body.get("mark_window", True) or plate

    # A quarter turn of the tube per frame. At 100% head size the eye window
    # is one frame tall; on the plate, the eye hole sets it.
    pitch_mm = math.pi * tube_mm / 4
    if plate:
        mm_per_px, *plate_at = plate_box(window)
        if pitch_mm < PLATE_WINDOW_MM[1] - 0.05:
            raise ValueError(f"the eye hole is {PLATE_WINDOW_MM[1]:g} mm tall, more than a quarter turn of that "
                             f"tube: use one at least {PLATE_WINDOW_MM[1] * 4 / math.pi:.1f} mm across")
    else:
        head_scale = float(body.get("head_scale", 1))
        if not HEAD_SCALE[0] <= head_scale <= HEAD_SCALE[1]:
            raise ValueError("head size must be 50..100%")
        mm_per_px = pitch_mm * head_scale / (window[3] - window[1])
    bounds = head_bounds(img)
    face_mm = PLATE_MM if plate else ((bounds[2] - bounds[0]) * mm_per_px, (bounds[3] - bounds[1]) * mm_per_px)
    frame_w_mm = (window[2] - window[0]) * mm_per_px
    strip_mm = (frame_w_mm, 4 * pitch_mm + GLUE_TAB_MM)

    room = (paper[0] - 2 * MARGIN_MM, paper[1] - 2 * MARGIN_MM - 16)  # top note, scale bar
    need = face_mm
    if need[0] > room[0] or need[1] > room[1]:
        raise ValueError(f"the face would be {face_mm[0]:.0f}x{face_mm[1]:.0f} mm, too big for the page; "
                         "make the eye window taller or use a thinner tube")
    if LABEL_MM + strip_mm[0] > room[0] or strip_mm[1] > room[1]:
        raise ValueError(f"the eye strip would be {strip_mm[0]:.0f}x{strip_mm[1]:.0f} mm, too big for the "
                         "page; make the eye window narrower or use a thinner tube")

    page_size = (_px(paper[0]), _px(paper[1]))
    face_page, strip_page = pages = [Image.new("RGB", page_size, "white") for _ in range(2)]
    ink, faint, line = "black", (120, 120, 120), _px(0.3)

    # Each centred across its page (the strip with its labels), and down it.
    face_at = ((paper[0] - need[0]) / 2, (paper[1] - need[1]) / 2)
    strip_at = ((paper[0] - strip_mm[0] + LABEL_MM) / 2, (paper[1] - strip_mm[1]) / 2)

    draw = ImageDraw.Draw(face_page)
    fx, fy = _px(face_at[0]), _px(face_at[1])
    if plate:
        # The whole head, squeezed onto the plate, and its eye hole.
        piece = squeeze_to_plate(img, bounds, window, mm_per_px, plate_at)
        face_page.paste(piece.resize((_px(PLATE_MM[0]), _px(PLATE_MM[1])), Image.LANCZOS), (fx, fy))
        hole_x = fx + _px((PLATE_MM[0] - PLATE_WINDOW_MM[0]) / 2)
        hole_y = fy + _px(PLATE_MM[1] - PLATE_WINDOW_BOTTOM_MM - PLATE_WINDOW_MM[1])
        _dashed_rect(draw, (hole_x, hole_y, hole_x + _px(PLATE_WINDOW_MM[0]), hole_y + _px(PLATE_WINDOW_MM[1])),
                     dash=_px(2), width=line, fill=ink)
    else:
        # The face, with the window to cut out marked.
        face_page.paste(img.crop(bounds).resize((_px(face_mm[0]), _px(face_mm[1])), Image.LANCZOS), (fx, fy))
        if mark_window:
            to_page = lambda x, y: (fx + _px((x - bounds[0]) * mm_per_px), fy + _px((y - bounds[1]) * mm_per_px))
            _dashed_rect(draw, (*to_page(window[0], window[1]), *to_page(window[2], window[3])),
                         dash=_px(2), width=line, fill=ink)

    # The strip: one rectangle to cut out, top to bottom spare, surprised,
    # open, closed, glue tab. Ticks outside it mark where frames meet.
    draw = ImageDraw.Draw(strip_page)
    sx, sy = _px(strip_at[0]), _px(strip_at[1])
    fw = _px(frame_w_mm)
    order = [("spare", decode(frames["surprised"])),
             ("surprised", decode(frames["surprised"])),
             ("open", img.crop(window)),
             ("closed", decode(frames["closed"]))]
    edges = [sy + _px(i * pitch_mm) for i in range(5)]
    fh = _px((window[3] - window[1]) * mm_per_px)
    for (label, frame), top, bottom in zip(order, edges, edges[1:]):
        # Centred in its quarter turn; when the window's shorter than that, its
        # top and bottom rows are stretched over the rest, so no gap shows mid-turn.
        frame = frame.resize((fw, fh), Image.LANCZOS)
        y = top + (bottom - top - fh) // 2
        if y > top:
            strip_page.paste(frame.crop((0, 0, fw, 1)).resize((fw, y - top)), (sx, top))
        if bottom > y + fh:
            strip_page.paste(frame.crop((0, fh - 1, fw, fh)).resize((fw, bottom - y - fh)), (sx, y + fh))
        strip_page.paste(frame, (sx, y))
        draw.text((sx - _px(3.5), (top + bottom) // 2), label, fill=faint, font=_font(2), anchor="rm")
    for y in edges[1:]:
        draw.line((sx - _px(3), y, sx - _px(1), y), fill=ink, width=line)
        draw.line((sx + fw + _px(1), y, sx + fw + _px(3), y), fill=ink, width=line)
    tab_bottom = edges[-1] + _px(GLUE_TAB_MM)
    draw.rectangle((sx, edges[-1], sx + fw - 1, tab_bottom), fill=(232, 232, 232))
    draw.text((sx + fw // 2, (edges[-1] + tab_bottom) // 2), "glue: roll the top edge over this",
              fill=faint, font=_font(2.8), anchor="mm")
    draw.rectangle((sx, sy, sx + fw - 1, tab_bottom), outline=ink, width=line)

    if plate:
        face_notes = (f"Page 1 of 2: for the {PLATE_MM[0]:g} x {PLATE_MM[1]:g} mm face plate. Cut out the face and "
                      "its dashed eye hole, and glue it on, lined up with the plate's own.",
                      "The eye strip is on page 2.")
    else:
        face_notes = (f"Page 1 of 2: cut out the face ({face_mm[0]:.0f} x {face_mm[1]:.0f} mm)"
                      + (" and its dashed eye window." if mark_window else "."),
                      "The eye strip that goes behind it is on page 2.")
    notes = [
        face_notes,
        (f"Page 2 of 2: cut out the eye strip ({strip_mm[0]:.0f} x {strip_mm[1]:.0f} mm) in one piece.",
         f"Roll it round a {tube_mm:g} mm tube, pictures out, so the open eyes show at rest."),
    ]
    for page, lines in zip(pages, notes):
        draw = ImageDraw.Draw(page)
        for i, text in enumerate(lines):
            draw.text((_px(MARGIN_MM), _px(MARGIN_MM + 4.5 * i)), text, fill=faint, font=_font(3), anchor="lt")
        _scale_bar(draw, page_size[1])

    buf = io.BytesIO()
    pages[0].save(buf, "PDF", resolution=DPI, save_all=True, append_images=pages[1:])
    return buf.getvalue()
