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

A message from before the agent was offline never approves, denies or grants
anything: whoever wrote it could not see what happened since. That includes one
Slack delivered in time, whose turn an outage or a sleep then held up. admit()
hands the turn a function that knows, `late`, and handler enforces it.

**Nothing is skipped quietly.** `_BEHIND` holds each channel that may still have
a message nobody took, from when, and is saved with the position. A channel
leaves it when its read worked and every message found there was taken. A read
that fails is logged and made again; one cut short by a limit says what it did
not look at. A message that was taken and then could not be dealt with is given
back: it stays on record as owed, with its thread, and its channel is read again.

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
_TO_READ = set()       # the ones the pass under way has not come to yet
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
        self.back = None       # since when there is contact, None without; older messages are late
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
                # Seen now, but it can be as old as the last look.
                self.back = None if sid is None else wall - _POLL_SEC
        if self.back is not None and wall - max(self.heard, self.back) > _GAP_SEC:
            self.back = None
            if not self.out:
                self.out = True
                if not self.owed:
                    self.owed, self.at = True, self.heard
                elif self.lost is None:
                    self.lost = self.heard
        alive, queued = watchdog._probe_processing(self._socket)
        drained = alive is not False and queued in (0, watchdog._MISSING)
        if pong is not None and wall - pong <= _PONG_SEC and drained:
            if self.back is None:      # the connection from before came to life again
                self.back, self._held = pong, mono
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


def _entry(event, **more):
    retval = {"at": round(time.time(), 1), "thread": event.get("thread_ts") or event.get("ts"), **more}
    return retval


def _taken(saved, key):
    entry = (saved or {}).get(key)
    retval = isinstance(entry, dict) and not entry.get("owed")
    return retval


def _take(event):
    """(taken, on record) for one message: taken False when it was before, by
    this process or an earlier one."""
    key = _key(event)
    with _LOCK:
        if key in _MINE:
            return False, True
        _MINE[key] = None
        if len(_MINE) > 5000:
            del _MINE[next(iter(_MINE))]
    new = []

    def add(saved):
        saved = _records(saved)
        if not _taken(saved, key):
            saved[key] = _entry(event)
            new.append(key)
        return saved
    value, ok = state.update(_TAKEN, add, default={})
    retval = (bool(new) or (not ok and not _taken(value, key)), ok)
    return retval


def _give_back(event):
    """Not taken after all: another delivery, or the next read, may take it. Its
    thread stays on record, or that read would not know to look there."""
    key = _key(event)
    with _LOCK:
        _MINE.pop(key, None)
    state.update(_TAKEN, lambda saved: {**_records(saved), key: _entry(event, owed=True)}, default={})


def _first_to_ask(event):
    """Whether this message is the one to ask about its thread: several old ones
    in one thread get one question an hour. On record before it is posted."""
    first = True

    def claim(saved):
        nonlocal first
        saved, mine = _records(saved), _entry(event, asked=True)
        first = not any(v.get("asked") and v.get("thread") == mine["thread"] and mine["at"] - v["at"] < 3600
                        and k.startswith(f"{event.get('channel')}:") for k, v in saved.items())
        if first:
            saved[_key(event)] = mine
        return saved
    state.update(_TAKEN, claim, default={})
    return first


def _back():
    """_Contact.back as of now, or 0 when nothing watches the connection."""
    with _LOCK:
        if _CONTACT is None:
            return 0
        _CONTACT.look()    # an event can be here before the next poll
        retval = _CONTACT.back
    return retval


