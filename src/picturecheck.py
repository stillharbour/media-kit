"""Looks at every picture of a long video before it is animated, and draws the ones that don't fit again.

Why: when the first finished videos were watched, about one picture in nine showed the wrong thing (four men instead of
three, a hammer with two handles, a forest where the words said seabed). A vision model compares each picture with
the words it is shown under. It only advises: when it can't answer, the pictures stay as they are."""
from __future__ import annotations

import contextlib
import io
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .common import log

BATCH = 8
MINUTES = 20       # the whole check of one video may take this long; what isn't looked at by then stays as it is
_until = 0.0       # clock time at which the check stops asking

LOOK = """You are the picture editor of a serious documentary channel. You get {n} pictures, in order. For each one you see the
narrator's words it is shown under, any big words that will be added over it later, and what the artist was asked to draw.
Video: {title}
{rows}
First say honestly what each picture shows, before you judge it: which object, how many of it (count them), what place, what
time period. Then compare that with the words. ok=false if a careful viewer would notice something wrong:
- the main subject is missing, or is a look-alike (Earth or the Moon where another planet, a star or a glowing ball was meant, a toy
  five-pointed star for a real star, a random slab or gadget for an abstract idea);
- the number of people or things differs from a number in the words or in the big words over the picture;
- wrong place (dry land for the sea floor), wrong time of day, wrong period (a modern or science-fiction thing in an old scene,
  or the other way round);
- a body, animal or object is deformed, doubled, melted or physically impossible (extra limbs, two handles, a boat on land);
- readable or garbled writing, a logo, a watermark, or a close-up face that looks like a real famous person;
- blood, a corpse or gore.
The big words are added later by the editor: they are never in the picture you see, and that is not a fault.
One line of narration is shown under several pictures in turn. A picture only has to show its own part, what was asked for, not
everything in the words or in the big words.
A picture that fits in mood and subject but misses a small detail is ok. Don't be fussy about style.
For ok=false give a new drawing instruction in "scene": one concrete, simple scene that says the same thing, the setting and period
first, then the subject described by its surface and shape, and the light, 15 to 40 words. The artist can't count above two and
can't draw exact shapes, so avoid needing that. No names of real people, nothing to read, no close-up faces.
Return JSON only: {{"pictures": [{{"n": 1, "shows": "max 12 words", "ok": true, "why": "", "scene": ""}}]}}"""

BEST = """These are {n} versions of one YouTube thumbnail, in order, for the video "{title}". Most people see it 3 cm wide on a phone.
Pick the one most people would stop at: one subject you understand in half a second, strong contrast, a visible tension or
question, nothing deformed or doubled, no stray writing besides the big words, and the words easy to read.
Return JSON only: {{"best": 1, "why": "max 20 words", "faults": ["what is wrong with version 1, or empty", "..."]}}"""


def _small(data: bytes, width: int = 640) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im.thumbnail((width, width))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=82)
    return b.getvalue()


@contextlib.contextmanager
def _quick(minutes: float):
    """Free AI services sometimes hang. Give each question 75 seconds, drop a model that doesn't answer, and stop after `minutes`,
    so a busy evening can't use up the time the video itself needs."""
    from . import llm
    global _until
    old, was = (llm.TIMEOUT, llm.QUICK), _until
    llm.TIMEOUT, llm.QUICK = 75, True
    _until = min(was or 1e18, time.time() + 60 * minutes)
    try:
        yield
    finally:
        (llm.TIMEOUT, llm.QUICK), _until = old, was


def look(items: list[dict], title: str, cfg: dict) -> dict[int, dict]:
    with _quick(float((cfg.get("longform") or cfg).get("check_minutes", MINUTES))):
        return _look(items, title, cfg)


