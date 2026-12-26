"""What Slack said while this process could not hear it (#676).

Slack hands an event to an open socket, retries for a few minutes, and then
drops it. So a mention sent while the laptop slept, while the network was down
or while the agent restarted was lost, and nobody was told. This module knows up
to when the agent heard everything, and once it is back it reads what was sent
since.

**Heard** is proven, not assumed: a pong came back on the current session and
the queue is empty, so all that Slack sent before that ping was received. A gap
is a minute without such proof, or a restart. The reads start once a connection
has lasted a minute again, which is longer than the ~45s a sleeping Mac wakes
for now and then: a turn started in one of those would freeze halfway.

**One door.** Slack also delivers late by itself, so a message can arrive twice:
from Slack, and from a read. Both go through admit(), which takes a message
once -- the record is written before the turn starts and outlives a restart --
and goes by its age when it was sent before contact came back:

- up to `handler.FRESH_SEC` (an hour): answered as usual;
- up to a day: not acted on; the thread is asked whether it is still wanted;
- older: logged.

A message that late never approves, denies or grants anything: whoever wrote it
could not see what happened since (`late=True`, enforced in handler).

**Nothing is skipped quietly.** `_BEHIND` holds each channel that may still have
a message nobody took, from when, and is saved with the position. A channel
leaves it when its read worked and every message found there was taken. A read
that fails is logged and made again; one cut short by a limit says what it did
not look at.

What it cannot find: a mention in a thread that is older than the channel's last
page of messages and that this agent had no part in lately. Slack has no call
that lists such a thread. Nor a direct message in a DM this process never saw a
message in, since the app has no scope that lists its DMs."""
import collections
import copy
import functools
import logging
import queue
import threading
import time

from slack_sdk.errors import SlackApiError
from slack_sdk.http_retry import RateLimitErrorRetryHandler

from . import approvals, config, handler, identity, slack_privacy, state, watchdog

_POLL_SEC = 5
_PONG_SEC = 30         # a pong older than this proves nothing about now; a ping goes out every 10s
_GAP_SEC = 60
_HOLD_SEC = 60
# Read from this long before the gap as well. Slack is told that an event
# arrived before its turn starts, so one can still be queued behind busy workers
# when the process ends. What was answered in that hour is on record.
_MARGIN_SEC = 3600
_ASK_SEC = 86400
_SAVE_SEC = 300        # each save rewrites the whole state file
_KEEP_SEC = 7 * 86400  # how long a taken message, and the thread it was in, is remembered

_PAGE = 200
_PAGES = 10            # per channel, and per thread
_THREADS = 50          # per channel
_PAUSE_SEC = 1.2       # between reads. Slack allows 50 a minute, and a live turn reads its thread too
_WORKERS = 4
_RETRY_SEC = 60
_RETRY_MAX_SEC = 3600

_POSITION = "slack_catchup"
_TAKEN = "slack_started"

# Subtypes in which somebody says something. The rest are Slack's own notes (a
# join, a new topic), whose text can name the agent without addressing it.
_SPOKEN = (None, "bot_message", "file_share", "me_message", "thread_broadcast")

_LOCK = threading.RLock()
_CONTACT = None        # the _Contact, once start() ran
_CLIENT = None         # Slack, with the waits a rate limit asks for
_RUN = _ASK = None     # what start() was given
_FLOOR = 0.0           # the first start with this module: before it another version answered
_BEHIND = {}           # channel -> a message newer than this may not have been taken there
_FAILED = set()        # the channels in _BEHIND to read again
_QUEUED = set()        # (channel, ts) found and not taken yet
_LINES = {}            # (channel, thread) -> the found messages waiting there, oldest first
_WORK = queue.Queue()  # keys of _LINES
_MINE = {}             # message key -> None: taken by this process, for when the file cannot be written
_HEARS = set()         # the channel types Slack sends this app plain messages from
_DMS = set()           # the DMs it did so in
_READING = False
_RETRY_AT = 0.0        # monotonic
_TRIES = 0


