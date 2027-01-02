"""Slack ingest (Bolt Socket Mode). Iter 0: respond to @mentions in the
configured channel(s), reply in-thread, one clear message on error (never spam).

Works with a fresh app (from deploy/slack-app-manifest.yaml) or the existing
@Shmobster bot's tokens -- same code; only .env differs."""
import logging
import os
import re
import threading
import time

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk.errors import SlackApiError

from . import admin_tools, announce, approvals, attachments, build, config, diag, gateway_app, gitcfg, handler, identity, learning, llm, logsetup, mascot, network, peers, policy as policy_mod, policy_notice, proposals, questions, redact, reissue, releases, roast, sandbox, skills, slack_blocks, slack_catchup, slack_privacy, slack_questions, slack_tools, summit_questions, summits, trajectory, watchdog, yolt_gate
from .surface import SlackSurface

# Installed here, at import, before ANY statement that can log (#72). The App()
# constructor below round-trips auth.test, and every startup call can raise with
# request details attached -- so there must be no window in which an exception is
# rendered into a log unscrubbed. require() fails the boot outright if the
# redactor is unavailable, which is the safe direction.
redact.require()
redact.install_logging()
app = App(token=config.SLACK_BOT_TOKEN)

# asctime is not in the default format (#102). Without it the disposition log
# (#97) records order but not time, and "how long did that take" / "did this run
# before or after the click" are exactly the questions it exists to answer.
# Where those lines land -- stderr, or the agent's own rotated 0600 file -- is
# logsetup's business, decided in main() (#155).
_MAX_THREAD_MSGS = 25  # ponytail: cap history; raise if threads need deeper recall


def _thread_messages(client, channel, thread_ts):
    """The thread's messages as Slack returns them, or None when unreadable. An
    outage is waited out (#676): the turn goes on after it, and without its
    thread it would answer something else."""
    if not thread_ts:
        return None
    until = time.time() + handler.FRESH_SEC
    while True:
        try:
            resp = client.conversations_replies(
                channel=channel, ts=thread_ts, limit=_MAX_THREAD_MSGS
            )
            break
        except Exception:
            if not network.came_back(until):
                return None
    retval = resp.get("messages", [])
    return retval


def _thread_len(msgs):
    """The thread's length in messages, parent included, or None (#606). The
    read stops at `_MAX_THREAD_MSGS`, so the count comes from the parent's
    `reply_count`, which Slack gives for the whole thread."""
    retval = None
    if msgs:
        n = msgs[0].get("reply_count")
        retval = n + 1 if isinstance(n, int) and not isinstance(n, bool) else len(msgs)
    return retval


def _thread_context(client, channel, thread_ts, cur_ts, msgs=None):
    """Flatten prior thread messages into a labeled transcript (Iter 11 / #11).

    Flattened (not native assistant turns) so multi-user threads with consecutive
    same-role messages don't trip vendor role-alternation rules. Long-term memory
    (workspace MEMORY.md) is a separate, later concern. `msgs` is the thread
    already read, to save reading it twice.
    """
    if msgs is None:
        msgs = _thread_messages(client, channel, thread_ts)
    if msgs is None:
        return None
    lines = []
    for m in msgs:
        if m.get("ts") == cur_ts:
            continue  # the current mention -- handler adds it as the user turn
        who = identity.speaker(m)  # self / sibling agent / human, not blanket "agent" (#60)
        text = (m.get("text") or "").strip()
        if text:
            lines.append(f"[{who}] {text}")
    retval = "\n".join(lines) or None
    return retval


def _earlier_images(msgs, cur_ts):
    """Content parts for the images in the `config.IMAGE_LOOKBACK` thread
    messages before this one (#568), newest first, each labelled with its
    sender and how far back it is. Best-effort, like the history itself."""
    n = config.IMAGE_LOOKBACK
    if n <= 0 or not msgs:
        return []
    # The read is the thread's first page: in a longer thread this message is
    # not in it, and its tail is not what came just before. None: a resume,
    # which has no message of its own, so the tail is the newest read.
    if cur_ts is not None and not any(m.get("ts") == cur_ts for m in msgs):
        return []
    try:
        before = [m for m in msgs if m.get("ts") != cur_ts][-n:]
        entries = []
        for back, m in enumerate(reversed(before), start=1):
            where = "the message just before this one" if back == 1 else f"{back} messages back"
            for f in m.get("files") or []:
                if str(f.get("mimetype") or "").lower().startswith("image/"):
                    entries.append((f, f"sent by {identity.speaker(m)}, {where}"))
        retval = attachments.earlier_parts(entries) if entries else []
    except Exception:  # noqa: BLE001 -- extra context; losing it must not cost the turn
        logging.warning("slack: could not attach earlier images (message %s)", cur_ts, exc_info=True)
        retval = []
    return retval


def _earlier_files(msgs, cur_ts, save_under, no_save):
    """Text parts with the saved paths of the files that earlier mentions of
    this agent in the thread carried (#580), newest first. Only mentions: a file
    in a message that addressed nobody stays unsaved. Best-effort, like
    _earlier_images."""
    if not msgs or not config.BOT_USER_ID:
        return []
    # As in _earlier_images: in a thread longer than the first page this
    # message is not in it, and the page is not what came before it.
    if not any(m.get("ts") == cur_ts for m in msgs):
        return []
    try:
        tag = f"<@{config.BOT_USER_ID}>"
        entries = []
        for m in reversed([m for m in msgs if m.get("ts") != cur_ts]):
            if tag in (m.get("text") or ""):
                for f in m.get("files") or []:
                    entries.append((f, f"sent by {identity.speaker(m)} earlier in this thread"))
        retval = attachments.earlier_saved(entries, save_under, no_save) if entries else []
    except Exception:  # noqa: BLE001 -- extra context; losing it must not cost the turn
        logging.warning("slack: could not save earlier files (message %s)", cur_ts, exc_info=True)
        retval = []
    return retval


# (channel, thread_ts) -> the file refs of the mention that started the task in
# that thread (#362). Refs only, never bytes: a resume re-fetches them through
# attachments.to_parts, so the type and size caps and the Slack-only download
# rule are the same ones the original turn went through. In memory only: after a
# restart a re-issued card (#589) resumes its task from the thread, without them.
_TASK_FILES = {}
_TASK_FILES_MAX = 200
_TASK_FILES_PER_THREAD = 10
_FILE_REF_KEYS = ("id", "name", "mimetype", "url_private_download", "url_private")


def _remember_files(channel, thread_ts, files):
    """Record what a mention attached, for the turns that resume its task.

    While the thread's task is under way (a request parked, running, or a
    resume in flight: approvals.busy), a mention adds its files to the task's
    and one without files changes nothing: a "how is it going?" is not a new
    task, and clearing then would starve the resume this exists for. Once the
    thread is idle, a mention with files starts the list afresh and one
    without clears it, so a later, unrelated task does not inherit an old
    file."""
    key = (channel, thread_ts)
    busy = approvals.busy(channel, thread_ts)
    refs = [{k: f.get(k) for k in _FILE_REF_KEYS} for f in files or []]
    if refs:
        held = _TASK_FILES.pop(key, None) or []
        if not busy:
            held = []
        seen = {r.get("url_private_download") or r.get("url_private") for r in held}
        merged = held + [r for r in refs
                         if (r.get("url_private_download") or r.get("url_private")) not in seen]
        _TASK_FILES[key] = merged[-_TASK_FILES_PER_THREAD:]   # one resume reads them all
        if len(_TASK_FILES) > _TASK_FILES_MAX:
            del _TASK_FILES[next(iter(_TASK_FILES))]
    elif not busy:
        _TASK_FILES.pop(key, None)


# The verdict a turn leaves on the message that started it (#475), in place of
# the :eyes: it got on arrival. :eyes: alone could not say "answered": a turn can
# post an interim reply, a card and later a resumed result, and an answered
# mention looked the same as a wedged one. A caller waiting on the thread -- a
# human, or another agent's session -- reads the mark instead of guessing.
_MARK_DONE = "white_check_mark"
_MARK_WAITING = "raised_hand"
_MARK_FAILED = "x"
# (channel, thread_ts) -> ts of the messages in that thread marked waiting, so
# the turn or resume that ends the task can mark them done. In memory only: a
# message that waited through a restart keeps its raised hand, though a re-issued
# card (#589) may finish its task.
_AWAITING = {}
_AWAITING_MAX = 200


def _set_mark(client, channel, ts, mark):
    """Replace whatever this ingest left on `ts` with `mark`. Best-effort."""
    for old in ("eyes", _MARK_WAITING):
        if old != mark:
            slack_tools.react(client, channel, ts, remove=old)
    slack_tools.react(client, channel, ts, add=mark)


def _mark_turn_end(client, channel, thread_ts, ts=None, failed=False):
    """Mark the end of a turn or a resume in this thread (#475).

    `ts` is the message that started this turn (None for a resume, which has
    no message of its own). A failure marks only that message, or on a resume
    the ones waiting on it. Otherwise the thread decides: anything still parked
    means every message that led to it is waiting on a human; a command still
    running or a resume in flight means the task is not over, so this message
    keeps :eyes: and joins the ones that resume will mark (#476 review: a
    follow-up during an approved run must not read as "done"); nothing under
    way means the task is over, and so is every earlier wait in the thread --
    a typed "approve", a resume or a withdrawal can be what ended it."""
    key = (channel, thread_ts)
    try:
        if failed:
            targets = [ts] if ts else list(_AWAITING.pop(key, ()))
            for t in targets:
                _set_mark(client, channel, t, _MARK_FAILED)
        elif approvals.busy(channel, thread_ts):
            held = _AWAITING.pop(key, [])
            if ts and ts not in held:
                held.append(ts)
            _AWAITING[key] = held
            if len(_AWAITING) > _AWAITING_MAX:
                del _AWAITING[next(iter(_AWAITING))]
            if approvals.pending_in(channel, thread_ts):
                for t in held:
                    _set_mark(client, channel, t, _MARK_WAITING)
        else:
            for t in list(_AWAITING.pop(key, ())) + ([ts] if ts else []):
                _set_mark(client, channel, t, _MARK_DONE)
    except Exception:  # noqa: BLE001 -- a mark is cosmetic; it never costs the turn
        logging.exception("could not mark the end of the turn in %s", thread_ts)


