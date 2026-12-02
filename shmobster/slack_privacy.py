"""Slack's half of the closed-conversation rule (#524).

shmobster serves private conversations. On Signal the gateway reports whether a
group is open and `gateway_app._closed` refuses one that is; this is the same
gate for Slack, where it used to be assumed: invited into a public channel, the
agent answered anyone in the workspace.

Open means anyone can join without the people already in it deciding: a public
channel, and a Slack Connect channel (shared with another organization, or
waiting on that share), whose members the other organization's admins add. A
DM passes. Anything Slack will not answer about -- an API error, a scope the
app lacks -- is refused: the rule fails closed. The operator may serve a
specific open channel by listing it in `allow_open_channels`, file-only."""
import logging
import threading
import time

from . import config

_TTL = 60          # a channel turned public is refused within a minute
_FAIL_TTL = 5      # a failed read is retried soon, so a blip is not an hour of silence
_REFUSE_EVERY = 3600

_LOCK = threading.Lock()
_CACHE = {}        # channel -> (checked at, reasons or None)
_REFUSED = {}      # channel -> when the refusal was last said there


def _read(client, channel):
    """The reasons `channel` is open, None when it is private, or a reason list
    saying it could not be read."""
    try:
        info = (client.conversations_info(channel=channel) or {}).get("channel") or {}
    except Exception as exc:  # noqa: BLE001 -- fail closed, say which error
        err = getattr(exc, "response", {})
        err = err.get("error", "") if hasattr(err, "get") else ""
        logging.warning("slack: cannot read whether %s is private (%s)", channel, err or type(exc).__name__)
        return ["I could not check whether it is private"], False
    if info.get("is_im"):
        return None, True
    reasons = []
    if not info.get("is_private"):
        reasons.append("it is a public channel")
    if info.get("is_ext_shared") or info.get("is_pending_ext_shared"):
        reasons.append("it is shared with another organization (Slack Connect)")
    return (reasons or None), True


def closed(client, channel, fresh=False):
    """None when `channel` may be served, else the reasons it may not.

    `fresh` reads Slack whatever the cache holds: admitting a turn and
    delivering its result do (#525 review), as Signal's `_guard` reads members
    fresh, so a channel opened a moment ago is not served on a minute-old
    "private". The cache is for the paths that fan out (announce, mirror)."""
    if not channel or str(channel).startswith("D") or channel in config.ALLOW_OPEN_CHANNELS:
        return None
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(channel)
    if not fresh and hit and now - hit[0] < (_TTL if hit[2] else _FAIL_TTL):
        return hit[1]
    why, ok = _read(client, channel)
    with _LOCK:
        _CACHE[channel] = (now, why, ok)
    return why


def refusal_due(channel):
    """Whether to say the refusal in `channel` now: at most once an hour."""
    now = time.time()
    with _LOCK:
        due = now - _REFUSED.get(channel, 0) >= _REFUSE_EVERY
        if due:
            _REFUSED[channel] = now
    return due


def refusal_text(why):
    retval = ("I only work in private channels, and I can't serve this one: "
              + "; ".join(why) + ". Make it private and not shared outside the "
              "organization, then ask me again.")
    return retval