class _Contact:
    """Up to when this process heard everything, from the Socket Mode client."""

    def __init__(self, socket, at):
        self._socket = socket
        self.at = at           # where the next read starts; stands still while `owed`
        self.owed = True       # there is something after `at` to read. A restart is a gap
        self.lost = None       # when a gap began that the read under way does not cover
        self.heard = at        # the newest proof
        self.out = True        # no connection has lasted _HOLD_SEC since contact was lost
        self.back = None       # when contact came back; older messages are late
        self._sid = None
        self._held = 0.0
        self._wall, self._mono = time.time(), time.monotonic()

    def look(self):
        """Read the connection's state. False when this SDK no longer shows it."""
        wall, mono = time.time(), time.monotonic()
        # The monotonic clock stops while the host sleeps, as in watchdog._loop.
        slept = (wall - self._wall) - (mono - self._mono) > _POLL_SEC
        self._wall, self._mono = wall, mono
        sid, pong = watchdog._probe(self._socket)
        if watchdog._MISSING in (sid, pong):
            return False
        if slept or sid != self._sid:
            self._sid, self._held = sid, mono
            if self.out:
                self.back = None
        if not self.out and wall - self.heard > _GAP_SEC:
            self.out, self.back = True, None
            if not self.owed:
                self.owed, self.at = True, self.heard
            elif self.lost is None:
                self.lost = self.heard
        alive, queued = watchdog._probe_processing(self._socket)
        drained = alive is not False and queued in (0, watchdog._MISSING)
        if pong is not None and wall - pong <= _PONG_SEC and drained:
            if self.out and self.back is None:
                self.back = pong
            self.heard = pong
            if mono - self._held >= _HOLD_SEC:
                self.out = False
        return True

    def position(self):
        retval = self.at if self.owed else self.heard
        return retval


def _why(exc):
    """What failed, for the log: Slack's error code when it gave one, our own
    words when they are ours."""
    resp = getattr(exc, "response", None)
    retval = resp.get("error") if hasattr(resp, "get") else str(exc) if isinstance(exc, RuntimeError) else None
    retval = retval or type(exc).__name__
    return retval


def _clock(when):
    retval = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))
    return retval


# ------------------------------------------------------------------- the door

def _key(event):
    retval = f"{event.get('channel')}:{event.get('ts')}"
    return retval


def _records(saved):
    """The taken messages still worth remembering."""
    now = time.time()
    retval = {k: v for k, v in (saved or {}).items()
              if isinstance(v, dict) and isinstance(v.get("at"), (int, float)) and now - v["at"] < _KEEP_SEC}
    return retval


def _take(event, asked):
    """(taken, on record) for one message: taken False when it was before, by
    this process or an earlier one."""
    key = _key(event)
    with _LOCK:
        if key in _MINE:
            return False, True
        _MINE[key] = None
        if len(_MINE) > 5000:
            del _MINE[next(iter(_MINE))]
    entry = {"at": round(time.time(), 1), "thread": event.get("thread_ts") or event.get("ts")}
    if asked:
        entry["asked"] = True
    new = []

    def add(saved):
        saved = _records(saved)
        if key not in saved:
            saved[key] = entry
            new.append(key)
        return saved
    value, ok = state.update(_TAKEN, add, default={})
    retval = (bool(new) or (not ok and key not in (value or {})), ok)
    return retval


def _give_back(event):
    """Not taken after all: another delivery, or the next read, may take it."""
    key = _key(event)
    with _LOCK:
        _MINE.pop(key, None)
    state.update(_TAKEN, lambda saved: {k: v for k, v in (saved or {}).items() if k != key}, default={})


def _asked_lately(event):
    """Whether this thread was already asked in the last hour: several old
    mentions in one thread get one question."""
    thread = event.get("thread_ts") or event.get("ts")
    retval = any(v.get("asked") and v.get("thread") == thread and time.time() - v["at"] < 3600
                 and k.startswith(f"{event.get('channel')}:")
                 for k, v in _records(state.get(_TAKEN)).items())
    return retval


def _late(ts):
    """Whether a message Slack delivers now was sent before contact came back."""
    with _LOCK:
        if _CONTACT is None:
            return False
        _CONTACT.look()    # the event can be here before the next poll
        back = _CONTACT.back
        if back is None and _CONTACT.out:
            # The connection is too new for its first pong.
            back = time.time() - _POLL_SEC
    retval = back is not None and ts < back
    return retval


def admit(event, run, ask, settled=None):
    """Take one message, live or found, and do what its age allows: `run(late)`
    is its turn, False when it never started, and `ask(age)` posts the question
    and returns whether that needs no other try. A found one passes
    `settled(ok)`: called once nothing more is owed for it (ok), or once it has
    to be found again."""
    ts = float(event.get("ts") or 0)
    late = settled is not None or _late(ts)
    age = time.time() - ts if late else 0
    old = handler.FRESH_SEC < age <= _ASK_SEC
    # Before this message is itself on record.
    quiet = old and _asked_lately(event)
    taken, on_record = _take(event, asked=old)
    done = settled or (lambda ok: None)
    if not taken:
        done(True)
    elif settled is not None and not on_record:
        # A restart would run it again. A live one is answered all the same.
        _give_back(event)
        done(False)
    elif age <= handler.FRESH_SEC:
        started = run(late) is not False
        if not started:
            _give_back(event)
        done(started)
    elif old:
        ok = quiet or ask(age)
        if not ok:
            _give_back(event)
        logging.info("catch-up: %s was sent ~%d min ago: %s", _key(event), age // 60,
                     "its thread was already asked" if quiet else "asked whether it is still wanted" if ok
                     else "could not ask")
        done(ok)
    else:
        logging.warning("catch-up: %s was sent at %s, over a day ago; not answered", _key(event), _clock(ts))
        done(True)


