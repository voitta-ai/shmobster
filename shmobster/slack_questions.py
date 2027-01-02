"""Question cards in Slack (#742): posting them, and what a press does.

Apart from `slack_app` for the reason `slack_blocks` is: that module cannot be
imported offline, and who may press what has to be testable. `questions` owns
the set and the record.

Only the person who was asked may press, trusted or not: an answer approves
nothing. Every post here reads the channel's privacy first (#524)."""
import logging
import re
import threading
import time

from . import config, peers, policy as policy_mod, questions, redact, slack_blocks, slack_privacy, summit_questions

_CHANNEL = re.compile(r"^(?:<#)?([CG][A-Z0-9]+)(?:\|[^>]*)?>?$")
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


def _put(send, blocks, **where):
    """Send a card. Slack fetches its picture itself and refuses the whole card when it
    cannot, so then the card goes out without the picture (#763)."""
    try:
        retval = send(blocks=blocks, **where)
    except Exception as exc:
        plain = slack_blocks.without_picture(blocks)
        # Slack's own code for it, never the text: after any other failure the card may be up.
        code = (getattr(exc, "response", None) or {}).get("error")
        if plain == blocks or code != "invalid_blocks":
            raise
        logging.warning("questions: Slack refused a card with its picture; sending it without")
        retval = send(blocks=plain, **where)
    return retval


def _post_card(client, s):
    """Post the card the set is at. Returns its ts; raises when it did not go out."""
    text, blocks = slack_blocks.step(s)
    where = {} if s.get("in_channel") else {"thread_ts": s["thread_ts"]}
    resp = _put(client.chat_postMessage, blocks, channel=s["channel"], text=text, **where)
    retval = resp["ts"]
    return retval


def _rewrite(client, s, ts, text, blocks):
    """Replace a card that has done its work. Whether it was replaced."""
    try:
        _put(client.chat_update, blocks, channel=s["channel"], ts=ts, text=text)
        retval = True
    except Exception:  # noqa: BLE001 -- a card left as it was says so when pressed
        logging.exception("questions: could not rewrite a card of [%s]", s["id"])
        retval = False
    return retval


def _target(args, here):
    """(the channel the card goes in, None), or (None, why it cannot go there) (#774)."""
    named = str(args.get("channel") or "").strip()
    m = _CHANNEL.match(named)
    if not named or named == here or (m and m.group(1) == here):
        retval = (here, None)
    elif m and here in policy_mod.question_requests_from(m.group(1)):
        retval = (m.group(1), None)
    else:
        may = ", ".join(f"<#{c}>" for c in policy_mod.question_targets(here)) or "none"
        retval = (None, f"cards asked for here cannot go to that channel. The ones that allow it: {may}. The "
                        "operator lists this channel in question_requests_from of the other channel's policy entry")
    return retval


