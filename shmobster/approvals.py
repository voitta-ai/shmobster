"""Pending mutating commands, awaiting a human okay (#48).

A command YOLT calls mutating is parked here with a short id instead of being
dropped on the floor; a trusted user then approves it by id (admin_tools
approve_command) and it runs.

The queue lives in this process, and a copy of it in the state file (#589), so
a restart can ask again instead of losing the question. Nothing in the copy is
an approval: the next process judges each request afresh (reissue.py) and
restore() parks the ones that still hold under new ids, for a new answer.

This module is ingest-agnostic: it holds the queue, and each ingest renders its
own approval surface over it (Slack posts Approve/Deny buttons -- #50).

An id is unique to this boot, not merely to this process's counter (#109). The
counter alone restarts at 1, while an approval card is a Slack message that
outlives the process and carries the id in its button value -- so after a
restart an old card could name whatever request was handed 1 the next time
round, and a human clicking Approve on what they read would release something
else. That is the one property the gate exists to provide, and neither the
channel scope nor the trust check catches it, since both are satisfied. So the
key is `<boot nonce>-<n>` with a nonce drawn fresh at every start: a card from a
previous boot matches nothing and is reported as no longer pending.

The nonce is on the id every surface prints, not only on the value the button
carries. A stale card still shows its id, and typing that id is the documented
fallback for when the buttons are not available -- so a bare `<n>` completed
into "this boot's <n>" would walk straight back into the same failure by the
typed route, the human reading one command while another one runs. A bare number
therefore resolves to nothing: what a human types is the id exactly as the card
shows it. An id that resolves to nothing is answered with how many requests are
parked, never with which -- that answer goes back into the model's tool loop,
where a live id is an id it can approve without a human ever having quoted it.

Every read and write of the queue is under one lock (#103). Bolt serves mention
handlers and button handlers on different threads, so surfacing cards, parking,
acquiring and popping all overlap; unsynchronized, the cheapest symptom is a
RuntimeError from iterating a dict another thread is mutating, and the most
expensive is an approved command that never runs.

Approval answers *may this run at all*; the channel policy (policy.check) still
answers *is this in scope* at exec time. The two are separate gates.

Park and claim are logged (#94). The queue lives only in this process, and the
approval card is the only other place a parked command is ever written down --
so once that card is gone, the log is the sole surviving record of what was
asked for. Commands are logged as repr: a newline in one would otherwise forge
extra lines in a line-oriented log, in the very record this exists to trust.
(The state file's copy is no such record: it forgets a request once it is
resolved.)

The command is scrubbed here, at the emission site, not left to the formatter
redact.install_logging() wraps. That formatter is installed by the Slack ingest
at import; this module is deliberately ingest-agnostic and reachable through
tools.run_shell from a script, a test, or the next ingest, none of which have
run that bootstrap. A log file is durable in a way an approval card is not, so
the one place that must not depend on who booted us is this one."""
import itertools
import logging
import os
import re
import secrets
import threading
import time

from . import config, redact, state

_PENDING = {}
_ids = itertools.count(1)
# Drawn fresh on every start and mixed into every id (#109). No process takes
# over another's, deliberately: the whole point is that a previous boot's ids
# resolve to nothing rather than to whatever has since reused their number. The
# saved queue names it only to say whose copy it is (#589).
#
# 64 bits, not the 32 that would also read as "random enough". A repeat is not a
# cosmetic clash here -- it is a card from a dead boot resolving to a live
# request again, which is the failure this exists to end, and it would be
# guarding a Slack message that can outlive many restarts. The cost of the extra
# bytes is eight more characters for whoever types an id by hand.
_NONCE = secrets.token_hex(8)
_MAX = 50
# Requests a surface has taken out of the queue and not yet finished or put
# back (#105). Ownership, not a flag: acquire() MOVES the request here, so
# there is exactly one transition and a second consumer -- another delivery of
# the same click, or a trusted user typing `approve <id>` mid-run -- can only
# ever be told "already in flight", never "no pending request" for a command
# that did run.
_INFLIGHT = {}  # request id -> the request dict
_LOCK = threading.Lock()
# Set for the length of a turn that an app posted in its person's name (#748).
# A request parked in such a turn records its requester as APP_PREFIX + id, so
# every route a resume takes -- an ingest, the deferred outcome, the state file
# after a restart, a reissue -- carries the provenance with the id, and the
# resumed turn is again an app's: it asks as the person and decides nothing.
APP_PREFIX = "app:"
_TURN = threading.local()


def app_turn(on):
    """Mark (or unmark) the current thread's turn as an app's post (#748)."""
    _TURN.via_app = bool(on)


def requester_of(requester):
    """(person id, via_app) for a recorded requester (#748)."""
    if isinstance(requester, str) and requester.startswith(APP_PREFIX):
        retval = (requester[len(APP_PREFIX):] or None, True)
    else:
        retval = (requester, False)
    return retval