def heard(event):
    """Called with each plain message Slack delivers. An app is sent only the
    kinds it subscribes to, and the reads must not answer more than that. It is
    also the only way to learn of a DM."""
    kind, channel = event.get("channel_type"), event.get("channel")
    with _LOCK:
        if _CONTACT is None or not kind or (kind in _HEARS and (kind != "im" or channel in _DMS)):
            return
        _HEARS.add(kind)
        if kind == "im":
            _DMS.add(channel)
    _save()


# ------------------------------------------------------------------ the reads

def _pages(call, **kwargs):
    """Each page of a Slack list, at most _PAGES of them, and whether more follow."""
    cursor = None
    for _ in range(_PAGES):
        time.sleep(_PAUSE_SEC)
        resp = call(limit=_PAGE, cursor=cursor, **kwargs)
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        yield resp, bool(cursor)
        if not cursor:
            break


def _conversations():
    """{channel: its type in events} for what there is to read. Raises when
    Slack does not say: an unread list is not an empty one."""
    retval = None
    for types in ("public_channel,private_channel,mpim", "public_channel,private_channel"):
        try:
            retval = {c["id"]: "mpim" if c.get("is_mpim") else "group" if c.get("is_private") else "channel"
                      for resp, _more in _pages(_CLIENT.users_conversations, types=types, exclude_archived=True)
                      for c in resp.get("channels") or []}
            break
        except SlackApiError as exc:
            if _why(exc) != "missing_scope":    # an older app: it lacks one of the *:read scopes
                raise
    listed_dms = {c for c in config.CHANNELS if c.startswith("D")}
    if retval is None:
        logging.warning("catch-up: this Slack app may not list its channels; reading slack.channels only. "
                        "Add channels:read and groups:read to the app")
        retval = {c: "group" for c in config.CHANNELS - listed_dms}
    with _LOCK:
        if "im" in _HEARS:
            retval.update({c: "im" for c in _DMS | listed_dms})
    return retval


def _known_threads(channel):
    """{thread: when this agent last had to do with it}, of this channel: it
    took a message there, or an approval is open there."""
    retval = {}
    for key, record in _records(state.get(_TAKEN)).items():
        if key.startswith(f"{channel}:") and record.get("thread"):
            retval[record["thread"]] = max(record["at"], retval.get(record["thread"], 0))
    for req_id in approvals.ids(channel):
        thread = (approvals.peek(req_id, channel) or {}).get("thread_ts")
        if thread:
            retval[thread] = time.time()
    return retval


def _addressed(event):
    """Whether the agent would have answered this, had Slack delivered it."""
    kind = event["channel_type"]
    text = event.get("text") or ""
    if event.get("user") == config.BOT_USER_ID:
        retval = False      # Slack never tells an app that it mentioned itself
    elif kind == "im":
        retval = identity.dm_turn(event)
    elif f"<@{config.BOT_USER_ID}>" in text or f"<@{config.BOT_USER_ID}|" in text:
        retval = event.get("subtype") in _SPOKEN
    else:
        retval = kind in _HEARS and identity.broadcast_turn(event)
    return retval


def _reacted(message):
    """Whether this agent's reaction is on it: the turn that answered it put it
    there. Slack's own record, for a message that ours does not have, such as
    one an older version took before this one was installed again."""
    retval = any(config.BOT_USER_ID in (r.get("users") or ()) for r in message.get("reactions") or ())
    return retval


