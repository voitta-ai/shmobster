"""Slack Block Kit rendering.

Separate from `slack_app` because that module builds the Bolt `App` at import
time (an `auth.test` round-trip), which makes everything in it untestable
offline -- and rendering an approval card is exactly the kind of thing that
needs a regression test, since it is one of the surfaces a credential can reach
(#72). Separate from `approvals` because that module is deliberately
ingest-agnostic: it owns the queue, each ingest renders its own surface."""
from . import approvals, mascot, policy, questions, redact, trajectory

# Slack refuses a section whose text runs past 3000 characters
# (`invalid_blocks`), and a parked command can be far longer than that. Past
# this length the card carries a head and a tail and links the full command,
# which the ingest posts as its own thread reply (message text has no such
# cap). The margin leaves room for the header line and the link.
CARD_COMMAND_MAX = 2000
_HEAD = 1200
_TAIL = 500


_ZWSP = "\u200b"


def escape(text):
    """Text as Slack mrkdwn shows it literally (#376). Slack reads `<...>` as a
    link, a user mention or a broadcast, and `&` as the start of an entity --
    inside a code block too -- so a command carrying `<@U...>`, `<!here>` or
    `<https://x|label>` would ping people or show a label of its choosing next to
    the Approve button. Slack's own rule: escape these three, nothing else."""
    retval = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return retval


def _inert(text):
    """The body of a code block that nothing in `text` can end early (#376).
    Escaped, and every run of backticks broken with a zero-width space, so a
    fence in the command cannot close the block and leave the rest rendered as
    mrkdwn; one at either edge is padded so it cannot join the block's own
    fence. Only what is shown changes -- the command that runs is untouched."""
    body = escape(text)
    while "``" in body:
        body = body.replace("``", "`" + _ZWSP + "`")
    if body.startswith("`"):
        body = _ZWSP + body
    if body.endswith("`"):
        body = body + _ZWSP
    retval = body
    return retval


def altered(text):
    """Whether _inert() has to put a zero-width space into `text` to keep it
    inert: a run of backticks, or one at either edge. Escaping alone does not
    alter what a copy yields -- Slack shows and copies `&lt;` as `<` -- but a
    zero-width space is copied along with the command."""
    retval = "``" in text or text.startswith("`") or text.endswith("`")
    return retval


def needs_full_reply(command):
    """Whether a card's command also needs the full-command reply: it does not
    fit on the card, or the card cannot show it in a form that copies exactly."""
    cmd = redact.scrub(command)
    retval = not command_fits(cmd) or altered(cmd)
    return retval


def code_block(text):
    """`text` in a mrkdwn code block, inert (#376)."""
    retval = f"```{_inert(text)}```"
    return retval


def _cost(ch):
    """Characters `ch` takes once inert: its entity, or a backtick and the
    zero-width space that may follow it. An upper bound, so a cut never runs
    over."""
    retval = {"&": 5, "<": 4, ">": 4, "`": 2}.get(ch, 1)
    return retval


def head(text, budget):
    """The longest prefix of `text` whose inert form fits in `budget`
    characters. Cut on the raw text, not the encoded one, so a cut never lands
    inside an entity."""
    used, end = 2, 0   # room for the edge padding
    for ch in text:
        used += _cost(ch)
        if used > budget:
            break
        end += 1
    retval = text[:end]
    return retval


def tail(text, budget):
    """The longest suffix of `text` whose inert form fits in `budget`."""
    retval = head(text[::-1], budget)[::-1]
    return retval


def command_fits(command):
    """Whether a command can go on a card whole. Measured after scrubbing and
    encoding, and after a control-bearing command is escaped, because that is
    the text the card actually carries."""
    retval = len(_inert(policy.show_controls(redact.scrub(command)))) <= CARD_COMMAND_MAX
    return retval