# The state-file key of the saved queue (#589). By config file, because two
# instances started from one clone share the state file, and one must never
# re-issue the other's live cards.
_STORE = f"approvals:{os.path.realpath(config._PATH)}"
# Off until restore(): a script or a check that imports this module must not
# write the live queue's copy. The state file's lock is taken inside _LOCK, never
# the other way round.
_SAVING = False
# Requests of an earlier process that cannot be asked again, each still owed a
# line in its thread saying so. Saved with the queue until the line is out.
_OWED = []
# A card that failed for a reason that may pass is retried on a later mention,
# not the next one regardless (#376): the wait doubles from the first value up
# to the cap, and a 429's Retry-After is honoured when it asks for longer. It
# is withdrawn only once it has failed at least _CARD_MIN_TRIES times AND has
# been failing for _CARD_GIVE_UP seconds -- three mentions inside a short
# Slack outage used to withdraw a valid request. A rate limit never withdraws
# one: Slack is saying when to come back, not that the card is bad.
_CARD_RETRY_FIRST = 30
_CARD_RETRY_MAX = 600
_CARD_MIN_TRIES = 3
_CARD_GIVE_UP = 900
_clock = time.monotonic
# When a request parked, for the age a human reads (#528). Wall time, not
# _clock: the monotonic clock on macOS stops while the host sleeps, and a card
# parked overnight on a laptop would read as minutes old -- which is the one
# misreading this age exists to prevent.
_wall = time.time

REASON_LABEL = "Reason recorded by shmobster (quote it exactly; do not restate it): "


def reason_line(why):
    """The reason a request parked, as the model reads it in the tool result
    (#528). It used to sit only in parentheses in the headline, and the agent
    paraphrased it -- and, with nothing anchoring it, sometimes invented one: a
    fetch carded for a grant-layer reason was explained to the approvers as a
    missing push, and they acted on the invented cause. On a labelled line of
    its own, so the words the card shows are the words the agent repeats.
    Here rather than in tools so every parking path (run_shell, an MCP mutate)
    renders it the same way without an import cycle."""
    retval = f"{REASON_LABEL}{why}\n"
    return retval


def parked_for(seconds):
    """How long a request has been parked, the way a human reads it (#528):
    the largest two units, so a day-old card cannot pass for a fresh one."""
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        retval = f"{days}d {hours}h"
    elif hours:
        retval = f"{hours}h {minutes}m"
    elif minutes:
        retval = f"{minutes}m"
    else:
        retval = f"{secs}s"
    return retval


def canonical(key):
    """The queue key for an id arriving from anywhere: a button value, a human
    typing `approve [a1b2c3d4e5f60718-4]`, a model relaying either.

    Normalization only, and only of what a human puts around an id they are
    copying: surrounding brackets, because every surface prints the id as
    `[<id>]` and quoting a card verbatim is the obvious thing to do; a leading
    `#`; stray whitespace. Deliberately not a place where a partial id is
    completed -- a bare number is not treated as this boot's, because the
    surface it was read off may be a card from a dead one, and expanding it here
    is exactly how the id a human read and the request that runs come apart
    again. Brackets around a bare number still leave a bare number."""
    retval = str(key).strip().strip("[]").strip().lstrip("#").strip()
    return retval


def from_this_boot(key):
    """Whether this id was minted by the process reading it (#258).

    Every id carries the boot's nonce, so a card that outlived a restart is
    distinguishable from a typo -- and those deserve different answers. The
    caller must still ask the queue: a same-boot id can be absent because it
    already ran."""
    retval = canonical(key).startswith(f"{_NONCE}-")
    return retval


def _clean(value):
    """`value` with every string in it scrubbed, dict keys included."""
    if isinstance(value, dict):
        retval = {_clean(k): _clean(v) for k, v in value.items()}
    elif isinstance(value, list):
        retval = [_clean(v) for v in value]
    else:
        retval = redact.scrub(value)
    return retval


def _record(command, reason, payload):
    """The part of a request that may be written to disk (#589): its text with
    credentials taken out. `exact` says nothing was: a request whose text had
    to change cannot be asked again, since what would run is not what is saved.
    Its payload is dropped then, all but the kind."""
    retval = {"command": redact.scrub(command), "reason": redact.scrub(reason), "payload": _clean(payload)}
    retval["exact"] = retval["command"] == command and retval["payload"] == payload
    if not retval["exact"] and payload:
        retval["payload"] = {"kind": payload.get("kind")}
    return retval


# What an ingest noted about where a request's card is, by note() or
# claim_unsurfaced(), and what a restart carries on from it.
_WHERE = ("card_tried", "posted", "card_ts", "full_link", "anchor", "replaces")


def _save(pending=None, lines=None, taking_over=False):
    """Write the queue to the state file (#589); whether it was written. Caller
    holds _LOCK.

    Always the whole set, never one entry: a removal that forgot to erase its
    record would re-issue a finished request on every restart, and a write that
    failed is made good by the next one. A held request stays in, marked, until
    release(): _RESOLVING, not _INFLIGHT, which finish() empties before the
    command runs.

    Never raises. A disk that is full must not lose a request that was just
    parked, or leave one held for good; it costs the restart its copy, and the
    log says so. Another process's set is left alone: after a restart the old
    process may still be finishing, and its queue is not the live one."""
    if not (_SAVING or taking_over):
        return False
    pending = _PENDING if pending is None else pending
    try:
        rows = []
        for held, pool in ((False, pending), (True, _RESOLVING)):
            for key, req in pool.items():
                row = {"id": key, "held": held, **req["record"]}
                row.update({k: req.get(k) for k in ("channel", "thread_ts", "requester", "refused", "parked_at")})
                row.update({k: req[k] for k in _WHERE if req.get(k)})
                # Who already answered a card of this thread's round (#519):
                # they cap the resumed turn after a restart too.
                row["resolvers"] = sorted(_RESOLVERS.get((req.get("channel"), req.get("thread_ts")), ()))
                rows.append(row)
        ours = {"boot": _NONCE, "open": rows, "owed": _OWED if lines is None else lines}
        value, ok = state.update(_STORE, lambda old: ours if taking_over or not isinstance(old, dict)
                                 or old.get("boot") in (None, _NONCE) else old)
        retval = ok and value is ours
        if not retval:
            logging.error("approvals: the queue was not saved (%s); a restart now would go by the last "
                          "copy that was", "the state file could not be written" if not ok
                          else "another process has taken it over")
    except Exception:  # noqa: BLE001 -- see above
        logging.exception("approvals: the queue was not saved; a restart now would go by the last copy that was")
        retval = False
    return retval