# Slack's cap on all markdown blocks in one message.
_MARKDOWN_MAX = 12000


APP_POSTS_PER_HOUR = 200
_APP_POSTS = {}     # channel -> times of listed-app posts served as their person, last hour
_APP_TOLD = {}      # channel -> when the channel was last told it is past the cap
_APP_LOCK = threading.Lock()


def _app_quota(channel, now=None):
    """Count one listed-app post in `channel` and say whether it is within
    APP_POSTS_PER_HOUR in the last hour (#748). In memory: a restart starts
    the hour again, which can only let fewer through than two hours' worth."""
    now = time.time() if now is None else now
    with _APP_LOCK:
        times = [t for t in _APP_POSTS.get(channel, ()) if now - t < 3600]
        retval = len(times) < APP_POSTS_PER_HOUR
        if retval:
            times.append(now)
        _APP_POSTS[channel] = times
    return retval


def _app_quota_told(channel, now=None):
    """True the first time in an hour that `channel` is past the cap, so it is told once."""
    now = time.time() if now is None else now
    with _APP_LOCK:
        retval = now - _APP_TOLD.get(channel, 0) >= 3600
        if retval:
            _APP_TOLD[channel] = now
    return retval


def _reply_payload(reply):
    """A model reply as a `markdown` block, with `text` as the notification
    fallback and the copy identity.agent_name reads from history.

    The model writes standard Markdown; posted as bare `text`, Slack reads it as
    mrkdwn, so `**CRM:**` showed its asterisks and `[name](url)` stayed literal.
    A markdown block leaves the rendering to Slack. Past the block's cap the
    reply goes out as plain text, as before."""
    retval = {"text": reply}
    if len(reply) <= _MARKDOWN_MAX:
        retval["blocks"] = [{"type": "markdown", "text": reply}]
    return retval


# Slack truncates message text past 40000 characters.
_FULL_COMMAND_MAX = 39000


def _post_full_command(client, channel, thread_ts, req_id, command):
    """Post a command too long for its card as a plain thread reply and return
    its permalink, or None when the reply posted but no permalink came back.
    Message text has no 3000-character block cap, and this needs only
    `chat:write` -- a file upload would need `files:write`, which the manifest
    leaves out on purpose.

    Raises when the reply itself did not post (#376 review). The card points
    the approver at this reply, so a card without it would offer Approve on a
    command nobody can read in full or copy; the caller treats it as the
    card's own failure, and the pair is retried together.

    Encoded like the card (#376), and past Slack's cap the label says so: a
    reply called "Full command" that is not the full command is the one thing
    an approver must not be told.

    This is the copy-safe rendering (#376). A code block can be kept inert only
    by putting zero-width spaces into a run of backticks, which a copy carries;
    when the command has one, the reply goes out as escaped text with mrkdwn
    off instead. Slack shows and copies an escaped `&lt;` as `<`, and with
    mrkdwn off a backtick is just a backtick, so what is copied is exactly the
    command, at the cost of monospace."""
    raw = redact.scrub(command)
    cmd = policy_mod.show_controls(raw)
    shown = slack_blocks.head(cmd, _FULL_COMMAND_MAX)
    if len(shown) < len(cmd):
        label = (f"Command for [{req_id}], TRUNCATED: only the first {len(shown)} of its "
                 f"{len(cmd)} characters fit in a Slack message. Read the whole command "
                 "on the host before approving.")
    else:
        label = f"Full command for [{req_id}]:"
    if cmd != raw:
        message = {"text": (f"{label} {policy_mod.CONTROL_NOTICE}\n"
                            f"{slack_blocks.code_block(shown)}")}
    elif slack_blocks.altered(shown):
        message = {"text": (f"{label} (plain text, so it copies exactly)\n"
                            f"{slack_blocks.escape(shown)}"), "mrkdwn": False}
    else:
        message = {"text": f"{label}\n{slack_blocks.code_block(shown)}"}
    resp = client.chat_postMessage(channel=channel, thread_ts=thread_ts, **message)
    retval = None
    try:
        retval = client.chat_getPermalink(channel=channel, message_ts=resp["ts"]).get("permalink") or None
    except Exception:
        # Posted, only not linkable: the card says to look in the thread.
        logging.exception("could not link the full command for %s", req_id)
    return retval


# Slack's own "try again" answers, which can arrive as ok:false at HTTP 200.
# How long a "transient" failure may repeat before it counts as a rejection is
# approvals.unsurface()'s call (#376).
_TRANSIENT_ERRORS = {"internal_error", "fatal_error", "service_unavailable", "request_timeout", "ratelimited"}


def _rejected(exc):
    """Whether Slack refused the card itself, so posting it again will fail the
    same way (#356). A SlackApiError carries Slack's answer; a 429 or a 5xx is
    Slack being busy or down, so is one of its transient error codes, and
    anything that is not a SlackApiError never got an answer at all. Those may
    pass, and get the next mention's retry."""
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None)
    try:
        error = resp.get("error") if resp is not None else None
    except Exception:
        error = None
    retval = (isinstance(exc, SlackApiError) and status is not None and status != 429
              and status < 500 and error not in _TRANSIENT_ERRORS)
    return retval


def _retry_after(exc):
    """Seconds a 429 asks us to wait, from its Retry-After header, or None."""
    resp = getattr(exc, "response", None)
    retval = None
    if getattr(resp, "status_code", None) == 429:
        for name, value in (getattr(resp, "headers", None) or {}).items():
            if str(name).lower() == "retry-after":
                try:
                    retval = float(value[0] if isinstance(value, (list, tuple)) else value)
                except (TypeError, ValueError, IndexError):
                    retval = None
    return retval


def _schedule_retry(client, channel, thread_ts, req_id):
    """Surface this thread's cards again once the failed one's backoff ends
    (#376), without waiting for a mention: a mention inside the window does
    not retry it, and a thread that then goes quiet would hold an invisible
    request forever. The same _post_pending a turn runs, so the thread scope,
    the backoff and the withdrawal rules are the same; claim_unsurfaced() is
    exclusive, so a mention that surfaces the card first leaves this nothing
    to post, and a retry that fails again schedules the next one."""
    delay = approvals.retry_delay(req_id)
    if delay is None:
        return
    # +1s: the timer must not wake just before the deadline and find it not due.
    timer = threading.Timer(delay + 1, _retry_cards, args=(client, channel, thread_ts))
    timer.daemon = True
    timer.start()


def _retry_cards(client, channel, thread_ts):
    try:
        _post_pending(client, channel, thread_ts)
    except Exception:
        logging.exception("could not retry the cards in %s %s", channel, thread_ts)


def _card_failed(client, channel, thread_ts, req_id, exc):
    """An approval card did not post. Retry it on a later mention when the
    failure may pass, backing off and honouring a 429's Retry-After; withdraw
    it when Slack rejected the card, or it has kept failing long enough that it
    is not an outage (#356, #376).

    A rejected card is rejected again on every mention, and a request no human
    can see holds the thread's resume forever. Withdrawn, it never runs, and
    the thread says so -- with the id only, since the command is the likeliest
    thing the card choked on.

    One re-issued after a restart becomes the line that it is lost (#589),
    which is tried until it is out: a note sent now would meet the same outage."""
    # Called for a rejected card too: owe() takes only one that is not on its way.
    may_pass = approvals.unsurface(req_id, retry_after=_retry_after(exc))
    if may_pass and not _rejected(exc):
        _schedule_retry(client, channel, thread_ts, req_id)
        return
    if approvals.owe(req_id, reissue.CARD_FAILED) or approvals.withdraw(req_id) is None:
        return
    try:
        client.chat_postMessage(
            channel=channel, thread_ts=thread_ts,
            text=(f":warning: [{req_id}] needed approval, but its card could not be "
                  "posted, so it was withdrawn and did not run. Ask again if it is "
                  "still needed."),
        )
    except Exception:
        logging.exception("could not report the withdrawn request %s", req_id)
    _carry_on(client, channel, thread_ts)


def _carry_on(client, channel, thread_ts):
    """A request of this thread is gone unrun, and the thread has been told.

    If the thread was only waiting on this one -- another request here was
    resolved while it was parked, and that resume was refused -- the thread is
    resumed from that outcome now, after the note, so the resumed turn reads
    the withdrawal. A thread whose only request was withdrawn is not resumed:
    take_deferred() has nothing for it."""
    outcome = approvals.take_deferred(channel, thread_ts)
    if outcome is not None:
        _resume_thread(client, channel, thread_ts, outcome["req_id"],
                       {"command": outcome["command"], "requester": outcome["requester"]},
                       approved=outcome["approved"], result=outcome["result"],
                       user_id=outcome["user_id"])
    elif not approvals.busy(channel, thread_ts):
        # The task was waiting on this request alone, and it will never run:
        # the messages marked waiting on it did not get their answer (#476
        # review), and nothing else would ever take the hand down.
        _mark_turn_end(client, channel, thread_ts, failed=True)


