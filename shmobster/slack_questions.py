"""Question cards in Slack (#742): posting them, and what a press does.

Apart from `slack_app` for the reason `slack_blocks` is: that module cannot be
imported offline, and who may press what has to be testable. `questions` owns
the set and the record.

Only the person who was asked may press, trusted or not: an answer approves
nothing. Every post here reads the channel's privacy first (#524)."""
import logging
import re

from . import config, peers, policy as policy_mod, questions, slack_blocks, slack_privacy

_USER = re.compile(r"^(?:<@)?([UW][A-Z0-9]+)(?:\|[^>]*)?>?$")


def _is_member(client, channel, user_id):
    """Whether this person is in the channel; None when Slack will not say."""
    try:
        cursor = None
        while True:
            resp = client.conversations_members(channel=channel, limit=200, cursor=cursor)
            if user_id in (resp.get("members") or []):
                return True
            cursor = (resp.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                return False
    except Exception:  # noqa: BLE001 -- unknown is an answer here
        logging.info("questions: could not read the members of %s", channel, exc_info=True)
        return None


def _post_card(client, s):
    """Post the card the set is at. Returns its ts; raises when it did not go out."""
    text, blocks = slack_blocks.step(s)
    where = {} if s.get("in_channel") else {"thread_ts": s["thread_ts"]}
    resp = client.chat_postMessage(channel=s["channel"], text=text, blocks=blocks, **where)
    retval = resp["ts"]
    return retval


def _rewrite(client, s, ts, text, blocks):
    """Replace a card that has done its work. Whether it was replaced."""
    try:
        client.chat_update(channel=s["channel"], ts=ts, text=text, blocks=blocks)
        retval = True
    except Exception:  # noqa: BLE001 -- a card left as it was says so when pressed
        logging.exception("questions: could not rewrite a card of [%s]", s["id"])
        retval = False
    return retval


def _ask(client, args, ctx):
    channel, thread_ts = ctx.get("channel"), ctx.get("thread_ts")
    items, why = questions.parse(args.get("questions"))
    if why:
        return f"NOT asked: {why}."
    title = args.get("title") or ""
    if title:
        title, why = questions._text(title, questions.MAX_TITLE, "the title")
        if why:
            return f"NOT asked: {why}."
    m = _USER.match(str(args.get("person") or ctx.get("user_id") or "").strip())
    if not m:
        return "NOT asked: give the person's Slack user id (U...). This turn has no asker to fall back on."
    person = m.group(1)
    if person == config.BOT_USER_ID:
        return "NOT asked: that is your own user id."
    if _is_member(client, channel, person) is False:
        return f"NOT asked: <@{person}> is not in this channel, so they could not see the card."
    session = args.get("session") or None
    if session and not policy_mod.claude_sessions(channel):
        return peers.OFF
    if session and session not in peers.grants(channel):
        return f"REFUSED: this channel has no grant for session '{session}'."
    s = questions.new(items, channel, thread_ts, person, title, session, bool(ctx.get("in_channel")))
    for at in range(len(items)):
        if not slack_blocks.question_fits({**s, "at": at}):
            return f"NOT asked: question {at + 1} is too long for a card once Slack encodes it. Shorten it."
    # Held by thread and person, so two calls at once cannot both find none open.
    slot = f"{channel}:{thread_ts}:{person}"
    if not questions.hold(slot):
        return "NOT asked: another set for this person is being posted in this thread right now."
    try:
        already = questions.open_for(channel, thread_ts, person)
        if already:
            return (f"NOT asked: <@{person}> still has questions open in this thread [{already['id']}]. Wait for "
                    "those answers, or take the set back with withdraw_questions first.")
        why = slack_privacy.closed(client, channel)
        if why is not None:
            return f"NOT asked: {channel} is not served ({'; '.join(why)})."
        # Saved before the card is up: a press on a card whose set is unknown goes nowhere.
        if not questions.save(s):
            return "NOT asked: the questions could not be saved on this host."
        try:
            s["card_ts"] = _post_card(client, s)
        except Exception as exc:  # noqa: BLE001 -- the model is told
            logging.exception("questions: could not post the first card of [%s]", s["id"])
            questions.drop(s["id"])
            return f"NOT asked: Slack did not take the card ({exc.__class__.__name__})."
        questions.save(s)
    finally:
        questions.release(slot)
    logging.info("questions: asked [%s] in %s, %d question(s)", s["id"], channel, len(items))
    where = f"go to session '{session}'" if session else "arrive in this thread as a new turn"
    place = "in the channel" if s["in_channel"] else "in this thread"
    retval = (f"Asked <@{person}>, set [{s['id']}]: the first card is up {place}. Once they confirm, the answers {where}. "
              "The card says it all and the request gets a check mark, so do not announce it: unless something "
              f"else in the request still needs an answer, end this turn now with only the word {questions.QUIET} "
              "(nothing is posted then).")
    return retval


def _withdraw(client, args, ctx):
    set_id = str(args.get("set_id") or "").strip().strip("[]")
    if not set_id:   # the id was in the result of an earlier turn's call, which later turns do not see
        found = questions.open_in(ctx.get("channel"), ctx.get("thread_ts"))
        if len(found) != 1 or found[0]["thread_ts"] != ctx.get("thread_ts"):
            rows = [f"[{s['id']}] for <@{s['person']}>: {s['title'] or s['items'][0]['question']}" for s in found]
            retval = ("Nothing withdrawn. Open in this channel, call again with the set_id of the one meant:\n"
                      + "\n".join(rows) if rows else "no questions are open in this channel")
            return retval
        set_id = found[0]["id"]
    if not questions.hold(set_id):
        return "NOT withdrawn: the person is answering one of these questions right now."
    try:
        s = questions.get(set_id, ctx.get("channel"))
        if s is None:
            return f"no set [{set_id}] is open in this channel"
        if not questions.drop(set_id):
            return "NOT withdrawn: this could not be saved on this host."
        if s.get("card_ts") and slack_privacy.closed(client, s["channel"]) is None:
            _rewrite(client, s, s["card_ts"], *slack_blocks.question_note(
                s, "These questions were withdrawn. Nothing more is needed here."))
    finally:
        questions.release(set_id)
    retval = f"Withdrawn. The answers so far:\n{questions.as_text(s)}"
    return retval


def dispatch(name, args, client, ctx):
    if client is None:
        return "question cards are only available in Slack"
    retval = _ask(client, args, ctx) if name == "ask_questions" else _withdraw(client, args, ctx)
    return retval


def _whisper(client, body, text):
    """A line only the person who pressed sees, beside the card: Slack shows one with a
    `thread_ts` only inside that thread, so a card in the channel gets none."""
    msg = body["message"]
    in_thread = msg.get("thread_ts") and msg["thread_ts"] != msg["ts"]
    try:
        client.chat_postEphemeral(channel=body["channel"]["id"], user=body["user"]["id"], text=text,
                                  **({"thread_ts": msg["thread_ts"]} if in_thread else {}))
    except Exception:  # noqa: BLE001 -- the card is untouched either way
        logging.exception("questions: could not answer a press")


def _typed(body, set_id, at):
    """What is in the card's own-words box, from the press's state."""
    vals = (((body.get("state") or {}).get("values") or {}).get(slack_blocks.words_block(set_id, at)) or {})
    retval = ((vals.get(slack_blocks.WORDS) or {}).get("value") or "").strip()
    return retval


def _ticked(body, set_id, at):
    """Which checkboxes are on, from the press's state."""
    vals = (((body.get("state") or {}).get("values") or {}).get(slack_blocks.ticks_block(set_id, at)) or {})
    retval = [int(o["value"]) for o in (vals.get(slack_blocks.TICKS) or {}).get("selected_options") or []]
    return retval


def _go(client, body, s, at, done, answered=None):
    """Show the set's card `at`. Returns what the pressed one is to become, as
    (set, text, blocks), or None when the new card did not go out: then the
    pressed one keeps its buttons, and pressing it again tries again. In a channel
    the pressed card itself becomes the next one (#749), so nothing is posted."""
    s = {**s, "at": at}
    if s.get("in_channel"):
        questions.save(s)
        retval = (s, *slack_blocks.step(s, answered))
        return retval
    try:
        s["card_ts"] = _post_card(client, s)
    except Exception:  # noqa: BLE001 -- said to the person who pressed
        logging.exception("questions: could not post the next card of [%s]", s["id"])
        _whisper(client, body, "I could not show the next step. If no new card comes, please press the button again.")
        return None
    questions.save(s)
    retval = (s, *done(s))
    return retval


# Seconds a press waits for the one before it, and then is told so. Never dropped
# in silence: while Slack was slow, presses on a card already on show were.
_WAIT = 5


def press(body, client, action):
    """One press on a question card or on the list of answers. Returns the set
    once its answers are confirmed, for the ingest to deliver; else None."""
    channel, kind = body["channel"]["id"], action.get("action_id") or ""
    why = slack_privacy.closed(client, channel)
    if why is not None:   # nothing is posted there; the set stays, and the card works once it is private
        logging.warning("questions: ignored a press in %s: %s", channel, "; ".join(why))
        return None
    value = (action.get("selected_option") or {}).get("value") if kind == "question_change" else action.get("value")
    set_id, _, rest = str(value or "").partition(":")
    if not questions.hold(set_id, _WAIT):
        logging.warning("questions: a press on [%s] came while another was still being handled", set_id)
        _whisper(client, body, "I am still working on your last press. Please press again in a moment.")
        return None
    try:
        confirmed, old = _pressed(body, client, kind, set_id, rest)
    finally:
        questions.release(set_id)
    # After the release: the new card is on show, and a slow answer from Slack
    # to this must not hold up a press on it.
    if old is not None:
        s, text, blocks = old
        moved = _rewrite(client, s, body["message"]["ts"], text, blocks)
        if not moved and s.get("in_channel"):
            _whisper(client, body, "I could not show the next step. If the card does not change, please press "
                                   "the button again.")
    if confirmed is not None and confirmed.get("in_channel"):
        _list_in_thread(client, confirmed)
    return confirmed


def _list_in_thread(client, s):
    """The confirmed answers, where they were asked for: whoever asked reads that
    thread, and the card with them is out in the channel."""
    try:
        client.chat_postMessage(channel=s["channel"], thread_ts=s["thread_ts"],
                                text=slack_blocks.answers_text(s, True), blocks=slack_blocks.answers(s, True))
    except Exception:  # noqa: BLE001 -- the card in the channel has them
        logging.exception("questions: could not post the answers of [%s] in its thread", s["id"])


def _pressed(body, client, kind, set_id, rest):
    """press(), while it has the set: (the confirmed set or None, what the
    pressed card is to become or None)."""
    nothing = (None, None)
    s = questions.get(set_id, body["channel"]["id"])
    if s is None:
        _whisper(client, body, "These questions are no longer open.")
        return nothing
    if body["user"]["id"] != s["person"]:
        _whisper(client, body, f"These questions are for <@{s['person']}>, so your press changed nothing. "
                               "You can write in the thread instead.")
        return nothing
    last = len(s["items"])
    shown = last if kind in ("question_change", "question_confirm") else int(rest.partition(":")[0])
    # Or the next one due: its card can be up without this process knowing,
    # when Slack posted it but its answer never came back. The one card in a
    # channel is always the newest, so whatever it shows can be answered.
    if not s.get("in_channel") and shown not in (s["at"], questions.next_at(s)):
        _whisper(client, body, "That card is already done. Please use the newest card in this thread.")
        return nothing
    if kind == "question_confirm":
        text, blocks = slack_blocks.answers_text(s, True), slack_blocks.answers(s, True)
        if not _rewrite(client, s, body["message"]["ts"], text, blocks):
            _whisper(client, body, "I could not record that. Please press Confirm again.")
            return nothing
        questions.drop(set_id)
        logging.info("questions: [%s] is confirmed", set_id)
        return (s, None)
    if kind == "question_change":
        old = _go(client, body, s, int(rest), lambda n: slack_blocks.question_note(
            n, f"Changing the answer to question {n['at'] + 1}. The list comes again after it."))
        return (None, old)
    note = _typed(body, set_id, shown)
    picked = _ticked(body, set_id, shown) if kind == "question_send" else [int(rest.partition(":")[2])]
    if not picked and not note:
        _whisper(client, body, "There is no answer yet. Pick an option, or write in the box and then press Send.")
        return nothing
    s = questions.answered(s, shown, picked, note)
    # On disk before the card says "Got it".
    if not questions.save(s):
        _whisper(client, body, "I could not save your answer. Please press the button again.")
        return nothing
    logging.info("questions: [%s] question %d of %d is answered", set_id, shown + 1, last)
    old = _go(client, body, s, questions.next_at(s), lambda n: slack_blocks.question_done(n, shown), shown)
    return (None, old)