def saved():
    """What the last process left in the state file (#589): (requests, owed
    lines), each a list of dicts. Empty for anything it does not recognize."""
    left = state.get(_STORE)
    left = left if isinstance(left, dict) else {}
    retval = tuple([r for r in (left.get(k) or []) if isinstance(r, dict) and r.get("id") and r.get("channel")]
                   for k in ("open", "owed"))
    return retval


def restore(requests, lines):
    """Take the saved queue over (#589): park `requests`, already judged by
    this process, under ids of this boot, with `lines` still to be said, and
    keep the copy up to date from here on. Whether it did.

    One write replaces the old set with the new one, before anything is
    parked. If it fails, nothing is: the old set is still there for the next
    start, and a card posted now would be posted again by it."""
    global _SAVING
    fresh = {}
    with _LOCK:
        for req in requests:
            answered = req.pop("resolvers", None)
            if answered:
                _RESOLVERS.setdefault((req["channel"], req["thread_ts"]), set()).update(answered)
            fresh[f"{_NONCE}-{next(_ids)}"] = {
                **req, "surfaced": False, "record": _record(req["command"], req["reason"], req["payload"])}
        retval = _save({**_PENDING, **fresh}, lines, taking_over=True)
        if retval:
            _PENDING.update(fresh)
            _OWED[:] = lines
            _SAVING = True
            for key, req in fresh.items():
                logging.info("approvals: re-issued [%s] in %s as [%s]: %s", req["replaces"]["id"],
                             req["channel"], key, repr(req["record"]["command"]))
    return retval


def note(key, **where):
    """Record on a request where its card is (#589; the names are in _WHERE),
    so the process after a restart can name it, find its thread and retire it.
    A click can take the request before the post that carried it returns, so a
    held one is looked up too."""
    with _LOCK:
        k = canonical(key)
        req = _PENDING.get(k) or _RESOLVING.get(k)
        if req is not None:
            req.update(where)
            _save()


def reissued(mine):
    """The re-issued requests whose card is not up yet, as (id, a copy of the
    request), of the channels `mine` accepts (#589). One being posted right now
    is among them: it may still fail."""
    with _LOCK:
        retval = [(k, dict(req)) for k, req in _PENDING.items()
                  if req.get("replaces") and not req.get("posted") and mine(req["channel"])]
    return retval


def owe(key, why):
    """Give up on the card of a re-issued request (#589): the request leaves the
    queue unrun, and its thread is owed the line instead, under the id of the
    card people saw. Whether it did. False for any other request, and for one
    whose card is up or on its way: unsurface() a card that failed first."""
    with _LOCK:
        k = canonical(key)
        req = _PENDING.get(k)
        retval = req is not None and bool(req.get("replaces")) and not req.get("surfaced")
        if retval:
            logging.info("approvals: gave up on a card for [%s] in %s (%s): %s", k, req["channel"],
                         repr(why), repr(req["record"]["command"]))
            del _PENDING[k]
            _OWED.append({**req["record"], **{w: req.get(w) for w in ("channel", "thread_ts", "anchor")},
                          **req["replaces"], "why": why})
            _save()
    return retval


def owed(mine):
    """The lines still to be said, of the channels `mine` accepts (#589)."""
    with _LOCK:
        retval = [dict(row) for row in _OWED if mine(row["channel"])]
    return retval


def settle(key):
    """The line owed for a request is out, or given up on (#589)."""
    with _LOCK:
        _OWED[:] = [row for row in _OWED if row["id"] != key]
        _save()


