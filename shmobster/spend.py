"""A daily dollar cap per channel, across model turns and image draws (#496).

`images.max_per_day` bounds how many images a channel asks for, not what it
spends, and model turns had no bound at all. A channel policy's
`max_usd_per_day` caps the two together:

    "max_usd_per_day": 15

**Reserve before, settle after.** Every paid call first reserves its worst case
against today's total and is refused when that would pass the cap, so no
request leaves that could overshoot it. When the call returns, the reservation
is settled to what the call reported costing. A model call reserves
`spend.model_call_reserve_usd` from shmobster-config.json; an image reserves its
model's `images.prices.<model>.worst_case_usd`, and is priced from LiteLLM's
price list when it returns.

**Unknown cost counts at the worst case, never 0** (cost.py). A call that
reports no price -- the codex subscription rung, a model missing from LiteLLM's
cost map -- settles at what it reserved. A call
whose worst case is not configured cannot be reserved, so a capped channel
refuses it rather than guess.

A call the vendor refused (a 4xx) is settled to 0: nothing was carried out. A
call that may have been carried out -- a timeout, a reset, a 5xx -- keeps its
reservation, for a model call as for an image (images._call).

One reservation covers the whole waterfall, and the Router may answer from a
fallback, so `model_call_reserve_usd` is the worst case over every rung, not
the primary's. A call that costs more than it reserved is settled to what it
cost, past the cap if it must be: the bound is only as good as that sizing.

**Subscription rungs by calls (#605).** A subscription rung (a `codex/` model)
has no per-call price, so under the dollar cap each of its calls counts the
full reserve. A channel's `max_subscription_calls_per_day` counts those calls
instead: with it set, a call answered by a subscription rung releases its
dollar reservation and takes one of the day's calls. Each call reserves in both
caps that have room, before it is known which rung answers, and goes only to
rungs whose cap had room: with the dollars spent it may still be answered by a
subscription rung, with the calls spent only by a priced one. It is refused
only when neither has room, and the refusal names the cap. Without the key,
nothing changes.

The day is local time, the boundary images._today() uses. The total is kept in
the state file, so a restart neither forgets the day's spending nor frees a
reservation a call in flight was holding.
"""
import datetime
import logging
import threading
import time

from . import config, state

_STATE_KEY = "spend"
# Subscription calls under their own key (#605), not in the dollar record: a
# process on an older version (a rollback, or the old process finishing its
# turns during a restart) rewrites that record as {date, usd} and would drop
# a count kept there (#671 review).
_CALLS_KEY = "spend_calls"
_NOTICE_EVERY = 3600
_NOTICE_LOCK = threading.Lock()
_NOTICED = {}             # channel -> when the cap was last announced there
_local = threading.local()


class CapReached(Exception):
    """A paid call this turn would pass the channel's daily cap. `calls` is the
    subscription call cap when that one is spent too (#605), else None; `cap`
    is the dollar cap, None when the channel has none."""

    def __init__(self, channel, cap, why=None, calls=None):
        spent = " and ".join(([f"${cap:.2f}"] if cap is not None else [])
                             + ([f"{calls} subscription calls"] if calls is not None else []))
        super().__init__(f"{channel}: daily cap reached ({spent})")
        self.channel = channel
        self.cap = cap
        self.why = why
        self.calls = calls


def cap(pol):
    """The channel's `max_usd_per_day`, or None when it has none."""
    v = pol.get("max_usd_per_day") if isinstance(pol, dict) else None
    retval = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None
    return retval


def call_cap(pol):
    """The channel's `max_subscription_calls_per_day` (#605), or None."""
    v = pol.get("max_subscription_calls_per_day") if isinstance(pol, dict) else None
    retval = v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
    return retval


def subscription(model):
    """Whether a waterfall model is a subscription rung: billed by plan, not
    per call. The codex rung is the one there is (#605)."""
    retval = str(model or "").startswith("codex/")
    return retval


def _today():
    return datetime.date.today().isoformat()


def _mine(totals, channel, field, day=None):
    """`channel`'s `field` (usd or calls) for `day` (today): 0 when its record
    is from another day. Each key resets the same way, at local midnight."""
    mine = (totals or {}).get(channel) or {}
    day = day or _today()
    retval = (mine.get(field, 0) or 0) if mine.get("date") == day else 0
    return retval


