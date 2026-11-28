"""Text-only dry run of the heads: a scene or a free conversation with the real
personas, prompts, scene planner and turn rules, but no devices, audio or TTS.
For tuning the dialogue.

    python dryrun.py scene "let's act out a shakespeare play"
    python dryrun.py chat "the best food in Toronto"
    python dryrun.py scene "a heist" --heads max alex --cut-after 5

Each line is one chat-model call; it paces itself to stay under the per-minute
chat limit.
"""

import argparse
import random
import time
from pathlib import Path

import pipeline
import room

PERSONAS = Path(__file__).parent / "personas"
# Trial keys allow ~20 chat calls a minute.
MIN_CALL_GAP_S = 3.2


class Head:
    def __init__(self, name: str, persona: str, client, scene_ref: dict):
        self.name = name
        self.persona = persona
        self.last_spoke = 0
        self.brain = pipeline.Brain(client, self.prompt)
        self.scene_ref = scene_ref  # {"scene": ...}, shared
        self.others: list["Head"] = []

    def prompt(self) -> str:
        others = [(o.name, pipeline.persona_bio(o.persona)) for o in self.others]
        scene = self.scene_ref.get("scene")
        knowledge = Path(__file__).parent / "knowledge.txt"
        return (self.persona
                + pipeline.knowledge_prompt(knowledge.read_text(encoding="utf-8").strip() if knowledge.exists() else "")
                + pipeline.group_prompt(self.name, others)
                + (pipeline.scene_prompt(scene, self.name) if scene else ""))


class DryRun:
    def __init__(self, names: list[str]):
        self.client = pipeline.make_client()
        self.ref: dict = {}
        self.heads = [Head(n.title(), (PERSONAS / f"{n}.txt").read_text(encoding="utf-8").strip(), self.client, self.ref)
                      for n in names]
        for h in self.heads:
            h.others = [o for o in self.heads if o is not h]
        self.lines = 0
        self.last_call = 0.0

    def label(self, head: Head) -> str:
        """As room.py: "Ivy (as Evelyn)" during a scene."""
        role = (self.ref.get("scene") or {}).get("roles", {}).get(head.name)
        return f"{head.name} (as {role['character']})" if role and role.get("character") not in (None, head.name) else head.name

    def say(self, head: Head, pending: list[tuple[str | None, str]], note: str = "") -> str:
        wait = self.last_call + MIN_CALL_GAP_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last_call = time.monotonic()
        names, own = [h.name for h in self.heads], [head.name]
        if self.ref.get("scene"):
            names += [r["character"] for r in self.ref["scene"]["roles"].values()]
            own.append(self.ref["scene"]["roles"].get(head.name, {}).get("character", ""))
        said = " ".join(head.brain.chunks(pending, names, own))
        self.lines += 1
        head.last_spoke = self.lines
        print(f"\n{head.name}: {said}" + (f"\n    ({note})" if note else ""))
        if said:
            head.brain.said(said)
            for o in head.others:
                o.brain.hear(self.label(head), said)
        return said

    def person(self, text: str):
        print(f"\nPERSON: {text}")
        for h in self.heads:
            h.brain.hear("Human", text)

    def next_speaker(self, last: Head, said: str) -> Head:
        others = [h for h in self.heads if h is not last] or self.heads
        named = [h for h in others if h.name.lower() in said.lower()]
        return min(named or others, key=lambda h: h.last_spoke)

    def by_name(self, name: str) -> Head:
        return next((h for h in self.heads if h.name == name), self.heads[0])

    def scene(self, request: str, cut_after: int | None):
        first = self.heads[0]
        self.person(request)
        places = random.choice(room.PLACES_LINES)  # said, not generated, as in room.py
        print(f"\n{first.name}: {places}\n    (places)")
        first.brain.said(places)
        for o in first.others:
            o.brain.hear(first.name, places)
        t = time.monotonic()
        scene = pipeline.plan_scene(self.client, request, [(h.name, pipeline.persona_bio(h.persona))
                                                           for h in self.heads])
        print(f"\n=== {scene['title']} ({time.monotonic() - t:.1f}s to plan)\n{scene['setting']}")
        for n, r in scene["roles"].items():
            print(f"  {n} as {r['character']}: {r['who']}")
        for i, b in enumerate(scene["beats"]):
            print(f"  {i + 1}. [{b['lead']}] {b['what']}")
        self.ref["scene"] = scene

        last, said, n = None, "", 0
        for i, beat in enumerate(scene["beats"]):
            for j in range(room.LINES_PER_BEAT):
                if cut_after is not None and n >= cut_after:
                    self.person("Cut! That's enough.")
                    return self.curtain(last, scene, "cut")
                head = self.by_name(beat["lead"]) if j == 0 else None
                if head is None or head is last:  # never twice in a row, as in room.py
                    head = self.next_speaker(last, said) if last else self.heads[0]
                note = ("Open the scene. " if n == 0 else "") + f"Beat {i + 1} of {len(scene['beats'])}: {beat['what']}"
                said = self.say(head, [(None, room.scene_note(scene, head.name, note))], f"beat {i + 1}")
                last, n = head, n + 1
        self.curtain(last, scene, "the end")

    def curtain(self, last: Head | None, scene: dict, why: str):
        head = min((h for h in self.heads if h is not last), key=lambda h: h.last_spoke, default=last)
        self.say(head, [(None, room.CURTAIN_NOTE)], f"curtain: {why}")
        self.ref["scene"] = None
        for h in self.heads:
            h.brain.hear(None, f'[The scene "{scene["title"]}" is over. You are yourselves again.]')
        print("\n=== scene over")

    def chat(self, topic: str, lines: int):
        first = self.heads[0]
        others = " and ".join(h.name for h in first.others)
        said = self.say(first, [(None, f"Start a conversation with {others} about: {topic}")])
        last = first
        for _ in range(lines - 1):
            head = self.next_speaker(last, said)
            note = room.BANTER_NOTE.format(last=last.name)
            said = self.say(head, [(None, f"[Private note for your next line: {note}]")], note)
            last = head


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["scene", "chat"])
    p.add_argument("prompt", help="what to act out, or what to talk about")
    p.add_argument("--heads", nargs="+", default=["max", "alex", "ivy"], help="persona names")
    p.add_argument("--cut-after", type=int, help="scene: say 'cut' after this many lines")
    p.add_argument("--lines", type=int, default=8, help="chat: how many lines")
    p.add_argument("--after", help="scene: something a person says once it's over")
    args = p.parse_args()

    run = DryRun(args.heads)
    if args.mode == "scene":
        run.scene(args.prompt, args.cut_after)
        if args.after:
            run.person(args.after)
            run.say(run.heads[-1], [])
    else:
        run.chat(args.prompt, args.lines)


if __name__ == "__main__":
    main()
