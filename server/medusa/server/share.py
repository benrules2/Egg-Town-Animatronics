"""Something a person shows the heads from the web page ("what do you think of
this?"): a photo, a document or a web page, turned into what a model can read.
An image stays an image (the chat model can see); everything else becomes text.
pipeline.describe_share writes it up for the heads.
"""

import base64
import io
import ipaddress
import re
import socket
import time
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlparse

import requests
from PIL import Image, ImageOps

MAX_UPLOAD = 20 * 1024 * 1024
# Plenty for a model to see a photo by, and small enough to send quickly.
IMAGE_SIDE = 1600
# A document's text past this is cut: the heads get a summary anyway.
MAX_TEXT = 15000
FETCH_TIMEOUT_S = 10
# The stage window's webcam: a smaller frame is plenty for a glance, and a
# view nobody has refreshed in this long is gone (the camera's off, the tab shut).
CAMERA_SIDE = 768
CAMERA_STALE_S = 60
USER_AGENT = "Mozilla/5.0 (compatible; RoboHead/1.0)"


@dataclass
class Shared:
    label: str          # how the heads hear of it: "a photo", 'a document called "x.pdf"'
    image: str = ""     # a data: URL, for a photo
    text: str = ""      # for a document or web page


def from_upload(name: str, data: bytes) -> Shared:
    if not data:
        raise ValueError("that file is empty")
    if len(data) > MAX_UPLOAD:
        raise ValueError("that file is too big (20 MB at most)")
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in ("pdf", "docx", "txt", "md", "csv", "html", "htm") or data[:5] == b"%PDF-":
        return Shared(f'a document called "{name}"', text=_document_text(ext, data))
    try:
        return Shared("a photo", image=_image_url(data))
    except Exception:
        raise ValueError("that isn't a photo or a document the heads can read (PDF, Word, text)")


def from_url(url: str) -> Shared:
    url = url.strip()
    if not re.match(r"^https?://", url):
        url = "https://" + url
    if not urlparse(url).hostname:
        raise ValueError("that doesn't look like a web address")
    _check_public(url)
    try:
        res = requests.get(url, timeout=FETCH_TIMEOUT_S, headers={"User-Agent": USER_AGENT})
        res.raise_for_status()
    except requests.RequestException as e:
        raise ValueError(f"couldn't open that page ({e.__class__.__name__})")
    _check_public(res.url)  # after redirects
    kind = res.headers.get("Content-Type", "").split(";")[0].strip().lower()
    data = res.content[:MAX_UPLOAD]
    if kind.startswith("image/"):
        return Shared(f"a picture from {urlparse(url).hostname}", image=_image_url(data))
    if kind == "application/pdf" or data[:5] == b"%PDF-":
        return Shared(f"a PDF from {url}", text=_document_text("pdf", data))
    if kind in ("text/html", "application/xhtml+xml", ""):
        title, text = _html_text(res.text)
        if not text:
            raise ValueError("that page has no text the heads can read (it may need JavaScript)")
        return Shared(f'a web page, "{title}" ({urlparse(url).hostname})' if title
                      else f"a web page from {urlparse(url).hostname}", text=text[:MAX_TEXT])
    if kind.startswith("text/"):
        return Shared(f"a text file from {url}", text=res.text[:MAX_TEXT])
    raise ValueError(f"the heads can't read that kind of page ({kind})")


def _check_public(url: str):
    """Only pages on the internet: the page may be handed to guests, and the
    server sits on the home network (the router, other machines)."""
    host = urlparse(url).hostname or ""
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(host, None)}
    except socket.gaierror:
        raise ValueError("couldn't find that site")
    if any(not ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs):
        raise ValueError("the heads only look at pages on the internet")


class Camera:
    """The stage window's latest webcam frame, which heads on a model that can
    see (pipeline.VISION_MODELS) get in their conversation every few lines.
    Only the newest frame is kept, in memory."""

    def __init__(self):
        self.image = ""
        self.seen = 0.0

    def frame(self, data: bytes):
        self.image = _image_url(data, CAMERA_SIDE)
        self.seen = time.monotonic()

    def still(self):
        """The camera's still on and nothing much has changed."""
        if self.image:
            self.seen = time.monotonic()

    def now(self) -> str:
        """The frame as a data: URL, or "" once the camera's gone quiet."""
        return self.image if time.monotonic() - self.seen < CAMERA_STALE_S else ""


def _image_url(data: bytes, side: int = IMAGE_SIDE) -> str:
    """`data` as a JPEG data: URL, upright and at most `side` on a side."""
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    img.thumbnail((side, side))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _document_text(ext: str, data: bytes) -> str:
    if ext == "pdf" or data[:5] == b"%PDF-":
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError
        text = ""
        try:
            for page in PdfReader(io.BytesIO(data)).pages:
                text += (page.extract_text() or "") + "\n"
                if len(text) > MAX_TEXT:
                    break
        except PyPdfError:
            raise ValueError("that PDF looks damaged; the heads couldn't read it")
    elif ext == "docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
        except (zipfile.BadZipFile, KeyError):
            raise ValueError("that Word file looks damaged (or it's an old .doc; save it as .docx)")
        text = re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", xml))
    elif ext in ("html", "htm"):
        text = _html_text(data.decode("utf-8", "ignore"))[1]
    else:
        text = data.decode("utf-8", "ignore")
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if not text:
        raise ValueError("couldn't find any text in that document (a scanned PDF? send a photo of it)")
    return text[:MAX_TEXT]


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "aside"}

    def __init__(self):
        super().__init__()
        self.title, self.parts, self.skipping, self.in_title = "", [], 0, False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        self.in_title = tag == "title"

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1
        if tag in ("p", "div", "li", "h1", "h2", "h3", "br", "tr"):
            self.parts.append("\n")
        self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skipping:
            self.parts.append(data)


def _html_text(html: str) -> tuple[str, str]:
    """(title, readable text) of a page, without its scripts and menus."""
    p = _Text()
    p.feed(html)
    text = re.sub(r"[ \t]+", " ", "".join(p.parts))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return " ".join(p.title.split()), text