def _ask(client, args, ctx):
    here, thread_ts = ctx.get("channel"), ctx.get("thread_ts")
    channel, why = _target(args, here)
    if why:
        return f"NOT asked: {why}."
    away = channel != here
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
        place = f"<#{channel}>" if away else "this channel"
        return f"NOT asked: <@{person}> is not in {place}, so they could not see the card."
    session = args.get("session") or None
    if session and not policy_mod.claude_sessions(here):
        return peers.OFF
    if session and session not in peers.grants(here):
        return f"REFUSED: this channel has no grant for session '{session}'."
    # An app's post is a person's agent asking on their behalf: it reads the answers itself (#777).
    then = args.get("then") if isinstance(args.get("then"), str) and not ctx.get("via_app") and not session else ""
    then = redact.scrub(then).strip()[:questions.MAX_THEN]
    s = questions.new(items, channel, thread_ts, person, title, session, away or bool(ctx.get("in_channel")),
                      here if away else None, then or None)
    for at in range(len(items)):
        if not slack_blocks.question_fits({**s, "at": at}):
            return f"NOT asked: question {at + 1} is too long for a card once Slack encodes it. Shorten it."
    # Held by thread and person, so two calls at once cannot both find none open.
    slot = f"{channel}:{thread_ts}:{person}"
    if not questions.hold(slot):
        return "NOT asked: another set for this person is being posted in this thread right now."
    line = _line(channel) if policy_mod.question_queue(channel) else None
    if line and not questions.hold(line, _WAIT):
        questions.release(slot)
        return "NOT asked: another card is being posted in this channel right now. Try again."
    try:
        already = questions.open_for(channel, thread_ts, person)
        if already:
            return (f"NOT asked: <@{person}> still has questions open in this thread [{already['id']}]. Wait for "
                    "those answers, or take the set back with withdraw_questions first.")
        why = slack_privacy.closed(client, channel)
        if why is not None:
            return f"NOT asked: {channel} is not served ({'; '.join(why)})."
        if line and (questions.shown(channel) or questions.waiting(channel)):
            s = questions.queued(s, first=args.get("urgent") is True)
            if not questions.save(s):
                return "NOT asked: the questions could not be saved on this host."
            logging.info("questions: queued [%s] in %s, %d question(s)", s["id"], channel, len(items))
            retval = (f"Queued for <@{person}>, set [{s['id']}]: <#{channel}> shows one card at a time. The queue "
                      f"now:\n{_queue_rows(channel, here)}\nThe card goes up by itself when it is due, so do not ask "
                      "again. Tell the asker in one short line that it is queued, and after how many others.")
            return retval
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
        if line:
            questions.release(line)
        questions.release(slot)
    logging.info("questions: asked [%s] in %s, %d question(s)", s["id"], channel, len(items))
    summit_questions.follow_soon(s["id"], channel)
    where = (f"go to session '{session}'" if session else "arrive in this thread as a new turn" if then else
             "are posted in this thread for whoever asked, and you do nothing with them")
    place = f"in <#{channel}>" if away else "in the channel" if s["in_channel"] else "in this thread"
    retval = (f"Asked <@{person}>, set [{s['id']}]: the first card is up {place}. Once they confirm, the answers {where}. "
              "The card says it all and the request gets a check mark, so do not announce it: unless something "
              f"else in the request still needs an answer, end this turn now with only the word {questions.QUIET} "
              "(nothing is posted then).")
    return retval


def _withdraw(client, args, ctx):
    set_id = str(args.get("set_id") or "").strip().strip("[]")
    if not set_id:   # the id was in the result of an earlier turn's call, which later turns do not see
        found = questions.open_in(ctx.get("channel"), ctx.get("thread_ts"))
        asked = [(questions.home(s), s["thread_ts"]) for s in found]
        if asked != [(ctx.get("channel"), ctx.get("thread_ts"))]:
            rows = [f"[{s['id']}] for <@{s['person']}>: {s['title'] or s['items'][0]['question']}" for s in found]
            retval = ("Nothing withdrawn. Open in this channel, call again with the set_id of the one meant:\n"
                      + "\n".join(rows) if rows else "no questions are open in this channel")
            return retval
        set_id = found[0]["id"]
    if not questions.hold(set_id):
        return "NOT withdrawn: the person is answering one of these questions right now."
    try:
        s = questions.find(set_id, ctx.get("channel"))
        if s is None:
            return f"no set [{set_id}] is open in this channel"
        if s.get("stale") and slack_privacy.closed(client, s["channel"]) is None:
            _take_down(client, s)
        if not questions.drop(set_id):
            return "NOT withdrawn: this could not be saved on this host."
        if s.get("card_ts") and slack_privacy.closed(client, s["channel"]) is None:
            _rewrite(client, s, s["card_ts"], *slack_blocks.question_note(
                s, "These questions were withdrawn. Nothing more is needed here."))
    finally:
        questions.release(set_id)
    summit_questions.follow_soon(set_id, s["channel"])
    advance(client, s["channel"])
    retval = f"Withdrawn. The answers so far:\n{questions.as_text(s)}"
    return retval


def _line(channel):
    """The name under which a channel's queue is held."""
    retval = f"queue:{channel}"
    return retval


