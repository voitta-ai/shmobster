"""Ask again, after a restart, for the approvals that were still open (#589).

The queue dies with its process; the copy in the state file says what was open
(approvals._save). take_over() reads it once, at boot, before any ingest can
park or answer anything. It judges each request under the policy in force now,
as run_shell or an MCP park would, and does one of two things:

- parks it again under an id of this boot. Its card names the card it replaces,
  and wants a new answer: nothing given to the old card carries over. A command
  the policy has since come to allow is still only asked about, because the turn
  that wanted it is over and nobody expects it to run now.
- owes its thread a line that says why it cannot be asked again.

deliver() gets both out. It knows no platform: the ingest says which
conversations are its own, posts a thread's cards the way its turns do, and
says a line. One that never calls it still has its requests judged and parked,
but their cards wait for the next turn in the thread, and its lines are never
said."""
import logging
import threading
import time

from . import approvals, config, grant, mcp, policy as policy_mod, redact, tools

# Seconds before each pass over what is still unsaid, some 8 hours in all. The
# later ones are for a platform that is down, or a channel whose privacy cannot
# be read. A card that failed to post has its own retry (approvals.unsurface);
# when that gives up, or the platform rejects the card, the ingest calls
# approvals.owe() with CARD_FAILED.
_PASSES = (0, 30, 120) + (600,) * 47
CARD_FAILED = "its new card could not be posted"
# How many times one request is asked again. A process that keeps dying after it
# came up would otherwise put a new card in the thread on every start.
_AGAIN_MAX = 3


def _seen(row):
    """The card a person last saw for this request: its own, or, when it was
    itself re-issued and never went up, the one it was to replace. Restarts
    come in chains, and the next card must name one that somebody has seen.
    `again` counts the re-issued cards that did go up."""
    old = row.get("replaces")
    if old and not row.get("posted"):
        retval = old
    else:
        retval = {**{k: row.get(k) for k in ("id", "card_ts", "full_link", "reason", "refused")},
                  "again": old.get("again", 0) + 1 if old else 0}
    return retval


def _too_old(parked_at):
    """Why a request parked at that time is not asked again any more, or None."""
    age, limit = time.time() - parked_at, config.APPROVAL_REISSUE_MAX_AGE_SEC
    retval = None
    if age > limit:
        retval = f"it is {approvals.parked_for(age)} old, past the {limit / 3600:g}h limit for asking again"
    return retval


def _gone(row):
    """Why a saved request cannot be asked again whatever the policy says, or
    None."""
    if not row.get("card_tried") and not row.get("replaces"):
        retval = "the turn that asked for it was cut off before its card was up"
    elif (row.get("payload") or {}).get("kind") == "plan":
        retval = ("a plan card is about a session's last reply, and I no longer have it, so the session "
                  "has to send its plan again")
    elif not row["exact"]:
        retval = "its text held a credential, and I do not write those to disk"
    elif _seen(row)["again"] >= _AGAIN_MAX:
        retval = f"I asked again {_AGAIN_MAX} times, and restarted each time before it was answered"
    else:
        retval = _too_old(row["parked_at"])
    return retval


def _judge(row):
    """(ok, why, refused): whether the policy in force now leaves this request
    for a human to decide, and the reason its new card gives."""
    channel, requester = row["channel"], approvals.requester_of(row.get("requester"))[0]
    policy = policy_mod.resolve(channel, requester)
    if (row.get("payload") or {}).get("kind") == "mcp":
        ok, why = mcp.recheck(row["payload"], policy)
        retval = (ok, why, False)
        return retval
    # The scope check first: it is what an approved command meets when it runs,
    # so a card for one it refuses would ask for an answer that changes nothing.
    ok, why = policy_mod.check(row["command"], policy)
    if not ok:
        retval = (False, f"this channel's policy refuses it now ({why})", False)
        return retval
    # One the sandbox can never run here (#522): no new card, an operator runs it.
    blocked = grant.operator_only(row["command"])
    if blocked:
        retval = (False, f"an operator runs it on the host: {blocked}", False)
        return retval
    granted, why, refused, _effect, _rebuilt = tools.judge(row["command"], policy, channel, requester,
                                                           row.get("thread_ts"))
    if granted:
        why = f"the policy would now run it without asking: {why}"
    retval = (True, why, refused)
    return retval


