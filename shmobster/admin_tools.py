"""Privileged tools: change my own restrictions (#36 tier 2) and approve a
parked mutating command (#48).

Only trusted users (config.trusted_users, matched by Slack user ID) may. A
non-trusted attempt is refused loudly and all trusted users are tagged.
set_policy changes *restrictions* (cwd / github_repos / aws_profile) -- never
the trusted_users list itself (that stays file-only, to prevent escalation).
approve_command grants *permission* for one already-parked command; the channel
policy still bounds its scope when it runs, and deny_command drops one unrun. reload_skills re-reads the skills
catalog (#74) -- gated too, since it changes which instructions I will follow."""
import re
from . import approvals, config, grant, identity, learning, mcp, policy as policy_mod, policy_notice, proposals, redact, skills, slack_blocks, tools

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "set_policy",
            "description": (
                "Change a channel's capability restrictions (cwd / github_repos / "
                "aws_profile). ONLY trusted users may. Call this ONLY when a "
                "trusted user explicitly asks you to widen or change your scope -- "
                "do NOT call it on your own initiative because a task seems to need "
                "more access. If you lack scope, say so and ask a trusted user; a "
                "self-initiated call just gets refused and alarms everyone."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "channel_id": {"type": "string", "description": "Channel ID (C...) whose policy to change; default to the current channel."},
                    "cwd": {"type": "string", "description": "Working dir for commands in that channel."},
                    "github_repos": {"type": "array", "items": {"type": "string"}, "description": "Allowed owner/repo globs for git/gh (empty list = no repo restriction)."},
                    "aws_profile": {"type": "string", "description": "AWS profile for commands in that channel."},
                    "exclude": {"type": "array", "items": {"type": "string"}, "description": "Paths under cwd to keep off-limits (best-effort text guard, e.g. [\"~/src/myproject/private\"]); empty list clears it."},
                    "skills": {"type": "array", "items": {"type": "string"}, "description": "Directories of <name>/SKILL.md this channel alone may load, on top of the global skills.paths (#130); empty list clears it."},
                },
                "required": ["channel_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reload_skills",
            "description": (
                "Re-scan the configured skills directories so newly added or "
                "edited skills are usable without restarting. ONLY trusted users "
                "may -- call it when one asks you to pick up new skills."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "approve_command",
            "description": (
                "Approve and run a mutating command that run_shell parked for "
                "approval. ONLY trusted users may, and only for the card their own "
                "message names ('approve a1b2c3d4e5f60718-3'), or for the one card "
                "open in this thread when their message is just 'approve'. Never "
                "pick an id for them: if they did not name one, ask which."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "request_id": {"type": "string", "description": "The id from the 'pending approval [id]' message, in full -- ids are unique per boot and a bare number resolves to nothing."},
                },
                "required": ["request_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "deny_command",
            "description": (
                "Deny a command that run_shell parked for approval: it is dropped "
                "and never runs. ONLY trusted users may -- use when a trusted user "
                "turns down a pending request id (e.g. 'deny a1b2c3d4e5f60718-3'). "
                "The typed twin of the Deny button, for a surface without one."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "request_id": {"type": "string", "description": "The id from the 'pending approval [id]' message, in full."},
                },
                "required": ["request_id"],
            },
        },
    },
]

_LEARNING_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "propose_skill",
            "description": (
                "Open the PR for a flagged skill proposal (the 'Worth a skill?' "
                "card). ONLY trusted users may -- use when one says so by id "
                "(e.g. 'propose a1b2c3d4e5f60718-2'). The card names the scope the "
                "classifier proposed; pass `scope` only when the trusted user asks for a "
                "different one ('open it for every channel' -> shared). Drafts the SKILL.md from this "
                "thread's record and opens a PR; merging it is the promotion."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "request_id": {"type": "string", "description": "The id from the 'Worth a skill?' card, in full."},
                    "scope": {"type": "string", "enum": ["channel", "shared"], "description": "Override the proposed scope: 'channel' for this channel only, 'shared' for every channel. Omit to use what the card proposed."},
                },
                "required": ["request_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "decline_skill",
            "description": (
                "Decline a flagged skill proposal by id. ONLY trusted users may. "
                "The thread is not asked again."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "request_id": {"type": "string", "description": "The id from the 'Worth a skill?' card, in full."},
                },
                "required": ["request_id"],
            },
        },
    },
]
TOOLS = TOOLS + _LEARNING_TOOLS

