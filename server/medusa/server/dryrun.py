"""Text-only dry run of the heads: a scene or a free conversation with the real
personas, prompts, scene planner and turn rules, but no devices, audio or TTS.
For tuning the dialogue.

    python dryrun.py scene "let's act out a shakespeare play"
    python dryrun.py chat "the best food in Toronto"
    python dryrun.py scene "a heist" --heads max alex --cut-after 5
    python dryrun.py interview                  # interview.json's host and guests
    python dryrun.py interview --demo --visitor "I'm Pat, I'm a dentist"
    python dryrun.py script balcony.txt --heads ivy theo   # who'd play what, and the lines in order

Each line is one chat-model call; it paces itself to stay under the per-minute
chat limit.
"""

import argparse
import json
import random
import time
from pathlib import Path

import interview
import pipeline
import script
import keysetup
import room

PERSONAS = Path(__file__).parent / "personas"
# Trial keys allow ~20 chat calls a minute.
MIN_CALL_GAP_S = 3.2


class Head:
    def __init__(self, name: str, persona: str, client, scene_ref: dict, slug: str = "", model: str = ""):
        self.name = name
        self.persona = persona
        self.slug = slug
        self.last_spoke = 0
        self.brain = pipeline.Brain(client, self.prompt, model=lambda: model)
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
        self.heads = []
        for n in names:
            # A character's own title and model, as on the server.
            info = PERSONAS.parent / "characters" / n / "character.json"
            info = json.loads(info.read_text(encoding="utf-8")) if info.exists() else {}
            self.heads.append(Head(info.get("title") or n.title(),
                                   (PERSONAS / f"{n}.txt").read_text(encoding="utf-8").strip(),
                                   self.client, self.ref, n, info.get("model", "")))
        for h in self.heads:
            h.others = [o for o in self.heads if o is not h]
        self.lines = 0
        self.last_call = 0.0
        self.reactions = False  # --reactions: ask how the listeners react to each line
        self.show = ""          # in an interview: "an interview show hosted by ..."
        self.recent: list[str] = []

    def label(self, head: Head) -> str:
        """As room.py: "Ivy (as Evelyn)" during a scene."""
        role = (self.ref.get("scene") or {}).get("roles", {}).get(head.name)
        return f"{head.name} (as {role['character']})" if role and role.get("character") not in (None, head.name) else head.name

    def pace(self):
        wait = self.last_call + MIN_CALL_GAP_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last_call = time.monotonic()

    def say(self, head: Head, pending: list[tuple[str | None, str]], note: str = "", sentences: int = 0) -> str:
        self.pace()
        names, own = [h.name for h in self.heads], [head.name]
        if self.ref.get("scene"):
            names += [r["character"] for r in self.ref["scene"]["roles"].values()]
            own.append(self.ref["scene"]["roles"].get(head.name, {}).get("character", ""))
        pieces = list(head.brain.chunks(pending, names, own))
        said = " ".join(pieces[:sentences] if sentences else pieces)
        self.lines += 1
        head.last_spoke = self.lines
        print(f"\n{head.name}: {said}" + (f"\n    ({note})" if note else ""))
        self.listen(head, said, getattr(self, "host", None))
        if said:
            head.brain.said(said)
            for o in head.others:
                o.brain.hear(self.label(head), said)
        return said

    def listen(self, head: Head, said: str, leave_out: Head | None = None):
        """--reactions: the other heads' listening reactions (as Room._listener_reactions)."""
        self.recent = (self.recent + [f"{head.name}: {said}"])[-6:]
        listeners = [h for h in self.heads if h is not head and h is not leave_out]
        if not (self.reactions and said and listeners):
            return
        self.pace()
        picks = pipeline.pick_reactions(self.client, head.name, said,
                                        [(h.name, pipeline.persona_bio(h.persona, 120)) for h in listeners],
                                        self.recent[:-1], self.show)
        heard = [f"{h.name}: {k}" for h in listeners if (k := interview.reaction_kind(picks.get(h.name)))
                 and random.random() < interview.REACTION_KEEP[k]]
        if heard:
            print(f"    (listening: {', '.join(heard)})")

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

    def interview(self, config: dict, demo: bool, visitor: str):
        """As Room's interview mode: the first head hosts, the rest are guests."""
        host = self.heads[0]
        order = [c.get("character") for c in config.get("guests") or []]
        guests = sorted(self.heads[1:], key=lambda h: order.index(h.slug) if h.slug in order else len(order))
        show = interview.Interview(config, host.name, [(g.name, g.slug) for g in guests], demo)
        self.show = f"an interview show hosted by {show.host}"
        print(f"=== {show.host} hosts {', '.join(g['name'] for g in show.guests)}" + (" (demo)" if demo else ""))
        heard, silent = "", False
        while not show.over:
            self.pace()
            t = time.monotonic()
            replies = room.host_drafts(host.brain, show.host_note(heard, "", silent), show.drafts())
            if not replies:
                print("\n(host's JSON failed)")
            reply = replies[0] if replies else {}
            if len(replies) > 1:
                hc = show.config["host"]
                lines = [interview.trim(str(r.get("line") or ""), hc.get("max_sentences", 3), hc.get("max_words", 35))
                         for r in replies]
                best, why = pipeline.pick_funniest(self.client, show.host, show.judge_goal(), lines, self.recent,
                                                   [g["name"] for g in show.guests])
                for i, line in enumerate(lines):
                    print(f"    {'>' if i == best else ' '} draft {i + 1}: {line}")
                if why:
                    print(f"      (picked: {why})")
                reply = replies[best]
            out = show.apply_host(reply)
            print(f"\n{host.name}: {out['line']}\n    (beat {show.asked_in}, {out['move']} -> "
                  f"{out['next']['name'] if isinstance(out['next'], dict) else out['next'] or 'end'}"
                  f"{', crosstalk' if out['crosstalk'] else ''}; {time.monotonic() - t:.1f}s)")
            if out.get("reaction"):
                # Made while the guest is still talking, and said over their line.
                print(f"    ({host.name} reacts to that line: {out['reaction']})")
            if out["line"]:
                host.brain.said(out["line"])
                for o in host.others:
                    o.brain.hear(host.name, out["line"])
                self.listen(host, out["line"])
            heard, silent = "", False
            if out["next"] == interview.VISITOR:
                show.heard_visitor()
                if visitor:
                    self.person(visitor)
                    heard = visitor
                else:
                    print("\n(the visitor says nothing)")
                    silent = True
                continue
            if not isinstance(out["next"], dict):
                continue
            g = out["next"]
            head = next(h for h in self.heads if h.name == g["head"])
            reveal = g["hidden_reveal"] and not g["revealed"] and g["presses"] >= interview.PRESSES_TO_REVEAL
            # The host picks its own reaction to a guest, with its next move.
            self.host = host
            said = self.say(head, [(None, show.guest_note(g))], f"pressed {g['presses']}x"
                            + (", REVEAL" if reveal else ""), config.get("guest_max_sentences", 2))
            self.host = None
            show.guest_said(g, said)
        print("\n=== signed off")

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