def _command(req):
    """The command as a card shows it: whole when it fits, otherwise head and
    tail around a link to the full text.

    Scrubbed before it is cut, not after: cutting first could split a
    credential so the redactor no longer recognizes either half. Encoded after
    it is cut, so the cut is measured in the characters Slack counts."""
    raw = redact.scrub(req["command"])
    cmd = policy.show_controls(raw)
    link = req.get("full_link")
    if command_fits(cmd):
        changed = altered(cmd)
        retval = code_block(cmd)
    else:
        first, last = head(cmd, _HEAD), tail(cmd, _TAIL)
        changed = altered(first) or altered(last)
        where = (f"<{link}|full command ({len(cmd)} chars)>" if link else
                 f"full command ({len(cmd)} chars) could not be linked -- "
                 f"look for it just above in this thread")
        retval = f"```{_inert(first)}\n...\n{_inert(last)}```\n{where}"
    if cmd != raw:
        # Shown escaped: no copy of the card or the reply is the command.
        retval += f"\n_{policy.CONTROL_NOTICE}_"
    elif changed:
        # A zero-width space went into the shown text, and a copy carries it
        # (#376): say so, and point at the reply that copies exactly.
        reply = f"<{link}|the full-command reply>" if link else "the full-command reply in this thread"
        retval += (f"\n_Display altered to keep it inert: copy the command from {reply}, "
                   f"not from this card._")
    return retval


def approval_text(req_id, req):
    """The notification fallback for an approval card: short, because the
    full command is on the card or linked from it. Escaped like the card: a
    mention in the fallback text notifies as well as one on the card."""
    cmd = redact.scrub(req["command"])
    if not command_fits(cmd):
        cmd = cmd[:200] + " ..."
    old = req.get("replaces")
    again = f" (replaces [{old['id']}], re-issued after a restart)" if old else ""
    retval = f"Needs approval [{req_id}]{again}: {escape(policy.show_controls(cmd))}"
    return retval


def approval(req_id, req):
    """Approve/Deny buttons for one parked command (#50). The command goes in a
    code block so a long one stays readable; the request id rides in the button
    value, which is what the action handler acts on.

    The id is boot-unique and shown in full (#109). This card is a Slack
    message that outlives the process, and both ways of acting on it -- the
    button and a human typing the id -- must resolve to nothing after a restart
    rather than to whichever request inherited its number."""
    if ((req.get("payload") or {}).get("kind")) == "plan":
        retval = _plan(req_id, req)
        return retval
    reason = escape(redact.scrub(req["reason"]))
    warning = policy.tree_warning(req["command"])
    retval = [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                # Scrubbed here, not only in the fallback `text`: the command
                # is rendered twice and a credential rides argv routinely (#72).
                # A refusal and a question must not look alike (#172): the
                # same lock and the same "needs approval" on both would leave a
                # trusted user clicking through a row of cards with no signal
                # that the classifier refused this one rather than queued it.
                # The buttons stay either way -- a human is still the last word
                # (#105) -- but overriding a refusal should read as a decision.
                # The reason is escaped like the command (#376): yolt_gate
                # renders its own failures with the command inside.
                "text": redact.scrub(
                    (f":no_entry: *Refused by the classifier* -- approve only if you "
                     f"are sure [{req_id}] ({reason})\n"
                     if req.get("refused") else
                     f":lock: *Needs approval* [{req_id}] ({reason})\n")
                    + (f":warning: *{escape(warning)}*\n" if warning else "")
                ) + _command(req),
            },
        },
        {
            "type": "actions",
            "block_id": f"approval_{req_id}",
            "elements": [
                {
                    "type": "button",
                    "action_id": "approve_command",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "Approve"},
                    "value": req_id,
                },
                {
                    "type": "button",
                    "action_id": "deny_command",
                    "style": "danger",
                    "text": {"type": "plain_text", "text": "Deny"},
                    "value": req_id,
                },
            ],
        },
    ]
    if req.get("replaces"):
        # A block of its own (#589): the section above may be at its limit.
        retval.insert(1, {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": (
                f":arrows_counterclockwise: Replaces [{req['replaces']['id']}]: re-issued after a restart. "
                "An answer to the old card does not count here.")}],
        })
    return retval


PLAN_NOTE = "plan_note"


def _plan(req_id, req):
    """A plan card (#603): the session's plan, inert, a note box, and Approve,
    Change, Reject. The note is read from the box when a button is pressed and
    goes to the session as written; Change and Reject need one."""
    session = escape(redact.scrub((req.get("payload") or {}).get("session") or ""))
    retval = [
        {"type": "section", "text": {"type": "mrkdwn", "text": (
            f":clipboard: *Plan for approval* [{req_id}] from Claude session `{session}`\n"
            + _command(req))}},
        {"type": "input", "block_id": f"{PLAN_NOTE}_{req_id}", "optional": True,
         "label": {"type": "plain_text", "text": "Note to the session (needed for Change and Reject)"},
         "element": {"type": "plain_text_input", "action_id": PLAN_NOTE, "multiline": True}},
        {"type": "actions", "block_id": f"approval_{req_id}", "elements": [
            {"type": "button", "action_id": "approve_command", "style": "primary",
             "text": {"type": "plain_text", "text": "Approve"}, "value": req_id},
            {"type": "button", "action_id": "change_plan",
             "text": {"type": "plain_text", "text": "Change"}, "value": req_id},
            {"type": "button", "action_id": "deny_command", "style": "danger",
             "text": {"type": "plain_text", "text": "Reject"}, "value": req_id},
        ]},
    ]
    return retval