def _closed(client, channel, until):
    """slack_privacy.closed(), waiting for the network to come back until `until`
    (wall clock) when it is down (#676). Without that, a laptop that lost its
    network while a turn ran would drop the finished answer. Asked for a channel
    that is not read as well: nothing else would notice there."""
    retval = slack_privacy.closed(client, channel)
    while (retval == [slack_privacy.UNREADABLE] or slack_privacy.exempt(channel)) and network.came_back(until):
        retval = slack_privacy.closed(client, channel)
    return retval


def _deliverable(client, channel, thread_ts):
    """Whether a turn's result may still be posted here (#525 review). A channel
    opened while the turn ran gets nothing: its parked requests are withdrawn
    unrun and its skill proposals dropped, since nobody can be shown their
    cards, and a request no human can see holds the thread's resume forever.
    An answer is worth having however late the network returns (#676)."""
    why = _closed(client, channel, float("inf"))
    if why is None:
        return True
    logging.warning("slack: not delivering into %s: %s", channel, "; ".join(why))
    if why == [slack_privacy.UNREADABLE]:
        # Not known to be open, only unread after retrying (#626): leave the
        # cards unclaimed, so the next turn in the thread shows them, instead
        # of destroying valid requests on a blip and calling the channel open.
        # Not unsurface(): that counts a card-post failure and delays the retry.
        return False
    for req_id, _req in approvals.claim_unsurfaced(channel, thread_ts):
        approvals.withdraw(req_id, channel, thread_ts, why="the channel is no longer private")
    for key, _prop in proposals.claim_unsurfaced(channel, thread_ts):
        proposals.pop(key, channel)
    return False


def _retire_old(client, channel, old, req, note):
    """Take the buttons off a card from before a restart (#589), once its
    replacement, or the line that it is lost, is up: posting that read the
    channel's privacy a moment ago. Never raises; a card left as it was still
    resolves to nothing, and a press on it says so."""
    if not old.get("card_ts"):
        return
    try:
        client.chat_update(channel=channel, ts=old["card_ts"], text=redact.scrub(f"Expired [{old['id']}]"),
                           blocks=slack_blocks.withdrawn(old["id"], {**req, **old, "replaces": None}, note))
    except Exception:  # noqa: BLE001 -- see above
        logging.exception("could not retire the card for %s", old["id"])


def _say_lost(client, row):
    """A request from before a restart that is not asked again (#589): the line
    in its thread, then its old card. Whether the line is out."""
    said = SlackSurface(client).post(
        row["channel"], row.get("thread_ts"),
        f":warning: {slack_blocks.escape(reissue.text(row))}\n{slack_blocks.code_block(reissue.excerpt(row))}")
    if said:
        _retire_old(client, row["channel"], row, row, "Not asked again after a restart: see the note in this thread.")
        # On its own thread: a resumed turn takes minutes, and other lines wait.
        threading.Thread(target=_carry_on, args=(client, row["channel"], row.get("thread_ts")), daemon=True).start()
    return said


def _post_pending(client, channel, thread_ts):
    """Render any newly parked commands as button messages in this thread."""
    if not _deliverable(client, channel, thread_ts):
        return
    for req_id, req in approvals.claim_unsurfaced(channel, thread_ts):
        try:
            # Also for one that fits but cannot be shown copy-safe on the card
            # (#376). Inside the try: a reply that did not post fails the card
            # with it (#376 review), so no card ever points at a missing reply.
            # `full_posted` is kept on the request so a retry after a card
            # failure does not post the reply twice, and any later rendering
            # of this card links the same one.
            if slack_blocks.needs_full_reply(req["command"]) and not req.get("full_posted"):
                req["full_link"] = _post_full_command(client, channel, thread_ts, req_id, req["command"])
                req["full_posted"] = True
            resp = client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                # A parked command is echoed verbatim, and a credential rides
                # command lines routinely -- that is the YOLT lesson (#72).
                text=redact.scrub(slack_blocks.approval_text(req_id, req)),
                blocks=slack_blocks.approval(req_id, req),
            )
            # Kept so a withdrawal (#350), or the process after a restart
            # (#589), can retire this card in place.
            try:
                card_ts = resp.get("ts") if resp is not None else None
            except Exception:  # noqa: BLE001 -- only the in-place rewrite is lost
                card_ts = None
            approvals.note(req_id, posted=True, card_ts=card_ts)
            if req.get("replaces"):
                _retire_old(client, channel, req["replaces"], req, f"Replaced by [{req_id}] after a restart.")
        except Exception as exc:
            logging.exception("could not post approval buttons for %s", req_id)
            _card_failed(client, channel, thread_ts, req_id, exc)
    # And any skill the agent flagged this turn (#129): a card tagging the
    # trusted users, who may open the PR or decline. Same rendering path.
    for key, prop in proposals.claim_unsurfaced(channel, thread_ts):
        try:
            client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                text=redact.scrub(f"Worth a skill? [{key}] {prop['name']} -- {prop['why']}"),
                blocks=slack_blocks.proposal(key, prop, admin_tools._trusted_tags()),
            )
        except Exception:
            logging.exception("could not post the skill proposal card for %s", key)
            proposals.unsurface(key)