def add(command, channel, reason, refused=False, requester=None, thread_ts=None, payload=None):
    key = f"{_NONCE}-{next(_ids)}"
    if getattr(_TURN, "via_app", False) and not str(requester or "").startswith(APP_PREFIX):
        # With no person too (an unlisted app's post): "app:" alone, so the
        # resume does not fall back to whoever approved (#752 review).
        requester = APP_PREFIX + (requester or "")
    # Logged before the queue is touched, for the same reason pop logs before
    # the delete: scrub() is fail-closed, and a raise after the insert would
    # leave a request parked that no caller ever got an id for -- an orphan
    # nobody can approve, which is the shape of bug this all exists to fix.
    # The reason gets the same treatment as the command: yolt_gate renders its
    # own failures as "yolt error: <exc>", and a TimeoutExpired there carries
    # the classifier's argv -- which is the command, again, by another route.
    record = _record(command, reason, payload)
    logging.info("approvals: parked [%s] in %s (%s): %s", key, channel,
                 repr(record["reason"]), repr(record["command"]))
    with _LOCK:
        _PENDING[key] = {
            "command": command, "channel": channel, "reason": reason, "surfaced": False,
            # Whether the classifier refused outright rather than asked (#172).
            # Carried on the request because the card is rendered from it, and a
            # human clicking through a row of cards has no other way to tell the
            # two apart. The default under-warns rather than over-warns: a
            # caller that forgets it gets an ordinary card for a refusal, not a
            # refusal card for an ordinary park, which would cry wolf on every
            # queue. run_shell is the only caller; a second one must pass it.
            "refused": refused,
            # The thread this belongs to, recorded at PARK time (#266).
            # It used to be written only when the ingest surfaced the card,
            # on the argument that the queue is ingest-agnostic and the tool
            # loop had no thread. The loop has had one since #238, and the
            # deferral had a cost: a request parked AFTER a surfacing pass was
            # invisible to pending_in(), so begin_resume() let the turn
            # continue while that card was still waiting. Measured -- two
            # parked, one surfaced, pending_in answered 1.
            #
            # claim_unsurfaced() still writes it, for a caller that does not
            # pass one; the two must agree and it no longer overwrites.
            "thread_ts": thread_ts,
            # WHOSE task this is, as opposed to who approves it (#262). The
            # resumed turn is the answer to the original question, so it must
            # be written for the person who asked -- a designer's task approved
            # by an operator still reaches the designer, in the same thread.
            "requester": requester,
            # A structured call for a non-shell approval (#299). run_shell parks
            # a command string and run_approved executes it with tools.execute;
            # an MCP mutate parks this instead -- {"kind": "mcp", server, tool,
            # url_sha, arguments} -- and run_approved routes on the kind.
            # Credentials are NOT here: only the server name, so its address
            # and headers are re-read from the live policy at execution.
            "payload": payload,
            # For the age the "still waiting on" note restates (#528).
            "parked_at": _wall(),
            # What of this the state file gets (#589).
            "record": record,
        }
        # Overflow never evicts a held request (#103). acquire() leaves it in
        # the queue until the approve path pops it, so an oldest-first eviction
        # during that window turns a trusted click into "no pending request"
        # and the command a human approved simply never runs.
        #
        # Nor the request being parked right now, which is otherwise its own
        # victim once everything older is held: add() would hand back an id for
        # a request it had just deleted. When there is nothing evictable the cap
        # is exceeded instead -- it is a safety valve on a 50-deep queue, and
        # going one over beats returning a dead id.
        # A held request is out of _PENDING entirely (#105), so overflow can
        # no longer evict it; only the request being parked right now is
        # protected here, or add() would return an id it just deleted.
        while len(_PENDING) > _MAX:
            victim = next((k for k in _PENDING if k != key), None)
            if victim is None:
                break
            _forget_deferred(_PENDING.pop(victim))
        _save()
    retval = key
    return retval


# Threads with a resume in flight (#169 review). Not a record of which threads
# have ever resumed -- a thread resumes once per round of parks, and there are
# many rounds.
_RESUMING = set()
# (channel, thread_ts) -> {token: when it began}: trusted people's answers to
# that thread's cards being handled right now (#620). withdraw() leaves alone
# a request parked before any of them began.
_ANSWERING = {}

# A message that is nothing but a decision (#620): `approve`, `deny`, ignoring
# any leading mentions. A sentence that also contains the word is not one.
_BARE = re.compile(r"^\s*(?:<@\w+>[\s,:]*)*(approve|approved|deny|denied)\s*[.!]*\s*$", re.I)
# A message that answers cards at all: the verb anywhere in it, as a word.
_DECISION_WORD = re.compile(r"\b(?:approve|approved|deny|denied)\b", re.I)


def bare_decision(text):
    """True for a message that is only `approve`, False for only `deny`, None
    for anything else (#620). The one shape a typed decision may have without
    naming a card's id, and then only while one card is open in the thread."""
    m = _BARE.match(text or "")
    retval = None if m is None else m.group(1).lower().startswith("approve")
    return retval


def answers_cards(text):
    """Whether a message reads as an answer to approval cards (#620)."""
    retval = bool(_DECISION_WORD.search(text or ""))
    return retval


def begin_answer(channel, thread_ts):
    """A trusted person's answer to this thread's cards has arrived: until
    end_answer(token), the agent cannot withdraw a request here that was parked
    before it (#620). In one incident a concurrent turn withdrew a card 1.8 s
    after the person's "Approve" arrived; the card they meant was gone before
    their turn read it. Cards parked after it are not ones they could mean, so
    their own turn may still withdraw a request it supersedes (#350)."""
    token = object()
    with _LOCK:
        _ANSWERING.setdefault((channel, thread_ts), {})[token] = _wall()
    return token


def end_answer(channel, thread_ts, token):
    with _LOCK:
        held = _ANSWERING.get((channel, thread_ts), {})
        held.pop(token, None)
        if not held:
            _ANSWERING.pop((channel, thread_ts), None)


def _answered(req):
    """Whether an answer that began after `req` was parked is in flight in its
    thread. Caller holds _LOCK."""
    began = _ANSWERING.get((req.get("channel"), req.get("thread_ts")), {}).values()
    retval = any(t >= req.get("parked_at", 0) for t in began)
    return retval