TOOLS.append({
    "type": "function",
    "function": {
        "name": "change_plan",
        "description": (
            "Answer a plan card with Change: the session is told to revise its plan, with the "
            "trusted user's note. ONLY trusted users may -- use when a trusted user types "
            "'change <id> <what to change>'. Approve and Reject of a plan card are "
            "approve_command and deny_command. The note is read from their own message, not "
            "from you."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "request_id": {"type": "string", "description": "The plan card's id, in full."},
            },
            "required": ["request_id"],
        },
    },
})
NAMES = {t["function"]["name"] for t in TOOLS}
# What a message may still ask for when the agent was offline after it was sent
# (#676). The rest are answers to a card.
_LATE_OK = {"set_policy", "reload_skills"}
LATE = ("REFUSED: you were offline after this message was sent, so it decides nothing: whoever wrote it could not "
        "see what has happened since. Say so, and that they can answer the card now if they still want it.")


def is_trusted(user_id, channel):
    """Trusted in this conversation: deployment-wide, or listed for it (#519)."""
    retval = config.is_trusted(user_id, channel)
    return retval


def owner_refusal(req, user_id, channel):
    """Why `user_id` may not approve this request (#608), or None. With an
    `owner` set, an MCP card is the machine owner's to approve: the call runs in
    a server outside shmobster's sandbox, on their machine. Denying stays open
    to trusted users, since it changes nothing on the host."""
    kind = ((req or {}).get("payload") or {}).get("kind")
    if kind == "session_start" and not config.OWNER:
        # Starting a session needs an owner to approve it (#602); with none,
        # nobody can, and the card is only for denying.
        return "REFUSED: starting a Claude session needs this machine's owner, and no `owner` is set."
    if not config.OWNER or kind not in ("mcp", "session_start") or user_id in config.OWNER:
        return None
    what = "an MCP call runs" if kind == "mcp" else "a new Claude session acts with their permissions"
    retval = (f"REFUSED: only this machine's owner, {_owner_tags(channel)}, may approve this card: {what} "
              "outside shmobster's sandbox, on their machine. A trusted user may still deny it.")
    return retval


def _owner_tags(channel):
    retval = " ".join(identity.mention(u, channel) for u in identity.same_medium(sorted(config.OWNER), channel)) \
        or "who has no id on this medium"
    return retval


def is_operator(user_id):
    """Trusted deployment-wide (#519): the powers that reach past one
    conversation -- policy, skills, operator notices -- need this."""
    retval = bool(user_id) and user_id in config.TRUSTED_USERS
    return retval


# What a channel-trusted user may do through dispatch (#519). Everything else
# there changes the deployment, not the conversation.
_CHANNEL_TOOLS = {"approve_command", "deny_command", "change_plan"}


def _is_plan(req):
    retval = ((req or {}).get("payload") or {}).get("kind") == "plan"
    return retval


def typed_note(text, req_id):
    """The note a person typed after a plan card's id (#603): everything after
    `<verb> <id>` in their own message, or "". Read here, from what they wrote,
    so the session gets their words and not the model's retelling."""
    if not text or not req_id:
        return ""
    m = re.search(r"\[?" + re.escape(req_id) + r"\]?[\s:,-]*(.*)", text, re.S)
    retval = m.group(1).strip() if m else ""
    return retval


def _typed_plan_ok(ctx, key, verbs):
    """A typed decision on a plan card counts only when the person's own
    message says it: one of `verbs` followed by this card's id (#632 review).
    A button press carries its note in ctx and is the press itself."""
    if isinstance(ctx.get("note"), str) or not _is_plan(approvals.peek(key, ctx.get("channel"))):
        return True
    retval = _names_card(ctx, key, verbs)
    return retval