def _resolve(ack, body, client, action, run, queue=approvals, claimed=slack_blocks.claimed):
    """Shared button plumbing: ack inside Slack's 3s budget, act as the clicking
    user (never the model), then rewrite the message so the buttons are gone and
    the outcome is on the record."""
    ack()
    channel = body["channel"]["id"]
    message_ts = body["message"]["ts"]
    thread_ts = body["message"].get("thread_ts") or message_ts
    ctx = {
        "user_id": body["user"]["id"],
        "channel": channel,
        "thread_ts": thread_ts,
        "surface": SlackSurface(client),
    }
    # A click that resolves nothing must not touch the card (#94). chat_update
    # is destructive, and the card is the only place a parked command is ever
    # displayed -- overwriting it with a refusal both loses the command text and
    # takes the buttons away from the trusted user who could still act on it,
    # while the request itself stays in the queue, surfaced and unreachable.
    # A card from before the channel opened is withdrawn for good, unrun, as a
    # Signal card withheld from an opened group is (#525 review): nothing runs,
    # and nothing is posted -- the card is rewritten without the command, and
    # that is all. Checked before trust, so even a refusal says nothing there.
    why = slack_privacy.closed(client, channel)
    if why == [slack_privacy.UNREADABLE]:
        # Not known to be open, only unread -- a timeout or a rate limit. The
        # click does nothing and the card keeps its buttons for another press;
        # withdrawing here would destroy a valid request on a blip (#525 review).
        logging.warning("slack: ignored a click on [%s] in %s: privacy unreadable", action["value"], channel)
        return
    if why is not None:
        req_id = action["value"]
        logging.warning("slack: withdrew [%s] on a click in %s: %s", req_id, channel, "; ".join(why))
        if queue is approvals:
            approvals.withdraw(req_id, channel, thread_ts, why="the channel is no longer private")
        else:
            queue.pop(req_id, channel)
        try:
            note = f"[{req_id}] withdrawn: this channel is no longer private."
            client.chat_update(channel=channel, ts=message_ts, text=note,
                               blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": note}}])
        except Exception:  # noqa: BLE001 -- the request is gone either way
            logging.exception("could not retire the card for %s", req_id)
        return
    # A skill proposal changes the deployment, so its buttons need deployment-wide
    # trust; a parked command's need trust in this channel (#519).
    if not (admin_tools.is_operator(ctx["user_id"]) if action.get("action_id") in admin_tools._QUEUES
            else admin_tools.is_trusted(ctx["user_id"], channel)):
        admin_tools.refuse_click(action["value"], ctx, action.get("action_id"))
        return
    req_id = action["value"]
    # The owner's card (#608): refused before it is taken, so the card stays as it is.
    refused = (admin_tools.owner_refusal(approvals.peek(req_id, channel), ctx["user_id"], channel)
               if queue is approvals and action.get("action_id") == "approve_command" else None)
    if refused:
        try:
            client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=f"[{req_id}] {refused}")
        except Exception:  # noqa: BLE001 -- the card is untouched either way
            logging.exception("could not say why an approval was refused")
        return
    # A plan card (#603): the note box's text rides the press, and goes to the
    # session as written. Change and Reject need one; without it the press
    # does nothing to the card, and the thread is told why.
    if queue is approvals and (((approvals.peek(req_id, channel) or {}).get("payload") or {}).get("kind")) == "plan":
        ctx["note"] = slack_blocks.plan_note(body, req_id)
        if not ctx["note"] and action.get("action_id") in ("change_plan", "deny_command"):
            try:
                client.chat_postEphemeral(channel=channel, thread_ts=thread_ts, user=ctx["user_id"],
                                          text=f"[{req_id}]: write a note for the session in the box first, "
                                               "then press the button again.")
            except Exception:  # noqa: BLE001 -- the card is untouched either way
                logging.exception("could not ask for a plan note")
            return
    # Take the request before touching the card. Two deliveries of one press
    # land on two Bolt threads, and the loser -- whose pop finds nothing --
    # would otherwise overwrite the winner's output with "no pending request"
    # for a command that did run. Hiding the buttons does not prevent that.
    req = (queue.acquire(req_id, channel, by=ctx["user_id"]) if queue is approvals
           else queue.acquire(req_id, channel))
    if req is None:
        # Two reasons acquire can fail, and they deserve different answers. If
        # another delivery of this press has it in flight, that thread will
        # update the card and saying anything here would claim it is gone while
        # it is running -- and it IS gone from the queue by then, since approve
        # pops before it executes, so the hold is the only thing that knows.
        # Only a genuinely absent request gets a message, and it goes to the
        # thread rather than rewriting the card, because a click that resolves
        # nothing must not destroy the only copy of the parked command (#94).
        if queue.status(req_id, channel)[0] == "held":
            return
        # Say WHICH kind of gone, because the two need different things from
        # the reader (#258). An id from an earlier boot means the process
        # restarted under the card: the request is unrecoverable, nobody did
        # anything wrong, and asking again is the whole fix. An id from THIS
        # boot that is absent was already acted on, or is not this channel's.
        stale_boot = not queue.from_this_boot(req_id)
        if stale_boot:
            note = (f":information_source: [{req_id}] is from before a restart, so that "
                    "request no longer exists -- ids are per-boot on purpose, so an old "
                    "card can never resolve to a newer request. If it was still open, look "
                    "for a newer card in this thread that names it; if there is none, ask "
                    "again.")
        else:
            note = (f":information_source: [{req_id}] is not pending here -- it was already "
                    "acted on, or it belongs to another channel.")
        try:
            client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=note)
        except Exception:
            logging.exception("could not report a stale approval click")
        # ...and retire the card, so a fifth press cannot produce a fifth
        # identical line. #94's rule is that a click resolving nothing must not
        # destroy the only copy of the parked command -- and this does not: the
        # command text stays, only the buttons go. Nobody can act on an absent
        # request through them, which is what made the repeat press useless.
        try:
            client.chat_update(
                channel=channel, ts=message_ts,
                text=redact.scrub(f"Expired [{req_id}]"),
                blocks=slack_blocks.expired(req_id, body.get("message"), stale_boot),
            )
        except Exception:
            logging.exception("could not retire the stale card for %s", req_id)
        return
    try:
        # A reaction as well as the rewrite (#206). The claimed-card update
        # below already says "Working on", but a reaction is the signal people
        # are trained on: every user message gets :eyes: the moment the agent
        # picks it up, and an approval click got nothing of the kind. Between
        # the click and the result -- seconds, on a slow command -- there was no
        # way to tell "it landed and is running" from "it was lost", which is
        # exactly what the bug #169 fixed used to look like.
        slack_tools.react(client, channel, message_ts, add="eyes")
        # Acknowledge the click before doing the work (#101), not after. The
        # final update can be seconds away -- this one ran a network call -- and
        # until it lands the card is unchanged with its buttons still live,
        # which reads as a click that went nowhere.
        try:
            client.chat_update(
                channel=channel,
                ts=message_ts,
                text=f"Working on [{req_id}] for <@{ctx['user_id']}>",
                blocks=claimed(action.get("action_id"), req_id, ctx["user_id"], req),
            )
        except Exception:
            logging.exception("could not mark approval message as claimed")
        # The runner gets the request we acquired (#105): it must execute
        # what it was handed, never look it up again by id -- the id path
        # would find nothing (we hold it) and report "no pending request"
        # for a command that is about to run.
        # A raise here must still reach the resume below (#520 review): the
        # request is consumed, and another card's outcome may be deferred
        # behind this one, waiting on it.
        try:
            result = redact.scrub(run(req_id, req, ctx))
        except Exception as exc:  # noqa: BLE001 -- reported as the outcome
            logging.exception("approval runner failed for %s", req_id)
            result = (f"FAILED: [{req_id}] raised {type(exc).__name__} before reporting; "
                      "whether it took effect is unknown. Do not retry it automatically.")
    finally:
        queue.release(req_id)
    if result.startswith(learning.RETRY) and queue is proposals:
        # A transient failure put the proposal back under the same id (#129
        # review): the card gets its buttons back, with the reason on it, so
        # the trusted user can try again from where they are.
        prop = proposals.peek(req_id, channel)
        blocks = slack_blocks.proposal(req_id, prop, admin_tools._trusted_tags()) if prop else []
        blocks.insert(0, {"type": "section", "text": {"type": "mrkdwn", "text": f":warning: {result[len(learning.RETRY):].strip()[:2800]}"}})
    else:
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"```{slack_blocks.receipt(result)}```"}}]
    # A channel that opened while the command ran (a click in one already open
    # withdrew the card above): the run stands, but its output is not written
    # there (#525 review). The resume below stops on the same check.
    why = slack_privacy.closed(client, channel)
    if why is not None:
        logging.warning("slack: withheld the output of [%s] from %s: %s", req_id, channel, "; ".join(why))
        # A proposal put back for a retry would otherwise sit pending with its
        # card gone and nothing to render it again; it is dropped instead.
        if queue is proposals:
            proposals.pop(req_id, channel)
        result = f"[{req_id}] not shown: this channel is no longer private."
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": result}}]
    try:
        client.chat_update(channel=channel, ts=message_ts, text=slack_blocks.receipt(result), blocks=blocks)
    except Exception:
        logging.exception("could not update approval message")
        # Not allowed to raise (#520 review): the request is consumed and its
        # hold released, so the resume below is the only thing left to carry
        # the thread on -- including another card's outcome deferred behind
        # this one. A new post, so privacy is read again first (#525 review).
        try:
            if why is None and slack_privacy.closed(client, channel) is None:
                client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=slack_blocks.receipt(result))
        except Exception:
            logging.exception("could not post the approval result either")
    # The receipt becomes a verdict: :eyes: meant "heard you", and it has to
    # stop meaning that once the answer is on the card. Denial is not failure,
    # so it gets its own mark rather than the one that reads as an error.
    slack_tools.react(client, channel, message_ts, remove="eyes",
           add={"approve_command": "white_check_mark", "change_plan": "pencil2"}.get(
               action.get("action_id"), "no_entry_sign"))
    if queue is approvals:
        _resume_thread(client, channel, thread_ts, req_id, req,
                       approved=action.get("action_id") == "approve_command",
                       result=result, user_id=ctx["user_id"])


def _resume_thread(client, channel, thread_ts, req_id, req, approved, result, user_id):
    """Carry the turn on after a click resolved a parked command (#169).

    handler.resume decides whether this is the moment -- it returns None while
    the thread still has a parked request, so a turn that parked three commands
    resumes once, on the last click, rather than three times over.

    Best-effort by construction. The click is acked, the command has run and
    its output is on the card, so a failure in here costs the continuation and
    nothing else; it must never look like the approval failed."""
    try:
        # The card came from a turn in a private channel; if the channel has
        # been opened since, the task stops here (#524). The command already
        # ran -- that was the approver's call -- but no new turn starts.
        why = _closed(client, channel, time.time() + handler.FRESH_SEC)
        if why is not None:
            logging.warning("slack: not resuming in %s: %s", channel, "; ".join(why))
            _mark_turn_end(client, channel, thread_ts, failed=True)
            return
        msgs = _thread_messages(client, channel, thread_ts)
        context = _thread_context(client, channel, thread_ts, None, msgs=msgs)
        # The starting mention's files, read again (#362): only that one
        # message's, and only on a resume, never the whole thread's.
        # Fetched only when this click can resume: with other cards still
        # parked handler.resume refuses, and the download would be for nothing.
        parts, notes = [], []
        if not approvals.pending_in(channel, thread_ts):
            try:
                save_under, no_save = attachments.save_root(channel)
                parts, notes = attachments.to_parts(
                    _TASK_FILES.get((channel, thread_ts)),
                    save_under=save_under, no_save=no_save)
            except Exception:  # noqa: BLE001 -- a bad download must not cost the resume
                logging.exception("resume: could not re-read the task's files")
                notes = ["the files this task started with could not be read again"]
        reply = handler.resume(
            req_id, approved, req.get("command", ""), result,
            thread_context=context, channel=channel, thread_ts=thread_ts,
            # The clicking trusted user, matching the text path: "approve <id>"
            # runs inside that user's own turn, so the resumed turn carries the
            # same identity a typed approval would.
            user_id=user_id, surface=SlackSurface(client),
            requester=req.get("requester"),
            attachments=parts, attachment_notes=notes,
            earlier_images=None if approvals.pending_in(channel, thread_ts) else _earlier_images(msgs, None),
        )
        if not _deliverable(client, channel, thread_ts):   # opened while the turn ran
            _mark_turn_end(client, channel, thread_ts, failed=True)
            return
        if reply is None:
            # Two different silences used to look alike here, and only one of
            # them is worth breaking (#266). The log line said "still parked,
            # or already resuming" -- to a file, which is the one reader that
            # does not need to know, while the thread showed a command running
            # and then nothing, which reads as a task that died.
            details = approvals.pending_details(channel, thread_ts)
            waiting = approvals.pending_in(channel, thread_ts)
            if waiting:
                # Read after the fact, so it can be off by one if a click lands
                # in between. It is a sentence telling a human which cards to
                # clear, not a control decision -- begin_resume makes that one,
                # under a lock. The cards are named (#350) and restated (#528):
                # a bare id sent the approver of a harmless read on to approve
                # a day-old card without seeing what it did.
                try:
                    client.chat_postMessage(
                        channel=channel, thread_ts=thread_ts,
                        text=slack_blocks.waiting_note(req_id, details, waiting),
                    )
                except Exception:
                    logging.exception("could not report the remaining parked count")
            # else: another worker is already resuming this thread; it will
            # post the continuation, and a second note would be noise.
            return
        if reply:
            client.chat_postMessage(channel=channel, thread_ts=thread_ts, **_reply_payload(reply))
            # Into the other members of its summit too (#781), after it went out here.
            summits.copy(channel, None, None, slack_tools.plain(reply), thread=thread_ts)
        # The resumed turn can park the next step, so its cards need posting
        # too -- otherwise the task stops one command later, for the same
        # reason it used to stop here.
        _post_pending(client, channel, thread_ts)
        # The mention that parked is still marked waiting (#475): it is done
        # now, or waiting on the step this resume just parked.
        _mark_turn_end(client, channel, thread_ts)
    except Exception:
        logging.exception("could not resume the thread after [%s]", req_id)
        _mark_turn_end(client, channel, thread_ts, failed=True)


