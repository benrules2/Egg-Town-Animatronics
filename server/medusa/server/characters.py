"""Characters: who a head is. Each is a personality prompt, personas/<name>.txt
(the persona the room's prompts use), plus characters/<name>/character.json
with its display title, its voice (voices/<voice>.wav; blank for the default
voice) and whether it's on the stage, and optionally a face:

    face.png                 the cutout head, on white
    closed.png, surprised.png  the eye window's other expressions
    face.json                {"window": eye window, "jaw": [x0, mouth y, x1(, jaw bottom y)]}
                             in face.png's pixels

A face can be printed for a physical head (headprint.py), and a character with
a face on the stage gets a virtual head there (/stage): the browser joins the
room as device ID face-<name>, always playing this character.

A guest's characters (people.py) record their "owner". They start
"backstage": nothing goes on the stage until an admin lets it on, and a guest
changing its face, name or personality sends it back. An admin can make any
character "shared", for every guest to put on their stage (but not change).

A persona file with no folder is a character too (titled from its name, with
the voice of the same name if there is one), so older personas carry over.
"""

import json
import re
import shutil
from pathlib import Path

import headprint

FRAMES = ("face", "closed", "surprised")
DEVICE_PREFIX = "face-"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:32]


def device_id(name: str) -> str:
    return DEVICE_PREFIX + name


def stage_character(device: str) -> str | None:
    """The character a stage head plays, from its device ID."""
    return device[len(DEVICE_PREFIX):] if device.startswith(DEVICE_PREFIX) else None