def _names_card(ctx, key, verbs):
    """Whether the person's own message is a decision on `key`: it opens, after
    any mentions and this agent's name, with one of `verbs` and then the id.
    The verb anywhere would let "do not approve <id>" count as approving it
    (#620 review)."""
    text = ctx.get("asker_text") or ""
    label = re.escape(config.AGENT_LABEL) if config.AGENT_LABEL else r"(?!)"
    lead = r"^\s*(?:(?:<@\w+>|@?" + label + r")[\s,:]*)*"
    retval = bool(re.match(lead + r"(?:" + "|".join(verbs) + r")\b[\s:,]*\[?" + re.escape(key) + r"(?![\w-])",
                           text, re.I))
    return retval


def _typed_command_ok(ctx, key, approve):
    """A typed decision on a command card is the person's, not the model's
    (#620): their own message names the card (`approve <id>`), or is only
    `approve` / `deny` while this is the one card open in the thread.

    The model used to pass whatever id it chose. In one incident a trusted
    user's "... you should be able to read any public repo!!!! Approve", with
    three cards open, had the card they likely meant withdrawn under them; the
    model then approved the other two, and both ran as that person's
    approval.

    The bare word never decides a card re-issued after a restart (#589): it may
    have been typed under the card that one replaces, whose answer is void."""
    verbs = ("approve", "approved") if approve else ("deny", "denied", "reject")
    if _names_card(ctx, key, verbs):
        return True
    bare = approvals.bare_decision(ctx.get("asker_text"))
    retval = (bare is approve and not (approvals.peek(key, ctx.get("channel")) or {}).get("replaces")
              and approvals.pending_ids(ctx.get("channel"), ctx.get("thread_ts")) == [key])
    return retval


def _which_card(ctx, key, verb):
    """What the model is told when a typed decision named no card it may act on
    (#620). The open ids are listed: with the check above, the model cannot act
    on one the person did not type, so naming them only helps the person pick."""
    ids = approvals.pending_ids(ctx.get("channel"), ctx.get("thread_ts"))
    shown = ", ".join(f"[{k}]" for k in ids)
    if ids:
        open_ = f" The cards open in this thread are {shown}."
    else:
        open_ = " No card is open in this thread."
    done = {"approve": "approved", "deny": "denied"}[verb]
    retval = (f"Nothing was {done} for [{key}]: a typed {verb} counts only when the person's own "
              f"message names the card ('{verb} <id>'), or is just '{verb}' while one card is open "
              f"here that was not re-issued after a restart.{open_} Ask them which one they mean; do "
              "not choose for them.")
    return retval


_PLAN_ASK = ("This is a plan card: it is decided only by a trusted user typing '{verb} {key} <note>' "
             "themselves, or by its buttons. Nothing was decided.")


def _note(ctx, req_id):
    retval = ctx["note"].strip() if isinstance(ctx.get("note"), str) else typed_note(ctx.get("asker_text"), req_id)
    return retval


def _held_answer(kind, key, channel, queue):
    """What a consumer that failed to take a request is told. Held and absent
    are different truths (#105): "no pending request" for a command another
    surface is running right now is exactly the contradiction the in-flight
    hold exists to prevent."""
    state, _req = queue.status(key, channel)
    if state == "held":
        retval = (
            f"[{key}] is already being acted on by another surface (a click or a "
            f"text approval got there first) -- do not retry; that surface will "
            f"report the outcome in this channel."
        )
        return retval
    retval = f"no pending {kind} '{key}' in this channel."
    return retval


def run_denied(request_id, req, ctx):
    """Core of Deny for a request the caller already acquired (#105): consume
    it and report. The button path acquires in _resolve; the text path in
    deny()."""
    approvals.finish(request_id)
    if _is_plan(req):
        from . import peers
        retval = peers.decide(req, "rejected", _note(ctx, request_id), ctx)
        return retval
    retval = f"DENIED by {identity.mention(ctx.get('user_id'), ctx.get('channel'))}, not run: {req['command']}"
    return retval


def run_changed(request_id, req, ctx):
    """Change on a plan card (#603): the session is asked to revise, with the
    person's note. Only a plan card has it."""
    approvals.finish(request_id)
    from . import peers
    retval = peers.decide(req, "change", _note(ctx, request_id), ctx)
    return retval