def answering(key, channel):
    """Whether withdraw() would leave this request for a person's answer."""
    with _LOCK:
        req = _PENDING.get(canonical(key))
        retval = req is not None and req.get("channel") == channel and _answered(req)
    return retval


# The latest outcome per thread that was refused a resume because other
# requests were still parked (#356). Normally the last of those resolving
# resumes the thread and this is simply dropped. It is kept for the one case
# where the last one never resolves by a human: its card is rejected and it is
# withdrawn, and without this nothing would ever carry the thread on. Bounded
# like the queue; the oldest thread's entry goes first.
_DEFERRED = {}  # (channel, thread_ts) -> the resume() arguments
# Requests a surface has acquired and not yet released (#356 review). Not
# _INFLIGHT: finish() takes a request out of that BEFORE its command runs, so
# for the whole run nothing in the queue says the thread has a resolution
# coming. take_deferred() reads this so a withdrawal cannot resume the thread
# under a click that is still running -- that click resumes it when it is done.
_RESOLVING = {}  # request id -> the request dict
# Everyone whose resolution feeds a thread's next resume (#519). The resumed
# turn reads the whole thread, so an outcome deferred while other cards were
# parked shapes it as much as the last click does; each of those people caps
# what that turn's admin tools may do, not only the one who resolved last.
# Taken only by a resume's claim, never evicted or cleaned up elsewhere (#520
# review): every other point of removal had an interleaving that dropped a
# delegate's record before the resume that read their outcome. A round that
# ends without a resume leaves its entry, which can only make a later resume
# in the thread stricter; each entry is a few user ids, and a restart keeps
# only those of a thread it re-issues a card in (#589).
_RESOLVERS = {}  # (channel, thread_ts) -> set of user ids
# Requests held by a surface that will call resume when it is done: the ones
# acquired with a resolver (#520 review). begin_resume waits on these only. A
# model-called approve also holds its request while it runs, but nothing
# resumes after it, so waiting on it would strand the deferred outcome.
_CALLBACKS = set()  # request ids
# The resolvers a resume claimed, moved here under the claim's lock (#520
# review): a record a later round adds between the claim and take_resolvers()
# stays in _RESOLVERS for that round's own continuation.
_CLAIMED = {}  # (channel, thread_ts) -> set of user ids


def _parked(channel, thread_ts, pool):
    """Whether any request in `pool` waits in this thread. Caller holds _LOCK.
    A request with no thread counts against every thread, as in pending_in()."""
    retval = any(req.get("channel") == channel and req.get("thread_ts") in (thread_ts, None)
                 for req in pool)
    return retval


def _forget_deferred(req):
    """A request left _PENDING by a route that is not withdraw(): drop the
    outcome kept for its thread if nothing there is parked any more (#356
    review). Caller holds _LOCK.

    A typed approve or deny, and overflow eviction, take the last request out
    of a thread without going through begin_resume(), which used to be the only
    thing that dropped a kept outcome. It then survived into a later round of
    parks, and a withdrawal hours on resumed the thread from an approval that
    round had nothing to do with. withdraw() does not call this: it is the one
    exit that is meant to hand the outcome to take_deferred()."""
    channel, thread_ts = req.get("channel"), req.get("thread_ts")
    for key in [k for k in _DEFERRED if k[0] == channel and thread_ts in (k[1], None)]:
        if not _parked(key[0], key[1], _PENDING.values()):
            del _DEFERRED[key]


def begin_resume(channel, thread_ts, outcome=None):
    """Claim the resume for this thread, or return False (#169 review).

    pending_in() alone is not enough. Two clicks land on two Bolt worker
    threads; each pops its own request and runs it, and when both finish both
    see an empty queue for the thread -- so both resume, and one thread gets
    two turns arguing about the same outcome. The check and the claim have to
    happen under one lock, which is what this is.

    `outcome`, when refused because the thread is still parked, is kept for
    take_deferred() (#356). A claim drops whatever was kept: the turn it
    starts reads the whole thread, so the deferred outcome is not lost, and
    keeping it would let a later withdrawal resume the thread a second time."""
    key = (channel, thread_ts)
    with _LOCK:
        if outcome is not None and outcome.get("user_id"):
            _RESOLVERS.setdefault(key, set()).add(outcome["user_id"])
        if key in _RESUMING:
            retval = False
        # A request still being resolved holds the claim too (#520 review), as
        # it does in take_deferred(): that surface releases it and then calls
        # resume itself, so resuming now would start the round's continuation
        # without its outcome and its resolver, and let that surface start a
        # second one.
        elif (_parked(channel, thread_ts, _PENDING.values())
              or _parked(channel, thread_ts, (_RESOLVING[k] for k in _CALLBACKS if k in _RESOLVING))):
            if outcome is not None:
                _DEFERRED.pop(key, None)
                _DEFERRED[key] = outcome
                while len(_DEFERRED) > _MAX:
                    del _DEFERRED[next(iter(_DEFERRED))]
            retval = False
        else:
            _DEFERRED.pop(key, None)
            _RESUMING.add(key)
            _CLAIMED[key] = _RESOLVERS.pop(key, set())
            retval = True
    return retval


