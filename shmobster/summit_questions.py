"""A question card in a summit, answered from its other members as a poll (#781 d).

A set of questions (`questions`) is put to one person on Slack cards. When the
card's channel is in a summit and that person is also in another member, a poll
of the question on show goes there, and the person's vote answers it as a press
on the card would: the card moves on, and the next question's poll follows.
After the last question, one more poll asks to send the answers or start over;
Send is the card's Confirm. Changing one answer, and answering in one's own
words, stay on the card.

**Only the asked person's vote counts**, the way only their press does: the
vote's sender must be the same `persons` id as the Slack user the set is for.
A poll is a post, so it goes out only while the summit is not stopped, into a
member that is still in it.

This module keeps which poll is which and knows nothing about Slack or the
gateway: transports register how to post and end a poll and who is in a
conversation, and the Slack ingest registers how a vote becomes a press."""
import logging
import threading

from . import identity, questions, redact, state, summits

_KEY = "summit_polls"       # poll message id -> {"set", "channel", "member", "at"}
_MAX = 200
_POLLERS = {}               # medium -> fn(member, question, options, multiple): the poll's message id
_ENDERS = {}                # medium -> fn(member, poll id)
_PRESENT = {}               # medium -> fn(member, person id): whether that person is in it
_ANSWER = []                # [fn(set_id, channel, at, picked, final)]: the vote, as a press on the card
_LOCK = threading.Lock()    # one reconciliation at a time, so a poll is never posted twice

SEND, AGAIN = "Send these answers", "Start over"


def set_poller(medium, fn):
    _POLLERS[medium] = fn


def set_ender(medium, fn):
    _ENDERS[medium] = fn


def set_present(medium, fn):
    _PRESENT[medium] = fn


def set_answer(fn):
    _ANSWER[:] = [fn]


def _person(s):
    """The `persons` id of the Slack user the set is for, or None."""
    for pid, where in (summits.people([s["channel"]]) or {}).items():
        if s["person"] in (where.get("slack") or []):
            return pid
    return None


def _poll_of(s, at, where):
    """(question, options, multiple) of the set's step `at`: a question, or the last step."""
    if at >= len(s["items"]):
        return (f"{identity.MIRRORED} from {where}: send these answers?\n{questions.as_text(s)}",
                [SEND, AGAIN], False)
    item = s["items"][at]
    title = f" ({s['title']})" if s.get("title") else ""
    text = f"{identity.MIRRORED} from {where}: question {at + 1} of {len(s['items'])}{title}: {item['question']}"
    retval = (text, [o["label"] for o in item.get("options") or []], bool(item.get("multiSelect")))
    return retval


def _clean(text):
    """A poll's words are not this agent's: scrubbed, and no @ addresses anyone."""
    retval = redact.scrub(text).replace("@", "@\u2060")
    return retval


def follow(set_id, channel):
    """Make the polls of one set match its card: end each one whose step is done or
    whose set is gone, and post the step on show where the person is and none is up."""
    with _LOCK:
        polls = dict(state.get(_KEY) or {})
        mine = {pid: p for pid, p in polls.items() if p.get("set") == set_id}
        s = questions.get(set_id, channel)
        for poll_id, p in mine.items():
            if s is None or p["at"] != s["at"] or s.get("waiting"):
                _end(p["member"], poll_id)
                polls.pop(poll_id, None)
        if s is not None and not s.get("waiting"):
            _post(s, polls)
        state.put(_KEY, dict(list(polls.items())[-_MAX:]))


def _end(member, poll_id):
    try:
        _ENDERS[summits._medium(member)](member, poll_id)
    except Exception:  # noqa: BLE001 -- an old poll left open takes no vote: its step is done
        logging.warning("summit: could not end poll %s in %s", poll_id, member, exc_info=True)


def _post(s, polls):
    name, others = summits._members(s["channel"])
    up = {p["member"] for p in polls.values() if p.get("set") == s["id"]}
    want = [c for c in others if c not in up and summits._medium(c) in _POLLERS]
    if not want:
        return
    pid = _person(s)
    if pid is None:
        return
    why = summits._stopped([s["channel"]] + others)
    if why:
        logging.warning("summit %s: no poll for [%s]: %s", name, s["id"], why)
        return
    question, options, multiple = _poll_of(s, s["at"], summits._label(s["channel"]))
    if len(options) < 2:
        return                      # a poll needs two options: this one is answered on the card
    for c in want:
        try:
            if not _PRESENT[summits._medium(c)](c, pid):
                continue
            # Checked again right before each post: a member may have opened meanwhile.
            now, members = summits._members(s["channel"])
            if now != name or c not in members or summits._stopped([s["channel"]] + members):
                return
            poll_id = _POLLERS[summits._medium(c)](c, _clean(question), [_clean(o) for o in options], multiple)
            if poll_id:
                polls[poll_id] = {"set": s["id"], "channel": s["channel"], "member": c, "at": s["at"]}
                logging.info("summit %s: poll for [%s] step %d in %s", name, s["id"], s["at"] + 1, c)
        except Exception:  # noqa: BLE001 -- one member's failure must not cost the others
            logging.exception("summit %s: could not post a poll for [%s] in %s", name, s["id"], c)


def follow_all():
    """follow() for every open set, and the end of every poll whose set is gone."""
    sets = {p["set"]: p["channel"] for p in (state.get(_KEY) or {}).values()}
    for channel in questions.channels():
        if summits._members(channel)[1]:
            for s in questions.asked_from(channel):
                sets[s["id"]] = s["channel"]
    for set_id, channel in sets.items():
        try:
            follow(set_id, channel)
        except Exception:  # noqa: BLE001 -- the next look tries again
            logging.exception("summit: could not follow the polls of [%s]", set_id)


def voted(member, poll_id, person_id, options):
    """A vote on poll `poll_id` in `member` by `person_id`. True when it answered a step."""
    p = (state.get(_KEY) or {}).get(poll_id)
    if not p or p.get("member") != member or not _ANSWER:
        return False
    s = questions.get(p["set"], p["channel"])
    if s is None or s["at"] != p["at"] or _person(s) != person_id or not person_id:
        logging.info("summit: a vote on poll %s in %s answers nothing", poll_id, member)
        return False
    picked = sorted({i for i in options if isinstance(i, int)})
    if not picked:
        return False
    final = p["at"] >= len(s["items"])
    if final and picked != [0] and picked != [1]:
        return False
    _ANSWER[0](s["id"], s["channel"], p["at"], picked, final)
    follow(s["id"], s["channel"])
    return True