def change_plan(request_id, ctx):
    """The typed Change (#603), trust-gated like deny()."""
    channel = ctx.get("channel")
    key = approvals.canonical(request_id)
    req = approvals.peek(key, channel)
    if req is not None and not _is_plan(req):
        retval = f"[{key}] is not a plan card: approve or deny it instead."
        return retval
    if not _typed_plan_ok(ctx, key, ("change",)):
        retval = _PLAN_ASK.format(verb="change", key=key)
        return retval
    if not _note(ctx, key):
        retval = (f"Change needs a note: ask them to type 'change {key} <what to change>' in one "
                  "message.")
        return retval
    req = approvals.acquire(key, channel)
    if req is None:
        retval = _held_answer("request", key, channel, approvals)
        return retval
    try:
        retval = run_changed(key, req, ctx)
    finally:
        approvals.release(key)
    return retval


def deny(request_id, ctx):
    """Drop a parked request without running it (#50 -- the Deny button).
    Trust-gated like approve_command; denial is a privileged act too, since a
    stranger could otherwise cancel work a trusted user asked for."""
    if not is_trusted(ctx.get("user_id"), ctx.get("channel")):
        retval = _refuse(ctx, "deny a mutating command")
        return retval
    channel = ctx.get("channel")
    key = approvals.canonical(request_id)
    if not _typed_plan_ok(ctx, key, ("reject", "deny")):
        retval = _PLAN_ASK.format(verb="reject", key=key)
        return retval
    peeked = approvals.peek(key, channel)
    if peeked is not None and not _is_plan(peeked) and not _typed_command_ok(ctx, key, False):
        retval = _which_card(ctx, key, "deny")
        return retval
    if _is_plan(approvals.peek(key, channel)) and not _note(ctx, key):
        retval = (f"Rejecting a plan needs a note: ask them to type 'reject {key} <why>' in one "
                  "message.")
        return retval
    req = approvals.acquire(key, channel)
    if req is None:
        retval = _held_answer("request", key, channel, approvals)
        return retval
    try:
        retval = run_denied(key, req, ctx)
    finally:
        approvals.release(key)
    return retval


def _audience(channel, operators):
    """Who can act on a refused attempt (#519): the deployment-wide list when
    the action needs it, else everyone trusted in this conversation. Tagging a
    channel delegate about a set_policy they cannot run either notifies nobody
    who can."""
    retval = config.TRUSTED_USERS if operators else config.trusted_in(channel)
    return retval


def _trusted_tags(channel=None, operators=False):
    return (" ".join(identity.mention(u, channel) for u in identity.same_medium(_audience(channel, operators), channel))
            or "(no trusted users configured)")


_REFUSED = "REFUSED: requester is not a trusted user. Trusted users have been notified."


def _refused(ctx, posted, operators=False):
    """The refusal line, saying only what actually happened (#512): an alert
    that did not post notified nobody, and one posted where no trusted user can
    see it -- a Signal group none of them is in, a DM -- tagged nobody."""
    if not posted:
        return ("REFUSED: requester is not a trusted user. The alert to trusted users could "
                "not be posted, so none of them has been notified.")
    surface, channel = ctx.get("surface"), ctx.get("channel")
    trusted = identity.same_medium(_audience(channel, operators), channel)
    reachable = surface.reachable(channel, trusted) if surface is not None else trusted
    if not reachable:
        return ("REFUSED: requester is not a trusted user. The alert is posted here, but no "
                "trusted user is in this conversation, so none of them has been notified.")
    return _REFUSED


def _post_alert(ctx, alert, card=None):
    """Post an alert straight to the channel, so the trusted-user tag is
    guaranteed rather than left to the model to relay. Returns whether Slack
    took it: refuse_click alerts at most once per user per request, so it has
    to know whether the one it is allowed to send actually landed.

    `card` rides along as blocks when the alert is about something still
    actionable (#215), so the alert IS the affordance rather than a pointer to
    one. The alert text becomes the first block: blocks win over `text` in the
    client, so a card without it would drop the sentence explaining why the
    card is there, and `text` stays as the notification fallback."""
    surface, channel = ctx.get("surface"), ctx.get("channel")
    if not (surface and channel):
        retval = False
        return retval
    blocks = None
    if card:
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": alert}}] + list(card)
    retval = surface.post(channel, ctx.get("thread_ts"), alert, blocks)
    return retval


