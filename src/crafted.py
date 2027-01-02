"""Hand-written, fact-checked Shorts (scripts/shorts/*.yaml), filmed and posted one per run.

One a day goes everywhere (16:41 UTC). The second timed run of the day (00:41 UTC) is its backup when it posted nothing
(posted_lately); otherwise it posts an extra Short on the platforms in config.yaml `crafted.second` (second_due).
Written from what is breaking out on small channels right now and from this channel's own best and worst videos
(state/insights.json). Used in file order; a script with `until` is dropped once its moment has passed.
"""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import yaml

from . import scratch
from .common import ROOT, log

FOLDER = ROOT / "scripts" / "shorts"


def second_due(cfg: dict, state) -> bool:
    """Whether the day's extra Short may go out: switched on, none in the last 20 hours, and enough scripts kept for the daily one."""
    c = (cfg.get("crafted") or {}).get("second") or {}
    if not c.get("enabled") or not c.get("platforms"):
        return False
    since = (dt.datetime.utcnow() - dt.timedelta(hours=20)).isoformat()
    if any(p.get("slot") == "second" and str(p.get("date", "")) > since for p in state.data.get("posts", [])[-20:]):
        log("The extra Short already went out today")
        return False
    left = _evergreens(state)
    if len(left) <= int(c.get("keep", 3)):
        log(f"No extra Short: only {len(left)} undated scripts left, kept for the daily one")
        return False
    return True


def second_cfg(cfg: dict) -> dict:
    """The settings the extra Short is made and repaired with: the cheap picture model first, so it stays inside the picture budget."""
    models = ((cfg.get("crafted") or {}).get("second") or {}).get("cf_models")
    return dict(cfg, story=dict(cfg.get("story", {}), cf_models=models)) if models else cfg


def _evergreens(state) -> list[tuple[str, dict]]:
    """Unused scripts that can go out on any day, in file order."""
    used, out = set(state.data.get("crafted_used") or []), []
    for f in sorted(FOLDER.glob("*.yaml")):
        if f.stem not in used:
            d = _read(f)
            if not d.get("until") and not d.get("from"):
                out.append((f.stem, d))
    return out


def _read(f: Path) -> dict:
    raw = f.read_text(encoding="utf-8")
    d = yaml.safe_load(raw)
    d["facts"] = raw.splitlines()[0].lstrip("# ") if raw.startswith("#") else ""
    return d


def next_script(state) -> tuple[str, dict] | None:
    used = set(state.data.get("crafted_used") or [])
    today = dt.datetime.utcnow().date().isoformat()
    evergreen = None
    for f in sorted(FOLDER.glob("*.yaml")):
        if f.stem in used:
            continue
        d = _read(f)
        if d.get("until") and str(d["until"]) < today:
            continue
        if d.get("from") and str(d["from"]) > today:
            continue
        if d.get("until"):                    # an event people are searching for right now beats everything else
            return f.stem, d
        evergreen = evergreen or (f.stem, d)
    return evergreen


def idea_of(d: dict) -> dict:
    sents = []
    for x in d["lines"]:
        text, scenes = str(x["t"]).strip(), [str(s) for s in x["s"]]
        words = text.split()
        n = len(scenes)
        cut = [round(i * len(words) / n) for i in range(n + 1)]
        sents.append({"text": text, "visual": str(x.get("v") or d["topic"]),
                      "shots": [{"words": " ".join(words[a:b]), "scene": s, "camera": str(x.get("c") or ""), "fx": x.get("fx") or []}
                                for a, b, s in zip(cut, cut[1:], scenes)]})
    return {"locked": True, "facts": d.get("facts", ""), "topic": d["topic"], "hook_text": d["hook"], "sentences": sents, "title": d["title"], "caption": d["caption"],
            "hashtags": d.get("hashtags") or [], "platform_hashtags": d.get("platform_hashtags") or {}}


def posted_lately(state, hours: float = 12) -> bool:
    """Whether a Short that passed its checks was posted on YouTube in the last hours."""
    since = (dt.datetime.utcnow() - dt.timedelta(hours=hours)).isoformat()
    return any(p.get("kind") == "scratch" and p.get("quality") == "passed" and str(p.get("date", "")) > since
               and str((p.get("results") or {}).get("youtube", "")).startswith("ok") for p in state.data.get("posts", [])[-20:])


def make(cfg: dict, state, workdir: Path, second: bool = False) -> dict | None:
    last = str(state.data.get("crafted_last") or "")
    if (os.environ.get("GITHUB_EVENT_NAME") == "schedule" and state.data.get("held")
            and last > (dt.datetime.utcnow() - dt.timedelta(hours=12)).isoformat()):
        raise scratch.SkipToday("today's Short was held back by the checks, so it gets another try instead of a new one")
    # the extra Short never takes a dated script: those go out on every platform
    picked = next(iter(_evergreens(state)), None) if second else next_script(state)
    if not picked:
        log("No hand-written Shorts left")
        return None
    key, d = picked
    log(f"Hand-written Short: {d['title']} ({key})")
    c = dict(second_cfg(cfg) if second else cfg, scratch=dict(cfg.get("scratch", {}), max_pictures=20))
    short = scratch.build(idea_of(d), None, c, workdir)
    state.data.setdefault("crafted_used", []).append(key)
    state.data["crafted_last"] = dt.datetime.utcnow().isoformat()
    state.add_topic(d["topic"])
    if short:
        short.update(theme=d.get("theme", ""), source=d.get("facts", "")[:600])
        if second:
            short.update(slot="second", only_platforms=list(cfg["crafted"]["second"]["platforms"]))
    return short