def _look(items: list[dict], title: str, cfg: dict) -> dict[int, dict]:
    """items: {"i": number, "say": words, "key": big words on the picture, "scene": drawing instruction, "pic": bytes}.
    Returns the answers by i."""
    from . import llm
    out: dict[int, dict] = {}
    for a in range(0, len(items), BATCH):
        part = items[a:a + BATCH]
        if time.time() > _until:
            log(f"Picture check: out of time, pictures {a + 1} to {len(items)} not looked at")
            break
        rows = "\n".join(f"Picture {k}: words: \"{x['say'][:260]}\"" + (f" | added later over it: \"{x['key']}\"" if x.get("key") else "")
                         + f" | asked for: {x['scene'][:260]}" for k, x in enumerate(part, 1))
        try:
            ans = llm.ask_json(LOOK.format(n=len(part), title=title, rows=rows), cfg, temperature=0.1,
                               images=[_small(x["pic"]) for x in part])
            got = ans.get("pictures") if isinstance(ans, dict) else ans
            for r in got or []:
                k = int(r.get("n", 0)) - 1
                if 0 <= k < len(part) and "ok" in r:
                    out[part[k]["i"]] = {"ok": r["ok"] in (True, "true", "yes"), "shows": str(r.get("shows", ""))[:120],
                                         "why": str(r.get("why", ""))[:160], "scene": str(r.get("scene", ""))[:400].strip()}
        except Exception as e:  # noqa: BLE001
            log(f"Picture check: pictures {a + 1} to {a + len(part)} not looked at ({str(e)[:140]})")
    return out


def improve(items: list[dict], title: str, cfg: dict, draw, rounds: int = 2) -> tuple[dict[int, bytes], dict]:
    """Look at all pictures, draw the wrong ones again from a better instruction and look again. `draw(scene, seed)` returns
    a picture or None. Returns {i: new picture} and a small report."""
    with _quick(float((cfg.get("longform") or cfg).get("check_minutes", MINUTES))):
        return _improve(items, title, cfg, draw, rounds)


def _improve(items: list[dict], title: str, cfg: dict, draw, rounds: int) -> tuple[dict[int, bytes], dict]:
    first = look(items, title, cfg)
    by = {x["i"]: x for x in items}
    bad = {i: r for i, r in first.items() if not r["ok"]}
    report = {"looked": len(first), "of": len(items), "wrong": len(bad), "left": []}
    log(f"Picture check: {len(first)} of {len(items)} looked at, {len(bad)} don't fit")
    new: dict[int, bytes] = {}
    for rnd in range(rounds):
        if not bad:
            break
        todo = [(i, r["scene"] or by[i]["scene"]) for i, r in bad.items()]
        for i, r in bad.items():
            log(f"  picture {i}: shows {r['shows']} ({r['why']})")
        with ThreadPoolExecutor(4) as ex:
            pics = list(ex.map(lambda t: draw(t[1], 90000 + 1000 * rnd + t[0]), todo))
        again = [dict(by[i], scene=s, pic=p) for (i, s), p in zip(todo, pics) if p]
        verdict = look(again, title, cfg)
        for x in again:
            v = verdict.get(x["i"])
            if v is None or v["ok"]:              # not looked at again: the new instruction is still the better bet
                new[x["i"]] = x["pic"]
                bad.pop(x["i"], None)
            else:
                bad[x["i"]] = v
    report["left"] = [{"n": i, "shows": r["shows"], "why": r["why"]} for i, r in bad.items()]
    log(f"Picture check: {len(new)} drawn again, {len(bad)} still doubtful")
    return new, report


def best_thumb(files: list[Path], title: str, cfg: dict) -> int:
    """Which thumbnail version most people would click. The first one when nobody can say."""
    from . import llm
    if len(files) < 2:
        return 0
    try:
        with _quick(4):
            ans = llm.ask_json(BEST.format(n=len(files), title=title), cfg, temperature=0.1, images=[_small(f.read_bytes(), 512) for f in files])
        k = int(ans.get("best", 1)) - 1
        log(f"Thumbnail: version {k + 1} of {len(files)} ({ans.get('why', '')}); faults: {ans.get('faults')}")
        return k if 0 <= k < len(files) else 0
    except Exception as e:  # noqa: BLE001
        log(f"Thumbnail versions not compared ({str(e)[:140]})")
        return 0