def spent(channel):
    """Today's total for `channel`: settled costs plus reservations still open."""
    retval = float(_mine(state.get(_STATE_KEY, {}), channel, "usd"))
    return retval


def reserve(channel, usd, limit):
    """Add `usd` to today's total unless that would pass `limit`. Returns a
    token for settle(), or None when refused."""
    got = {}

    def take(totals):
        totals = dict(totals or {})
        day = _today()
        used = float(_mine(totals, channel, "usd", day))
        if used + usd <= limit:
            totals[channel] = {"date": day, "usd": round(used + usd, 6)}
            got["day"] = day
        return totals

    _, ok = state.update(_STATE_KEY, take, {})
    # The day the locked update wrote, not a second read: across midnight the
    # two differ, and the token would settle against the wrong day (#671 review).
    retval = (channel, got["day"], usd) if ok and got.get("day") else None
    return retval


def settle(token, actual):
    """Replace a reservation with what the call cost; None means unpriced, which
    keeps the reservation. A reservation from a day that has ended is left in
    that day: the call was made then."""
    if token is None:
        return
    channel, day, reserved = token
    if actual is None:
        return
    delta = float(actual) - reserved
    if not delta:
        return

    def adjust(totals):
        totals = dict(totals or {})
        if ((totals.get(channel) or {}).get("date")) == day:
            used = float(_mine(totals, channel, "usd", day))
            totals[channel] = {"date": day, "usd": round(max(0.0, used + delta), 6)}
        return totals

    _, ok = state.update(_STATE_KEY, adjust, {})
    if not ok:
        logging.warning("spend: could not settle a reservation in %s (state lock)", channel)


# ------------------------------------------------------------------ model calls

def _count_call(channel, limit):
    """Take one of today's subscription calls unless `limit` is reached.
    Returns a token for _uncount_call(), or None when refused."""
    got = {}

    def take(totals):
        totals = dict(totals or {})
        day = _today()
        used = int(_mine(totals, channel, "calls", day))
        if used < limit:
            totals[channel] = {"date": day, "calls": used + 1}
            got["day"] = day
        return totals

    _, ok = state.update(_CALLS_KEY, take, {})
    retval = (channel, got["day"]) if ok and got.get("day") else None
    return retval


class CallsFull(Exception):
    """No subscription call left today for a dial that has not been sent."""


def _gate_call(channel, limit):
    """Take one of today's subscription calls for a dial about to go out: a
    repeat or second subscription dial in one request, or a first dial whose
    reservation is from a day that has ended (#671 review). Returns the token
    of the count written; raises CallsFull when today's are used; returns None
    when the state file could not be written, so the dial goes out uncounted
    rather than a lock hiccup failing the turn."""
    got = {}

    def take(totals):
        totals = dict(totals or {})
        day = _today()
        used = int(_mine(totals, channel, "calls", day))
        got["full"] = used >= limit
        if not got["full"]:
            totals[channel] = {"date": day, "calls": used + 1}
            got["day"] = day
        return totals

    _, ok = state.update(_CALLS_KEY, take, {})
    # A full count read under the lock stands even if the no-op write failed.
    if got.get("full"):
        raise CallsFull(channel)
    if not (ok and got.get("day")):
        logging.warning("spend: could not count a subscription call in %s (state lock)", channel)
        return None
    retval = (channel, got["day"])
    return retval


def _uncount_call(token, n=1):
    """Give back `n` calls counted under `token`, on the day they were taken.
    Returns whether the state file was written."""
    if token is None or n <= 0:
        return True
    channel, day = token

    def give(totals):
        totals = dict(totals or {})
        if ((totals.get(channel) or {}).get("date")) == day:
            used = int(_mine(totals, channel, "calls", day))
            totals[channel] = {"date": day, "calls": max(0, used - n)}
        return totals

    _, ok = state.update(_CALLS_KEY, give, {})
    if not ok:
        logging.warning("spend: could not give back a subscription call in %s (state lock)", channel)
    return bool(ok)


def begin(channel, pol):
    """The turn on this thread spends for `channel` under `pol`'s caps. Called
    again after a policy change mid-turn."""
    _local.channel = channel
    _local.cap = cap(pol) if channel else None
    _local.calls = call_cap(pol) if channel else None


