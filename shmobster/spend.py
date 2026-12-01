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
_NOTICE_EVERY = 3600
_NOTICE_LOCK = threading.Lock()
_NOTICED = {}             # channel -> when the cap was last announced there
_local = threading.local()


class CapReached(Exception):
    """A paid call this turn would pass the channel's daily cap."""

    def __init__(self, channel, cap, why=None):
        super().__init__(f"{channel}: daily spending cap ${cap:.2f} reached")
        self.channel = channel
        self.cap = cap
        self.why = why


def cap(pol):
    """The channel's `max_usd_per_day`, or None when it has none."""
    v = pol.get("max_usd_per_day") if isinstance(pol, dict) else None
    retval = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None
    return retval


def _today():
    return datetime.date.today().isoformat()


def spent(channel):
    """Today's total for `channel`: settled costs plus reservations still open."""
    mine = (state.get(_STATE_KEY, {}) or {}).get(channel) or {}
    retval = float(mine.get("usd", 0.0)) if mine.get("date") == _today() else 0.0
    return retval


def reserve(channel, usd, limit):
    """Add `usd` to today's total unless that would pass `limit`. Returns a
    token for settle(), or None when refused."""
    got = {}

    def take(totals):
        totals = dict(totals or {})
        mine = totals.get(channel) or {}
        used = float(mine.get("usd", 0.0)) if mine.get("date") == _today() else 0.0
        if used + usd <= limit:
            totals[channel] = {"date": _today(), "usd": round(used + usd, 6)}
            got["ok"] = True
        return totals

    _, ok = state.update(_STATE_KEY, take, {})
    retval = (channel, _today(), usd) if ok and got.get("ok") else None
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
        mine = totals.get(channel) or {}
        if mine.get("date") == day:
            totals[channel] = {"date": day, "usd": round(max(0.0, float(mine.get("usd", 0.0)) + delta), 6)}
        return totals

    _, ok = state.update(_STATE_KEY, adjust, {})
    if not ok:
        logging.warning("spend: could not settle a reservation in %s (state lock)", channel)


# ------------------------------------------------------------------ model calls

def begin(channel, pol):
    """The turn on this thread spends for `channel` under `pol`'s cap. Called
    again after a policy change mid-turn."""
    _local.channel = channel
    _local.cap = cap(pol) if channel else None


def end():
    _local.channel = None
    _local.cap = None


def before_call():
    """Reserve one model call for the turn on this thread. Returns a token for
    after_call(), None when the turn is uncapped; raises CapReached."""
    channel, limit = getattr(_local, "channel", None), getattr(_local, "cap", None)
    if not channel or limit is None:
        return None
    per = config.SPEND.get("model_call_reserve_usd")
    if not isinstance(per, (int, float)) or isinstance(per, bool) or per <= 0:
        raise CapReached(channel, limit, "spend.model_call_reserve_usd is not set, so a model call "
                                         "cannot be reserved against the cap")
    token = reserve(channel, float(per), limit)
    if token is None:
        raise CapReached(channel, limit)
    return token


def after_call(token, cost):
    settle(token, cost)


# ------------------------------------------------------------------ the notice

def _reset_at():
    now = datetime.datetime.now().astimezone()
    retval = f"midnight {now.tzname() or 'local time'}"
    return retval


def line(exc):
    """What a refused turn says."""
    if exc.why:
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