def _refuse(ctx, what, operators=False):
    """Loud refusal, and tag all trusted users so they know.

    Deliberately does NOT assert the user asked for this (#59): the attempt to
    {what} may be the agent's own initiative during this user's turn, not a
    request from them. The old wording ("<user> asked me to change my config")
    read as a prompt-injection attack whenever the model self-initiated a
    set_policy call, and sent agents into false-alarm paralysis.

    The button path does know who acted and writes its own alert -- see
    refuse_click, where the hedge above would be a lie (#94)."""
    alert = (
        f":warning: A privileged change was attempted during {identity.mention(ctx.get('user_id'), ctx.get('channel'))}'s turn "
        f"(to {what}) and refused -- only trusted users may. This can be my own "
        f"doing, not necessarily their request. {_trusted_tags(ctx.get('channel'), operators)} for visibility."
    )
    retval = _refused(ctx, _post_alert(ctx, alert), operators)
    return retval


_CLICK_LABELS = {
    "approve_command": "Approve", "deny_command": "Deny", "change_plan": "Change",
    "open_skill_pr": "Open PR", "decline_skill": "Decline",
}
_QUEUES = {"open_skill_pr": proposals, "decline_skill": proposals}
_CLICK_ALERTED = {}  # (request_id, channel, user_id) -> None; one alert each
_CLICK_ALERT_MAX = 200


def _alerted(request_id, channel, user_id):
    """Whether this user's click on this request here has already been alerted.

    Leaving the card standing (#94) also leaves its buttons re-clickable, and
    the alert tags every trusted user -- so without this, one stranger holding
    down a button is an unbounded ping. The destructive chat_update used to
    swallow the second click by accident; this does it on purpose. In-memory
    and capped, like the queue it shadows.

    Keyed by channel too (#107), and on the boot-unique queue key rather than
    the short id (#109): without either, a stale click on [1] silences the
    alert for a live [1] -- in another channel, or after a restart in the same
    one -- hiding exactly the unauthorized click trusted users are meant to
    hear about."""
    retval = (str(request_id), channel, user_id) in _CLICK_ALERTED
    return retval


def _mark_alerted(request_id, channel, user_id):
    """Record a *delivered* alert. Only delivery counts: a swallowed Slack
    failure on the one alert a user gets would otherwise mean the trusted users
    are never told and every retry is suppressed as already-told."""
    _CLICK_ALERTED[(str(request_id), channel, user_id)] = None
    while len(_CLICK_ALERTED) > _CLICK_ALERT_MAX:
        del _CLICK_ALERTED[next(iter(_CLICK_ALERTED))]


# Slack refuses a section whose text runs past 3000 characters, and a parked
# command can be longer than that (#215). The approval card now cuts such a
# command to a head and a tail with a link, so it fits, and a card that still
# fails to post withdraws its request; this stays as the guard, because an
# oversized card sent here would cost the alert itself: the post raises, `_post_alert` returns False,
# `_mark_alerted` never fires, and the trusted users are simply not told that
# an unauthorized click happened. That is the one thing this path exists to
# guarantee. So an oversized card degrades to the wording it replaced, which
# was always text and always fit.
_SLACK_SECTION_MAX = 3000


def _fits(card):
    """Whether every section in a card is inside Slack's per-section limit.

    Checked rather than remembered: a size rule that lives only in a comment is
    one a longer command walks straight past, and the failure is silent at the
    surface that matters."""
    retval = all(
        len(b.get("text", {}).get("text", "")) <= _SLACK_SECTION_MAX
        for b in (card or []) if b.get("type") == "section"
    )
    return retval


def _live_card(queue, key, req):
    """The still-parked request, rendered fresh and clickable (#215).

    Each queue renders its own surface, so the renderer is chosen by queue
    rather than by sniffing the dict -- the same split `_QUEUES` already makes
    for `status`. Returns None when there is nothing to render, so a caller
    cannot turn a missing request into an empty card."""
    if req is None:
        retval = None
    elif queue is proposals:
        retval = slack_blocks.proposal(key, req, _trusted_tags())
    else:
        retval = slack_blocks.approval(key, req)
    return retval