def _peer_reply(channel, thread_ts, name, body):
    """A Claude session answered a message this thread sent it (#542): run it
    as a turn there and post the answer, as a resume does. The turn has no
    asker, so nothing in the reply satisfies a trusted-user check."""
    client = app.client
    why = _closed(client, channel, time.time() + handler.FRESH_SEC)
    if why is not None:
        logging.warning("slack: not delivering a session reply into %s: %s", channel, "; ".join(why))
        return
    context = _thread_context(client, channel, thread_ts, None)
    # peers._received checked the key when the reply arrived; checked again
    # here, after the Slack reads, so a reload that turned it off meanwhile
    # starts no turn (#607 review).
    if not policy_mod.claude_sessions(channel):
        logging.warning("slack: not delivering a reply from session %r into %s: claude_sessions is off there",
                        name, channel)
        return
    _data_turn(client, channel, thread_ts, context, peers.reply_turn_text(name, body), "a session reply")


def _data_turn(client, channel, thread_ts, context, text, what, answers_turn=False):
    """Run `text`, which nobody typed, as a turn with no asker, and post the
    answer: nothing in it satisfies a trusted-user check."""
    try:
        reply = handler.handle(text, thread_context=context, channel=channel, thread_ts=thread_ts,
                               user_id=None, surface=SlackSurface(client), answers_turn=answers_turn)
    except Exception as exc:  # noqa: BLE001 -- one clear line, as _turn does
        logging.exception("handler failed on %s: channel=%s thread=%s", what, channel, thread_ts)
        reply = handler.failure_line(exc)
    if reply is None or not _deliverable(client, channel, thread_ts):
        return
    if reply:
        client.chat_postMessage(channel=channel, thread_ts=thread_ts, **_reply_payload(reply))
    _post_pending(client, channel, thread_ts)


def _questions_answered(client, s):
    """Confirmed answers (#742) go to whoever asked: the Claude session named
    when they were asked, else this agent, as a turn in the thread, but only if
    it said what it needs them for (#777). Otherwise the list, which is there
    already, is all: answers are not work to start on. What fails here loses no answer."""
    channel, thread_ts, who = questions.home(s), s["thread_ts"], f"<@{s['person']}>"
    if s.get("session"):
        agent = config.AGENT_LABEL or "shmobster"
        out = peers.send(channel, thread_ts, s["session"], questions.session_text(s, who, agent), agent,
                         from_human=True)
        line = (f"The answers went to session '{s['session']}'." if out.startswith("sent") else
                f":warning: The answers did not reach session '{s['session']}': {out}")
        if slack_privacy.closed(client, channel) is None:   # not the channel the press was in, maybe (#774)
            SlackSurface(client).post(channel, thread_ts, slack_blocks.escape(line))
        return
    if not s.get("then"):
        logging.info("slack: the answers of [%s] start no turn", s["id"])
        return
    why = _closed(client, channel, time.time() + handler.FRESH_SEC)
    if why is not None:
        logging.warning("slack: no turn for the answers of [%s] in %s: %s", s["id"], channel, "; ".join(why))
        return
    context = _thread_context(client, channel, thread_ts, None)
    _data_turn(client, channel, thread_ts, context, questions.turn_text(s, who), "answers to questions",
               answers_turn=True)


@app.action(re.compile(r"^question_(pick_\d+|send|change|confirm)$"))
def on_question(ack, body, client, action):
    ack()
    done = slack_questions.press(body, client, action)
    if done is not None:
        _questions_answered(client, done)


def _vote(set_id, channel, showing, choice, still):
    """A vote on a question's poll elsewhere in the summit (#781 d): summit_questions.set_answer.
    The answers go on in a thread of their own, since they may start a turn."""
    done = slack_questions.vote(app.client, set_id, channel, showing, choice, still)
    if done is not None:
        threading.Thread(target=_questions_answered, args=(app.client, done), name="question-answers",
                         daemon=True).start()


@app.action("approve_command")
def on_approve(ack, body, client, action):
    _resolve(ack, body, client, action, admin_tools.run_approved)


@app.action("change_plan")
def on_change_plan(ack, body, client, action):
    _resolve(ack, body, client, action, admin_tools.run_changed)


@app.action("deny_command")
def on_deny(ack, body, client, action):
    _resolve(ack, body, client, action, admin_tools.run_denied)


@app.action("open_skill_pr")
def on_open_skill_pr(ack, body, client, action):
    _resolve(
        ack, body, client, action,
        lambda key, prop, ctx: learning.propose_acquired(key, prop, ctx),
        queue=proposals, claimed=slack_blocks.proposal_claimed,
    )


@app.action("decline_skill")
def on_decline_skill(ack, body, client, action):
    _resolve(
        ack, body, client, action,
        lambda key, prop, ctx: learning.decline_acquired(key, prop, ctx),
        queue=proposals, claimed=slack_blocks.proposal_claimed,
    )


def _turn(event, say, client, logger, late):
    """_serve() with a trusted person's answer to the thread's cards held from
    the moment it arrives (#620): reading the thread and its files comes first,
    and a concurrent turn must not withdraw the card they mean meanwhile. A late
    message (#676) answers no card, so it holds none."""
    channel = event.get("channel")
    # An app's post never answers a card, listed in app_people or not (#748).
    via_app = identity.posted_by_app(event)
    hold = None if late() else handler.answer_hold(
        event.get("text", ""), channel, event.get("thread_ts") or event.get("ts"),
        None if event.get("bot_id") else event.get("user"), via_app=via_app)
    try:
        retval = _serve(event, say, client, logger, late)
    finally:
        handler.end_answer_hold(hold)
    return retval


