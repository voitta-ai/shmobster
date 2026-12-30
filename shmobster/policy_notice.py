"""Tell each channel when what the agent may do there changes (#583).

A policy edit followed by a restart, or a `set_policy` from chat, changes a
channel's capability envelope, and nobody in that channel hears of it. The
people there go on asking for what it could do before, and the thread history
goes on saying it cannot do what it now can (#437).

The signal is a change in the channel's *effective* settings, the same thing
`policy.resolve` serves: the channel's own entry (after a gateway `link`), or
`default_policy` when it has none, plus who is trusted there and the model
waterfall. The last copy each channel was told about is kept in the state
file, the way `announce` keeps the version (#77), and compared on boot and
after every `set_policy`.

What a notice may say is an allowlist, by exact key, and everything else fails
closed into "N other settings changed":

- shown with values: the spend caps, `fresh_thread_after`, features switched
  on or off, trusted users added (as a mention, never an id) or removed (a count), and
  the waterfall by model name;
- named without values: shell and grant rules, skills;
- never named: `env`, `cwd` and other paths, and any key not listed here.

The snapshot holds no secret either. It is built from the policy file as
written, before `${VAR}` expansion, and for every key whose value is not shown
it keeps a short digest, never the value: an `env` entry pasted in literally
would otherwise land in the state file.

Ingest-agnostic, like `announce`: the transport registers `post(channel, text)`
(True once delivered) and the list of channels it serves. A channel is recorded
only after its notice was delivered, so a failed or withheld post is tried
again at the next compare. A channel with no record gets one silently: the
first boot after this feature must not post every channel's settings."""
import hashlib
import json
import logging
import threading
import time

from . import config, identity, policy as policy_mod, state

_STATE_KEY = "policy_notified"

# Shown with their value: key -> label.
VALUES = {
    "max_usd_per_day": "the daily spend cap",
    "max_subscription_calls_per_day": "the daily cap on subscription calls",
    "fresh_thread_after": "the thread length after which I suggest a new thread",
}
# Shown as on or off. `images` is on when the channel has an images block.
SWITCHES = {
    "claude_sessions": "talking to Claude sessions",
    "unattended": "unattended mode",
    "show_usage": "showing usage",
    "images": "drawing images",
    "question_queue": "queueing question cards",
    "roast": "the weekly roast",
}
# Named without values, a group per line.
GROUPS = {
    "app people": ("app_people",),
    "which channels may ask for question cards here": ("question_requests_from",),
    "shell rules": ("github_repos", "github_write", "github_write_free", "allow_read",
                    "allow_write", "allow_domains", "read_domains", "exclude", "vercel",
                    "aws_profile"),
    "skills": ("skills", "always_skills", "voice", "skill_check"),
}
# Read from the channel's own entry only, never default_policy, as the gate
# reads them (policy.claude_sessions, policy.app_people, roast.language).
_OWN_ONLY = ("claude_sessions", "app_people", "roast")
# The operator's note, posted verbatim when its text changes. Not a setting.
NOTE_KEY = "notice"

_SHOWN = set(VALUES) | set(SWITCHES) | {k for keys in GROUPS.values() for k in keys} | {NOTE_KEY}

# One notice for several reloads close together.
DEBOUNCE_SEC = 60

_post = None
_channels = None
_timer = None
_timer_lock = threading.Lock()


def _digest(value):
    retval = hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return retval


def _raw_policies():
    """channel_policies and default_policy as loaded, before ${VAR} expansion."""
    raw = config.RAW_POLICIES or {}
    retval = (raw.get("channel_policies") or {}, raw.get("default_policy") or {})
    return retval