def refuse_click(request_id, ctx, action_id):
    """A non-trusted user pressed Approve or Deny on a parked command (#94).

    Split from the model path because the two know different things. A button
    press has an unambiguous actor -- the model cannot click -- so the #59
    hedge would be a falsehood here, and saying it sent an agent hunting a
    self-initiated mutation that had never happened.

    It also names the command, because the click is exactly when someone asks
    "what was parked?", and the card that answers that is the only other place
    it is written down. The queue is left untouched: refusing a click must not
    consume the request.
    """
    label = _CLICK_LABELS.get(action_id, "a button")
    user_id = ctx.get("user_id")
    who = identity.mention(user_id, ctx.get("channel"))
    channel = ctx.get("channel")
    # Keyed on the canonical id, so a `#4` and a `4` are one request and one
    # alert -- and so a previous boot's id and this boot's cannot share an entry
    # (#109), which is what let a stale click silence the alert for a live one.
    key = approvals.canonical(request_id)
    if _alerted(key, channel, user_id):
        retval = "REFUSED: requester is not a trusted user. Trusted users have already been notified."
        return retval
    queue = _QUEUES.get(action_id, approvals)
    # A skill proposal's buttons need deployment-wide trust (#519).
    operators = action_id in _QUEUES
    _state, req = queue.status(key, channel)
    # Kept before the flattening below, because rendering a live card needs the
    # request as its own queue's renderer expects it (#215).
    live = req
    # Only the pending branch sets one. A held request is already being acted
    # on and an absent one cannot be acted on at all, so a card in either would
    # be a button that does nothing -- the failure this is fixing, inverted.
    card = None
    if req is not None and "command" not in req:
        # A skill proposal (#129) renders as its name, not a command line.
        req = {"command": f"skill proposal `{req.get('name')}`"}
    if _state == "held":
        # Asked FIRST, because the queue goes quiet in the middle of this: a
        # trusted click acquires the request, rewrites the card to the claimed
        # button-less state, and the approve path pops it before running the
        # command -- so peek() says "pending" early in that window and "gone"
        # for the whole run, while neither is the useful answer. Only the hold
        # spans it. Promising live buttons here would send someone to press
        # buttons that are no longer there; calling it gone is worse still,
        # since the command is executing as the message is written.
        alert = (
            f":warning: {who} clicked *{label}* on request [{key}], but only "
            f"trusted users may act on a parked command -- nothing ran. A trusted "
            f"user is already acting on it. {_trusted_tags(channel, operators)} for visibility."
        )
        if req is not None:
            alert += "\n" + redact.scrub(f"```{req['command']}```")
    elif _state == "absent":
        # A stale card -- already claimed, denied, evicted, or cleared by a
        # restart. Saying "still parked" here would be the same kind of
        # confident falsehood this whole change exists to stop telling.
        alert = (
            f":warning: {who} clicked *{label}* on request [{key}], which is "
            f"no longer pending in this channel -- nothing ran. Only trusted users "
            f"may act on a parked command. {_trusted_tags(channel, operators)} for visibility."
        )
    else:
        # Says what happens next, not just what the rule is (#107). The card
        # and its buttons are deliberately left standing -- refusing a click
        # must not consume the request -- and without being told so the thread
        # reads this as the click having consumed something.
        #
        # It used to say the buttons "on the card above" were still live. True,
        # and useless: "above" is however far the conversation has travelled
        # since. Measured -- a click landed 43 minutes and a dozen messages
        # after the card was posted, the alert pointed up at it, and the
        # trusted user asked the agent to list what was parked and approved by
        # typing ids instead. The buttons worked the entire time; nobody could
        # find them. So the alert carries its own (#215), and the click lands
        # where the conversation is.
        #
        # Two cards for one request is fine: both resolve the same id, whichever
        # is clicked gets rewritten to the claimed state, and a click on the
        # other then reads "no longer pending", which is true. The command is
        # not repeated here -- the card renders it, scrubbed, and printing it
        # twice in one message is how a credential gets two chances (#72).
        card = _live_card(queue, key, live)
        if not _fits(card):
            card = None
        # Reached only for "pending", which `status()` never returns without a
        # request -- said out loud because the fallback below quotes it.
        shown = req["command"] if req is not None else f"(request {key})"
        head = (f":warning: {who} clicked *{label}* on request [{key}], but only "
                f"trusted users may act on a parked command -- nothing ran. The "
                f"request is still parked")
        if card is None:
            # No card to carry, so say where the original is and name the
            # command, exactly as before. Scrubbed like every other rendering of
            # a parked command (#72): a credential rides argv routinely, and
            # this is a fresh channel post.
            alert = (
                f"{head} and the *Approve* / *Deny* buttons on the card above "
                f"are still live, so {_trusted_tags(channel, operators)} can act on it there."
                "\n" + redact.scrub(f"```{shown}```")
            )
        else:
            alert = f"{head}, so {_trusted_tags(channel, operators)} can act on it right here."
    posted = _post_alert(ctx, alert, card)
    if posted:
        _mark_alerted(key, channel, user_id)
    retval = _refused(ctx, posted, operators)
    return retval