def take_deferred(channel, thread_ts):
    """The outcome a withdrawal should resume this thread with, or None (#356).

    Only when nothing is parked in the thread any more and a human resolved a
    request whose resume was refused while it waited. A thread whose only
    request was withdrawn has nothing here and is not resumed: no human acted,
    and a turn started from a withdrawal would likely park the same command
    and meet the same rejected card. Taken under the lock with the parked
    check, so two withdrawals cannot both take it.

    Not while a request in the thread is being resolved, either: that surface
    calls resume() when it is done, and resuming here first would leave its
    outcome to an "already resuming" refusal. The kept outcome stays; that
    claim drops it."""
    key = (channel, thread_ts)
    with _LOCK:
        if (_parked(channel, thread_ts, _PENDING.values())
                or _parked(channel, thread_ts, _RESOLVING.values())):
            retval = None
        else:
            retval = _DEFERRED.pop(key, None)
    return retval


def take_resolvers(channel, thread_ts):
    """Everyone who resolved a request feeding the resume just claimed (#519),
    as begin_resume() snapshotted them under the claim's lock."""
    with _LOCK:
        retval = _CLAIMED.pop((channel, thread_ts), set())
    return retval


def end_resume(channel, thread_ts):
    """Release the claim, so the next round of parks in this thread can resume."""
    with _LOCK:
        _RESUMING.discard((channel, thread_ts))
        _CLAIMED.pop((channel, thread_ts), None)


def busy(channel, thread_ts):
    """Whether this thread has a task still under way: a request parked, being
    run, or a resume in flight. pending_in() counts only the first, which is 0
    for the whole run of an approved command and of the resumed turn (#367
    review)."""
    with _LOCK:
        retval = (_parked(channel, thread_ts, _PENDING.values())
                  or _parked(channel, thread_ts, _RESOLVING.values())
                  or (channel, thread_ts) in _RESUMING)
    return retval


def pending_in(channel, thread_ts):
    """How many requests are still parked in this thread (#169).

    A turn can park several commands, and each gets its own card. Resuming the
    turn on the first click would start a turn per click, in the same thread,
    each one seeing a different half of the outcome -- so the ingest asks this
    and resumes only when the answer is 0. A request being run right now is
    held, which means it is out of _PENDING entirely (#105) and correctly not
    counted here: the click that is resolving it is the one asking."""
    with _LOCK:
        # A card with no thread counts against EVERY thread in the channel
        # (#266 review). It cannot happen from the Slack ingest -- `thread_ts`
        # is `event["thread_ts"] or event["ts"]`, and every message has a ts --
        # but a future ingest (#25's email, say) that forgot to pass one would
        # otherwise park a card invisible to this count, and the turn would
        # resume while it waited. Blocking every thread is over-strict and
        # visible; being invisible is neither.
        retval = sum(1 for req in _PENDING.values()
                     if req.get("channel") == channel
                     and req.get("thread_ts") in (thread_ts, None))
    return retval


def pending_ids(channel, thread_ts):
    """The ids of the requests parked in exactly this thread, oldest first
    (#350). For the note a human reads when a resolved request is still
    waiting on others: a count alone could not show that the one left is a
    request the agent already abandoned. #109 kept these out of the model's
    tool loop: an id it was never shown was an id it could approve without a
    human having quoted it. Since #620 a typed decision counts only when the
    person's own message names the id (or is a bare verb with that one card
    open), so admin_tools may now list them when it refuses, for the person
    to pick from; nothing the model does with one approves it.

    A request with no thread is counted by pending_in() but not named here
    (#350 review): it would be named in every thread of the channel, and
    approving is channel-scoped, so a thread that never saw its card would be
    handed an id it could approve. Nor is one whose card is not up -- not yet
    posted, or failed and waiting out its backoff (unsurface() clears the
    flag): its id would be approvable by typing it, without the card that
    shows the command and why it parked."""
    retval = [k for k, _req, _age in pending_details(channel, thread_ts)]
    return retval


def pending_details(channel, thread_ts):
    """pending_ids() with what each card said: (id, a copy of the request,
    seconds parked), oldest first, under exactly pending_ids()' filter (#528).

    The note that names the remaining cards used to name them by id alone. A
    card parked for a day was approved 22 seconds after that note, by someone
    who had just approved a harmless read and had no reason to scroll a day
    back to see what the remaining one did -- it turned off SSH host-key
    checking. So the note restates each card, and it may restate only the
    cards a human can see, for the same reasons pending_ids() names only
    those."""
    now = _wall()
    with _LOCK:
        retval = [(k, dict(req), now - req.get("parked_at", now))
                  for k, req in _PENDING.items()
                  if req.get("channel") == channel
                  and req.get("thread_ts") is not None
                  and req.get("thread_ts") == thread_ts
                  and req.get("surfaced")]
    return retval