def _queue_rows(channel, here):
    """The channel's sets in order, for a reader in `here`. Seen from another channel, a set
    that was not asked for there is counted and not described (#774)."""
    rows = []
    for s in questions.shown(channel) + questions.waiting(channel):
        if here not in (channel, questions.home(s)):
            rows.append(f"- {'waiting' if s.get('waiting') else 'open'}: a set that was not asked for here")
            continue
        given = sum(a is not None for a in s["answers"])
        rows.append(f"- {'waiting' if s.get('waiting') else 'open'} [{s['id']}] for <@{s['person']}>: "
                    f"{s['title'] or s['items'][0]['question']} ({given} of {len(s['items'])} answered)")
    retval = "\n".join(rows)
    return retval


def _queue(client, args, ctx):
    channel, first = ctx.get("channel"), str(args.get("next") or "").strip().strip("[]")
    if first:
        if not questions.hold(first, _WAIT):
            return "Not moved: that set is being posted or changed right now."
        try:
            s = questions.find(first, channel)
            if s is None or not s.get("waiting"):
                return f"Not moved: no set [{first}] is waiting in this channel."
            if not questions.save(questions.queued(s, first=True)):
                return "Not moved: this could not be saved on this host."
        finally:
            questions.release(first)
    parts = []
    for c in [channel] + sorted(questions.asked_from(channel) | set(policy_mod.question_targets(channel))):
        name = "this channel" if c == channel else f"<#{c}>"
        head = (f"One card at a time in {name}." if policy_mod.question_queue(c) else
                f"{name[0].upper()}{name[1:]} has no queue: every card goes up at once.")
        parts.append(f"{head}\n{_queue_rows(c, channel) or 'No questions are open or waiting.'}")
    retval = "\n\n".join(parts)
    return retval


def _post_waiting(client, set_id, channel):
    """Put up the card of a set that waits. Whether it is up."""
    if not questions.hold(set_id):
        return False
    try:
        s = questions.get(set_id, channel)
        if s is None or not s.get("waiting"):
            return False
        up = questions.due(s)
        # Saved first, as in _ask: were it the other way round, a failed save would post it again and again.
        if not questions.save(up):
            return False
        try:
            up["card_ts"] = _post_card(client, up)
        except Exception as exc:  # noqa: BLE001 -- tried again by the next look
            logging.warning("questions: could not post the queued card of [%s]: %s", set_id, type(exc).__name__)
            questions.save(s)
            return False
        questions.save(up)
    finally:
        questions.release(set_id)
    logging.info("questions: the queued set [%s] is up in %s", set_id, channel)
    summit_questions.follow_soon(set_id, channel)
    return True


def advance(client, channel):
    """Put up the next waiting card, if no card is open in the channel (#760). Where the
    queue was turned off meanwhile, all of them. Never raises: whoever calls it has
    done its own work, and `_loop` looks again."""
    try:
        if not questions.waiting(channel) or slack_privacy.closed(client, channel) is not None:
            return
        if not questions.hold(_line(channel), _WAIT):
            return
        try:
            for s in questions.waiting(channel):
                if policy_mod.question_queue(channel) and questions.shown(channel):
                    break
                # One that cannot be posted does not hold up the ones behind it.
                _post_waiting(client, s["id"], channel)
        finally:
            questions.release(_line(channel))
    except Exception:  # noqa: BLE001
        logging.exception("questions: could not go on with the queue of %s", channel)


def _ask_again(client, set_id, channel):
    """Take down a card that nobody answered for a day, and put its set at the back of the
    queue. The answers given so far stay."""
    if not questions.hold(set_id):
        return
    try:
        s = questions.get(set_id, channel)
        if s is None or s.get("waiting") or not questions.is_overdue(s):
            return
        if not questions.save(questions.queued(s)):
            return
        logging.info("questions: no answer to [%s] for a day, so it is asked again", set_id)
        if s.get("card_ts"):
            _rewrite(client, s, s["card_ts"], *slack_blocks.question_note(
                s, "No answer for a day, so this card is closed. The questions come again on a new card, "
                   "with the answers given so far."))
    finally:
        questions.release(set_id)


