# Matrix, through voitta-gateway (#566)

This page covers running shmobster in Matrix rooms and using it there. Matrix reaches the
agent through [voitta-gateway](https://github.com/voitta-ai/voitta-gateway) 0.6.5 or later,
the same way [Signal](signal.md) does, and behaves as it does on Signal except where this page
says otherwise. Creating the bot account, its device and key backup, and setting up a room
are the gateway's: see its
Matrix channel doc (`matrix.md` in its [channel docs](https://github.com/voitta-ai/voitta-gateway/tree/master/docs/channels)).
Back to the [README](../README.md).

## Setup

- **Gateway.** In `gateway.yaml`, add the agent's Matrix account under `adapters.matrix` and
  list each room it serves under `conversations`, with this agent's consumer. One Matrix
  account per agent. The gateway joins only listed rooms; invite the account by its Matrix id,
  never by email.
- **Version.** shmobster needs voitta-gateway 0.6.5 or later, for every medium, Signal
  included: 0.6.1 stops treating a direct chat that grew past two people as a DM, 0.6.2
  says which thread an edit is in and which agent sent each of the account's messages, and
  0.6.3 fills `attachment_id` in history, without which a file from earlier in a room cannot
  be attached again (before it, every such file reads as missing). Files received before the
  gateway ran 0.6.3 stay missing. 0.6.5 lets shmobster set its accounts' profile picture
  (#642). Upgrade the gateway first, then shmobster: a shmobster
  that needs a newer gateway than the one running stops serving every gateway medium until
  the gateway is upgraded. With an
  older gateway it serves nothing and logs why once an hour.
- **Policy.** A room is the channel `matrix:<label>`, where `<label>` is its name under the
  gateway's `conversations`, not the room's name in Element. Give it a policy under that key,
  or `link` it to a Slack channel, as on Signal. A direct chat is `matrix:id:<id>` and falls
  back to `default_policy`. `room` makes it one room with a Slack channel or a Signal group
  ([One room across Slack, Signal and Matrix](../README.md#one-room-across-slack-signal-and-matrix-636)).
- **Trust.** `trusted_users` lists a Matrix user as `matrix:<their Matrix id>`, e.g.
  `matrix:@someone:example.org`.
- **Account name.** `gateway.account_name` may be one string for every medium, or one per
  medium: `{"signal": "<Signal profile name>", "matrix": "<Matrix display name>"}`. The agent
  is told the account's name on the medium it is answering on.

## Rooms it will serve

shmobster serves only closed rooms, as it serves only closed Signal groups (CLAUDE.md). The
gateway reads the room's state; a room is open when anyone but an invited user can join it,
when members other than admins can invite, when its history is readable by anyone, when
guests can join a room that is not invite-only, or when it is not end-to-end encrypted. The
gateway's doc lists the rules and who counts as an admin. An open room, or one whose state
cannot be read, is refused: once an hour the agent says why in the room, and every post to it
is withheld.

To close a room in Element, a room admin opens the room settings and:

1. under **Security & Privacy**, sets **Access** to **Private (invite only)**, with
   encryption on;
2. under **Roles & Permissions**, sets **Invite users** to **Admin**. Element's default lets
   any member invite, which counts as open.

A room created inside a space defaults to "space members can join", which is open. The
operator can serve a specific open room anyway by listing `matrix:<label>` in
`allow_open_channels`. The agent re-checks a room at most once a minute.

## Using it

- **Mentions.** Pick the agent's name from Element's autocomplete: that makes a real mention
  (a pill). Typing `@name`, or the account's full Matrix id, also reaches it. A bare name
  without the `@` reaches it only in a room the gateway opts into `names`. Renaming the
  account's display name needs no change here.
- **Quotes.** Replying to one of the agent's messages reaches it too, as on Signal.
- **Threads.** Ask in a thread and the answer lands in that thread, with everything that
  follows from it: approval cards, the outcome of an approval, and the turn that carries on
  after it. The agent reads the thread (its first message and the replies) as its history.
  Each thread has its own approvals, so a card parked in one thread does not hold another,
  or the main timeline.
- **Approvals are text,** as on Signal. A card names the request id; a trusted user answers
  by quoting the card with `approve <id>` or `deny <id>`, or by writing
  `<agent name> approve <id>`. Approved from outside the thread, the request still resolves,
  and its outcome and the resumed turn go to the thread that parked it.
- **People** are named by the operator's `persons` name in `gateway.yaml`, else by their
  Matrix id without the leading `@` (`someone:example.org`). Matrix ids are public, unique
  and chosen once, so showing them reveals nothing. Display names are never used: anyone can
  set theirs to anyone else's name. The agent mentions someone by writing `@<that name>`,
  which goes out as a real Matrix mention.
- **New releases (#584)** reach a Matrix user in `trusted_users` in a direct chat with the
  agent's account. If there is none yet, the gateway opens one, encrypted, and the person gets
  an invite.
- **Attachments, edits, reactions** behave as on Signal: images and files are read (the
  gateway decrypts them), an edit gets one answer, and the agent marks a message it is
  working on with 👀.
- **Long answers** are split to Matrix's limit (the gateway reports it, 24000 bytes), so they
  rarely split at all.
- **What it reads.** Its history is the room's recent messages, or the thread's, read from
  the server: everyone's, words included, as in a Slack thread, not only those addressed to it
  as on Signal. So there are no `[not shown to me]` lines, and `unaddressed_context` adds
  nothing here. With a `room` (#636), a turn in another member gets the same recent messages,
  so there too words that were addressed to no agent; they are read again for each turn and
  not stored.
- **Other agents** on their own Matrix accounts are `persons` entries with `agent: true`, and
  the same three-answer limit between agents applies.

## Not yet

- The agent does not cite messages by their `matrix.to` permalinks; the gateway logs them.
- A post for a thread quotes the newest message the agent has seen there, and that is kept in
  memory. Only an open approval request takes it across a restart, so that its new card lands
  in the same thread ([restarts](signal.md#how-it-behaves)). In any other thread the next
  message sets it again.