def _missed(channel, kind, since, back):
    """The messages in `channel` after `since` that no turn was started for,
    oldest first, up to `back`: Slack delivers the later ones. With them the
    error of a thread that could not be read, or None: the rest is still worth
    having. Raises when nothing could be read."""
    why = slack_privacy.closed(_CLIENT, channel)
    if why == [slack_privacy.UNREADABLE]:
        raise RuntimeError("cannot tell whether it is private")
    if why is not None:
        return [], None    # not served (#524), and a read is no reason to say so there
    # Newest first and without a lower bound, so that at least one page is read:
    # a reply shows only on its thread's first message, which can be older.
    seen, more = [], False
    for resp, more in _pages(_CLIENT.conversations_history, channel=channel):
        seen += resp.get("messages") or []
        if not seen or float(seen[-1]["ts"]) <= since:
            more = False
            break
    if more:
        logging.warning("catch-up: %s has more than %d messages since %s; the ones before %s were not looked at",
                        channel, len(seen), _clock(since), _clock(float(seen[-1]["ts"])))
    on_pages = {m["ts"] for m in seen}
    threads = {m["ts"]: float(m["latest_reply"]) for m in seen
               if m.get("latest_reply") and float(m["latest_reply"]) > since}
    threads.update({t: at for t, at in _known_threads(channel).items() if t not in on_pages})
    newest = sorted(threads, key=threads.get, reverse=True)
    if len(newest) > _THREADS:
        logging.warning("catch-up: %s has %d threads to read; only the newest %d were looked at",
                        channel, len(newest), _THREADS)
    failed = None
    for thread in newest[:_THREADS]:
        try:
            for resp, more in _pages(_CLIENT.conversations_replies, channel=channel, ts=thread, oldest=f"{since:.6f}"):
                seen += resp.get("messages") or []
        except SlackApiError as exc:
            if _why(exc) != "thread_not_found":     # deleted since
                failed = exc
            more = False
        if more:
            logging.warning("catch-up: thread %s in %s has more than %d replies since %s; the rest was not looked at",
                            thread, channel, _PAGE * _PAGES, _clock(since))
    taken = _records(state.get(_TAKEN))
    found = {}
    for message in seen:
        event = {**message, "channel": channel, "channel_type": kind}
        if (since < float(event["ts"]) < back and _addressed(event) and not _reacted(event)
                and _key(event) not in taken):
            found[event["ts"]] = event
    retval = ([found[ts] for ts in sorted(found, key=float)], failed)
    return retval


def _read():
    """One pass: every channel after a gap, or the ones that failed before.
    Raises when the channels could not be listed; then nothing has changed."""
    if not config.BOT_USER_ID:      # unresolved at startup; without it no mention can be told
        config.BOT_USER_ID = _CLIENT.auth_test()["user_id"]
    with _LOCK:
        full, since, back = _CONTACT.owed, _CONTACT.at, _CONTACT.back
        _CONTACT.lost = None
    if back is None:
        raise RuntimeError("out of touch again")
    kinds = _conversations()
    with _LOCK:
        if full:
            for channel in kinds:
                _BEHIND[channel] = min(since, _BEHIND.get(channel, since))
            # From here _BEHIND says what is unread, so the position may move.
            _CONTACT.owed = _CONTACT.lost is not None
            if _CONTACT.owed:
                _CONTACT.at = _CONTACT.lost
        for channel in set(_BEHIND) - set(kinds):       # left, or archived
            del _BEHIND[channel]
            _FAILED.discard(channel)
        todo = {c: _BEHIND[c] for c in kinds if c in _BEHIND and (full or c in _FAILED)}
        _FAILED.difference_update(todo)
    if full:
        logging.info("catch-up: out of touch with Slack since %s; reading %d conversation(s)",
                     _clock(since), len(todo))
    count = 0
    for channel, at in todo.items():
        events = []
        try:
            if _CONTACT.out:
                raise RuntimeError("out of touch again")
            events, failed = _missed(channel, kinds[channel], max(_FLOOR, at - _MARGIN_SEC), back)
        except Exception as exc:  # noqa: BLE001 -- one unreadable channel must not cost the others
            failed = exc
        if failed is not None:
            logging.warning("catch-up: could not read all of %s since %s (%s); it will be read again",
                            channel, _clock(at), _why(failed))
            with _LOCK:
                _FAILED.add(channel)
        count += len(events)
        _queue(channel, events)
    logging.info("catch-up: %d missed message(s) found; %d conversation(s) could not be read", count, len(_FAILED))


def _pass():
    global _READING
    try:
        _read()
        failed = bool(_FAILED)
    except Exception as exc:  # noqa: BLE001 -- tried again below
        logging.warning("catch-up: could not start reading (%s); trying again", _why(exc))
        failed = True
    with _LOCK:
        if failed:
            _again()
        _READING = False
    _save()


def _again():
    """Read what is left over once more, later each time. With _LOCK."""
    global _RETRY_AT, _TRIES
    if time.monotonic() >= _RETRY_AT:       # not once per message of one pass
        _TRIES += 1
        _RETRY_AT = time.monotonic() + min(_RETRY_MAX_SEC, _RETRY_SEC * 2 ** (_TRIES - 1))


# ---------------------------------------------------- what was found, and turns