def admit(event, run, ask, found=False):
    """Take one message, live or found by a read, and do what its age allows.
    `run(late)` is its turn. It asks `late()` whenever that matters: whether the
    agent was offline after the message was sent, which can also happen while
    the turn runs. It returns False when it never started, because it waited for
    the network until the message was old. `ask(age)` posts the question, and
    returns whether that needs no other try."""
    ts, back = float(event.get("ts") or 0), _back()
    came_late = found or back is None or ts < back

    def late():
        retval = came_late or _back() != back
        return retval
    done = functools.partial(_settled, event.get("channel"), event.get("ts"))
    taken, on_record = _take(event)
    if not taken:
        done(True)
        return
    if found and not on_record:
        # A restart would run it again. A live one is answered all the same.
        _give_back(event)
        done(False)
        return
    if (not came_late or time.time() - ts <= handler.FRESH_SEC) and run(late) is not False:
        done(True)
        return
    age = time.time() - ts
    if age > _ASK_SEC:
        logging.warning("catch-up: %s was sent at %s, over a day ago; not answered", _key(event), _clock(ts))
        done(True)
        return
    first = _first_to_ask(event)
    ok = not first or ask(age)
    if not ok:
        _give_back(event)
    logging.info("catch-up: %s was sent ~%d min ago: %s", _key(event), age // 60,
                 "its thread was already asked" if not first else "asked whether it is still wanted" if ok
                 else "could not ask; it will be tried again")
    done(ok)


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


def _missed(channel, kind, since, until):
    """The messages in `channel` after `since` that no turn was started for,
    oldest first, up to `until`: Slack delivers the later ones. With them the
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
    saved = _records(state.get(_TAKEN))
    found = {}
    for message in seen:
        event = {**message, "channel": channel, "channel_type": kind}
        at, entry = float(event["ts"]), saved.get(_key(event))
        # One given back is owed even if Slack delivered it after `until`, and
        # whatever its turn left on it.
        open_still = entry.get("owed") if entry else at < until and not _reacted(event)
        if open_still and at > since and _addressed(event):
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
        _TO_READ.clear()
        _TO_READ.update(todo)
    if full:
        logging.info("catch-up: out of touch with Slack since %s; reading %d conversation(s)",
                     _clock(since), len(todo))
    count = 0
    for channel, at in todo.items():
        events = []
        try:
            if _CONTACT.out:
                raise RuntimeError("out of touch again")
            # `back` can be a poll earlier than the connection.
            events, failed = _missed(channel, kinds[channel], max(_FLOOR, at - _MARGIN_SEC), back + _POLL_SEC)
        except Exception as exc:  # noqa: BLE001 -- one unreadable channel must not cost the others
            failed = exc
        if failed is not None:
            logging.warning("catch-up: could not read all of %s since %s (%s); it will be read again",
                            channel, _clock(at), _why(failed))
        with _LOCK:    # one step: a turn that ends in between would take the channel off the list
            _TO_READ.discard(channel)
            if failed is not None:
                _FAILED.add(channel)
            _queue(channel, events)
        count += len(events)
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
    if channel not in _FAILED and channel not in _TO_READ and not any(c == channel for c, _ts in _QUEUED):
        _BEHIND.pop(channel, None)
        if not _BEHIND:
            _TRIES = 0


def _settled(channel, ts, ok):
    """Nothing more is owed for this message (ok), or its channel has to be read
    again for it."""
    with _LOCK:
        found = (channel, ts) in _QUEUED
        _QUEUED.discard((channel, ts))
        if not ok:
            _BEHIND[channel] = min(float(ts), _BEHIND.get(channel, float(ts)))
            _FAILED.add(channel)
            _again()
        if found:      # a live one says nothing about the rest of its channel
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
            try:
                admit(event, functools.partial(_RUN, event), functools.partial(_ASK, event), found=True)
            except Exception:  # noqa: BLE001 -- the next one still gets its turn
                logging.exception("catch-up: the turn for %s failed", _key(event))
                # Finds nothing if the message was taken before that.
                _settled(line[0], event["ts"], False)


# ------------------------------------------------------------------- the watch

def _save():
    # The record is made under the file's lock, so of two saves at once the one
    # that lands last is the newer. So never call into state while holding _LOCK.
    def record(saved):
        with _LOCK:
            retval = saved if _CONTACT is None else {
                "floor": _FLOOR, "at": round(_CONTACT.position(), 1), "behind": dict(_BEHIND),
                "hears": sorted(_HEARS), "dms": sorted(_DMS)}
        return retval
    state.update(_POSITION, record)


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
    # An owed message can be older than all that, and its own record is the only
    # one that is always written.
    for key in (k for k, v in _records(state.get(_TAKEN)).items() if v.get("owed")):
        channel, ts = key.rsplit(":", 1)
        _BEHIND[channel] = min(float(ts), _BEHIND.get(channel, float(ts)))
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