def context():
    """This thread's spending context (channel, dollar cap, call cap), for work
    it hands to another thread that must be counted there (#553)."""
    retval = (getattr(_local, "channel", None), getattr(_local, "cap", None), getattr(_local, "calls", None))
    return retval


def charge(channel, usd):
    """Add a call already made to `channel`'s total for today, with no cap
    check: a re-check of a parked rung (#553) is counted, never gated, so it
    cannot take the room a turn needs. Returns True on a successful write."""
    def add(totals):
        totals = dict(totals or {})
        day = _today()
        used = float(_mine(totals, channel, "usd", day))
        totals[channel] = {"date": day, "usd": round(used + float(usd), 6)}
        return totals
    _, ok = state.update(_STATE_KEY, add, {})
    return ok


def end():
    _local.channel = None
    _local.cap = None
    _local.calls = None


class Hold:
    """One model call's reservations, and which rungs it may go to (#605).
    `usd` and `call` are the dollar and subscription-call reservations, each
    None when not taken. With a call cap (`metered`), a subscription rung may
    answer only when a call was taken, and any other rung only when the
    dollars were; without one, every rung is metered in dollars, as before."""

    def __init__(self, channel, usd, call, metered, priced, limit=None, why=None, calls=None):
        self.channel = channel
        self.usd = usd
        self.call = call
        self.metered = metered
        self.priced = priced
        self.limit = limit
        self.why = why
        self.calls = calls

    def refusal(self):
        """The CapReached for a call no live rung could take: the cap that was
        spent is the one the remaining rungs needed."""
        retval = (CapReached(self.channel, None, calls=self.calls) if self.priced
                  else CapReached(self.channel, self.limit, self.why))
        return retval

    def allows(self, model):
        """Whether this call may go to the rung serving `model`."""
        retval = (self.call is not None) if (self.metered and subscription(model)) else self.priced
        return retval


def before_call():
    """Reserve one model call for the turn on this thread. Returns a Hold for
    after_call(), None when the turn is uncapped; raises CapReached when no
    rung has room."""
    channel = getattr(_local, "channel", None)
    limit, calls = getattr(_local, "cap", None), getattr(_local, "calls", None)
    if not channel or (limit is None and calls is None):
        return None
    usd, why = None, None
    if limit is not None:
        per = config.SPEND.get("model_call_reserve_usd")
        if not isinstance(per, (int, float)) or isinstance(per, bool) or per <= 0:
            why = ("spend.model_call_reserve_usd is not set, so a model call cannot be "
                   "reserved against the cap")
        else:
            usd = reserve(channel, float(per), limit)
    priced = limit is None or usd is not None
    call = _count_call(channel, calls) if calls is not None else None
    if not priced and call is None:
        raise CapReached(channel, limit, why, calls=calls)
    retval = Hold(channel, usd, call, calls is not None, priced, limit, why, calls)
    return retval


# ---------------------------------------------------------- what was dialled

def attempts_begin(hold=None):
    """Start this thread's log of the rungs one model request dials (#671
    review). Settlement reads it, not the rung order: a rung the Router skipped
    in cooldown was never sent, and one that answered 4xx carried nothing out."""
    _local.attempts = []
    _local.hold = hold


def attempts_end():
    """Drop this thread's dial log and hold once the request is settled, so
    nothing outside a request is counted against it."""
    _local.attempts = None
    _local.hold = None


def attempt(subscription_rung, call_id=None):
    """Note one dial, as it is sent. Returns its record; `ran` stays True (it
    may have been carried out) unless the caller learns it was refused.

    In a channel that counts subscription calls, every subscription dial holds
    one of today's calls before it goes out: the first uses the call
    before_call() reserved, and any other takes a fresh one under the cap
    (#671 review). Raises CallsFull, and notes nothing, when there is none:
    the caller must not send it."""
    rec = {"sub": bool(subscription_rung), "ran": True, "charge": None, "id": call_id}
    log = getattr(_local, "attempts", None)
    if log is not None:
        hold = getattr(_local, "hold", None)
        if rec["sub"] and hold is not None and hold.metered:
            # The first is the reserved call; a repeat is counted now, on the
            # day it is sent. `charge` is the count written, so a refund goes
            # back to that day and an unwritten one is never refunded.
            first = not any(a["sub"] for a in log)
            fresh = hold.call is not None and hold.call[1] == _today()
            rec["charge"] = hold.call if first and fresh else _gate_call(hold.channel, hold.calls)
        log.append(rec)
    return rec