def snapshot(channel):
    """What a notice may compare for `channel`: shown values as they are,
    everything else as a digest."""
    pols, default = _raw_policies()
    target = policy_mod.linked(channel) or channel
    own = {k: v for k, v in (pols.get(target) or {}).items() if k not in policy_mod.ROUTING_KEYS}
    effective = own or default
    retval = {}
    for key, value in effective.items():
        if key in _OWN_ONLY:
            continue
        if key in VALUES or key == NOTE_KEY:
            retval[key] = value
        elif key == "images":
            # On or off, and the block itself as a digest: a changed daily
            # image cap is a change too, named without its values.
            retval[key] = True
            retval["_images"] = "#" + _digest(value)
        elif key in SWITCHES:
            retval[key] = bool(value)
        else:
            retval[key] = "#" + _digest(value)
    for key in _OWN_ONLY:
        if key == "roast":
            retval[key] = bool(own.get(key))
        elif key == "app_people":
            # Ids, so a digest (#748): the change is named, the people are not.
            retval[key] = "#" + _digest(own[key]) if own.get(key) else False
        else:
            retval[key] = own.get(key) is True
    retval["question_queue"] = (pols.get(target) or {}).get("question_queue") is True
    asking = (pols.get(target) or {}).get("question_requests_from")
    if asking:   # ids of other channels, so a digest (#774); left out when unset, as before the key existed
        retval["question_requests_from"] = "#" + _digest(asking)
    # Digests, not ids: the state holds no user id (#583 review). Additions are
    # named from the live list in changes(); removals can only be counted.
    retval["_trusted"] = sorted(_digest(u) for u in config.trusted_in(channel))
    retval["_waterfall"] = _waterfall()
    return retval


def _waterfall():
    """The waterfall's model names as written in the config. A name that is a
    ${VAR} reference, or holds one, is kept as a digest and never shown."""
    retval = []
    for w in (config._RAW or {}).get("waterfall") or ():
        if not isinstance(w, dict):
            continue
        name = w.get("model") or w.get("name")
        retval.append("#" + _digest(name) if not isinstance(name, str) or "${" in name else name)
    return retval


def _show(value, key=None):
    retval = f"${value}" if key == "max_usd_per_day" and isinstance(value, (int, float)) else str(value)
    if len(retval) > 40:
        retval = retval[:37] + "..."
    return retval


def changes(old, new, channel=None):
    """The notice lines for going from snapshot `old` to `new`, in a fixed order."""
    lines = []
    for key, label in VALUES.items():
        if old.get(key) != new.get(key):
            if key in new:
                was = f" (was {_show(old[key], key)})" if key in old else ""
                lines.append(f"{label} is now {_show(new[key], key)}{was}")
            else:
                lines.append(f"{label} is no longer set")
    for key, label in SWITCHES.items():
        if bool(old.get(key)) != bool(new.get(key)):
            lines.append(f"{label} is now {'on' if new.get(key) else 'off'}")
    if old.get("images") and new.get("images") and old.get("_images") != new.get("_images"):
        lines.append("image settings changed")
    before, after = set(old.get("_trusted") or ()), set(new.get("_trusted") or ())
    added = sorted(u for u in config.trusted_in(channel) if _digest(u) in after - before) if channel else []
    if added:
        here = identity.same_medium(added, channel)
        named = [identity.mention(u, channel) for u in here]
        elsewhere = len(added) - len(here)
        if elsewhere:
            named.append(f"{elsewhere} on another transport" if named
                         else f"{elsewhere} trusted user{'s' if elsewhere > 1 else ''} on another transport")
        lines.append(f"trusted users added: {', '.join(named)}")
    removed = len(before - after)
    if removed:
        lines.append(f"{removed} trusted user{'s' if removed > 1 else ''} removed")
    if list(old.get("_waterfall") or ()) != list(new.get("_waterfall") or ()):
        models = new.get("_waterfall") or ()
        if any(str(m).startswith("#") for m in models):
            lines.append("the model waterfall changed")
        else:
            lines.append("the model waterfall is now " + ", ".join(_show(m) for m in models))
    # A key that a snapshot lacks is off: a key that a release adds or retires is not a
    # change in any channel where it was never set (#773). Nor is one set to false or
    # null, whose digest a snapshot keeps when the release does not know the key.
    def _v(snap, k):
        retval = snap.get(k, False)
        return False if retval in (None, _OFF_FALSE, _OFF_NULL) else retval

    for name, keys in GROUPS.items():
        if any(_v(old, k) != _v(new, k) for k in keys):
            lines.append(f"{name} changed")
    other = {k for k in set(old) | set(new) if k not in _SHOWN and not k.startswith("_")}
    n = sum(1 for k in other if _v(old, k) != _v(new, k))
    if n:
        lines.append(f"{n} other setting{'s' if n > 1 else ''} changed")
    retval = lines
    return retval