def claim_unsurfaced(channel, thread_ts=None, anchor=None):
    """Requests in this channel that no ingest has rendered yet, marked as
    surfaced so a second call (or a second reply in the same thread) doesn't
    post duplicate buttons. Returns [(id, request), ...].

    Locked like the rest: this runs on the mention thread while button handlers
    add and pop on theirs, and iterating _PENDING unsynchronized raises
    RuntimeError: dictionary changed size during iteration -- which would take
    out the reply that was about to show the buttons. The snapshot is built and
    marked under the lock, then posted outside it.

    A claim is also what tells a restart that the turn got as far as its cards
    (#589): one never claimed belongs to a turn that was cut off. `anchor` is
    whatever the ingest needs to find the thread again after one, when
    `thread_ts` alone is not enough."""
    out = []
    now = _clock()
    with _LOCK:
        for key, req in list(_PENDING.items()):
            if req.get("channel") != channel or req.get("surfaced"):
                continue
            # Another thread's request is left for that thread's turn, which
            # surfaces what it parked when it ends, a failed turn included.
            # Taking it here posted a card into a conversation that never
            # asked for it: two turns ran at once in one channel, and the one
            # that finished first carried the other's cards off with it.
            # A caller with no thread is no exception (#376): it gets only the
            # requests that have none either, so a card that failed in one
            # thread can never come back in another, whose resume would then
            # be the one to run while the first held the deferred outcome.
            if req.get("thread_ts") is not None and req["thread_ts"] != thread_ts:
                continue
            # A failed card waits out its backoff (#376); it stays parked.
            if req.get("card_retry_at", 0) > now:
                continue
            req["surfaced"] = True
            # Since #266 add() records the thread at park time, so this is the
            # fallback for a caller that did not pass one.
            if req.get("thread_ts") is None:
                req["thread_ts"] = thread_ts
            req["card_tried"] = True
            if anchor:
                req["anchor"] = anchor
            out.append((key, req))
        if out:
            _save()
    retval = out
    return retval


def unsurface(key, retry_after=None):
    """The ingest could not post the card for a reason that may pass -- a rate
    limit, a Slack outage, the network (#129 review): make the request
    eligible for another one on a later mention, rather than pending with no
    surface and no id anyone was ever shown. A card Slack rejects outright is
    withdrawn instead (#356).

    Returns True while the request stays parked for another try, and False
    when it is no longer pending or should now be withdrawn: Slack can answer
    some payloads with internal_error or a 5xx every time, and an endless
    retry is the same permanent thread hold that withdraw() exists to end
    (#356 review). That call is made on time, not on a count of mentions
    (#376): the next try waits out a doubling backoff, or `retry_after`
    seconds when a 429 asked for longer, and the request is given up only
    after _CARD_MIN_TRIES failures spanning _CARD_GIVE_UP seconds. A failure
    carrying a Retry-After never gives it up. Counted on the request, under
    the lock."""
    now = _clock()
    with _LOCK:
        req = _PENDING.get(canonical(key))
        if req is None:
            retval = False
        else:
            req["surfaced"] = False
            failures = req["card_failures"] = req.get("card_failures", 0) + 1
            first = req.setdefault("card_failed_at", now)
            wait = min(_CARD_RETRY_FIRST * 2 ** (failures - 1), _CARD_RETRY_MAX)
            if retry_after is not None:
                wait = max(wait, retry_after)
            req["card_retry_at"] = now + wait
            retval = (retry_after is not None or failures < _CARD_MIN_TRIES
                      or now - first < _CARD_GIVE_UP)
    return retval


def retry_delay(key):
    """Seconds until a card that failed may be posted again, 0 when it already
    may, or None when the request is no longer pending (#376). The ingest
    schedules its own retry with this: claim_unsurfaced() holds the card back
    until then, and a thread with no later mention would otherwise never see
    it again while it held the thread's resume."""
    now = _clock()
    with _LOCK:
        req = _PENDING.get(canonical(key))
        retval = None if req is None else max(0.0, req.get("card_retry_at", now) - now)
    return retval


def withdraw(key, channel=None, thread_ts=None, why="its card could not be posted", requester=None):
    """Slack rejected the card itself: drop the request unrun (#356).

    unsurface() retries on the next mention, and a card Slack rejects is
    rejected the same way every time -- so the request stayed parked with no
    card and no id any human was shown. Nobody could approve or deny it, and
    since pending_in() and begin_resume() count it, every later approval in the
    thread resolved and then stopped, waiting on it.

    Withdrawn is the safe direction: a request nobody can see is worse than
    being asked again. Only a pending request is withdrawn; a held one is being
    acted on by someone who quoted its id, and is left to that surface. Logged
    before the delete, like acquire(), so a fail-closed scrub leaves the request
    parked rather than gone unrecorded.
    Returns the request, or None when there was nothing to withdraw. Nothing
    here runs the command.

    The agent withdraws its own request too, when it has superseded it (#350):
    a request it abandoned holds the thread's resume exactly as an invisible
    one does. That caller passes `channel` and `thread_ts`, and only a request
    parked in that very thread is withdrawn -- not another thread's, and not
    one with no thread, which counts against every thread in the channel and
    so belongs to none of them in particular. Nor one parked before a trusted
    person's answer to that thread's cards arrived, while it is handled
    (begin_answer, #620). `requester`, when given, must be whose task the
    request is: an untrusted participant could otherwise drop
    someone else's request, which is a deny without the trusted-user gate
    deny_command has (#350 review). The caller passes None for a trusted user.
    Checked here, under the lock, with the rest of the match."""
    with _LOCK:
        k = canonical(key)
        req = _PENDING.get(k)
        if req is not None and channel is not None and (
                req.get("channel") != channel or req.get("thread_ts") is None
                or req.get("thread_ts") != thread_ts
                # The person, not the app marker (#748): their own typing may withdraw what
                # their app parked; the app's own turn is refused before it gets here.
                or (requester is not None and requester_of(req.get("requester"))[0] != requester)
                or _answered(req)):
            req = None
        if req is None:
            retval = None
        else:
            logging.info("approvals: withdrew [%s] in %s (%s): %s",
                         k, req.get("channel"), repr(redact.scrub(why)), repr(redact.scrub(req["command"])))
            del _PENDING[k]
            _save()
            retval = req
    return retval