def _queue(channel, events):
    with _LOCK:
        for event in events:
            if (channel, event["ts"]) in _QUEUED:
                continue
            _QUEUED.add((channel, event["ts"]))
            line = (channel, event.get("thread_ts") or event["ts"])
            if line not in _LINES:
                _LINES[line] = collections.deque()
                _WORK.put(line)
            _LINES[line].append(event)
        _caught_up(channel)


def _caught_up(channel):
    global _TRIES
    if channel not in _FAILED and not any(c == channel for c, _ts in _QUEUED):
        _BEHIND.pop(channel, None)
        if not _BEHIND:
            _TRIES = 0


def _settled(channel, ts, ok):
    with _LOCK:
        if (channel, ts) not in _QUEUED:
            return
        _QUEUED.discard((channel, ts))
        if not ok:
            _FAILED.add(channel)
            _again()
        _caught_up(channel)


def _work():
    """Takes one thread's found messages at a time, in order."""
    while True:
        line = _WORK.get()
        while True:
            with _LOCK:
                if not _LINES[line]:
                    del _LINES[line]
                    break
                event = _LINES[line].popleft()
            settled = functools.partial(_settled, line[0], event["ts"])
            try:
                admit(event, functools.partial(_RUN, event), functools.partial(_ASK, event), settled)
            except Exception:  # noqa: BLE001 -- the next one still gets its turn
                logging.exception("catch-up: the turn for %s failed", _key(event))
                settled(False)      # nothing, once it was taken


# ------------------------------------------------------------------- the watch

def _save():
    with _LOCK:
        if _CONTACT is None:
            return
        record = {"floor": _FLOOR, "at": round(_CONTACT.position(), 1), "behind": dict(_BEHIND),
                  "hears": sorted(_HEARS), "dms": sorted(_DMS)}
    # Two saves can land in the wrong order. That is safe: an older record only
    # makes the next read start earlier, and what was taken is on record.
    state.put(_POSITION, record)


def _loop():
    global _READING, _RETRY_AT, _TRIES, _CONTACT
    saved_at = time.monotonic()
    was_out = True
    while True:
        time.sleep(_POLL_SEC)
        try:
            with _LOCK:
                if not _CONTACT.look():
                    logging.error("catch-up: cannot read the connection's state from the socket mode client "
                                  "(slack_sdk internals changed?) -- OFF: a message sent while the agent is "
                                  "offline is lost (#676)")
                    _CONTACT = None
                    return
                # Not from this look() alone: a live message may have looked first.
                lost, was_out = _CONTACT.out and not was_out, _CONTACT.out
                if lost:
                    _RETRY_AT, _TRIES = 0.0, 0
                due = (not _READING and not _CONTACT.out and (_CONTACT.owed or bool(_FAILED))
                       and time.monotonic() >= _RETRY_AT)
                _READING = _READING or due
            if lost:
                logging.info("catch-up: out of touch with Slack since %s", _clock(_CONTACT.heard))
            if due:
                threading.Thread(target=_pass, name="slack-catchup-read", daemon=True).start()
            if lost or time.monotonic() - saved_at >= _SAVE_SEC:
                saved_at = time.monotonic()
                _save()
        except Exception:  # noqa: BLE001 -- an unwatched connection is what this module is for
            logging.exception("catch-up: check failed; continuing")


def start(socket, client, run, ask):
    """Watch `socket` (the Socket Mode client) from now on. `run(event, late)`
    runs one found message's turn, `ask(event, age)` posts the question; see
    admit(). Works with the watchdog off."""
    global _CONTACT, _CLIENT, _RUN, _ASK, _FLOOR
    saved = state.get(_POSITION)
    saved = saved if isinstance(saved, dict) else {}
    now = time.time()
    first = not isinstance(saved.get("floor"), (int, float))
    _FLOOR = now if first else saved["floor"]
    at = saved.get("at") if isinstance(saved.get("at"), (int, float)) else _FLOOR
    _BEHIND.update({c: t for c, t in (saved.get("behind") or {}).items() if isinstance(t, (int, float))})
    _HEARS.update(saved.get("hears") or ())
    _DMS.update(saved.get("dms") or ())
    _CLIENT = copy.copy(client)
    _CLIENT.retry_handlers = [*client.retry_handlers, RateLimitErrorRetryHandler(max_retry_count=5)]
    _RUN, _ASK = run, ask
    _CONTACT = _Contact(socket, min(at, now))
    if first:
        _save()
    for _ in range(_WORKERS):
        threading.Thread(target=_work, name="slack-catchup-turn", daemon=True).start()
    threading.Thread(target=_loop, name="slack-catchup", daemon=True).start()