def refuse_dial(rec):
    """A subscription dial the vendor refused (4xx): nothing ran, so its call
    goes back now, before the next dial is gated, not at settlement (#671
    review). The charge is cleared so settlement cannot give it back again."""
    rec["ran"] = False
    if _uncount_call(rec.get("charge")):
        rec["charge"] = None    # else settlement tries again (#671 review)


def attempts():
    retval = list(getattr(_local, "attempts", None) or [])
    return retval


def refused_priced(refused, call_id):
    """Mark the priced dial litellm sent as `call_id` refused: its failure
    callback, which runs in the requesting thread right after that dial fails
    and before any fallback is sent (checked on litellm 1.113.3). A failure
    with no matching dial -- a rung that failed before it was sent -- marks
    nothing (#671 review)."""
    log = getattr(_local, "attempts", None)
    if not (log and refused and call_id):
        return
    for a in log:
        if not a["sub"] and a.get("id") == call_id:
            a["ran"] = False


def release(hold):
    """Give back everything `hold` reserved: the call was never sent."""
    if hold is None:
        return
    settle(hold.usd, 0.0)
    _uncount_call(hold.call)


def after_call(hold, cost=None, answered=True):
    """Settle `hold` from this request's attempt log. `answered`: the last dial
    answered at `cost` (None: unpriced); else the whole request failed.

    Without a call cap, as before: an answer settles to its cost (a failed
    request is the caller's, which releases on a refusal as it always did).
    With one, each kind keeps its hold when a dial of that kind may have run:
    a subscription dial keeps the call, a priced one the dollars -- at the
    answer's cost when a priced rung answered, else at the reserve."""
    if hold is None:
        return
    log = attempts()
    last_sub = bool(log) and log[-1]["sub"]
    if not hold.metered:
        if answered:
            settle(hold.usd, cost)
        return
    priced_ran = any(not a["sub"] and a["ran"] for a in log)
    if answered and not last_sub:
        settle(hold.usd, cost)
    else:
        settle(hold.usd, None if priced_ran else 0.0)
    # Each subscription dial that was charged (the first is the reservation,
    # the rest were counted as they were sent) is given back only when it was
    # refused; a dial whose count was never written is not refunded (#671
    # review). The reservation goes back when no subscription dial was made.
    if not any(a["sub"] for a in log):
        _uncount_call(hold.call)
    for a in log:
        if a["sub"] and not a["ran"]:
            _uncount_call(a["charge"])


# ------------------------------------------------------------------ the notice

def _reset_at():
    now = datetime.datetime.now().astimezone()
    retval = f"midnight {now.tzname() or 'local time'}"
    return retval


def line(exc):
    """What a refused turn says."""
    if exc.calls is not None and exc.why:
        retval = (f"This conversation has reached its daily limit of {exc.calls} subscription "
                  f"model calls, and I can't meter other calls against its daily spending cap of "
                  f"${exc.cap:.2f}: {exc.why}. An operator has to set it.")
    elif exc.calls is not None:
        spent = (f"its daily spending cap of ${exc.cap:.2f} and its daily limit of "
                 f"{exc.calls} subscription model calls" if exc.cap is not None
                 else f"its daily limit of {exc.calls} subscription model calls")
        retval = (f"This conversation has reached {spent}, so I'm not answering until it "
                  f"resets at {_reset_at()}.")
    elif exc.why:
        retval = (f"This conversation has a daily spending cap of ${exc.cap:.2f}, and I can't "
                  f"meter this: {exc.why}. An operator has to set it.")
    else:
        retval = (f"This conversation has reached its daily spending cap of ${exc.cap:.2f}, so "
                  f"I'm not answering or drawing until it resets at {_reset_at()}.")
    return retval


def notice(exc):
    """line(exc) when it has not been said in this channel within the hour,
    else None: a busy channel past its cap hears it once an hour, not per message."""
    now = time.time()
    with _NOTICE_LOCK:
        due = now - _NOTICED.get(exc.channel, 0) >= _NOTICE_EVERY
        if due:
            _NOTICED[exc.channel] = now
    retval = line(exc) if due else None
    return retval
