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

_REFUSE_EVERY = 3600
# The reason given when Slack would not say. Refused like an open channel, but
# a caller that would otherwise destroy something -- a click withdrawing its
# card for good -- can tell "unknown" from "open" and leave it for a retry.
UNREADABLE = "I could not check whether it is private"

_LOCK = threading.Lock()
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
        return [UNREADABLE]
    if info.get("is_im"):
        return None
    reasons = []
    if not info.get("is_private"):
        reasons.append("it is a public channel")
    if info.get("is_ext_shared") or info.get("is_pending_ext_shared"):
        reasons.append("it is shared with another organization (Slack Connect)")
    return reasons or None


def closed(client, channel):
    """None when `channel` may be served, else the reasons it may not.

    Read from Slack every time, never cached (#525 review): every caller is
    about to admit a turn or post something, and a cached "private" let a
    channel opened a moment ago get either. One conversations.info per post is
    far inside its rate limit at a chat agent's volume."""
    if not channel or str(channel).startswith("D") or channel in config.ALLOW_OPEN_CHANNELS:
        return None
    retval = _read(client, channel)
    return retval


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