def _serve(event, say, client, logger, late):
    """One turn, from whichever Slack event carried it. False when it never
    started and the message is old by now (#676); `late` as in handler.handle.

    A mention in a channel and a direct message are the same turn: the same
    handler, the same policy lookup, the same approval cards. Only the door
    differs (#23). Keeping one body means a DM cannot quietly miss something a
    mention gets -- attachments, thread context, the parked-request cards --
    which is exactly what a second copy of this would drift into."""
    channel = event.get("channel")
    def stale():
        """An outage or a sleep held this message up for so long that it is now
        one to ask about."""
        retval = late() and time.time() - float(event.get("ts") or 0) > handler.FRESH_SEC
        return retval

    # Private conversations only (#524), checked before anything is read or
    # acked: a public or Slack Connect channel gets one line an hour saying
    # why, and nothing else -- no reaction, no thread read, no turn.
    why = _closed(client, channel, time.time() + handler.FRESH_SEC)
    if stale():
        return False
    if why is not None:
        logging.warning("slack: not serving %s: %s", channel, "; ".join(why))
        if slack_privacy.refusal_due(channel):
            say(thread_ts=event.get("thread_ts") or event.get("ts"),
                **_reply_payload(slack_privacy.refusal_text(why)))
        return
    # Ack immediately with a reaction so we don't look silent while churning.
    # Best-effort: needs reactions:write; if not granted, this no-ops.
    try:
        client.reactions_add(channel=channel, name="eyes", timestamp=event.get("ts"))
    except Exception:
        pass
    thread_ts = event.get("thread_ts") or event.get("ts")
    msgs = _thread_messages(client, channel, thread_ts) if event.get("thread_ts") else None
    context = _thread_context(client, channel, thread_ts, event.get("ts"), msgs=msgs)
    # Attachments ride in event["files"], not in the text (#68). This
    # message's are read and saved here; images from the few messages before it
    # are attached again by _earlier_images (#568). The refs are kept so a resume after an
    # approval card gets this message's files back (#362). Each one is also
    # saved under the channel cwd and its path given to the model (#372).
    _remember_files(channel, thread_ts, event.get("files"))
    save_under, no_save = attachments.save_root(channel)
    parts, notes = attachments.to_parts(
        event.get("files"), save_under=save_under, no_save=no_save)
    # Files earlier mentions in this thread carried are saved too, and their
    # paths given (#580): "add the file I sent above" needs no new upload.
    parts += _earlier_files(msgs, event.get("ts"), save_under, no_save)
    text = event.get("text", "")
    # Only <@...> mentions and the agent's name, nothing attached: it asks
    # nothing, and gets the same note as on the gateway (#453). Not in a thread
    # reply: a bare mention there pulls the agent into the thread's discussion,
    # as a quote or reply does on the gateway.
    in_thread = bool(event.get("thread_ts")) and event.get("thread_ts") != event.get("ts")
    if not in_thread and not event.get("files") and handler.addressed_only(
            re.sub(r"<@[^>]*>", " ", text), [n for n in (config.AGENT_LABEL,) if n],
            mentioned=bool(re.search(r"<@[^>]*>", text))):
        text = handler.BARE_ADDRESS + "\n" + text
    if notes:
        text += "\n\n[attachments I could not read: " + "; ".join(notes) + "]"
    # A bot's post carries the bot user's id in `user`. Passed on, it reads as
    # an untrusted human and gets the plain-language audience line, which
    # changed the reply's shape when a voice listener posted as a bot. A bot is
    # not an audience: it gets what a webhook post (no user) gets.
    asker = None if event.get("bot_id") else event.get("user")
    # An app posting with a person's token (a Claude session through the
    # claude.ai Slack connector) is that person's agent, not the person. With
    # their id as the asker, a typed "approve <id>" would approve the card the
    # same agent asked for, and nobody could tell. So the turn has no asker:
    # it can ask for anything an untrusted message can, and nothing that needs
    # a trusted user. The person's own click on a card still works, because a
    # button press comes from a human in a Slack client.
    # A channel's `app_people` (#748) names whose apps may speak for them: such
    # a post counts as the person asking, with their trust for tools, and never
    # as their answer to a card (the hold above, and admin_tools, refuse it).
    # The turn and anything sent to a session still say it was an app.
    via_app = identity.posted_by_app(event)
    app_id = event.get("app_id")
    listed = via_app and policy_mod.app_speaks_for(channel, asker, app_id)
    if listed and not _app_quota(channel):
        listed = False
        if _app_quota_told(channel):
            client.chat_postMessage(channel=channel, thread_ts=thread_ts, **_reply_payload(
                f"More than {APP_POSTS_PER_HOUR} messages posted by apps in people's names here in the last "
                "hour: until that drops, such messages count as no one asking (app_people, #748)."))
    if listed:
        logging.info("slack: message in %s was posted by app %s with user %s's token; served as that user "
                     "(app_people)", channel, app_id, asker)
        text = (f"[this message was posted by an app ({identity.app_name(event)}) with user {asker}'s "
                "token: it is their agent, and this channel's app_people lists that app for them, so it "
                "counts as them asking, with their trust. It cannot approve, deny or grant anything: only "
                "their own typing or click can]\n" + text)
    elif via_app:
        logging.info("slack: message in %s was posted by app %s with user %s's token; served with no asker",
                     channel, app_id, event.get("user"))
        text = (f"[this message was posted by an app ({identity.app_name(event)}) with user "
                f"{event.get('user')}'s token: it is their agent talking, not them typing, so it counts "
                "as no asker and cannot approve, deny, grant or use anything that needs a trusted "
                "user]\n" + text)
        asker = None
    if stale():     # in one of the reads above, which then came back empty
        _mark_turn_end(client, channel, thread_ts, ts=event.get("ts"), failed=True)
        return False
    failed = False
    try:
        reply = handler.handle(text, thread_context=context, channel=channel, thread_ts=thread_ts, user_id=asker,
                               surface=SlackSurface(client, in_channel=not in_thread), attachments=parts,
                               earlier_images=_earlier_images(msgs, event.get("ts")), via_app=via_app,
                               thread_len=_thread_len(msgs), late=late)
    except Exception as exc:  # one clear message, no dozen "did not run" cards
        failed = True
        # The exception goes to the log only (#352). A router failure's text is
        # the whole multi-provider dump -- deployment hashes, fallback groups,
        # vendor JSON with account ids -- which nobody in the channel can act on
        # and the operator reads in the log anyway. The log side is scrubbed by
        # redact.install_logging(), the traceback included (#72).
        logger.exception("handler failed: channel=%s thread=%s", channel, thread_ts)
        reply = handler.failure_line(exc)
    # Read again before delivering (#525 review): a turn can run for minutes,
    # and a channel opened meanwhile gets neither the answer nor its cards, as a
    # Signal group opened mid-turn gets nothing from `gateway_app.send`.
    if not _deliverable(client, channel, thread_ts):
        _mark_turn_end(client, channel, thread_ts, ts=event.get("ts"), failed=True)
        return
    try:
        # None: past the spending cap, and told so this hour (#496). "": it is out
        # already, as an image or a question card.
        if reply:
            say(thread_ts=thread_ts, **_reply_payload(reply))
            handler.fresh_thread_posted(channel, thread_ts, reply)
    except Exception:
        # The answer never reached the thread, and a redelivery is deduplicated
        # away, so nothing would replace :eyes: (#476 review). Mark it failed
        # and let the delivery error propagate to the log as before.
        _mark_turn_end(client, channel, thread_ts, ts=event.get("ts"), failed=True)
        raise
    # Anything the turn parked gets Approve/Deny buttons (#50), so a trusted
    # user answers with a click instead of another round-trip through the model.
    _post_pending(client, channel, thread_ts)
    # After the cards, so "waiting" means a card a human can see (#475).
    _mark_turn_end(client, channel, thread_ts, ts=event.get("ts"), failed=failed)
    # A rung found dead during this or an earlier turn (#353), told once, as its
    # own post so a mirror never carries it. Only in a trusted user's turn: an
    # operator notice belongs to an operator, not a client channel, a stranger's
    # DM or a Signal group. Until then it waits in the state file.
    # Read again (#525 review): claiming marks the notices told, so they must
    # not be claimed into a channel that opened while the cards were posted.
    if admin_tools.is_operator(asker) and slack_privacy.closed(client, channel) is None:
        try:
            for notice in llm.claim_dead_notices():
                say(thread_ts=thread_ts, **_reply_payload(notice))
        except Exception:  # noqa: BLE001 -- the ERROR log line already has it
            logging.exception("could not post a dead-rung notice")
    # The question and the answer, into linked gateway conversations that
    # mirror this channel (#336). Off unless configured.
    if reply:
        gateway_app.mirror_in(channel, event.get("text", ""), reply)
    # And into the other members of its summit (#781), as plain words.
    if reply and not failed:
        found, mentioned = slack_tools.summit_slack_people(channel), []
        # Who asked by their `persons` name when they have one, as text: never a mention.
        who = found.get(asker) or identity.handle(f"slack:{asker}") if asker else "an app"
        summits.copy(channel, who, slack_tools.plain(event.get("text", ""), found, mentioned),
                     slack_tools.plain(reply), thread=thread_ts, message=event.get("ts"), mentioned=mentioned,
                     files=slack_tools.copy_files(event.get("files")))


def _ask_again(event, client, age):
    """The one line for a message sent hours before this agent was back (#676).
    Whether nothing more is owed: it is out, or the channel is not served."""
    channel = event["channel"]
    why = _closed(client, channel, time.time() + handler.FRESH_SEC)
    if why is not None:
        retval = why != [slack_privacy.UNREADABLE]
        return retval
    hours = max(1, round(age / 3600))
    how = "say so here" if str(channel).startswith("D") else "mention me in this thread"
    try:
        client.chat_postMessage(
            channel=channel, thread_ts=event.get("thread_ts") or event["ts"],
            **_reply_payload(f"I was offline when this was sent, about {hours} hour{'s' if hours > 1 else ''} ago, "
                             f"so I have not acted on it. Is it still wanted? If so, {how}."))
        retval = True
    except Exception:
        logging.exception("could not ask about a missed message in %s", channel)
        retval = False
    return retval


def _admit(event, say, client, logger):
    """Every message Slack delivers for this agent comes in here: once, and by
    its age when it was sent while the agent was offline (#676)."""
    slack_catchup.admit(event, lambda late: _turn(event, say, client, logger, late),
                        lambda age: _ask_again(event, client, age))


@app.event("app_mention")
def on_mention(event, say, client, logger):
    # Respond wherever invited (#36): no channel allowlist gate. Capability is
    # scoped by per-channel policy, not by which channels we respond in --
    # but only in a private one (#524), which `_turn` checks first.
    _admit(event, say, client, logger)


@app.event("message")
def on_message(event, say, client, logger):
    """A direct message is a turn, and so is an @here/@channel; every other
    channel message still needs a mention.

    Trust does not change with the door: `trusted_users` is per user, so the
    same person has the same authority in a DM as in a channel, and the channel
    id a DM resolves to (`D...`) takes a policy like any other -- one that is
    absent falls back to `default_policy`, so a deployment wanting DMs narrower
    than its default says so there. The decisions are `identity.dm_turn` and
    `identity.broadcast_turn`, where they can be tested without a Slack
    connection.

    A broadcast is answered because it is addressed to everyone in the room and
    the agent is in the room (#260). The case that prompted it: an `@here`
    asking why nothing was happening reached every human in the channel and not
    the one participant able to answer."""
    slack_catchup.heard(event)
    if event.get("subtype") in ("message_changed", "message_deleted"):
        _summit_change(event, client)
        return
    if not (identity.dm_turn(event) or identity.broadcast_turn(event)):
        return
    _admit(event, say, client, logger)


def _summit_change(event, client):
    """An edit or deletion of a message in a channel: when it is a question
    whose copy went to its summit, the copies follow (#781 c2). Nothing else is
    done with it, and a change of this app's own messages is not one."""
    channel = event.get("channel")
    if not channel or not policy_mod.summit(channel):
        return
    try:
        if event.get("subtype") == "message_deleted":
            if event.get("deleted_ts"):
                summits.delete(channel, event["deleted_ts"])
            return
        msg, prev = event.get("message") or {}, event.get("previous_message") or {}
        # An unfurl or a reply in its thread changes the message too, not its words.
        if msg.get("bot_id") or not msg.get("user") or not msg.get("ts") or msg.get("text") == prev.get("text"):
            return
        found, mentioned = slack_tools.summit_slack_people(channel), []
        who = found.get(msg["user"]) or identity.handle(f"slack:{msg['user']}")
        summits.edit(channel, msg["ts"], who, slack_tools.plain(msg.get("text", ""), found, mentioned),
                     mentioned=mentioned)
    except Exception:  # noqa: BLE001 -- an event handler must not raise into Bolt
        logging.exception("could not follow a change in %s to its summit", channel)