def message(lines, note=None):
    retval = "My settings in this channel changed:\n" + "\n".join(f"- {line}" for line in lines)
    if note:
        retval += "\n\nFrom the operator: " + str(note)
    return retval


def register(post, channels):
    """`post(channel, text)` -> True once delivered; `channels()` -> the ids served."""
    global _post, _channels
    _post, _channels = post, channels


def _record(channel, snap, text=None):
    def _put(cur):
        cur = dict(cur or {})
        entry = {"snap": snap}
        if text is not None:
            entry.update({"at": time.time(), "text": text})
        elif channel in cur and "at" in cur[channel]:
            entry.update({k: cur[channel][k] for k in ("at", "text")})
        cur[channel] = entry
        return cur
    state.update(_STATE_KEY, _put, {})


def pending(channel):
    """Whether `channel` has a change it was not told about yet."""
    prev = ((state.get(_STATE_KEY, {}) or {}).get(channel) or {}).get("snap")
    if prev is None:
        return False
    snap = snapshot(channel)
    retval = bool(changes(prev, snap, channel)) or bool(_new_note(prev, snap))
    return retval


def _new_note(prev, snap):
    """The operator note to post, when its text changed and is not empty."""
    retval = snap.get(NOTE_KEY) if snap.get(NOTE_KEY) != prev.get(NOTE_KEY) else None
    return retval


def mark_notified(channel):
    """`channel` has been told already: it asked for the change itself, and the
    reply to it said so. Only call this when nothing else was pending there."""
    if channel:
        _record(channel, snapshot(channel))


def check():
    """Compare every served channel with what it was last told, and post one
    notice where it differs. Returns {channel: text} for what was posted."""
    if _post is None or _channels is None:
        return {}
    told = state.get(_STATE_KEY, {}) or {}
    posted = {}
    for channel in sorted(_channels() or ()):
        try:
            snap = snapshot(channel)
        except Exception:
            logging.exception("policy notice: could not read the settings of %s", channel)
            continue
        prev = (told.get(channel) or {}).get("snap")
        if prev is None:
            _record(channel, snap)
            continue
        lines = changes(prev, snap, channel)
        note = _new_note(prev, snap)
        if not lines and not note:
            if prev != snap:
                _record(channel, snap)
            continue
        text = message(lines, note) if lines else "From the operator: " + str(note)
        try:
            ok = _post(channel, text)
        except Exception:
            logging.exception("policy notice: could not post to %s", config.CHANNEL_NAMES.get(channel, channel))
            ok = False
        if not ok:
            continue
        # Kept for the agent's context line; a mention carries a user id, so the
        # trusted-users line is kept without the names.
        kept = ["trusted users added" if line.startswith("trusted users added:") else line for line in lines]
        _record(channel, snap, "; ".join(kept) if kept else "an operator note")
        posted[channel] = text
        logging.info("policy notice: posted to %s (%s)", config.CHANNEL_NAMES.get(channel, channel), "; ".join(lines))
    retval = posted
    return retval


def schedule():
    """Compare after DEBOUNCE_SEC; a reload while one is pending joins it."""
    global _timer

    def _run():
        global _timer
        with _timer_lock:
            _timer = None
        try:
            check()
        except Exception:
            logging.exception("policy notice: check failed")

    with _timer_lock:
        if _timer is not None:
            return
        _timer = threading.Timer(DEBOUNCE_SEC, _run)
        _timer.daemon = True
        _timer.start()


def prompt_block(channel, max_age_sec=14 * 86400):
    """One line for the agent's per-turn context after a notice, so an earlier
    "I can't do X" in the thread does not outlive the change (#437)."""
    if not channel:
        return None
    entry = (state.get(_STATE_KEY, {}) or {}).get(channel) or {}
    at = entry.get("at")
    if not at or time.time() - at > max_age_sec:
        return None
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(at))
    retval = (f"Your settings in this channel changed at {when} ({entry.get('text')}). Anything "
              "said earlier in this thread about what you can or cannot do here may predate "
              "that; go by your current rules and tools.")
    return retval


# The digests a snapshot keeps for a key set to false or null (#773 review).
_OFF_FALSE = "#" + _digest(False)
_OFF_NULL = "#" + _digest(None)