def _is_card(m, set_id):
    """Whether a message is a card of this set: this agent's own post, with a block named after
    the set. The words in it prove nothing, since anyone can write the id."""
    named = [b for b in m.get("blocks") or [] if f"_{set_id}" in str(b.get("block_id"))]
    retval = bool(named and config.BOT_USER_ID) and m.get("user") == config.BOT_USER_ID
    return retval


def _newer(client, s):
    """What came into the channel after the card: (how many messages, the ts of a copy of this
    card or None). Replies in threads do not count, and neither do the lines for who joined or left."""
    count, copy, cursor = 0, None, None
    while True:   # to the end: a copy may be anywhere, and the card is there for a day at most
        resp = client.conversations_history(channel=s["channel"], oldest=s["card_ts"], limit=200, cursor=cursor)
        for m in resp.get("messages") or []:
            if m.get("ts") == s["card_ts"]:
                continue
            count += m.get("subtype") not in ("channel_join", "channel_leave", "group_join", "group_leave")
            if copy is None and _is_card(m, s["id"]):
                copy = m["ts"]
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    return count, copy


def _move_to(client, s, ts):
    """Make the card at `ts` the set's card, and take the one before it down. Returns the set,
    or None when that could not be saved. The one before is on record until it is down, so a
    restart in between leaves none behind."""
    s = {**s, "stale": (s.get("stale") or []) + [s["card_ts"]], "card_ts": ts, "moved": time.time()}
    if not questions.save(s):
        return None
    retval = _take_down(client, s)
    return retval


def _take_down(client, s):
    """Remove the cards that the set's card replaced. Returns the set, which keeps on record
    those that Slack would neither delete nor change."""
    left = []
    for ts in s["stale"]:
        try:
            client.chat_delete(channel=s["channel"], ts=ts)
        except Exception as exc:  # noqa: BLE001 -- then it says so itself
            logging.warning("questions: could not delete a moved card of [%s]: %s", s["id"], type(exc).__name__)
            if "message_not_found" not in str(exc) and not _rewrite(client, s, ts, *slack_blocks.question_note(
                    s, "This card is further down in the channel now.")):
                left.append(ts)
    retval = {**s, "stale": left}
    questions.save(retval)
    return retval


def _bring_down(client, set_id, channel):
    """Put a buried card at the bottom of the channel again (#766). Slack cannot move a message,
    so it is posted anew, which notifies the person, and then the old one is deleted."""
    if not questions.hold(set_id):
        return
    try:
        s = questions.get(set_id, channel)
        if s is None or s.get("waiting"):
            return
        if s.get("stale"):
            s = _take_down(client, s)
        if not questions.may_move(s):
            return
        count, copy = _newer(client, s)
        # Slack posted it the last time, but its answer never came back.
        if copy:
            _move_to(client, s, copy)
            return
        if count < questions.BURIED:
            return
        # The hour counts from here even if Slack refuses, so that nothing is tried every minute.
        s = {**s, "moved": time.time()}
        if not questions.save(s):
            return
        ts = _post_card(client, s)
        if _move_to(client, s, ts) is None:
            _take_down(client, {**s, "stale": (s.get("stale") or []) + [ts]})   # the old card stays the one
            return
        logging.info("questions: the card of [%s] was buried; it is at the bottom again", set_id)
    finally:
        questions.release(set_id)


def look(client):
    """One look at every channel's queue: cards that are overdue or buried, and the next one due."""
    for channel in questions.channels():
        try:
            if policy_mod.question_queue(channel) and slack_privacy.closed(client, channel) is None:
                for s in questions.shown(channel):
                    if questions.is_overdue(s):
                        _ask_again(client, s["id"], channel)
                    elif s.get("stale") or questions.may_move(s):
                        _bring_down(client, s["id"], channel)
        except Exception:  # noqa: BLE001 -- one channel must not cost the others
            logging.exception("questions: could not look at the queue of %s", channel)
        advance(client, channel)
    try:
        summit_questions.follow_all()
    except Exception:  # noqa: BLE001 -- this loop also keeps the queues going
        logging.exception("questions: could not look at the polls")