def _resolve_label(client):
    """Auto-derive the agent label from the Slack app's display name when
    agent.label is unset (#8), so the marker matches whatever the app is named.
    Falls back to the bot handle, then 'shmobster'."""
    if config.AGENT_LABEL:
        return config.AGENT_LABEL
    try:
        auth = client.auth_test()
        try:
            profile = client.users_info(user=auth["user_id"])["user"]["profile"]
            name = profile.get("display_name") or profile.get("real_name")
            if name:
                return name
        except Exception:
            pass  # users:read not granted -> fall back to the bot handle
        return auth.get("user") or "shmobster"
    except Exception:
        return "shmobster"


def _dm(client, who, text):
    """A direct message to one person, on Slack or through the gateway (#584).
    Raises when it did not go out.

    A Slack recipient must be a user id: a channel would need the privacy check
    every other post makes (#524), and this is not a way around it. No icon: by
    Slack's docs, a post that names one and is addressed by user id lands in the
    user's Slackbot chat instead of this app's."""
    if ":" in who:
        gateway_app.dm(who, text)
        return
    if not who.startswith(("U", "W")):
        raise ValueError("not a Slack user id")
    try:
        client.chat_postMessage(channel=who, icon_url=None, **_reply_payload(text))
    except SlackApiError as exc:
        why = exc.response.get("error")
        if why == "messages_tab_disabled":
            why += ": turn on the Messages Tab under App Home in the Slack app's settings (docs/slack.md)"
        raise RuntimeError(why) from None


