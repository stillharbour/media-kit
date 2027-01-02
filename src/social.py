"""Comments on Facebook, Instagram and TikTok, read and answered through Buffer's API (possible since 16 December 2026,
marked experimental there). comments.py writes, checks and picks the replies; this file only fetches and delivers.
YouTube keeps its own route in comments.py, so no comment is ever answered twice.

Only a viewer's own first comment under a video is answered, never a reply to a reply: two robots could talk for ever.

    python -m src.social         # look only: how many comments wait on each platform. Prints no comment text."""
from __future__ import annotations

import datetime as dt
import json

import requests

from .common import STATE_FILE, log
from .publish import _gql

PLATFORMS = ("facebook", "instagram", "tiktok")
MAX_CHARS = {"tiktok": 100}          # TikTok allows 150 in all: the label and the viewer's @name need the rest

INBOX = """query($after: String, $input: EngagementInboxByChannelIdsInput!) {
  engagementInboxByChannelIds(first: 100, after: $after, input: $input) {
    edges { node { id status isOwnEngagement parentId publishedAt text ... on Comment { postId isHidden isDeleted } } }
    pageInfo { hasNextPage endCursor }
  }
}"""
REPLY = """mutation($input: ReplyToEngagementInput!) {
  replyToEngagement(input: $input) {
    __typename
    ... on LimitReachedError { message }
    ... on VoidMutationError { message }
  }
}"""


def _channels(only=PLATFORMS) -> list[tuple[str, str, str]]:
    """(organisation id, channel id, platform)"""
    out = []
    for org in _gql("query { account { organizations { id } } }")["account"]["organizations"]:
        for c in _gql('query { channels(input: {organizationId: "%s"}) { id service } }' % org["id"])["channels"]:
            if c["service"].lower() in only:
                out.append((org["id"], c["id"], c["service"].lower()))
    return out


def _inbox(org: str, channel: str, since: str, status: str = "") -> list[dict]:
    rows, after = [], None
    find = {"publishedAt": {"from": since}, **({"status": status} if status else {})}
    for _ in range(5):
        d = _gql(INBOX, {"after": after, "input": {"organizationId": org, "channelIds": [channel], "engagementType": "comment",
                                                   "filters": find}})["engagementInboxByChannelIds"]
        rows += [e["node"] for e in d["edges"]]
        if not d["pageInfo"]["hasNextPage"]:
            break
        after = d["pageInfo"]["endCursor"]
    return rows


def _since(days: float) -> str:
    return (dt.datetime.utcnow() - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def unanswered(days: float, only=PLATFORMS) -> list[dict]:
    """Viewers' comments that have no reply yet, in the shape comments.py uses."""
    out = []
    for org, channel, platform in _channels([p for p in PLATFORMS if p in only]):
        for n in _inbox(org, channel, _since(days), "unreplied"):
            text = str(n.get("text") or "").strip()
            if (text and n.get("status") == "unreplied" and not n.get("isOwnEngagement") and not n.get("parentId")
                    and not n.get("isHidden") and not n.get("isDeleted") and n.get("publishedAt")):
                out.append({"id": n["id"], "platform": platform, "video": n["postId"], "date": n["publishedAt"][:16],
                            "comment": text[:600]})
    return out


def videos(post_ids: list[str]) -> dict[str, dict]:
    """Title and caption of the videos these comments are under."""
    try:
        posts = json.loads(STATE_FILE.read_text(encoding="utf-8")).get("posts") or []
    except (OSError, ValueError):
        posts = []
    titles = {str(v)[3:]: p.get("title", "") for p in posts for v in (p.get("results") or {}).values() if str(v).startswith("ok:")}
    out = {}
    for i in dict.fromkeys(post_ids):
        text = str((_gql("query($i: PostInput!) { post(input: $i) { text } }", {"i": {"id": i}}).get("post") or {}).get("text") or "")
        out[i] = {"title": titles.get(i) or (text.strip().splitlines() or [""])[0][:90], "description": text}
    return out


def send(comment_id: str, text: str) -> str:
    """'ok'; 'stop' = surely not sent, try another day; 'unclear' = may have been sent; anything else = refused, and why."""
    try:
        r = _gql(REPLY, {"input": {"engagementId": comment_id, "engagementType": "comment", "text": text}})["replyToEngagement"]
    except requests.RequestException:
        return "unclear"
    except RuntimeError as e:
        why = str(e)
        if "HTTP 5" in why:
            return "unclear"
        return "stop" if any(w in why for w in ("HTTP 401", "HTTP 403", "HTTP 429", "FORBIDDEN", "UNAUTHORIZED", "RATE_LIMIT")) else why[:200]
    if r["__typename"] == "ReplyToEngagementSuccess":
        return "ok"
    return "stop" if r["__typename"] == "LimitReachedError" else str(r.get("message") or r["__typename"])[:200]


def main() -> int:
    for org, channel, platform in _channels((*PLATFORMS, "youtube")):
        rows = [n for n in _inbox(org, channel, _since(30)) if not n.get("isOwnEngagement")]
        count = {s: sum(n["status"] == s for n in rows) for s in sorted({n["status"] for n in rows})}
        log(f"{platform}: {len(rows)} comments in 30 days {count or ''}")
    log(f"Waiting for a reply, at most 3 days old: {len(unanswered(3))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
