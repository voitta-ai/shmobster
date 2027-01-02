"""A question card in a summit, answered from its other members as a poll (#781 d).

A set of questions (`questions`) is put to one person on Slack cards. When the
card's channel is in a summit and that person is also in another member, a poll
of the question on show goes there, and the person's vote answers it as a press
on the card would: the card moves on, and the next question's poll follows.
After the last question, one more poll asks to send the answers or start over;
Send is the card's Confirm. Changing one answer, answering in one's own words,
and a question that takes several answers stay on the card: a vote arrives with
each tick, so the first one would end such a question.

**Only the asked person's vote counts**, the way only their press does: the
vote's sender must be the same `persons` id as the Slack user the set is for.
A poll is a post, so it goes out only while the summit is not stopped, into a
member that is still in it, and a vote is taken under the same conditions.

This module keeps which poll is which and knows nothing about Slack or the
gateway: transports register how to post and end a poll and who is in a
conversation, and the Slack ingest registers how a vote becomes a press."""
import logging
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

from . import identity, questions, redact, state, summits

# [{"set", "channel", "member", "at", "key", "poll", "over"}]: one row for each showing of a
# step in a member. `key` makes its post idempotent, `poll` is its message id once it is
# out, False when it was refused for good, and `over` a poll that is done but not yet ended.
_KEY = "summit_polls"
_MAX = 200
_POLLERS = {}               # medium -> fn(member, text, question, options, key): the poll's id, None, or False
_ENDERS = {}                # medium -> fn(member, poll id): True when there is nothing left to end
_PRESENT = {}               # medium -> fn(member, person id): whether that person is in it
_ANSWER = []                # [fn(set_id, channel, at, choice)]: the vote, as a press on the card
_LOCK = threading.Lock()    # one reconciliation at a time, so a poll is never posted twice
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="summit-polls")

SEND, AGAIN = "send", "again"
_LAST = ["Send these answers", "Start over"]
# What Signal takes, in UTF-16 units: signal-cli refuses a longer one, and the apps drop it.
MAX_QUESTION, MAX_OPTION = 200, 100


def set_poller(medium, fn):
    """How a transport posts a poll: `fn(member, text, question, options, key)` posts
    `text`, when there is one, and then a poll that takes one answer. It returns the
    poll's id; None when it may go out later; False when it was refused for good.
    The same `key` never posts twice."""
    _POLLERS[medium] = fn


def set_ender(medium, fn):
    _ENDERS[medium] = fn


def set_present(medium, fn):
    _PRESENT[medium] = fn


def set_answer(fn):
    """How a vote becomes a press: `fn(set_id, channel, at, choice)`, where `choice` is
    an option's index, or SEND or AGAIN at the last step."""
    _ANSWER[:] = [fn]


def _rows():
    retval = [r for r in state.get(_KEY) or [] if isinstance(r, dict)]
    return retval


def _person(s, others):
    """The `persons` id of the Slack user the set is for; None when there is none, or
    when two of them claim that Slack address."""
    found = [pid for pid, where in summits.people([s["channel"], *others]).items()
             if s["person"] in (where.get("slack") or [])]
    retval = found[0] if len(found) == 1 else None
    return retval


def _units(text):
    retval = len(text.encode("utf-16-le", "surrogatepass")) // 2
    return retval


def _plain(text):
    """A poll's words are not this agent's: scrubbed, and no @ addresses anyone."""
    retval = redact.scrub(text).replace("@", "@\u2060")
    return retval


def _fit(text, limit):
    """`text`, cut to at most `limit` UTF-16 units."""
    if _units(text) <= limit:
        return text
    while _units(text) > limit - 1:
        text = text[:-1]
    retval = text.rstrip() + "\u2026"
    return retval


def _poll_of(s, pid):
    """(text, question, options) of the step on show, or None when it cannot be a poll.
    `text` goes before the poll and holds what the poll has no room for, or is None."""
    at = s["at"]
    head = f"{identity.MIRRORED} from {summits._label(s['channel'])}, for {pid}: "
    title = f" ({s['title']})" if s.get("title") else ""
    if at >= len(s["items"]):
        text = f"{head}the answers so far{title}\n\n{questions.as_text(s)}"
        retval = (_plain(text), _fit(_plain(head + "send the answers above?"), MAX_QUESTION), list(_LAST))
        return retval
    item = s["items"][at]
    options = item["options"]
    if item.get("multi") or len(options) < 2:       # a poll needs two options
        return None
    step = f"question {at + 1} of {len(s['items'])}"
    question = _plain(f"{head}{step}{title}: {item['question']}")
    labels = [_plain(f"{questions.letter(i)}. {o['label']}") for i, o in enumerate(options)]
    text = None
    if (_units(question) > MAX_QUESTION or any(_units(x) > MAX_OPTION for x in labels)
            or any(o.get("description") for o in options)):
        rows = [f"{questions.letter(i)}. {o['label']}" + (f"\n    {o['description']}" if o.get("description") else "")
                for i, o in enumerate(options)]
        text = _plain(f"{head}{step}{title}: {item['question']}\n\n" + "\n".join(rows))
        question = _plain(f"{head}{step}, written above")
    retval = (text, _fit(question, MAX_QUESTION), [_fit(x, MAX_OPTION) for x in labels])
    return retval


