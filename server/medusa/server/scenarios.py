"""Scenarios: named ways the room is set up ("Work demo", "Home"), switched
between one at a time from the config page.

A scenario holds a prompt every head is told (where they are, who they're
talking to), the shared knowledge, the conversation settings, who's on the
stage and which character each physical head plays. The live copies of all but
the prompt stay where they always were (settings.json, knowledge.txt, the
characters' stage flags); scenarios.json keeps the rest. Switching first saves
what's on now into the scenario being left, so it comes back as it was left.
"""

import json
import logging
import threading

import characters

log = logging.getLogger("robo-stub")

# The settings a scenario keeps; voice quality, blinking and the like are the
# hardware's, the same in every scenario.
SETTINGS = ("persona", "conversation", "max_lines", "chattiness", "web_search")


class Scenarios:
    def __init__(self, settings):
        self.settings = settings
        self.file = settings.base / "scenarios.json"
        # {"active": name or "", "scenarios": {name: {"title", "prompt", "settings",
        # "knowledge", "stage", "heads"}}}
        self.data = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() \
            else {"active": "", "scenarios": {}}
        self.lock = threading.Lock()

    def _save(self):
        self.file.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")

    def listing(self) -> dict:
        """For the config page: which is on, and each one's name, title and prompt."""
        return {"active": self.data["active"],
                "scenarios": sorted(({"name": n, "title": s["title"], "prompt": s["prompt"]}
                                     for n, s in self.data["scenarios"].items()), key=lambda s: s["title"].lower())}

    def prompt(self) -> str:
        """The active scenario's prompt, for every head."""
        active = self.data["scenarios"].get(self.data["active"])
        return active["prompt"] if active else ""

    def _snapshot(self) -> dict:
        """What's on now, as a scenario keeps it."""
        st = self.settings
        return {"settings": {k: st.values[k] for k in SETTINGS},
                "knowledge": st.knowledge(),
                "stage": [c["name"] for c in st.characters.all() if c["stage"] and not c.get("backstage")],
                "heads": {d: own.get("character") for d, own in st.values["heads"].items()
                          if not characters.stage_character(d)}}

    def _apply(self, saved: dict):
        """Puts a scenario's snapshot live. What's gone since (a character
        deleted, a head forgotten) is skipped; what's new is left as it is."""
        st = self.settings
        values = dict(saved["settings"])
        if not st.characters.exists(values.get("persona", "")):
            values.pop("persona", None)
        st.update(values)
        st.save_knowledge(saved["knowledge"])
        on = set(saved["stage"])
        for c in st.characters.all():
            # A guest's character waiting backstage waits for an admin, whatever the scenario.
            if not c.get("backstage") and c["stage"] != (c["name"] in on):
                st.characters.save({"name": c["name"], "stage": c["name"] in on})
        for device_id, character in saved["heads"].items():
            if device_id in st.values["heads"] and (character is None or st.characters.exists(character)):
                if st.values["heads"][device_id].get("character") != character:
                    st.update_head(device_id, {"character": character})
        st.on_change()

    def create(self, title: str, prompt: str = "") -> str:
        """A new scenario of what's on now, which becomes the active one."""
        title = title.strip()[:40]
        base = characters.slug(title)
        if not base:
            raise ValueError("give the scenario a name")
        with self.lock:
            name = next(n for n in (base, *(f"{base}-{i}" for i in range(2, 100))) if n not in self.data["scenarios"])
            now = self._snapshot()
            if self.data["active"] in self.data["scenarios"]:
                self.data["scenarios"][self.data["active"]].update(now)
            self.data["scenarios"][name] = {"title": title, "prompt": prompt.strip()[:2000], **now}
            self.data["active"] = name
            self._save()
        log.info("scenario %r made from what's on now", title)
        return name

    def edit(self, name: str, title: str | None = None, prompt: str | None = None):
        with self.lock:
            scenario = self.data["scenarios"].get(name)
            if not scenario:
                raise ValueError("no such scenario")
            if title is not None:
                if not title.strip():
                    raise ValueError("give the scenario a name")
                scenario["title"] = title.strip()[:40]
            if prompt is not None:
                scenario["prompt"] = prompt.strip()[:2000]
            self._save()
        log.info("scenario %r saved", scenario["title"])

    def switch(self, name: str):
        with self.lock:
            if name not in self.data["scenarios"]:
                raise ValueError("no such scenario")
            if name == self.data["active"]:
                return
            if self.data["active"] in self.data["scenarios"]:
                self.data["scenarios"][self.data["active"]].update(self._snapshot())
            self._apply(self.data["scenarios"][name])
            self.data["active"] = name
            self._save()
        log.info("switched to the scenario %r", self.data["scenarios"][name]["title"])

    def delete(self, name: str):
        with self.lock:
            if name == self.data["active"]:
                raise ValueError("that's the scenario that's on; switch to another first")
            if self.data["scenarios"].pop(name, None) is None:
                raise ValueError("no such scenario")
            self._save()