def take_over():
    """Judge what the last process left open, and park it again or owe it a
    line. Once, at boot. Never raises: a saved queue that cannot be read or
    judged must not keep the agent down."""
    try:
        rows, lines = approvals.saved()
        requests = []
        for row in rows:
            try:
                gone = "it was being answered" if row["held"] else _gone(row)
                ok, why, refused = (False, gone, False) if gone else _judge(row)
            except Exception:  # noqa: BLE001 -- unsure is a line, never a card
                logging.exception("reissue: could not judge [%s]", row["id"])
                ok, why = False, "I could not check it against the policy in force now"
            why = redact.scrub(why)      # it can quote the command, and a line is saved until it is out
            if ok:
                requests.append({
                    **{k: row.get(k) for k in ("command", "channel", "thread_ts", "requester", "payload",
                                               "parked_at", "anchor", "resolvers")},
                    "reason": why, "refused": refused, "replaces": _seen(row)})
            else:
                logging.info("reissue: not asking again for [%s] in %s: %s", row["id"], row["channel"], repr(why))
                lines.append({**row, **_seen(row), "why": why})
        if approvals.restore(requests, lines) and rows:
            logging.info("reissue: %d request(s) were open at the last stop: %d asked again, %d owed a line",
                         len(rows), len(requests), len(rows) - len(requests))
    except Exception:  # noqa: BLE001 -- see above
        logging.exception("reissue: could not take over the last process's approval requests")


_EXCERPT = 500


def excerpt(row):
    """Enough of a request's command to know it by, for the ingest to put
    under text(row). Nobody approves from it, so it may be cut."""
    cmd = policy_mod.show_controls(redact.scrub(row["command"]))
    retval = cmd if len(cmd) <= _EXCERPT else cmd[:_EXCERPT] + " ..."
    return retval


def text(row):
    """What a thread is told about a request that is not asked again."""
    if row.get("held"):
        retval = (f"[{row['id']}] was being answered when I restarted, and I cannot tell whether it ran. "
                  "Check before you ask for it again:")
    else:
        retval = (f"[{row['id']}] was still open when I restarted, and I cannot ask for its approval again: "
                  f"{row['why']}. It did not run. Ask me again if it is still needed:")
    return retval


def deliver(mine, cards, line):
    """Get one ingest's re-issued cards and owed lines out, from a thread of
    its own. `mine(channel)` accepts the ingest's conversations;
    `cards(channel, thread_ts)` posts what waits in a thread; `line(row)` says
    text(row) and excerpt(row) there, retires the old card if it can, and
    returns whether the line is out."""
    threading.Thread(target=_deliver, args=(mine, cards, line), name="reissue", daemon=True).start()


def _deliver(mine, cards, line):
    for wait in _PASSES:
        time.sleep(wait)
        waiting = approvals.reissued(mine)
        if not waiting and not approvals.owed(mine):
            return
        for key, req in waiting:         # the platform can be away for longer than the limit
            old = _too_old(req["parked_at"])
            if old:
                approvals.owe(key, old)
        for channel, thread_ts in dict.fromkeys((req["channel"], req["thread_ts"]) for _key, req in waiting):
            try:
                cards(channel, thread_ts)
            except Exception:  # noqa: BLE001 -- one thread's trouble is not the next one's
                logging.exception("reissue: could not post the cards in %s", channel)
        for row in approvals.owed(mine):
            try:
                if line(row):
                    approvals.settle(row["id"])
            except Exception:  # noqa: BLE001 -- as above
                logging.exception("reissue: could not say that [%s] was lost", row["id"])
    # Given up on, not kept: the next start would try them all again, and so
    # would every one after it.
    for row in approvals.owed(mine):
        logging.warning("reissue: could not say in %s that [%s] was lost", row["channel"], row["id"])
        approvals.settle(row["id"])