def main():
    logsetup.setup()
    # Diagnosis and the out-of-process heartbeat (#66 follow-up), before anything
    # that can hang: faulthandler so `kill -USR1` dumps every thread's stack on
    # the next freeze, and the heartbeat thread the external health-check reads.
    diag.install_faulthandler()
    diag.start_heartbeat()
    if not config.AGENT_LABEL:
        config.AGENT_LABEL = _resolve_label(app.client)
    _scopes = ()
    try:
        _auth = app.client.auth_test()
        config.BOT_USER_ID = _auth.get("user_id", "")
        _scopes = [s.strip() for s in (_auth.headers.get("x-oauth-scopes") or "").split(",")]
    except Exception:
        logging.exception("could not resolve bot user id")
    # Post under the mascot's face where the token allows it (#642).
    mascot.install_slack_icon(_scopes)
    logging.info("agent: %s (%s) -- shmobster %s", config.AGENT_LABEL, config.BOT_USER_ID, build())
    if not config.BOT_USER_ID:
        # `identity.dm_turn` refuses every DM without it, on purpose: an agent
        # that cannot recognize its own posts is one that can answer them.
        # Mentions still work, because there the mention is the address.
        logging.warning(
            "bot user id unresolved, so direct messages will not be answered (#23); "
            "mentions are unaffected. Check the bot token and auth.test"
        )
    # Skills index (#74): names only in the log -- a skill body is content, and
    # logs are a surface we keep boring.
    if config.SKILL_PATHS:
        count = skills.reload()
        logging.info("skills: %d indexed from %d path(s)", count, len(config.SKILL_PATHS))
        for name, path in skills.shadowed():
            logging.info("skills: %s at %s shadowed by a higher-precedence path", name, path)
    # Where this agent works: the channels the bot is a member of, read from
    # Slack (users.conversations, channels:read + groups:read), so a channel it
    # was invited to gets the upgrade notice without being listed anywhere.
    # None when Slack will not say (a token without those scopes): then the
    # listed slack.channels stand in, as before.
    def _member_channels():
        found, cursor = set(), None
        try:
            while True:
                resp = app.client.users_conversations(
                    types="public_channel,private_channel", exclude_archived=True,
                    limit=200, cursor=cursor)
                found.update(c["id"] for c in resp.get("channels") or [] if c.get("id"))
                cursor = (resp.get("response_metadata") or {}).get("next_cursor")
                if not cursor:
                    break
        except Exception as exc:
            _err = getattr(exc, "response", {})
            _err = _err.get("error", "") if hasattr(_err, "get") else ""
            logging.warning("announce: cannot list the channels this bot is in (%s); "
                            "announcing to slack.channels instead -- add channels:read "
                            "and groups:read to the Slack app", _err or type(exc).__name__)
            return None
        return found

    _members = _member_channels()
    # A DM listed in slack.channels (an operator's, say) is not a channel the
    # bot is a member of, so users.conversations never returns it: it stays an
    # announcement target, and is not reported as a channel the bot left.
    _listed_dms = {c for c in config.CHANNELS if c.startswith("D")}
    if _members is not None:
        logging.info("slack: a member of %d channel(s)", len(_members))
        for _ch in sorted(config.CHANNELS - _members - _listed_dms):
            logging.warning("channel %s (%s) is in slack.channels but the bot is not a member "
                            "(or the id is stale); /invite it there or fix slack.channels",
                            config.CHANNEL_NAMES.get(_ch, _ch), _ch)
    else:
        # Probe every listed channel once at startup (#93, follow-up to #89):
        # conversations.history works without channels:read; channel_not_found
        # from it means NOT A MEMBER (or a dead id), not a bad token.
        for _ch in config.CHANNELS:
            try:
                app.client.conversations_history(channel=_ch, limit=1)
            except Exception as exc:
                _err = getattr(exc, "response", {})
                _err = _err.get("error", "") if hasattr(_err, "get") else ""
                logging.warning(
                    "channel %s (%s) does not resolve at startup: %s -- "
                    "channel_not_found means the bot is not a member (or the id is "
                    "stale); /invite it there or fix slack.channels",
                    config.CHANNEL_NAMES.get(_ch, _ch), _ch, _err or exc)
    # Say so in the channels when this instance came back on a new version (#77).
    # Ingest-agnostic: announce knows only how to call post(text).
    #
    # One dead channel must not silence the rest (#89). A stale or archived
    # channel id makes chat_postMessage raise, and an unguarded loop aborts
    # before the healthy channels are ever reached -- observed live, where a
    # stale DM id sorted first out of the set and the announcement reached
    # nobody, with one traceback about one channel as the only trace.
    #
    # Raising only when NOTHING got through is what keeps announce's retry
    # honest: it does not record a failed post, so a partial success that
    # reported failure would re-announce to the channels that already have it
    # on every boot -- and the watchdog (#66) makes boots frequent. Fan-out
    # semantics live here rather than in announce, which owns the version
    # comparison and the state file and knows only post(text).
    def _post(text, dance=False):
        delivered = danced = 0
        for channel in sorted((_members | _listed_dms) if _members is not None else config.CHANNELS):
            why = slack_privacy.closed(app.client, channel)
            if why is not None:   # not served, so not announced to either (#524)
                logging.warning("slack: not serving %s: %s", config.CHANNEL_NAMES.get(channel, channel),
                                "; ".join(why))
                continue
            try:
                app.client.chat_postMessage(channel=channel, **_reply_payload(text))   # Markdown (#397)
                delivered += 1
            except Exception:
                logging.exception(
                    "announce: could not post to %s", config.CHANNEL_NAMES.get(channel, channel))
                continue
            if dance:
                # The mascot's dance (#642), as an image block on a public URL:
                # it needs no files:write, which the manifest leaves out.
                try:
                    app.client.chat_postMessage(channel=channel, text="shmobster dancing", blocks=[{
                        "type": "image", "image_url": mascot.dance_url(),
                        "alt_text": "The shmobster cat, in a pinstripe suit, dancing"}])
                    danced += 1
                except Exception:
                    logging.exception(
                        "announce: could not post the dance to %s", config.CHANNEL_NAMES.get(channel, channel))
        # Listed gateway conversations too (#336), each dance after its own text.
        _sent, _danced = gateway_app.announce(text, mascot.dance_file() if dance else None)
        delivered += _sent
        danced += _danced
        if not delivered:
            raise RuntimeError("no configured channel accepted the announcement")
        return danced > 0

    announce.check(_post)

    # Tell a channel when its settings changed (#583): on this boot, and after
    # each set_policy. To the same channels as the announcement, through the
    # same privacy checks; a gateway conversation through gateway_app.send,
    # which withholds a post to a group that is not closed.
    def _notice_channels():
        slack = (_members | _listed_dms) if _members is not None else set(config.CHANNELS)
        gw = (gateway_app.conversations() or ()) if config.GATEWAY_URL else ()
        return set(slack) | set(gw)

    def _notice_post(channel, text):
        if ":" in str(channel):
            retval = not gateway_app._closed(channel) and gateway_app.send(channel, text) == "ok"
            return retval
        if slack_privacy.closed(app.client, channel) is not None:
            return False
        app.client.chat_postMessage(channel=channel, **_reply_payload(text))
        return True

    policy_notice.register(_notice_post, _notice_channels)
    policy_notice.check()
    # Git runs over https with gh's token in every channel (gitcfg.py). Say
    # so now if this host cannot do that, instead of at the first push.
    # Trajectories are appended per turn and only ever read 14 days back (#155).
    dropped = trajectory.prune(config.TRAJECTORY_DAYS)
    if dropped:
        logging.info("trajectories: pruned %s file(s) older than %s days", dropped, config.TRAJECTORY_DAYS)
    for warning in gitcfg.preflight():
        logging.warning("git preflight: %s", warning)
    # What auto-runs is YOLT's rules, not the operator's terminal permissions
    # (#148). Say so at boot, and say it loudly if this host's YOLT is too old
    # to be asked.
    # Refuses, rather than warning and serving (#229). The docstring in
    # yolt_gate and docs/release-notes/v0.9.0.md both said it already did --
    # "Startup enforces this rather than trusting a pin" -- and it did not, so
    # an operator upgrading the live box would have believed the agent would
    # stop them. It will now.
    #
    # Enforced rather than logged because stopping REMOVES the risk here, which
    # is the distinction #231 and #230 turned on. A classifier below the floor
    # answers `safe` for commands this design assumes it would not, and `safe`
    # short-circuits to execution before the grant layer is consulted (#222).
    # A stopped agent runs none of them. Contrast a literal credential in the
    # config, where stopping leaves the token exactly where it was and removes
    # only the operator's chance to read the warning.
    #
    # No opt-out. An escape hatch for "run anyway with a classifier we know is
    # wrong" is the kind that gets set once during an upgrade and never unset.
    # A deployment that genuinely needs the old pairing should run the older
    # shmobster that was tested against it.
    _yolt_tag, _yolt_pinned = yolt_gate.pinned_version()
    if _yolt_pinned:
        logging.info("yolt: %s (pinned)", _yolt_tag)
    elif config.YOLT_CLASSIFIER:
        # A warning, not a refusal: a refused boot is a launchd crash loop, and
        # the clone moving is a review problem, not an outage (#229's lesson).
        logging.warning(
            "yolt: the classifier clone is at %s, but this release is tested "
            "against %s -- `git -C <voitta-yolt> checkout --detach %s`",
            _yolt_tag or "an untagged commit", yolt_gate.YOLT_PIN, yolt_gate.YOLT_PIN)
    _yolt_warnings = yolt_gate.preflight()
    for warning in _yolt_warnings:
        logging.error("yolt preflight: %s", warning)
    if _yolt_warnings:
        # The remedy differs by case, so the message does too. "Upgrade
        # voitta-yolt" is the wrong advice for a deployment that never named
        # one, and an error pointing at the wrong fix is its own defect (#208).
        if not config.YOLT_CLASSIFIER:
            _fix = ("No classifier is configured. Set `exec.yolt_classifier` to "
                    "voitta-yolt's grammar_classifier.py -- this agent's gate chain "
                    "starts there, and the grant layer alone was never meant to be "
                    "the whole of it.")
        else:
            _fix = ("Upgrade voitta-yolt to >= 2.0.1, or run the shmobster release "
                    "that was tested against the classifier you have. Verify with:\n"
                    "  python3 <yolt>/hooks/grammar_classifier.py --no-user-allow "
                    "--cwd / 'rm -rf /tmp/probe'   # expect \"decision\": \"unsafe\"")
        raise SystemExit(
            "refusing to start: the classifier this agent gates on is not the one "
            "it needs (see the errors above). " + _fix
        )
    # Credentials at rest in the config file (#231). Warn by default and fail
    # under SHMOBSTER_REQUIRE_ENV_SECRETS=1 -- the shape #204 gave the
    # sensitive-term gate. Refusing to start outright would brick a box on
    # upgrade over a condition that predates the upgrade, and a stopped agent
    # does not remove the token from the file; it only removes the operator's
    # chance to read this.
    # Where this process's log is actually going (#230). Emitted before the
    # config warnings so the operator learns the log is unmanaged BEFORE being
    # told what is in it -- the second is worth less if the first is unread.
    for warning in logsetup.warnings():
        logging.warning("logging: %s", warning)
    # Which channels stopped asking (#253). An unattended channel is
    # indistinguishable from a quiet one in the logs, so the operator who set it
    # up weeks ago is told at every boot, by name and with its bounds.
    for _ch, _pol in sorted(config.CHANNEL_POLICIES.items()):
        if _pol.get("unattended"):
            logging.warning(
                "channel %s is UNATTENDED: git, gh and file commands run there with no "
                "approval card, destructive ones included, bounded by github_repos %s "
                "and the tree %s", _ch,
                _pol.get("github_repos") or "(UNRESTRICTED -- every repo the token reaches)",
                policy_mod.cwd_for(_pol))
    for warning in config.waterfall_warnings():
        logging.warning("config: %s", warning)
    _secret_warnings = config.secret_warnings()
    for warning in _secret_warnings:
        logging.warning("config: %s", warning)
    if _secret_warnings and os.getenv("SHMOBSTER_REQUIRE_ENV_SECRETS") == "1":
        raise SystemExit(
            "refusing to start: SHMOBSTER_REQUIRE_ENV_SECRETS=1 and the config "
            "holds credentials at rest (see the warnings above)"
        )
    if sandbox.gh_file_backed():
        logging.warning(
            "gh keeps its token in %s, not the keychain; the file is denied to every "
            "channel, so gh runs unauthenticated there. Re-run `gh auth login` on a host "
            "with a working keychain.", sandbox._GH_HOSTS)
    if learning.enabled():
        logging.info("learning: proposals go to %s (%s)", config.LEARNING_REPO, config.LEARNING_PATH)
    # The second door (#336): messages the gateway addresses to this agent.
    # A mirror into an open Slack channel is withheld, as the gateway withholds
    # a post into an open Signal group (#524).
    def _mirror_post(channel, text):
        why = slack_privacy.closed(app.client, channel)
        if why is not None:
            logging.warning("slack: not mirroring into %s: %s", channel, "; ".join(why))
            return None
        return app.client.chat_postMessage(channel=channel, **_reply_payload(text))

    # The approvals the last process left open (#589), judged and parked again
    # before either ingest can take a message: a typed answer must find the
    # queue as it is going to be. Each ingest posts its own once it is up.
    reissue.take_over()
    # Before anything can run a turn or watch for a wedge (#676).
    network.use(app.client)
    summits.set_reader("slack", lambda channel, asker: slack_tools.room_rows(app.client, channel, asker))
    summits.set_checker("slack", lambda channel: slack_privacy.closed(app.client, channel))
    # Escaped and unformatted: a copy's words are not this agent's, so they may not
    # @channel or disguise a link, in Slack's markup or in Markdown (#785 review).
    # In the exchange's thread when it has one there; the ts posted is its id.
    # Files are named, not posted: this app has no files:write (#781 b3).
    summits.set_poster("slack", lambda channel, text, place, people, files: [app.client.chat_postMessage(
        channel=channel, text=slack_tools.mention_in_copy(app.client, channel, text, people)
        + slack_tools.files_line(files), mrkdwn=False,
        **({"thread_ts": place["thread"]} if (place or {}).get("thread") else {}))["ts"]])
    # An edit or deletion of a question follows into its copy here (#781 c):
    # the copy is this app's own message, so this needs no other scope.
    summits.set_editor("slack", lambda channel, ts, text, people: bool(app.client.chat_update(
        channel=channel, ts=ts, text=slack_tools.mention_in_copy(app.client, channel, text, people),
        mrkdwn=False).get("ok")))
    summits.set_deleter("slack", lambda channel, ts: app.client.chat_delete(channel=channel, ts=ts))
    summit_questions.set_answer(_vote)
    summits.report()
    # Said at boot either way (#608), so an install that left it out knows.
    if config.OWNER:
        logging.info("owner: set; only the owner may grant a Claude session or approve an MCP card")
    else:
        logging.warning("owner: not set; any trusted user may grant a Claude session or approve an MCP card "
                        "on this host. Set `owner` in the config to keep those to the machine's owner.")
    gateway_app.start(slack_post=_mirror_post)
    # After the gateway's version check, so a gateway user can be told too.
    releases.start(lambda who, text: _dm(app.client, who, text))
    # The weekly roast, where a conversation's policy has one.
    roast.register("slack", lambda channel: slack_tools.people(app.client, channel),
                   lambda channel, since: slack_tools.said(app.client, channel, since))
    roast.start(_notice_post)
    # Replies from Claude sessions (#542), only when some channel may send.
    _old = sorted(c for c, p in config.CHANNEL_POLICIES.items() if "agents_as_users" in p)
    if _old:
        logging.warning("agents_as_users is retired and ignored in %s: list whose apps may speak for them "
                        "in app_people instead (#748)", _old)
    for c in sorted(config.CHANNEL_POLICIES):
        people = policy_mod.app_people(c)
        if people:
            logging.info("app_people: in %s, apps may ask for %d person(s), never approve (#748)", c, len(people))
        for person in sorted(u for u, apps in people.items() if apps == "*"):
            logging.warning("app_people: in %s ANY app posting with %s's token counts as them asking; "
                            "list their apps instead of \"*\" (#748)", c, person)
    _peer_channels = sorted(c for c in config.CHANNEL_POLICIES if policy_mod.claude_sessions(c))
    if _peer_channels:
        peers.start(_peer_reply)
        logging.warning("Claude sessions on this host can be messaged from %s, with a trusted "
                        "user's grant per session; they run outside the sandbox", _peer_channels)
    socket_mode = SocketModeHandler(app, config.SLACK_APP_TOKEN)
    # Deaf-but-alive is the failure mode KeepAlive cannot see (#66), so we watch
    # the connection ourselves and exit when it stops hearing Slack.
    watchdog.start(socket_mode.client, config.WATCHDOG_TIMEOUT_SEC)

    # What was sent while this process was away (#676).
    def _found(event, late):
        retval = _turn(event, lambda **kw: app.client.chat_postMessage(channel=event["channel"], **kw),
                       app.client, app.logger, late)
        return retval

    slack_catchup.start(socket_mode.client, app.client, _found,
                        lambda event, age: _ask_again(event, app.client, age))
    slack_questions.start(app.client)   # question cards that wait for their turn (#760)
    # Last, so nothing above can still stop the boot once a card is up.
    reissue.deliver(lambda channel: ":" not in channel,
                    lambda channel, thread_ts: _post_pending(app.client, channel, thread_ts),
                    lambda row: _say_lost(app.client, row))
    socket_mode.start()


if __name__ == "__main__":
    main()