_LOOK = 60      # seconds between looks; a confirmed or withdrawn card goes on at once


def _loop(client):
    while True:
        look(client)
        time.sleep(_LOOK)


def start(client):
    """Keep the queues going in the background, from what the state file holds."""
    threading.Thread(target=_loop, args=(client,), name="questions", daemon=True).start()


def dispatch(name, args, client, ctx):
    if client is None:
        return "question cards are only available in Slack"
    retval = {"ask_questions": _ask, "withdraw_questions": _withdraw, "question_queue": _queue}[name](client, args, ctx)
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
    s = {**s, "at": at, "touched": time.time()}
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
    summit_questions.follow_soon(set_id, channel)
    if confirmed is not None and confirmed.get("in_channel"):
        _list_in_thread(client, confirmed)
    if confirmed is not None:
        advance(client, channel)
    return confirmed


def vote(client, set_id, channel, showing, choice, still):
    """A vote on a poll of this set in another member of its summit (#781 d), as a press by
    the person it is for: `summit_questions` has checked that it is theirs. It counts only
    while the card shows what the poll did and `still()` is true. Returns what press() does."""
    s = questions.get(set_id, channel)
    if s is None or not s.get("card_ts"):
        return None
    body = {"channel": {"id": channel}, "user": {"id": s["person"]}, "vote": (showing, still),
            "message": {"ts": s["card_ts"], "thread_ts": None if s.get("in_channel") else s["thread_ts"]}}
    if choice == summit_questions.SEND:
        action = {"action_id": "question_confirm", "value": set_id}
    elif choice == summit_questions.AGAIN:
        action = {"action_id": "question_restart", "value": set_id}
    else:
        action = {"action_id": f"question_pick_{choice}", "value": f"{set_id}:{s['at']}:{choice}"}
    retval = press(body, client, action)
    return retval


def _list_in_thread(client, s):
    """The confirmed answers, where they were asked for: whoever asked reads that
    thread, and the card with them is out in the channel, maybe another one (#774)."""
    channel = questions.home(s)
    try:
        why = slack_privacy.closed(client, channel) if channel != s["channel"] else None
        if why is not None:
            logging.warning("questions: the answers of [%s] stay out of %s: %s", s["id"], channel, "; ".join(why))
            return
        client.chat_postMessage(channel=channel, thread_ts=s["thread_ts"],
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
    # A copy further down, that Slack posted without this process knowing (#766), is the card now.
    if s.get("in_channel") and s.get("card_ts") and not s.get("waiting") and (
            float(body["message"]["ts"]) > float(s["card_ts"])):
        s = _move_to(client, s, body["message"]["ts"]) or s
    # A card that was taken down after a day or moved, but that Slack would not change.
    replaced = s.get("in_channel") and (s.get("place") or s.get("moved")) and s.get("card_ts") not in (None, body["message"]["ts"])
    if s.get("waiting") or replaced:
        _whisper(client, body, "This card is closed. The questions come on a new card, with your answers so far.")
        return nothing
    # A vote is for what its poll showed: a press that came first has changed that. And the
    # summit may have stopped while the vote waited for the set (#816 review).
    showing, still = body.get("vote") or (None, None)
    if still and (showing != questions.showing(s) or not still()):
        logging.info("questions: a vote on [%s] changes nothing: the card moved on, or the summit stopped", set_id)
        return nothing
    # Whatever comes of the press, somebody is on this card, so it stays where it is (#766).
    s = {**s, "touched": time.time()}
    questions.save(s)
    last = len(s["items"])
    shown = last if kind in ("question_change", "question_confirm", "question_restart") else int(rest.partition(":")[0])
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
        if s.get("stale"):
            _take_down(client, s)   # the last try: once the set is gone, a press there says it is no longer open
        questions.drop(set_id)
        logging.info("questions: [%s] is confirmed", set_id)
        return (s, None)
    if kind == "question_restart":      # only from a vote: no card has this button
        old = _go(client, body, {**s, "answers": [None] * last}, 0, lambda n: slack_blocks.question_note(
            n, "Starting over. The questions come again, from the first one."))
        return (None, old)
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
