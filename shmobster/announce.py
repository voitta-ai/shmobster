"""Announce a version change once, on the first boot after an upgrade (#77).

An instance is restarted constantly -- the watchdog does it, launchd does it --
so "announce on boot" would be noise. The signal is a *version change*: the
last announced version is persisted, and only a difference is worth saying.

No state file does NOT mean "stay quiet". Every deployment that predates this
feature has no state, and the first boot after pulling it is precisely the
upgrade worth announcing -- staying silent there would skip the only rollout
this feature was written for. So an unrecorded previous version announces too,
in a shape that does not claim to know where it came from. The cost is one
extra message on a genuinely new install, which tells that channel which build
just joined it -- worth saying anyway.

Ingest-agnostic on purpose. This module knows nothing about Slack; it takes a
`post(text)` callable, so a second ingest mode (email, CLI, whatever comes) gets
upgrade announcements by passing its own poster. See CLAUDE.md -- a new ingest
that skips this is a mode where operators stop hearing about upgrades."""
import logging

from . import __version__, build, state


def _major():
    retval = int(__version__.split(".")[0])
    return retval


def dance_due():
    """Whether this announcement comes with the mascot's dance (#642): the first
    one since this instance learned to dance, and the first on each new major
    version. Recorded only once a dance was delivered, so a failed one is
    tried again with the next announcement rather than skipped."""
    danced = state.get("danced_major")
    retval = danced is None or _major() > danced
    return retval

_RELEASE_URL = "https://github.com/voitta-ai/shmobster/releases/tag/v{version}"


def message(previous):
    """The announcement text. `previous` is the version last announced, or None
    when this instance has never recorded one -- an install that predates the
    state file, or a new deployment. Those are indistinguishable from here, so
    the wording claims only what is known."""
    url = _RELEASE_URL.format(version=__version__)
    # Standard Markdown, as model replies are: each ingest renders it for its
    # surface (a Slack markdown block; Signal styles through the gateway).
    # Slack mrkdwn here reached Signal raw (#397).
    if previous is None:
        retval = (
            f"\u2728 now running **shmobster v{__version__}** "
            f"-- [release notes]({url}). Build `{build()}`."
        )
    else:
        retval = (
            f"\u2728 upgraded to **shmobster v{__version__}** (from v{previous}) "
            f"-- [release notes]({url}). Now running `{build()}`."
        )
    return retval


def check(post):
    """Announce via `post(text)` if this instance is running a version it has not
    announced before. Returns the text posted, or None.

    A missing state file is announced, not swallowed: an install that predates
    the state file looks exactly like a fresh one from here, and staying quiet
    would skip the first real upgrade to this feature. The message just does not
    claim a previous version it does not have."""
    previous = state.get("announced_version")
    if previous == __version__:
        retval = None
        return retval
    text = message(previous)
    dance = dance_due()
    try:
        # post(text, dance=True) also sends the dance, after the text, and
        # returns whether any channel got it; a failed dance must never cost
        # the announcement itself (CLAUDE.md, "Adding an ingest mode").
        danced = post(text, dance=True) if dance else post(text)
    except Exception:
        # Do not record: an announcement that failed to post should be retried
        # on the next boot rather than silently skipped.
        logging.exception("announce: could not post upgrade notice")
        retval = None
        return retval
    state.put("announced_version", __version__)
    if dance and danced:
        state.put("danced_major", _major())
    logging.info("announce: %s -> %s announced", previous or "(unrecorded)", __version__)
    retval = text
    return retval