def cast_only(path: Path, names: list[str], humans: list[str]):
    """Script mode's casting, as Room does it (the chat model matching roles
    to the personas), then the script as it would be said. No TTS, no lines
    made: a script's words are its own."""
    lines = script.parse(path.read_text(encoding="utf-8"))
    run = DryRun(names)
    heads = [(h.name, h.slug) for h in run.heads]
    picks = pipeline.cast_script(run.client, [(r.name, r.sample) for r in script.roles(lines)],
                                 [(h.name, pipeline.persona_bio(h.persona, 160)) for h in run.heads])
    cast = script.auto_cast(lines, heads, picks)
    cast.update({r: script.HUMAN for r in cast if r.lower() in {h.lower() for h in humans}})
    print("=== cast")
    for r in script.roles(lines):
        print(f"{r.name:>20}: {cast[r.name]}  ({r.lines} lines, {r.words} words)")
    print("\n=== the script")
    for ln in lines:
        who = cast[ln.role]
        print(f"{'(you) ' if who == script.HUMAN else ''}{who} as {ln.role}: {ln.text}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["scene", "chat", "interview", "script"])
    p.add_argument("prompt", nargs="?", default="", help="what to act out, or what to talk about")
    p.add_argument("--heads", nargs="+", help="persona names (interview: the host first; default: "
                                               "interview.json's host and guests)")
    p.add_argument("--demo", action="store_true", help="interview: demo mode (the visitor first)")
    p.add_argument("--config", type=Path, help="interview: a config to try (default interview.json)")
    p.add_argument("--reactions", action="store_true", help="show how the listeners react to each line")
    p.add_argument("--visitor", default="", help="interview --demo: what the visitor says (default: nothing)")
    p.add_argument("--cut-after", type=int, help="scene: say 'cut' after this many lines")
    p.add_argument("--lines", type=int, default=8, help="chat: how many lines")
    p.add_argument("--after", help="scene: something a person says once it's over")
    p.add_argument("--human", nargs="+", default=[], help="script: roles a person plays")
    args = p.parse_args()
    keysetup.load_env(Path(__file__).parent / ".env")  # the keys, as the server reads them

    if args.mode == "interview":
        path = args.config or Path(__file__).parent / "interview.json"
        config = interview.load(path if path.exists() else path.with_name("interview.example.json"))
        heads = args.heads or [config["host"]["character"]] + [c["character"] for c in config["guests"]
                                                                  if c.get("character")]
        run = DryRun(heads)
        run.reactions = args.reactions
        run.interview(config, args.demo or config.get("demo"), args.visitor)
        return
    if args.mode == "script":
        if not args.prompt:
            p.error("give the script's file")
        cast_only(Path(args.prompt), args.heads or ["max", "alex", "ivy"], args.human)
        return
    if not args.prompt:
        p.error("say what to act out or talk about")
    run = DryRun(args.heads or ["max", "alex", "ivy"])
    run.reactions = args.reactions
    if args.mode == "scene":
        run.scene(args.prompt, args.cut_after)
        if args.after:
            run.person(args.after)
            run.say(run.heads[-1], [])
    else:
        run.chat(args.prompt, args.lines)


if __name__ == "__main__":
    main()
