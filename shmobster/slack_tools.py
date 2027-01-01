"""Slack-read tools (#28): let the agent fetch context a user references --
other threads, channel history, or a permalinked message -- using the bot's own
Slack client (needs channels:history / groups:history, already granted).

These are only exposed when the ingress provides a Slack client (i.e. the Slack
app). Other ingresses pass client=None and these tools aren't offered.

Every one of them is scoped to the channel the turn is happening in (#151).
They used to take an arbitrary `channel_id` straight to the client, past
`policy.check`, past the grant layer and past the approval card -- so the agent
could read any channel the bot belongs to, and post (or `<@mention>` someone)
into any of them, with no human in the path. Under the injection surface the
rest of this repo is built around -- thread text, attachments, fetched pages --
that is a cross-channel action a stranger can ask for.

So the target defaults to the current channel, and reaching another one
requires the channel's policy to name it in `slack_channels`. That is #149's
shape rather than an approval card's: a fetch to a host outside `allow_domains`
is refused rather than queued, because "may this channel reach that place at
all" is an operator's decision made in advance, not a per-message one. Posting
into another channel is the same question."""
import logging
import re

from . import attachments, config, identity, policy, redact, slack_privacy, summits

_MAX_OUTPUT = 4000
_PERMALINK = re.compile(r"/archives/(C\w+)/p(\d+)")

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "slack_read_thread",
            "description": "Read all messages in a Slack thread (its parent + replies).",
            "parameters": {
                "type": "object",
                "properties": {
                    "channel_id": {"type": "string", "description": "Channel ID (C...). Optional; defaults to this channel. Another channel works only if this channel's policy names it."},
                    "thread_ts": {"type": "string", "description": "Parent message ts."},
                },
                "required": ["thread_ts"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "slack_read_channel",
            "description": "Read recent messages from a Slack channel.",
            "parameters": {
                "type": "object",
                "properties": {
                    "channel_id": {"type": "string", "description": "Channel ID (C...). Optional; defaults to this channel. Another channel works only if this channel's policy names it."},
                    "limit": {"type": "integer", "description": "How many recent messages (default 20)."},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "slack_read_permalink",
            "description": "Resolve a Slack message permalink (a .../archives/C.../p... URL) to that message and its thread.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The Slack message permalink."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "slack_member",
            "description": "Say who a Slack member id (U... or W...) belongs to: the name, a person or an app, and whether the account is deleted. Use it when a message tags an id that nobody here answers to, or when someone asks whose id it is. It answers only in a turn that a trusted user started.",
            "parameters": {
                "type": "object",
                "properties": {
                    "user_id": {"type": "string", "description": "The member id, bare or as <@U...>."},
                },
                "required": ["user_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "slack_post",
            "description": "Post a message in another thread, in another channel, or at the top of this channel, outside any thread. Mention people and agents there with <@USERID>. Do NOT use it for the thread you are answering in, nor to deliver your answer: your reply is posted in that thread for you, and a <@USERID> in your reply pings that person or agent as a post would. To post into a thread, pass its thread_ts -- without it the message lands in the channel, outside the thread.",
            "parameters": {
                "type": "object",
                "properties": {
                    "channel_id": {"type": "string", "description": "Channel ID (C...) to post to. Optional; defaults to this channel. Another channel works only if this channel's policy names it in slack_channels."},
                    "text": {"type": "string", "description": "Message text. Mention users with <@USERID>."},
                    "thread_ts": {"type": "string", "description": "Optional: post as a reply in this thread."},
                },
                "required": ["text"],
            },
        },
    },
]

NAMES = {t["function"]["name"] for t in TOOLS}

# The answer to a post into the thread that the turn's reply goes to (#683). It
# used to go out, and then the reply followed, saying that it had been posted. An
# agent mentioned in both answered twice.
# shortcut: the agent cannot put several messages into the thread it answers in;
# allow it when someone needs that, such as options to react to one by one.
_OWN_THREAD = (
    "not posted: your reply already goes to this thread. Write this text as your final reply, mentions "
    "included; they ping there as they would in a post. Do not post it in the channel instead."
)


def _fmt(messages):
    lines = []
    for m in messages:
        who = identity.speaker(m)
        text = (m.get("text") or "").strip()
        if text:
            lines.append(f"[{who}] {text}")
    out, cut = redact.clip("\n".join(lines) or "(no messages)", _MAX_OUTPUT)
    if cut:
        out += "\n...[truncated]"
    return out


def _read_thread(client, channel_id, thread_ts):
    r = client.conversations_replies(channel=channel_id, ts=thread_ts, limit=50)
    return _fmt(r.get("messages", []))


def _read_channel(client, channel_id, limit=20):
    r = client.conversations_history(channel=channel_id, limit=int(limit))
    return _fmt(r.get("messages", []))


def _read_permalink(client, url):
    m = _PERMALINK.search(url or "")
    if not m:
        return "not a Slack archive permalink (expected .../archives/C.../p...)"
    channel_id, digits = m.group(1), m.group(2)
    ts = digits[:-6] + "." + digits[-6:]
    r = client.conversations_replies(channel=channel_id, ts=ts, limit=50)
    return _fmt(r.get("messages", []))


_PAGE = 200               # messages per request, the most that Slack advises
_ROOM_THREADS = 5
_ROOM_PAGES = 5           # per thread
_USER = re.compile(r"<@(\w+)(?:\|[^>]*)?>")


def _member(client, user_id):
    """One line on who a member id is (#799). A message that tags the id of a
    deleted app reaches nobody, and without this the agent cannot say so.
    Needs users:read; without it the line says that, and guesses nothing."""
    text = str(user_id or "").strip()
    tagged = _USER.fullmatch(text)
    uid = tagged.group(1) if tagged else text
    if not uid:
        retval = "slack_member: no user_id given"
        return retval
    try:
        user = client.users_info(user=uid)["user"]
    except Exception as exc:
        why = str(exc)
        if "missing_scope" in why:
            retval = "cannot look a member up: this Slack app lacks the users:read scope (docs/slack.md)"
        elif "user_not_found" in why:
            retval = f"{uid}: no such member in this workspace"
        else:
            retval = f"member lookup failed: {exc}"
        return retval
    profile = user.get("profile") or {}
    name = profile.get("display_name") or user.get("real_name") or user.get("name") or "no name"
    kind = "this agent" if uid == config.BOT_USER_ID else ("an app" if user.get("is_bot") else "a person")
    retval = f"{uid}: {name} ({kind}{', deleted' if user.get('deleted') else ''})"
    return retval


def _mirrored(m):
    """Whether this message is a copy that `mirror` put in the channel (#336)."""
    retval = m.get("user") == config.BOT_USER_ID and identity.MIRRORED in (m.get("text") or "")
    return retval


def _name_elsewhere(uid):
    """A Slack member for a reader on another medium, where the member id says
    nothing and is nobody's business (gateway_app.for_signal)."""
    retval = (config.AGENT_LABEL or "me") if uid == config.BOT_USER_ID else identity.handle(f"slack:{uid}")
    return retval


def room_rows(client, channel, asker):
    """A Slack channel as another conversation's turn sees it (#636): rows for
    summits.set_reader. The newest messages, replies in threads included: this
    agent answers in threads, and conversations.history leaves replies out.

    shortcut: misses a thread whose first message is not among the channel's
    last 200, a sixth thread active at once, and what follows a thread's first
    1000 new replies; page further when a room needs those."""
    why = slack_privacy.closed(client, channel)
    if why is not None:
        retval = (None, "; ".join(why))
        return retval
    top = client.conversations_history(channel=channel, limit=_PAGE)["messages"]
    found = {m["ts"]: m for m in top}
    latest = {m["ts"]: m["latest_reply"] for m in top if m.get("latest_reply")}
    # As many messages as are shown are known to be this new, so no older one can be.
    times = sorted({m["ts"] for m in top if not _mirrored(m)} | set(latest.values()), reverse=True)
    oldest = times[summits.MESSAGES - 1] if len(times) >= summits.MESSAGES else "0"
    active = sorted((t for t in latest if latest[t] >= oldest), key=latest.get, reverse=True)
    for parent in active[:_ROOM_THREADS]:
        pages = client.conversations_replies(channel=channel, ts=parent, oldest=oldest, inclusive=True, limit=_PAGE)
        for _, page in zip(range(_ROOM_PAGES), pages):
            found.update((m["ts"], m) for m in page["messages"])
    rows = []
    for ts, m in sorted(found.items()):
        if _mirrored(m):              # its original is where it was said
            continue
        who, text = identity.speaker(m), m.get("text") or ""
        if ":" in asker:
            uid = str(m.get("user") or m.get("bot_id"))
            who = who.replace(f"user {uid}", uid).replace(uid, _name_elsewhere(uid))
            text = _USER.sub(lambda u: "@" + _name_elsewhere(u.group(1)), text)
        if m.get("thread_ts", ts) != ts:
            who += f", in the thread started {summits.stamp(float(m['thread_ts']))}"
        rows.append((float(ts), who, text, [f.get("name") or "a file" for f in m.get("files") or []]))
    retval = (rows, None)
    return retval


_LINK = re.compile(r"<([^@#!|>][^|>]*)(?:\|([^>]*))?>")
_CHANNEL = re.compile(r"<#\w+(?:\|([^>]*))?>")


def plain(text, people=None, mentioned=None):
    """Slack's markup as plain words, for a copy into another conversation
    (#781): people by name, links as their text and address, entities undone.
    With `people` ({Slack id: persons id}) and `mentioned`, a list, a mention of
    one of them is summits.MENTION and their persons id goes in `mentioned`, in
    order (#781 b2)."""
    def one(u):
        pid = (people or {}).get(u.group(1))
        if pid and mentioned is not None:
            mentioned.append(pid)
            return summits.MENTION
        return "@" + _name_elsewhere(u.group(1))
    # A typed MENTION becomes a character no Slack id holds, not nothing, so it
    # cannot join two halves of one (#804 review).
    retval = _USER.sub(one, (text or "").replace(summits.MENTION, "\ufffd"))
    retval = _CHANNEL.sub(lambda c: "#" + (c.group(1) or "a channel"), retval)
    retval = _LINK.sub(lambda l: f"{l.group(2)} ({l.group(1)})" if l.group(2) else l.group(1), retval)
    retval = retval.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return retval


def summit_slack_people(channel):
    """{Slack id: persons id} for the operator's people in this channel's summit
    who have a Slack address (#781 b2), so a mention of one crosses as theirs."""
    name = policy.summit(channel)
    channels = [c for c in config.CHANNEL_POLICIES if name and policy.summit(c) == name]
    retval = {uid: pid for pid, addrs in summits.people(channels).items() for uid in (addrs.get("slack") or [])}
    return retval


def mention_in_copy(client, channel, text, people):
    """A summit copy for this Slack channel, escaped, with each summits.MENTION a
    real mention of its person when they are a person in this channel, else
    their name (#781 b2). The only live markup is what this puts in."""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if summits.MENTION not in text:
        return text
    addrs = summits.people([c for c in config.CHANNEL_POLICIES
                            if policy.summit(c) and policy.summit(c) == policy.summit(channel)])
    try:
        here = set(people_in(client, channel))
    except Exception as exc:  # noqa: BLE001 -- names, not mentions, when it cannot tell
        logging.warning("summit: could not list the people in %s: %s", channel, type(exc).__name__)
        here = set()
    out, people = [], list(people)
    for i, chunk in enumerate(text.split(summits.MENTION)):
        if i:
            pid = people.pop(0) if people else None
            uid = next((u for u in (addrs.get(pid) or {}).get("slack") or [] if u in here), None)
            out.append(f"<@{uid}>" if uid else "@" + (pid or "someone"))
        out.append(chunk)
    retval = "".join(out)
    return retval


def files_line(files):
    """The line a Slack copy names its files in (#781 b3): this app posts none."""
    names = [redact.scrub(f.get("name") or "a file") for f in files or []]
    retval = ("\n[files, not copied here: " + ", ".join(names).replace("&", "&amp;").replace("<", "&lt;")
              .replace(">", "&gt;") + "]") if names else ""
    return retval


def copy_files(files):
    """A Slack message's files as summit copies take them (#781 b3): fetched
    only when a member posts them, with the cap a turn's files have."""
    retval = []
    for f in files or []:
        url = f.get("url_private_download") or f.get("url_private")
        retval.append({"name": f.get("name") or "a file", "mime": (f.get("mimetype") or "").lower() or None,
                       "part": None, "fetch": (lambda u=url: attachments._fetch(u)) if url else None})
    return retval


def people_in(client, channel):
    """The people, not bots, in a Slack channel; raises when it cannot tell."""
    ids = [uid for page in client.conversations_members(channel=channel, limit=_PAGE) for uid in page["members"]]
    retval = [uid for uid in ids if uid != config.BOT_USER_ID
              and not (client.users_info(user=uid)["user"].get("is_bot") or uid == "USLACKBOT")]
    return retval


def people(client, channel):
    """The people in a channel, for roast.register: no bot, no deactivated account.
    Needs users:read. Any failed lookup raises, because a bot taken for a person
    would be tagged, and being tagged starts its turn."""
    if slack_privacy.closed(client, channel) is not None:
        return None
    ids = [uid for page in client.conversations_members(channel=channel, limit=_PAGE) for uid in page["members"]]
    found = {uid: client.users_info(user=uid)["user"] for uid in ids if uid != config.BOT_USER_ID}
    retval = [uid for uid, u in found.items() if not (u.get("is_bot") or u.get("deleted") or uid == "USLACKBOT")]
    return retval


def said(client, channel, since):
    """What was said in a channel after `since`, threads included, for roast.register.

    shortcut: misses new replies in a thread that was started before `since`, and
    what lies past the first 10 pages; page further when a busy channel needs it."""
    if slack_privacy.closed(client, channel) is not None:
        return None
    pages = client.conversations_history(channel=channel, oldest=f"{since:.6f}", limit=_PAGE)
    found = {m["ts"]: m for _, page in zip(range(10), pages) for m in page["messages"]}
    for parent in [ts for ts, m in found.items() if m.get("reply_count")]:
        pages = client.conversations_replies(channel=channel, ts=parent, limit=_PAGE)
        for _, page in zip(range(_ROOM_PAGES), pages):
            found.update((m["ts"], m) for m in page["messages"])
    retval = []
    for ts, m in sorted(found.items()):
        if m.get("subtype") in ("channel_join", "channel_leave") or _mirrored(m):
            continue
        agent = m.get("bot_id") or identity.posted_by_app(m)
        retval.append((float(ts), None if agent else m.get("user"), m.get("text") or ""))
    return retval


def react(client, channel, ts, add=None, remove=None):
    """Best-effort reaction bookkeeping. Needs reactions:write; without it this
    is a no-op and nothing else changes, which is why no caller checks it.

    Slack rejects `already_reacted` and `no_reaction`, and both mean the state
    is already what was asked for -- so a retry, or two deliveries of one press,
    must not turn a cosmetic call into a logged error."""
    for name, fn in ((remove, "reactions_remove"), (add, "reactions_add")):
        if not name:
            continue
        try:
            getattr(client, fn)(channel=channel, name=name, timestamp=ts)
        except Exception as exc:
            if not any(k in str(exc) for k in ("already_reacted", "no_reaction")):
                logging.info("reaction %s %s: %s", fn, name, exc)


def _scope(target, ctx):
    """(ok, reason) for reaching `target` from this turn. The turn's own channel
    always; any other only when the policy named it."""
    here = (ctx or {}).get("channel")
    if not target or target == here:
        return (True, "")
    named = ((ctx or {}).get("policy") or {}).get("slack_channels") or []
    # A bare string is one id, not a haystack. Written `"slack_channels": "C9"`
    # instead of `["C9"]` -- an easy thing to type -- `target in named` becomes
    # a substring test, and a policy naming `C99999` would admit `C9`. Measured
    # before this line existed: it posted.
    if isinstance(named, str):
        named = [named]
    elif not isinstance(named, (list, tuple, set)):
        named = []
    # Surrounding whitespace in a hand-written policy entry is a typo, not a
    # different channel. Case is left alone on purpose: Slack ids are already
    # uppercase, and folding could only ever widen what matches.
    if str(target).strip() in {str(n).strip() for n in named}:
        return (True, "")
    retval = (
        False,
        f"refusing to reach {target}: this turn is in {here or 'no channel'}, and "
        f"{target} is not in this channel's slack_channels policy",
    )
    return retval


def _marker():
    if config.AGENT_LABEL:
        return f":robot_face: [agent: {config.AGENT_LABEL}]"
    return ":robot_face: [agent]"


def _post(client, channel_id, text, thread_ts=None):
    why = slack_privacy.closed(client, channel_id)
    if why is not None:   # nothing goes into an open channel (#524)
        return f"not posted: {channel_id} is not served ({'; '.join(why)})"
    r = client.chat_postMessage(
        channel=channel_id, text=f"{_marker()} {text}", thread_ts=thread_ts or None
    )
    if r.get("ok"):
        return f"posted to {channel_id} (ts {r.get('ts')})"
    return f"post failed: {r.get('error')}"


def dispatch(name, args, client, ctx=None):
    if client is None:
        return "no slack client available in this context"
    here = (ctx or {}).get("channel")
    # An omitted channel_id means "here", which is what the model should be
    # asking for nearly always. A named one still has to clear the scope check;
    # defaulting is a convenience, not the gate.
    target = args.get("channel_id") or here
    try:
        if name == "slack_member":
            # No channel in it: a member id is the workspace's, not a
            # conversation's, so the scope check below has nothing to hold on
            # to. Trust is the gate instead (#800 review): the id may belong to
            # someone outside this conversation, whom a guest here could not
            # look up in Slack, and the name that comes back is that member's
            # own text.
            if not config.is_trusted((ctx or {}).get("user_id"), here):
                retval = ("slack_member: only a trusted user's request may look a member up, and this "
                          "turn's asker is not one. Nothing was looked up.")
                return retval
            retval = _member(client, args.get("user_id", ""))
            return retval
        if name == "slack_read_permalink":
            # The target is inside the URL rather than in an argument, so it is
            # parsed first and checked like any other (#151).
            url = args.get("url", "")
            m = _PERMALINK.search(url or "")
            if not m:
                return "not a Slack archive permalink (expected .../archives/C.../p...)"
            ok, why = _scope(m.group(1), ctx)
            if not ok:
                return why
            return _read_permalink(client, url)
        # "Is there a target at all" before "may we reach it": a falsy target
        # never reached the client either way, but the order said otherwise to
        # anyone reading it.
        if not target:
            return f"{name}: no channel_id given and this turn is not in a channel"
        ok, why = _scope(target, ctx)
        if not ok:
            return why
        if name == "slack_read_thread":
            retval = _read_thread(client, target, args.get("thread_ts", ""))
        elif name == "slack_read_channel":
            retval = _read_channel(client, target, args.get("limit", 20))
        elif name == "slack_post":
            thread = str(args.get("thread_ts") or "").strip()
            if thread and target == here and thread == (ctx or {}).get("thread_ts"):
                retval = _OWN_THREAD
            else:
                retval = _post(client, target, args.get("text", ""), args.get("thread_ts"))
        else:
            retval = f"unknown slack tool: {name}"
    except Exception as exc:
        retval = f"slack read error: {exc}"
    return retval
