"""Heads in Google Meet calls as members of their own: one meetbot.py (Chrome)
per head, started and stopped from the page. Each joins the room as that
character's head (device ID face-<name>, like the stage), so a character on
the stage moves into the call."""

import atexit
import base64
import json
import logging
import re
import subprocess
import sys
import threading
from pathlib import Path

import characters

log = logging.getLogger("robo-stub")

# meet.google.com/abc-defg-hij, or a Workspace nickname.
MEET_URL = re.compile(r"^(?:https?://)?meet\.google\.com/([a-z0-9][a-z0-9-]{2,60})/?(?:\?.*)?$", re.IGNORECASE)
MAX_BOTS = 6  # each is a whole Chrome


class Meet:
    def __init__(self, chars: characters.Characters, ws_port: int):
        self.characters = chars
        self.ws = f"ws://127.0.0.1:{ws_port}/ws"
        self.bots: dict[str, dict] = {}  # character name -> {"proc", "title", "url", "status", "detail"}
        self.lock = threading.Lock()
        atexit.register(self.leave)

    def start(self, url: str, names: list[str]) -> list[dict]:
        m = MEET_URL.match(url.strip())
        if not m:
            raise ValueError("paste a Google Meet link (meet.google.com/abc-defg-hij)")
        url = f"https://meet.google.com/{m.group(1)}"
        with self.lock:
            busy = [n for n, b in self.bots.items() if b["proc"].poll() is None]
            new = [n for n in dict.fromkeys(names) if n not in busy]
            if not new:
                raise ValueError("pick at least one head that isn't in a call already")
            if len(busy) + len(new) > MAX_BOTS:
                raise ValueError(f"at most {MAX_BOTS} heads in calls at once (each is a whole Chrome)")
            for name in new:
                if not self.characters.exists(name):
                    raise ValueError(f"no character {name!r}")
            for name in new:
                self._launch(name, url)
        return self.status()

    def _launch(self, name: str, url: str):
        info, face = self.characters.info(name), self.characters.face(name)
        images = None
        if face:
            images = {f: "data:image/png;base64," + base64.b64encode(self.characters.image(name, f)).decode()
                      for f in characters.FRAMES}
        cfg = {"url": url, "title": info["title"], "device_id": characters.device_id(name), "ws": self.ws,
               "face": {"window": face["window"], "jaw": face["jaw"]} if face else None, "images": images}
        proc = subprocess.Popen([sys.executable, str(Path(__file__).parent / "meetbot.py")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8")
        proc.stdin.write(json.dumps(cfg))
        proc.stdin.close()
        bot = {"proc": proc, "title": info["title"], "url": url, "status": "starting", "detail": ""}
        self.bots[name] = bot
        threading.Thread(target=self._follow, args=(name, bot), daemon=True, name=f"meet-{name}").start()
        log.info("%s is joining %s", info["title"], url)

    def _follow(self, name: str, bot: dict):
        """The bot's progress, into its status and the server log."""
        for line in bot["proc"].stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                msg = None
            # Anything that isn't the bot's own {"status"} is Chrome talking. A stray
            # line of JSON that wasn't (a bare number) used to kill this thread,
            # freezing the status and leaving the bot's output undrained.
            if not isinstance(msg, dict) or "status" not in msg:
                log.info("%s's Chrome: %s", bot["title"], line.rstrip()[:300])
                continue
            if msg["status"] == "page":
                log.info("%s in Meet: %s", bot["title"], msg["detail"])
                continue
            bot["status"], bot["detail"] = msg["status"], msg.get("detail", "")
            log.info("%s in Meet: %s%s", bot["title"], bot["status"], f" ({bot['detail']})" if bot["detail"] else "")
        bot["proc"].wait()
        if bot["status"] not in ("left", "turned away", "failed"):
            bot["status"], bot["detail"] = "left", f"Chrome exited ({bot['proc'].returncode})"

    def leave(self, name: str | None = None):
        """Has a head (or every head) leave its call."""
        with self.lock:
            for n, bot in self.bots.items():
                if (name is None or n == name) and bot["proc"].poll() is None:
                    bot["status"] = "leaving"
                    bot["proc"].terminate()  # meetbot.py clicks Leave call on SIGTERM

    def status(self) -> list[dict]:
        return [{"character": n, "title": b["title"], "url": b["url"], "status": b["status"], "detail": b["detail"],
                 "running": b["proc"].poll() is None} for n, b in self.bots.items()]
