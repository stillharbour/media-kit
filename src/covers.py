"""Puts the drawn thumbnail on a long video once YouTube has published it.

Buffer posts the video but can't send a thumbnail for YouTube, so YouTube would pick a frame by itself. The run that posts
a long video waits for it and sends the picture within minutes (at_once), because the first hour decides a lot. The hourly
comment run (run) does it for videos that were booked for later. Both find the video on the channel by its title and use the
YouTube sign-in that posts the replies. Free: about 52 of the 10,000 daily units for each video.

The hourly run also puts each new long video first in the public playlist of long videos (to_list, another 52 units)."""
from __future__ import annotations

import datetime as dt
import json
import time

import requests

from .common import ROOT, STATE_FILE, env, log

LIST = "https://www.googleapis.com/youtube/v3/playlistItems"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
DAYS, MAX_TRIES = 7, 5


def due(posts: list[dict], done: dict, now: dt.datetime) -> list[dict]:
    """Long videos of the last week that have a thumbnail which isn't on YouTube yet."""
    return [p for p in posts if p.get("kind") == "longform" and p.get("thumb") and str((p.get("results") or {}).get("youtube", "")).startswith("ok:")
            and now - dt.datetime.fromisoformat(str(p["date"])[:16]) < dt.timedelta(days=DAYS)
            and not p.get("cover_set") and not (done.get(p["file"]) or {}).get("set") and int((done.get(p["file"]) or {}).get("tries", 0)) < MAX_TRIES]


def _published(channel: str) -> dict[str, str]:
    """Title -> video id of the channel's newest uploads."""
    from .comments import _get
    rows = _get("playlistItems", env("YOUTUBE_API_KEY"), part="snippet", playlistId="UU" + channel[2:], maxResults=50).get("items") or []
    return {r["snippet"]["title"].strip().lower(): r["snippet"]["resourceId"]["videoId"] for r in reversed(rows)}


def _picture(where: str) -> bytes:
    """The thumbnail from its web address, or from a file in this project (a path such as scripts/long/swap/x.jpg)."""
    if not where.startswith("http"):
        f = ROOT / where
        return f.read_bytes() if f.is_file() else b""
    r = requests.get(where, timeout=60)
    return r.content if r.status_code == 200 else b""


def _send(yt, vid: str, pic: bytes) -> str:
    """Put the picture on the video; "" when it worked, otherwise why not."""
    r = requests.post(UPLOAD, params={"videoId": vid}, headers={**yt.auth, "Content-Type": "image/jpeg"}, data=pic, timeout=120)
    return "" if r.status_code == 200 else f"HTTP {r.status_code} {r.text[:200]}"


def at_once(title: str, thumb: str, minutes: float = 20, pause: float = 45) -> str:
    """Wait until a video that was just posted is on the channel, then set its thumbnail. Returns when it was set, or ""
    (then the hourly run tries again). Never stops the run that posted the video."""
    try:
        from .comments import _YouTube
        channel = json.loads((ROOT / "state" / "replies.json").read_text(encoding="utf-8"))["channel"]
        pic, end = _picture(thumb), time.monotonic() + minutes * 60
        while pic:
            vid = _published(channel).get(title.strip().lower())
            if vid:
                why = _send(_YouTube(channel), vid, pic)
                log(f"Thumbnail {'not set yet: ' + why if why else 'set'}: {title}")
                if not why:
                    return dt.datetime.utcnow().isoformat(timespec="minutes")
            if time.monotonic() + pause > end:
                break
            time.sleep(pause)
        log("The thumbnail waits for the hourly run")
    except Exception as e:  # noqa: BLE001
        log(f"The thumbnail waits for the hourly run ({type(e).__name__}: {str(e)[:150]})")
    return ""


def run(data: dict) -> int:
    """Set what is due and note it in data["covers"] (state/replies.json). Never stops the replies."""
    done = data["covers"] = json.loads(json.dumps(data.get("covers") or {}))      # a copy, so the change is noticed and saved
    posts = json.loads(STATE_FILE.read_text(encoding="utf-8")).get("posts") or []
    todo, n = due(posts, done, dt.datetime.utcnow()), 0
    if not todo:
        return 0
    from .comments import _YouTube
    live = _published(data["channel"])
    todo = [(p, live[p["title"].strip().lower()]) for p in todo if p["title"].strip().lower() in live]      # not out yet: next hour
    yt = _YouTube(data["channel"]) if todo else None
    for p, vid in todo:
        note = done.setdefault(p["file"], {"tries": 0})
        note["video"], note["tries"] = vid, note["tries"] + 1
        pic = _picture(p["thumb"])
        if not pic:
            note["why"] = "the picture is gone"
            continue
        why = _send(yt, vid, pic)
        if why:
            note["why"] = why
            log(f"Thumbnail not set ({p['title'][:40]}): {why}")
        else:
            note["set"] = dt.datetime.utcnow().isoformat(timespec="minutes")
            note.pop("why", None)
            n += 1
            log(f"Thumbnail set: {p['title']}")
    return n


def _add(yt, vid: str, playlist: str) -> str:
    """Put the video first in the playlist, unless it's in there already; "" when it's in, otherwise why not."""
    r = requests.get(LIST, params={"part": "id", "playlistId": playlist, "videoId": vid}, headers=yt.auth, timeout=30)
    if r.status_code != 200:
        return f"HTTP {r.status_code} {r.text[:200]}"
    if r.json().get("items"):
        return ""
    what = {"playlistId": playlist, "resourceId": {"kind": "youtube#video", "videoId": vid}}
    for snippet in ({**what, "position": 0}, what):       # a playlist sorted by date takes no position
        r = requests.post(LIST, params={"part": "snippet"}, headers=yt.auth, json={"snippet": snippet}, timeout=30)
        if r.status_code != 400:
            break
    return "" if r.status_code == 200 else f"HTTP {r.status_code} {r.text[:200]}"


def to_list(cfg: dict, data: dict) -> int:
    """Add the last week's long videos to longform.playlist and note it in data["covers"]. Only public videos count."""
    playlist = str((cfg.get("longform") or {}).get("playlist") or "")
    done = data["covers"] = json.loads(json.dumps(data.get("covers") or {}))
    posts, now = json.loads(STATE_FILE.read_text(encoding="utf-8")).get("posts") or [], dt.datetime.utcnow()
    todo = [p for p in posts if playlist and p.get("kind") == "longform" and str((p.get("results") or {}).get("youtube", "")).startswith("ok:")
            and now - dt.datetime.fromisoformat(str(p["date"])[:16]) < dt.timedelta(days=DAYS)
            and not (done.get(p["file"]) or {}).get("listed") and int((done.get(p["file"]) or {}).get("list_tries", 0)) < MAX_TRIES]
    if not todo:
        return 0
    from .comments import _YouTube
    live = _published(data["channel"])
    todo = [(p, live[p["title"].strip().lower()]) for p in todo if p["title"].strip().lower() in live]
    yt, n = _YouTube(data["channel"]) if todo else None, 0
    for p, vid in todo:                  # oldest first, so the newest ends up on top
        note = done.setdefault(p["file"], {"tries": 0})
        note["video"], note["list_tries"] = vid, int(note.get("list_tries", 0)) + 1
        why = _add(yt, vid, playlist)
        if why:
            note["list_why"] = why
            log(f"Not in the playlist yet ({p['title'][:40]}): {why}")
        else:
            note["listed"] = now.isoformat(timespec="minutes")
            note.pop("list_why", None)
            n += 1
            log(f"In the playlist: {p['title']}")
    return n