def plan_note(body, req_id):
    """The note typed into a plan card's box, from a button press's state."""
    vals = (((body or {}).get("state") or {}).get("values") or {}).get(f"{PLAN_NOTE}_{req_id}") or {}
    retval = ((vals.get(PLAN_NOTE) or {}).get("value") or "").strip()
    return retval


def waiting_card(req_id, req, age):
    """One remaining card, restated in the note that says a task is still
    waiting on it (#528): what it runs, cut the way its card cuts it, why it
    was carded, and how long it has been parked -- so approving it does not
    depend on scrolling back to a card posted a day earlier. A refusal still
    reads as one (#172). Escaped and scrubbed like the card (#72, #376)."""
    reason = escape(redact.scrub(req.get("reason") or ""))
    kind = ":no_entry: *refused by the classifier*" if req.get("refused") else ":lock: needs approval"
    retval = (redact.scrub(f"• [{req_id}] {kind}, parked {age}\n"
                           f"reason: {reason}\n")
              + _command(req))
    return retval


# Under Slack's 40000-character message text, with room for the lines around
# the cards. Past it the rest are named by id, as every card was before #528.
_WAITING_BUDGET = 36000


def waiting_note(req_id, details, waiting):
    """The note a resolved card leaves when the task is still waiting on others
    (#266). `details` is approvals.pending_details(): the cards a human can see,
    each restated (#528). `waiting` is pending_in()'s count, which also counts
    requests whose card is not shown here -- those are counted, never named
    (#350 review)."""
    plural = "s" if waiting > 1 else ""
    cards, used, unnamed = [], 0, []
    for k, req, seconds in details:
        card = waiting_card(k, req, approvals.parked_for(seconds))
        if used + len(card) > _WAITING_BUDGET:
            unnamed.append(f"[{k}]")
            continue
        cards.append(card)
        used += len(card)
    hidden = waiting - len(details)
    extra = ([f"also {', '.join(unnamed)} (not restated: too long for one message)"] if unnamed else []) \
        + ([f"and {hidden} whose card is not shown here"] if hidden > 0 else [])
    retval = "\n".join(
        [f":hourglass: [{req_id}] is resolved, and this task is waiting on {waiting} more "
         f"request{plural} in this thread:"]
        + cards + extra
        + ["It continues on its own once the last one is approved or denied -- "
           "no need to re-mention me. If one of them is stale, ask me to withdraw it."])
    return retval


_RECEIPT_MAX = 2900
_RECEIPT_TAIL = 1200


def receipt(result):
    """An approved command's result as the card it replaces shows it, inside
    Slack's 3000-character section limit. A failure keeps its end as well as
    its head (#534 review): its stderr tail comes last, and when other cards
    in the thread are still parked, this receipt is the only place the
    resumed turn reads an earlier card's outcome -- it reads the thread. A
    head cut there dropped the line that said why, and the agent guessed."""
    if len(result) <= _RECEIPT_MAX or not trajectory.failed(result):
        retval = result[:_RECEIPT_MAX]
        return retval
    marker = "\n...[truncated]...\n"
    # The status line can sit in the middle of the cut, behind a long command
    # (#534 review): carry it to the top, since it is the line the resumed
    # turn is told to cite.
    # Whole or not at all: a line straddling either edge of the cut counts as
    # cut. Decided against the head shortened for it, so carrying it cannot
    # itself push a line that would have fitted out of the head.
    at = result.find(trajectory.FAILED_PREFIX)
    status = result[at:].split("\n", 1)[0] + "\n"
    head_room = _RECEIPT_MAX - _RECEIPT_TAIL - len(marker)
    in_head = at + len(status) - 1 <= head_room - len(status)
    in_tail = at >= len(result) - _RECEIPT_TAIL
    if in_head or in_tail:
        status = ""
    else:
        head_room -= len(status)
    retval = (status + result[:head_room] + marker + result[-_RECEIPT_TAIL:])
    return retval


