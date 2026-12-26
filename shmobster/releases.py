"""Tell the operator in a direct message when a newer shmobster is out (#584).

The other half of `announce`: that one says in the channels what this instance
was upgraded to, this one says to a person what it could be upgraded to. Notify
only: nothing here fetches, upgrades or restarts anything.

Once a day the newest release is read from the GitHub API, without a token, and
compared with `__version__`. A newer one is sent to `admin`, or to everyone in
`trusted_users` when the config names no admin, once per person and release.
The state file keeps when the last check ran and what each person was last told,
so neither a restart nor a failed message to one person repeats it to another.

Ingest-agnostic, like `announce`: it takes a `dm(user_id, text)` callable that
raises when the message did not go out. See CLAUDE.md, "Adding an ingest mode"."""
import json
import logging
import re
import threading
import time
import urllib.request

from . import __version__, build, config, identity, state

_KEY = "release_check"      # state: {"at": last check, "told": {user id: version}}
_DAY = 24 * 3600
# How often the clock is read. Wall time, in short sleeps: a sleeping Mac stops
# the monotonic clock, and one day-long sleep would stretch by every night of it.
_LOOK = 3600
_UA = "shmobster/release_check (+https://github.com/voitta-ai/shmobster)"
_UPGRADE_HEADINGS = ("upgrading", "what an upgrade requires")


def _version(text):
    """`v1.2.3` or `1.2.3` as (1, 2, 3); anything else is older than any release."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text or "")
    retval = tuple(int(n) for n in m.groups()) if m else (0, 0, 0)
    return retval


def _latest():
    """The newest release. GitHub leaves drafts and pre-releases out of this one."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{config.RELEASE_REPO}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=20) as resp:
        retval = json.load(resp)
    return retval


def _upgrade_section(notes):
    """What the release's notes say an upgrade needs, or "" when they do not say."""
    parts = re.split(r"(?m)^## +(.+?)\s*$", notes or "")
    retval = next((body.strip() for title, body in zip(parts[1::2], parts[2::2])
                   if title.lower() in _UPGRADE_HEADINGS), "")
    return retval


def message(tag, notes):
    """The text, as standard Markdown: each ingest renders it for its surface."""
    repo = f"https://github.com/{config.RELEASE_REPO}"
    new, running = _version(tag), _version(__version__)
    minors = new[1] - running[1] if new[0] == running[0] else 0
    behind = f", {minors} minor versions behind" if minors > 1 else ""
    needs = _upgrade_section(notes) or "Its notes have no upgrade section, so read them first."
    retval = (
        f"shmobster **{tag}** is out ([release notes]({repo}/releases/tag/{tag})). "
        f"This deployment runs `{build()}`{behind}.\n\n"
        f"**What an upgrade to {tag} requires**\n\n{needs}\n\n"
        f"Releases skipped on the way have requirements of their own: [all releases]({repo}/releases).\n\n"
        # The steps as of that release: they pin the voitta-yolt it was tested with.
        f"To upgrade, follow [the README's steps]({repo}/blob/{tag}/README.md#upgrading)."
    )
    return retval


def check(dm):
    """Look for a newer release, unless that was done in the last day, and tell
    whoever has not heard of it. Raises when GitHub cannot be asked."""
    kept = state.get(_KEY) or {}
    now = time.time()
    if 0 <= now - kept.get("at", 0) < _DAY:
        return
    kept = {"at": now, "told": dict(kept.get("told") or {})}
    # Before the request, so a failed check waits for tomorrow too. Unrecorded,
    # every look would send the message again, so then nothing is sent.
    if not state.put(_KEY, kept):
        return
    release = _latest()
    tag = release["tag_name"]
    logging.info("releases: the newest is %s, running %s", tag, build())
    if _version(tag) <= _version(__version__):
        return
    text = message(tag, release.get("body"))
    for who in [config.ADMIN] if config.ADMIN else sorted(config.TRUSTED_USERS):
        if _version(kept["told"].get(who)) >= _version(tag):
            continue
        name = identity.handle(who) if ":" in who else who     # an account id stays out of the log
        try:
            dm(who, text)
        except Exception as exc:  # noqa: BLE001 -- one person's failure must not cost the others
            logging.warning("releases: could not tell %s about %s, trying again tomorrow: %s", name, tag, exc)
            continue
        kept["told"][who] = tag
        state.put(_KEY, kept)
        logging.info("releases: told %s about %s", name, tag)


def _loop(dm):
    while True:
        try:
            check(dm)
        except Exception as exc:  # noqa: BLE001 -- this thread must outlive a bad day
            logging.warning("releases: the check failed, trying again tomorrow: %s", exc)
        time.sleep(_LOOK)


def start(dm):
    """Check now and once a day from here on, in the background."""
    if not config.RELEASE_CHECK:
        logging.info("releases: the daily check is off (release_check)")
        return
    threading.Thread(target=_loop, args=(dm,), name="releases", daemon=True).start()