def _on_show(row, s):
    """Whether the row's poll is of the step that the set's card shows now."""
    retval = s is not None and not s.get("waiting") and row["at"] == s["at"] and not row.get("over")
    return retval


def follow(set_id, channel):
    """Make the polls of one set match its card: end each one whose step is done or
    whose set is gone, and post the step on show where the person is and none is up."""
    with _LOCK:
        rows, s = _rows(), questions.get(set_id, channel)
        name, others = summits._members(channel)
        kept = []
        for row in rows:
            if row["set"] != set_id or (_on_show(row, s) and row["member"] in others):
                kept.append(row)
            elif row["poll"] and not _end(row):
                kept.append({**row, "over": True})
        if kept != rows:
            state.put(_KEY, kept[-_MAX:])
        if s is not None and s.get("card_ts") and not s.get("waiting") and others:
            _post(s, name, others, kept)


def _end(row):
    """End a poll. Whether that is settled; if not, the next look tries again."""
    try:
        retval = bool(_ENDERS[summits._medium(row["member"])](row["member"], row["poll"]))
    except Exception as exc:  # noqa: BLE001 -- an old poll left open takes no vote: its step is done
        logging.warning("summit: could not end a poll in %s: %s", row["member"], type(exc).__name__)
        retval = False
    return retval


def _post(s, name, others, rows):
    """Post the step on show in every member where its poll is missing. Under _LOCK."""
    step = {r["member"]: r for r in rows if r["set"] == s["id"] and not r.get("over")}
    want = [c for c in others if summits._medium(c) in _POLLERS and (c not in step or step[c]["poll"] is None)]
    pid = _person(s, others) if want else None
    poll = _poll_of(s, pid) if pid else None
    if poll is None:
        return
    for c in want:
        try:
            if not _PRESENT[summits._medium(c)](c, pid):
                continue
            # Right before each post: a member may have opened or left while the one before was slow.
            now, members = summits._members(s["channel"])
            why = ("the summit changed" if now != name or c not in members
                   else summits._stopped([s["channel"], *members]))
            if why:
                logging.warning("summit %s: no poll for [%s]: %s", name, s["id"], why)
                return
            row = step.get(c)
            if row is None:
                row = {"set": s["id"], "channel": s["channel"], "member": c, "at": s["at"],
                       "key": f"poll:{s['id']}:{secrets.token_hex(4)}", "poll": None}
                rows.append(row)
                # Saved first: a post whose answer never came back is repeated with the same key.
                if not state.put(_KEY, rows[-_MAX:]):
                    rows.remove(row)
                    return
            row["poll"] = _POLLERS[summits._medium(c)](c, *poll, row["key"])
            state.put(_KEY, rows[-_MAX:])
            if row["poll"]:
                logging.info("summit %s: a poll for [%s], step %d, in %s", name, s["id"], s["at"] + 1, c)
        except Exception:  # noqa: BLE001 -- one member's failure must not cost the others
            logging.exception("summit %s: could not post a poll for [%s] in %s", name, s["id"], c)


def _followed(set_id, channel):
    try:
        follow(set_id, channel)
    except Exception:  # noqa: BLE001 -- the next look tries again
        logging.exception("summit: could not follow the card of [%s]", set_id)


def follow_soon(set_id, channel):
    """follow(), after whatever the caller is doing: it checks and posts to other
    conversations, and a press or a turn does not wait for that."""
    if summits._members(channel)[1] or any(r["set"] == set_id for r in _rows()):
        _pool.submit(_followed, set_id, channel)


def follow_all():
    """follow() for every open set, and the end of every poll whose set is gone."""
    sets = {r["set"]: r["channel"] for r in _rows()}
    for channel in questions.channels():
        if summits._members(channel)[1]:
            sets.update({s["id"]: channel for s in questions.shown(channel)})
    for set_id, channel in sets.items():
        _followed(set_id, channel)


def voted(member, poll_id, pid, options):
    """A vote on `poll_id` in `member` by the person `pid`. Whether it was handed on as
    an answer. Nobody else's vote is, nor one on a step that is done."""
    with _LOCK:             # a vote can come before the post that made its poll is on record
        row = next((r for r in _rows() if r["poll"] == poll_id and r["member"] == member), None) if poll_id else None
    if row is None or not pid or not _ANSWER:
        return False
    s = questions.get(row["set"], row["channel"])
    _, others = summits._members(row["channel"])
    if not _on_show(row, s) or member not in others or _person(s, others) != pid:
        logging.info("summit: a vote in %s answers nothing: not the asked person's, or its step is done", member)
        return False
    last = row["at"] >= len(s["items"])
    count = len(_LAST) if last else len(s["items"][row["at"]]["options"])
    if len(options) != 1 or type(options[0]) is not int or not 0 <= options[0] < count:
        return False        # a vote taken back, or not one of this poll's
    why = summits._stopped([row["channel"], *others])
    if why:
        logging.warning("summit: a vote in %s is not taken: %s", member, why)
        return False
    _ANSWER[0](s["id"], row["channel"], row["at"], (SEND, AGAIN)[options[0]] if last else options[0])
    return True