_CLAIMED_VERB = {"approve_command": "Approving", "deny_command": "Denying", "change_plan": "Sending changes for"}


def claimed(action_id, req_id, user_id, req):
    """The card a click leaves behind while it is being acted on (#101).

    Posted before the command runs, not after. `chat_update` is silent -- no
    notification, no unread marker -- so a card that only changes once the
    command finishes leaves the clicker with a live button and no sign their
    click landed, which reads as a lost click. It also takes the buttons away
    inside Slack's ack window, which is what closes the double-click race:
    approve pops the request and then executes, so a second click during a slow
    run finds nothing pending and overwrites the real output with an error.

    The command stays visible, because this replaces the only place it is
    shown and the operator still wants to read it while it runs.
    """
    text = f":hourglass_flowing_sand: *{_CLAIMED_VERB.get(action_id, 'Working on')}* [{req_id}] -- <@{user_id}>"
    if req:
        # Scrubbed for the reason approval() gives: a credential rides argv.
        text += "\n" + _command(req)
    retval = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    return retval


def expired(req_id, message, stale_boot):
    """The card a request leaves behind once nothing can act on it (#258).

    Buttons that resolve to nothing are worse than no buttons: the reader
    presses again, gets the same line, and concludes the agent is broken --
    which is exactly what four identical "not pending here" replies looked
    like from the outside.

    #94's rule holds, and is the reason for the `message` argument: a click
    that resolves nothing must not destroy the only copy of the parked
    command, so the command is lifted out of the card being replaced rather
    than dropped. Only the actions block goes."""
    kept = []
    for block in (message or {}).get("blocks") or []:
        if block.get("type") != "actions":
            # block_id is dropped: Slack rejects an echoed id in a rewritten
            # message, and the text is the part worth keeping.
            kept.append({k: v for k, v in block.items() if k != "block_id"})
    why = ("this card predates a restart, so its request is gone -- use the newer card for it in this "
           "thread if there is one, or ask again"
           if stale_boot else "already acted on")
    kept.append({
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": f":lock: *Expired* [{req_id}] -- {why}."}],
    })
    retval = kept
    return retval


def withdrawn(req_id, req, note):
    """The card a request leaves behind once the agent withdrew it (#350), or a
    restart ended it (#589): the approval card without its buttons and note
    box, so the command stays readable (#94), and the reason underneath."""
    kept = [b for b in approval(req_id, req) if b.get("type") not in ("actions", "input")]
    kept.append({
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": redact.scrub(f":no_entry_sign: [{req_id}] {escape(note)}")}],
    })
    retval = kept
    return retval


def proposal(key, prop, tags):
    """The "worth a skill?" card (#129): the agent's flag, tagging the trusted
    users who may act on it, with Open PR / Decline. Same shape as the
    approval card so the click handler is shared; the id rides in the value."""
    # Where it would land and why, before anyone clicks (#210). The classifier
    # only proposes -- the trusted click is still the gate -- so the card has to
    # show its reasoning, not just its answer: a proposal a human cannot check
    # is one they have to take on faith.
    _scope = prop.get("scope", "channel")
    _where = ("this channel only" if _scope == "channel" else "every channel")
    _lines = [f":bulb: *Worth a skill?* [{key}] `{prop['name']}` -- {prop['why']}",
              f"scope: *{_where}* -- {prop.get('scope_reason') or 'default'}"]
    if prop.get("amends"):
        _lines.append(f"may amend the existing `{prop['amends']}` rather than add a sibling")
    if _scope == "shared":
        # Named, not offered as a button. Publishing to the public catalog needs
        # the catalog.json / bundle-symlink / version-bump wiring that
        # claudeception owns, and a second copy of it here would drift (#210 Q3).
        _lines.append("if this belongs in the *public* catalog, hand it to the "
                      "skillz session -- this instance does not publish there")
    _lines.append(f"{tags} -- a trusted user decides; nothing is written until then. "
                  f"To change the scope, say so when you approve.")
    text = redact.scrub("\n".join(_lines))
    retval = [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {
            "type": "actions",
            "block_id": f"proposal_{key}",
            "elements": [
                {
                    "type": "button",
                    "action_id": "open_skill_pr",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "Open PR"},
                    "value": key,
                },
                {
                    "type": "button",
                    "action_id": "decline_skill",
                    "text": {"type": "plain_text", "text": "Decline"},
                    "value": key,
                },
            ],
        },
    ]
    return retval