def _reload_skills():
    """Re-scan the skills paths (#74). Reading files is not a mutation, but the
    trust gate stays on: it changes what instructions the agent will follow."""
    try:
        count = skills.reload()
    except Exception as exc:
        retval = f"reload_skills failed: {exc}"
        return retval
    retval = f"skills reloaded: {count} indexed ({', '.join(skills.names()) or 'none'})"
    return retval


def run_approved(request_id, req, ctx):
    """Core of Approve for a request the caller already acquired (#105):
    consume it (finish before execute -- the same pop-then-run rule as
    always), run it under the channel policy, report."""
    # Every surface checks before it acquires; this is the one they all pass,
    # so a surface that forgot fails closed, and the request stays parked.
    refused = owner_refusal(req, ctx.get("user_id"), ctx.get("channel"))
    if refused:
        return refused
    approvals.finish(request_id)
    payload = req.get("payload")
    if _is_plan(req):
        # A plan card (#603): approving it sends the decision to the session.
        # Nothing runs here, whatever the card's text says.
        from . import peers
        retval = peers.decide(req, "approved", _note(ctx, request_id), ctx)
        return retval
    if payload and payload.get("kind") == "session_start":
        # A session start (#602): the plan is checked again and run by peers;
        # the card's text is never run as a command.
        from . import peers
        out = peers.launch_session(payload)
    elif payload and payload.get("kind") == "mcp":
        # A non-shell approval (#299): route on the payload kind rather than
        # running the display string as a command. mcp.run_payload re-reads the
        # server's credentials from the live policy; they never lived in req.
        out = mcp.run_payload(payload, ctx.get("channel"))
    else:
        # With the REQUESTER's credentials, not the approver's (#338): an
        # approval is permission to run what was asked, not a loan of the
        # approver's token.
        policy = policy_mod.resolve(ctx.get("channel"), approvals.requester_of(req.get("requester"))[0])
        if grant.operator_only(req["command"]):
            # Parked before #522: approved, and refused before it could launch.
            out = tools.execute(req["command"], policy)
            retval = (f"APPROVED by {identity.mention(ctx.get('user_id'), ctx.get('channel'))}, "
                      f"but not run: {req['command']}\n{out}")
            return retval
        out = tools.execute(req["command"], policy)
    retval = f"APPROVED by {identity.mention(ctx.get('user_id'), ctx.get('channel'))} and ran: {req['command']}\n{out}"
    return retval