def pop(key, channel):
    """Claim and consume a request in one step: acquire() then finish().

    Returns None for a request that is held by another surface (#105) exactly
    as for one that is absent -- callers that need to tell those apart ask
    status(). Kept as the composite because "take it and run it" is still the
    common shape for a caller that owns no card."""
    req = acquire(key, channel)
    if req is not None:
        finish(key)
        release(key)  # a no-op on the queue after finish(); ends the resolving mark
    retval = req
    return retval


def acquire(key, channel, by=None):
    """Take ownership of a request, or return None.

    `by` is who is resolving it (#519), recorded for the thread's next resume
    here, under the same lock as the claim: the surface publishes the result
    before it asks to resume, and a resume claimed by another card in that gap
    reads this result without its resolver being known otherwise. Only surfaces
    that resume pass it; a model-called approve or deny feeds the turn already
    running, which its own asker caps, and a record nothing consumes would cap
    an unrelated later round instead.

    The request MOVES out of _PENDING (#105): while a surface holds it, no
    other consumer can pop it, approve it by text, or evict it on overflow --
    they see "held", not "gone", and the log cannot end up with one surface
    saying the command ran while another says there was nothing to run. That
    was #103's hold made advisory; this is it made authoritative.

    The caller owes exactly one of finish() -- the request is consumed, on the
    same pop-before-execute rule as before -- or release(), which puts it back
    pending, the retryable direction. release() after finish() is a no-op, so
    a finally: release() around a body that finishes on success is correct.

    Logged here as the claim: this is now the moment a request leaves the
    queue, and the log's job is to record that exactly once (#94). Logged
    before the move for the reason the old pop() logged before its delete:
    scrub() is fail-closed, and failing here leaves the request parked."""
    with _LOCK:
        k = canonical(key)
        req = _PENDING.get(k)
        if req is None or req.get("channel") != channel or k in _INFLIGHT:
            retval = None
        else:
            logging.info("approvals: claimed [%s] in %s: %s", k, channel, repr(redact.scrub(req["command"])))
            del _PENDING[k]
            _INFLIGHT[k] = req
            _RESOLVING[k] = req
            _forget_deferred(req)
            if by:
                _CALLBACKS.add(k)
                rk = (channel, req.get("thread_ts"))
                _RESOLVERS.setdefault(rk, set()).add(by)
            _save()
            retval = req
    return retval


def finish(key):
    """Consume a held request for good. The counterpart of acquire(); called
    before the command runs, preserving the old pop-then-execute semantics."""
    with _LOCK:
        _INFLIGHT.pop(canonical(key), None)


def status(key, channel):
    """One locked snapshot of a request: ("held"|"pending"|"absent", req|None).

    Read in a single acquisition rather than peek() and then held(), so a
    surface can never render a state that never existed -- pending according to
    one call and not held according to the next, because a click landed in
    between. It can still go stale on the way to Slack; nothing about a live
    queue is instantaneously true. What it must not be is self-contradictory.

    "held" is asked first because a held request lives in _INFLIGHT, not
    _PENDING (#105), for the whole duration of the run. Unlike before, "held"
    now comes WITH the request, so a surface that must name the command -- a
    refused click during a run (#94) -- can. Channel-scoped throughout: an id
    is unique per boot (#109), so the scope is no longer what keeps two
    channels' requests apart -- it is the separate guarantee that an approval
    raised in one channel is answerable only there (#107).
    """
    with _LOCK:
        k = canonical(key)
        held = _INFLIGHT.get(k)
        if held is not None and held.get("channel") == channel:
            retval = ("held", held)
            return retval
        req = _PENDING.get(k)
        if req is not None and req.get("channel") != channel:
            req = None
        if req is not None:
            retval = ("pending", req)
        else:
            retval = ("absent", None)
    return retval


def release(key):
    """Put a held request back in the queue -- the surface could not or did
    not act on it. No-op on the queue after finish() and for a key never
    acquired, so a finally: release() is always safe; either way it ends the
    request's resolving mark (#356 review). `surfaced` is left as it was: the card
    that acquired it is still standing."""
    with _LOCK:
        k = canonical(key)
        was_held = _RESOLVING.pop(k, None) is not None
        _CALLBACKS.discard(k)
        req = _INFLIGHT.pop(k, None)
        if req is not None:
            _PENDING[k] = req
        if was_held:
            _save()


def peek(key, channel):
    """Read a parked request without claiming it. Channel-scoped like pop, for
    the same reason. A surface that has to *name* a command -- a refused click
    saying which command it did not run (#94) -- needs this; popping there would
    be the very bug the refusal exists to prevent."""
    with _LOCK:
        req = _PENDING.get(canonical(key))
        if req is None or req.get("channel") != channel:
            retval = None
        else:
            retval = req
    return retval


def ids(channel=None):
    """Outstanding request keys, optionally only this channel's. The keys as
    they are, which is also what every surface shows a human (#109) -- there is
    no second, shorter form of an id to render or to type."""
    with _LOCK:
        retval = [
            k for k, v in list(_PENDING.items())
            if channel is None or v.get("channel") == channel
        ]
    return retval