_CLAIMED_VERB.update({"open_skill_pr": "Drafting the skill PR for", "decline_skill": "Declining"})


def proposal_claimed(action_id, key, user_id, prop):
    text = f":hourglass_flowing_sand: *{_CLAIMED_VERB.get(action_id, 'Working on')}* [{key}] -- <@{user_id}>"
    if prop:
        text += "\n" + redact.scrub(f"`{prop['name']}` -- {prop['why']}")
    retval = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    return retval


# Question cards (#742). Slack's limit on a section is 3000 characters.
_SECTION = 2900
WORDS = "question_words"
TICKS = "question_ticks"


def words_block(set_id, at):
    """The block id of a card's own-words box: one per question, so what was
    typed for one is never read for another."""
    retval = f"{WORDS}_{set_id}_{at}"
    return retval


def ticks_block(set_id, at):
    retval = f"{TICKS}_{set_id}_{at}"
    return retval


def _quoted(text):
    retval = "\n".join("> " + escape(line) for line in text.splitlines())
    return retval


def _question_head(s, at):
    title = f"*{escape(s['title'])}*\n" if s["title"] else ""
    retval = f"{title}*Question {at + 1} of {len(s['items'])}*\n{escape(s['items'][at]['question'])}"
    return retval


def question_text(s):
    """The question and its choices. Also the message's plain text, which is
    what a notification shows and what an agent reads in the thread's history."""
    at, item = s["at"], s["items"][s["at"]]
    rows = [f"*{questions.letter(i)}.* {escape(o['label'])}"
            + ("  _(suggested)_" if i == item["suggested"] else "")
            + (f"\n{_quoted(o['description'])}" if o["description"] else "")
            for i, o in enumerate(item["options"])]
    # Tagged once in a thread: whoever answered the first card is following it. The one
    # card in a channel always says who it is for, and an edit notifies nobody.
    tag = f"<@{s['person']}> " if s.get("in_channel") or (not any(s["answers"]) and at == 0) else ""
    retval = f"{tag}{_question_head(s, at)}\n\n" + "\n".join(rows)
    return retval


def question_fits(s):
    retval = len(question_text(s)) <= _SECTION
    return retval


def _words(s, label, hint=None):
    retval = {"type": "input", "block_id": words_block(s["id"], s["at"]), "optional": True,
              "label": {"type": "plain_text", "text": label},
              "element": {"type": "plain_text_input", "action_id": WORDS, "multiline": True,
                          "max_length": questions.MAX_NOTE}}
    if hint:
        retval["hint"] = {"type": "plain_text", "text": hint}
    return retval


def _send(s, label):
    retval = {"type": "actions", "block_id": f"question_send_{s['id']}_{s['at']}", "elements": [
        {"type": "button", "action_id": "question_send", "value": f"{s['id']}:{s['at']}",
         "text": {"type": "plain_text", "text": label}}]}
    return retval


def question(s):
    """One question: a button for each option, or a checkbox for each when several
    may be picked, and a box for their own words. No button is colored, since
    that reads as one already pressed. Boxes sit in input blocks, which send
    nothing until a button is pressed."""
    at, item = s["at"], s["items"][s["at"]]
    if item["multi"]:
        retval = [
            {"type": "section", "text": {"type": "mrkdwn", "text": question_text(s)}},
            {"type": "input", "block_id": ticks_block(s["id"], at), "optional": True,
             "label": {"type": "plain_text", "text": "Pick one or more"},
             "element": {"type": "checkboxes", "action_id": TICKS, "options": [
                 {"text": {"type": "plain_text", "text": questions.letter(i)}, "value": str(i)}
                 for i in range(len(item["options"]))]}},
            _words(s, "Or add your own words"),
            _send(s, "Send"),
        ]
        return retval
    retval = [
        {"type": "section", "text": {"type": "mrkdwn", "text": question_text(s)}},
        {"type": "actions", "block_id": f"question_{s['id']}_{at}", "elements": [
            {"type": "button", "action_id": f"question_pick_{i}", "value": f"{s['id']}:{at}:{i}",
             "text": {"type": "plain_text", "text": questions.letter(i)},
             "accessibility_label": f"{questions.letter(i)}. {o['label']}"[:75]}
            for i, o in enumerate(item["options"])]},
        _words(s, "Or answer in your own words", "If you press a letter, what you wrote here goes along as a note."),
        _send(s, "Send my own words"),
    ]
    return retval