def _approve_command(args, ctx):
    channel = ctx.get("channel")
    req_id = approvals.canonical(args.get("request_id", ""))
    if not _typed_plan_ok(ctx, req_id, ("approve", "approved")):
        retval = _PLAN_ASK.format(verb="approve", key=req_id)
        return retval
    if (not _is_plan(approvals.peek(req_id, channel)) and approvals.peek(req_id, channel) is not None
            and not _typed_command_ok(ctx, req_id, True)):
        retval = _which_card(ctx, req_id, "approve")
        return retval
    refused = owner_refusal(approvals.peek(req_id, channel), ctx.get("user_id"), channel)
    if refused:
        return refused
    req = approvals.acquire(req_id, channel)
    if req is None and approvals.status(req_id, channel)[0] == "held":
        retval = _held_answer("request", req_id, channel, approvals)
        return retval
    if req is None:
        # How many are parked, never which (#109). The likeliest way to reach
        # here is a trusted user quoting an id off a card from before a restart,
        # and this answer goes back into the tool loop as another turn the model
        # may act on -- so listing the live ids hands it an approvable id the
        # human never named, and "helpfully" retrying with one runs a command
        # nobody quoted. The count still says the queue is not empty, which is
        # what stops "no pending request" reading as "your request was
        # consumed" (#107); the id itself is on the card, where the human is.
        parked = len(approvals.ids(channel))
        also = f" {parked} other request(s) are parked here." if parked else ""
        retval = (
            f"no pending request '{req_id}' in this channel.{also} Do not guess "
            f"another id: ask the user to quote the id from the card they mean, "
            f"or to use its Approve button."
        )
        return retval
    try:
        retval = run_approved(req_id, req, ctx)
    finally:
        approvals.release(req_id)
    return retval


def _may(name, user_id, channel):
    retval = is_operator(user_id) or (name in _CHANNEL_TOOLS and is_trusted(user_id, channel))
    return retval


def dispatch(name, args, ctx):
    if name not in NAMES:
        return f"unknown admin tool: {name}"
    user_id = ctx.get("user_id")
    # A resumed turn runs as the requester but was set going by whoever
    # resolved its cards, so all of them must be allowed (#519).
    channel = ctx.get("channel")
    if not (_may(name, user_id, channel) and all(_may(name, r, channel) for r in ctx.get("resumed_by") or ())):
        what = {
            "set_policy": "change my config restrictions",
            "reload_skills": "reload my skills",
            "propose_skill": "open a skill PR",
            "decline_skill": "decline a skill proposal",
            "deny_command": "deny a mutating command",
            "change_plan": "answer a plan card",
        }.get(name, "approve a mutating command")
        return _refuse(ctx, what, operators=name not in _CHANNEL_TOOLS)
    if ctx.get("late") and name not in _LATE_OK:
        return LATE
    if ctx.get("via_app"):
        # A post an app made in a person's name asks as them under app_people
        # (#748), and decides nothing: an agent must not approve what it asked for.
        return ("REFUSED: this message was posted by an app in its person's name. It may ask, but approving, "
                "denying, answering a card and changing settings are the person's own, by their typing or "
                "the card's button. Nothing was done.")
    if name == "reload_skills":
        retval = _reload_skills()
        return retval
    if name == "approve_command":
        retval = _approve_command(args, ctx)
        return retval
    if name == "deny_command":
        retval = deny(args.get("request_id", ""), ctx)
        return retval
    if name == "change_plan":
        retval = change_plan(args.get("request_id", ""), ctx)
        return retval
    if name == "propose_skill":
        retval = learning.propose(args.get("request_id", ""), ctx, scope=args.get("scope"))
        return retval
    if name == "decline_skill":
        retval = learning.decline(args.get("request_id", ""), ctx)
        return retval
    updates = {
        "cwd": args.get("cwd"),
        "github_repos": args.get("github_repos"),
        "aws_profile": args.get("aws_profile"),
        "exclude": args.get("exclude"),
        "skills": args.get("skills"),
    }
    channel_id = args.get("channel_id") or ctx.get("channel")
    # A linked gateway conversation has no policy of its own (#336).
    channel_id = policy_mod.linked(channel_id) or channel_id
    asker = ctx.get("channel")
    # The channel that asked gets this reply, so it is not told again (#583):
    # only when the change is to its own settings and it had nothing else
    # waiting to be told, or a notice it never got would be lost.
    asker_told = bool(asker) and (policy_mod.linked(asker) or asker) == channel_id
    try:
        asker_told = asker_told and not policy_notice.pending(asker)
    except Exception:
        asker_told = False
    try:
        pol = config.set_channel_policy(channel_id, updates)
        if asker_told:
            policy_notice.mark_notified(asker)
        policy_notice.schedule()
        return f"policy for {channel_id} updated (live): {pol}"
    except Exception as exc:
        return f"set_policy failed: {exc}"