class Characters:
    def __init__(self, base: Path):
        self.personas = base / "personas"
        self.voices = base / "voices"
        self.dir = base / "characters"
        self.dir.mkdir(exist_ok=True)

    def _folder(self, name: str) -> Path:
        if not NAME_RE.match(name):
            raise ValueError("bad character name")
        return self.dir / name

    def exists(self, name: str) -> bool:
        return bool(NAME_RE.match(name)) and (self.personas / f"{name}.txt").exists()

    def info(self, name: str) -> dict:
        """{"title", "voice", "stage"} (defaults for a bare persona)."""
        meta = self._folder(name) / "character.json"
        if meta.exists():
            return json.loads(meta.read_text(encoding="utf-8"))
        voice = name if (self.voices / f"{name}.wav").exists() else ""
        return {"title": name.replace("-", " ").replace("_", " ").title(), "voice": voice, "stage": False}

    def face(self, name: str) -> dict | None:
        meta = self._folder(name) / "face.json"
        if not meta.exists():
            return None
        return {**json.loads(meta.read_text(encoding="utf-8")), "updated": meta.stat().st_mtime}

    def get(self, name: str) -> dict:
        prompt = (self.personas / f"{name}.txt").read_text(encoding="utf-8").strip()
        return {"name": name, "device_id": device_id(name), **self.info(name), "prompt": prompt,
                "face": self.face(name)}

    def all(self) -> list[dict]:
        out = [self.get(p.stem) for p in self.personas.glob("*.txt") if NAME_RE.match(p.stem)]
        return sorted(out, key=lambda c: c["title"].lower())

    def on_stage(self) -> list[dict]:
        return [c for c in self.all() if c["stage"] and c["face"] and not c.get("backstage")]

    def owned_by(self, email: str) -> list[dict]:
        """The characters a guest made (see people.py)."""
        return [c for c in self.all() if c.get("owner") == email]

    def for_guest(self, email: str) -> list[dict]:
        """What a guest sees: their own characters and the shared ones."""
        return [c for c in self.all() if c.get("owner") == email or c.get("shared")]

    def save(self, body: dict, owner: str = "") -> dict:
        """Creates a character (no "name") or changes one ("name"); fields left
        out are kept. "title", "prompt", "voice", "stage", and "face": None to
        remove it, or {"image", "window", "frames": {"closed", "surprised"},
        "jaw"} with images as base64 (data URLs or bare). Admins also set
        "shared", "backstage" and "model" (pipeline.MODELS). `owner`: the guest making or changing it,
        which sends it backstage if it's new or looks or talks differently."""
        name = body.get("name")
        if name:
            if not self.exists(name):
                raise ValueError("no such character")
            info = self.info(name)
        else:
            base = slug(str(body.get("title", "")))
            if not base:
                raise ValueError("give the character a name")
            name = next(n for n in (base, *(f"{base}-{i}" for i in range(2, 100))) if not self.exists(n))
            info = {"title": "", "voice": "", "stage": False}
            if owner:
                info["owner"] = owner
        if owner and (not body.get("name") or "face" in body
                      or ("title" in body and str(body["title"]).strip()[:40] != info["title"])
                      or ("prompt" in body and str(body["prompt"]).strip() != self.get(name)["prompt"])):
            info["backstage"] = True
        if "title" in body:
            info["title"] = str(body["title"]).strip()[:40]
        if not info["title"]:
            raise ValueError("give the character a name")
        if "voice" in body:
            voice = body["voice"] or ""
            if voice and not (self.voices / f"{voice}.wav").exists():
                raise ValueError(f"no voice {voice!r}")
            info["voice"] = voice
        if "stage" in body:
            info["stage"] = bool(body["stage"])
        if "model" in body:
            info["model"] = str(body["model"] or "")
        for key in ("shared", "backstage"):
            if key in body and not owner:
                info[key] = bool(body[key])
        prompt = str(body["prompt"]).strip() if "prompt" in body else None
        if prompt == "" or (prompt is None and not self.exists(name)):
            raise ValueError("write (or generate) who they are first")

        folder = self._folder(name)
        if "face" in body:
            if body["face"]:
                self._save_face(folder, body["face"])
            else:
                for f in (*(f"{k}.png" for k in FRAMES), "face.json"):
                    (folder / f).unlink(missing_ok=True)
        if prompt is not None:
            (self.personas / f"{name}.txt").write_text(prompt + "\n", encoding="utf-8")
        folder.mkdir(exist_ok=True)
        (folder / "character.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        return self.get(name)

    def _save_face(self, folder: Path, face: dict):
        img = headprint.decode(face.get("image", ""))
        window = headprint.check_window(img, face.get("window"))
        frames = face.get("frames") or {}
        if not all(frames.get(k) for k in headprint.EXPRESSIONS):
            raise ValueError("generate (or upload) the closed and surprised eyes first, or remove the face")
        try:
            jaw = [int(round(float(v))) for v in face.get("jaw")]
            if len(jaw) not in (3, 4):
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("bad jaw") from None
        x0, y, x1 = jaw[:3]
        if not (0 <= x0 < x1 <= img.width and window[3] <= y < img.height):
            raise ValueError("the jaw must sit below the eye window, inside the photo")
        # The jaw's bottom edge: to the chin when left out.
        if len(jaw) == 4 and not y < jaw[3] <= img.height:
            raise ValueError("the jaw's bottom must sit below the mouth line, inside the photo")
        folder.mkdir(exist_ok=True)
        img.save(folder / "face.png")
        for key in headprint.EXPRESSIONS:
            headprint.decode(frames[key]).save(folder / f"{key}.png")
        (folder / "face.json").write_text(json.dumps({"window": list(window), "jaw": jaw}, indent=2) + "\n",
                                          encoding="utf-8")

    def image(self, name: str, frame: str) -> bytes:
        if frame not in FRAMES:
            raise ValueError("bad frame")
        path = self._folder(name) / f"{frame}.png"
        if not path.exists():
            raise FileNotFoundError(name)
        return path.read_bytes()

    def delete(self, name: str):
        if not self.exists(name):
            raise ValueError("no such character")
        (self.personas / f"{name}.txt").unlink(missing_ok=True)
        shutil.rmtree(self._folder(name), ignore_errors=True)