def _answer(s, at):
    answer = s["answers"][at]
    rows = [f"*{questions.letter(i)}.* {escape(s['items'][at]['options'][i]['label'])}" for i in answer["picked"]]
    if answer["note"]:
        rows.append(_quoted(answer["note"]))
    retval = "\n".join(rows)
    return retval


def _sections(text):
    """`text` as sections, split where it runs past Slack's limit. Only heavy
    escaping gets it there, so where a split lands does not matter much, as long
    as it is not inside an entity."""
    out = []
    while text:
        part = text[:_SECTION]
        if len(text) > _SECTION:
            amp = part.rfind("&")
            if amp > 0 and ";" not in part[amp:]:
                part = part[:amp]
        out.append({"type": "section", "text": {"type": "mrkdwn", "text": part}})
        text = text[len(part):]
    retval = out
    return retval


def _standing_out(headline, blocks):
    """The blocks of a card that waits for its person, under a headline and with a moving
    picture, so that it is seen among the other messages (#763). The picture sits beside
    the first text, so that the card gets no taller."""
    first = {**blocks[0], "accessory": {"type": "image", "image_url": mascot.question_url(),
                                        "alt_text": "A question waits for an answer"}}
    retval = [{"type": "header", "text": {"type": "plain_text", "text": headline}}, first] + blocks[1:]
    return retval


def without_picture(blocks):
    retval = [{k: v for k, v in b.items() if k != "accessory"} for b in blocks]
    return retval


def step(s, done=None):
    """(text, blocks) of the one card in a channel (#749): what the set is at now,
    under what was understood of question `done`. The list of answers needs no such line."""
    if s["at"] == len(s["items"]):
        retval = (answers_text(s), _standing_out("Please confirm your answers", answers(s)))
        return retval
    got = "" if done is None else f":white_check_mark: Got it, question {done + 1}:\n{_answer(s, done)}"
    text = question_text(s)
    retval = (f"{got}\n\n{text}" if got else text, _standing_out("Question for you", _sections(got) + question(s)))
    return retval


def question_done(s, at):
    """(text, blocks) of an answered card: the question, and what was understood."""
    text = f"{_question_head(s, at)}\n:white_check_mark: Got it:\n{_answer(s, at)}"
    retval = (text, _sections(text))
    return retval


def question_note(s, note):
    """(text, blocks) of a card that is closed without an answer on it."""
    text = f"*{escape(s['title']) or 'Questions'}*\n{escape(note)}"
    retval = (text, _sections(text))
    return retval


def _answers_head(s, confirmed):
    title = f"*{escape(s['title'])}*\n" if s["title"] else ""
    retval = title + (f":white_check_mark: Answers from <@{s['person']}>, confirmed:" if confirmed else
                      f"Thank you, <@{s['person']}>. These are your answers. Are they right?")
    return retval


def _answer_rows(s):
    retval = [f"*{i + 1}.* {escape(item['question'])}\n{_answer(s, i)}" for i, item in enumerate(s["items"])]
    return retval


def answers_text(s, confirmed=False):
    retval = "\n\n".join([_answers_head(s, confirmed)] + _answer_rows(s))
    return retval


def answers(s, confirmed=False):
    """Every answer, to confirm or change; once confirmed, only the list."""
    rows = [_answers_head(s, confirmed)] + _answer_rows(s)
    retval = [block for row in rows for block in _sections(row)]
    if len(retval) > 48:   # Slack takes 50 blocks; packed, the longest set fits
        retval = _sections("\n\n".join(rows))
    if not confirmed:
        retval.append({"type": "actions", "block_id": f"question_end_{s['id']}", "elements": [
            {"type": "button", "action_id": "question_confirm", "value": f"{s['id']}:",
             "text": {"type": "plain_text", "text": "Confirm"}},
            {"type": "static_select", "action_id": "question_change",
             "placeholder": {"type": "plain_text", "text": "Change an answer"},
             "options": [{"text": {"type": "plain_text", "text": f"Question {i + 1}"}, "value": f"{s['id']}:{i}"}
                         for i in range(len(s["items"]))]}]})
    return retval
