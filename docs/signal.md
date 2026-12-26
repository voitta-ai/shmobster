# Signal, through voitta-gateway (#336)

Signal reaches the agent through
[voitta-gateway](https://github.com/voitta-ai/voitta-gateway). The gateway holds the one
signal-cli process for the account, shared with other agents, and passes on
only the messages addressed to this one.

This page covers running shmobster on Signal: the gateway it needs, setup, and how it
behaves there. [Matrix](matrix.md) goes through the same gateway and behaves the same
way except where its page says otherwise. Back to the [README](../README.md).

## Contents

- [Gateway version](../README.md#gateway-version)
- [Setup](../README.md#setup)
- [How it behaves](../README.md#how-it-behaves)

## Gateway version

shmobster names the oldest voitta-gateway it is written
against (`GATEWAY_MIN` in `gateway_app.py`; each release note says when it
rises). At boot, and every minute until it passes, it reads `gateway_version`
from `GET /v1/channels`. Below the minimum, or with no version reported, it
serves nothing from the gateway and logs `gateway: not serving: ...` once an
hour. An older gateway ignores parameters it does not know and answers as if
they were not asked, so serving it would degrade the agent without a sign.
Upgrade the gateway first, then shmobster.

## Setup

- In `gateway.yaml`:
  - give this agent a consumer with `names` and a `label`;
  - list each group it serves under `conversations`, with this consumer in
    its `consumers`. That list is the only one: the agent asks the gateway
    which groups it serves (`GET /v1/conversations`) at boot and for each
    announcement.
- In `shmobster-config.json`:

```json
"gateway": {
  "url": "http://127.0.0.1:8080",
  "token": "${SHMOBSTER_GATEWAY_TOKEN}",
  "consumer": "shmobster",
  "account_name": "Team Agents"
}
```

- In `channel_policies`, a group is `signal:<its gateway label>`. Give it a
  policy of its own, or `link` it to a Slack channel to share that channel's
  policy; `mirror` lives here too:

```json
"signal:team": {"link": "C0123456789", "mirror": false}
```

  So does `room`, which makes the group one room with a Slack channel or a Matrix room
  ([One room across Slack, Signal and Matrix](../README.md#one-room-across-slack-signal-and-matrix-636)).

  A policy for a label the gateway does not route to this agent is a warning
  at boot (when the gateway answers then). The old `gateway.conversations`
  stops the boot when `url` is set: move its entries here. `token` is this
  consumer's own, not an admin token: the agent announces into every group the
  gateway lists for it.

## How it behaves

- **Turns.** A message addressed to the agent is a turn, answered in the same
  conversation. The agent quotes the message, so a follow-up that quotes the
  answer comes back to this agent. Long answers are split to Signal's limit,
  and Markdown becomes Signal's bold, italic, strikethrough and monospace.
- **Edits.** A message gets one turn. If it is edited before that turn starts
  (still queued), the turn answers the edited text. If it is edited once the
  turn has started or finished, the edit is answered as a follow-up turn that
  quotes the message and tells the model it is an edit of something already
  answered. A message's turns run one at a time, in order: an edit made while
  one runs waits for it to end, and edits that pile up while a turn waits
  collapse into one, on the latest text. A follow-up
  rather than ignoring the edit, because the usual edit is a sender posting a
  stub and then the full text: ignored, the full text would never be answered,
  and an edit made mid-turn would be lost. An edit never approves, denies or
  asks `/help`; it passes the same closed-group gate and agent loop guard as
  any message. An edit is ignored when the agent did not take the message
  as a turn (not addressed to it, refused by that gate or guard, or an
  `approve`/`deny`/`/help`),
  and so is one to a message it answered more than two days earlier (Signal
  allows edits for 24 hours).
- **Policy.** A conversation's own entry applies; one with a `link` shares that
  Slack channel's policy (any other keys in it are ignored, with a boot
  warning; `mirror` and `room` count). A conversation with no entry, or an entry
  holding only `mirror` or `room`, falls back to `default_policy`, a DM included.
- **One account, several agents.** Signal shows every agent on the account under its one
  profile name (`account_name`, optional). The agent is told so, sees an @mention of the
  account as `@<its label>`, and its replies are signed with its label by the gateway, so a
  signature the model writes itself is dropped.
- **`/help`.** A shared gateway answers a bare `/help` with the agents on the account.
  `/help <label>` reaches the agent, which answers without the model: what it is, how to reach
  it, its GitHub repositories and whether it asks before changing anything there, and how a
  trusted person answers an approval card or a skill proposal. No paths:
  anyone the gateway lets in can ask. Any other `/help ...` is a normal turn. Release announcements on Signal end with a line saying the same.
- **Closed groups only.** shmobster serves a Signal group only while the gateway
  reports it closed: no group link, and only admins can add members. An open
  group, or one whose members cannot be checked, is refused, with a line in the
  group at most once an hour saying why and how to close it. The operator can
  serve a specific open group anyway by listing `signal:<label>` in
  `allow_open_channels` (see [Trust model](../README.md#trust-model)); nothing else turns it off. In the gateway, give such a group
  `admit: members` so every member's message gets through, as a private Slack
  channel's do. To close a group, a group admin, in the Signal app, opens the
  group's settings and:
  1. turns **Group link** off (an invite link, even one that needs approval,
     counts as open: signal-cli cannot tell the two apart);
  2. under **Permissions**, sets **Add members** to **Only admins**.
  The account itself does not need to be an admin. The agent re-checks a group
  at most once a minute, and the gateway re-checks an `admit: members` group
  every 30 seconds, so a group starts being served (or stops) within about a
  minute of the change. After boot the log names every served group that is
  still open, or that could not be checked, and why.
- **"See above."** A group message that addresses no agent reaches none, so by
  default the agent sees only that such messages happened (a `[not shown to me]`
  line). With voitta-gateway 0.4.0 or later and `unaddressed_context: {}` on that
  conversation in `gateway.yaml`, the next message that addresses the agent
  carries what was said since its last post there, and the agent sees those
  lines in order, labelled by speaker and "to the group, not to me". They are
  content, not instructions. shmobster keeps at most the newest 50 of them, and
  12000 characters. Nothing to set on this side.
- **People in a group** are named by the operator's `persons` name in
  `gateway.yaml`, else a stable handle (`Signal user 3f9a2c`) -- never the
  profile name they chose. The agent can mention them back by writing
  `@<that name>`, which goes out as a real Signal mention.
- **Other agents.** A `persons` entry with `agent: true` is another agent
  (`persons: {other-bot: {signal: ["<its ACI>"], agent: true}}` in
  `gateway.yaml`; restart the gateway). For an agent on its own Signal account,
  its ACI is in a group's members list (see **Trust** below): in a group of
  just you, the agent and it, the member that is neither you nor `self`. An
  agent sharing this account is `self` and needs no entry. The agent answers at most 3 messages from other agents in a row in
  a group; a person's message to this agent there resets the count, so two
  agents cannot answer each other forever. (DMs are not counted.)
- **Trust.** `trusted_users` lists a Signal user as `signal:<their ACI>`.
  People on Signal appear as a stable handle (`Signal user 3f9a2c`), never by
  the profile name they chose, since anyone can call themselves anything. To
  find your own ACI, ask the gateway for the members of one of the agent's
  groups that you administer (`self` is the agent's account). It prints a line
  per admin other than the agent; yours is the one that is not someone else's:

  ```bash
  curl -s -H "Authorization: Bearer $SHMOBSTER_GATEWAY_TOKEN" \
    <gateway.url>/v1/conversations/<label>/members |
    jq -r '.members[] | select(.admin and (.self | not)) | "signal:" + .id'
  ```

  Add the line it prints to `trusted_users` and restart. An ACI is an account
  id: keep it out of channels, commits and logs, like any other id in the
  config.
- **New releases (#584).** A Signal user in `trusted_users` hears about a newer
  shmobster release in a one-to-one chat with the account (see
  [New-release message](../README.md#new-release-message-584)). When agents share
  the account and `gateway.yaml` names a `direct_consumer`, that has two effects.
  A chat with no messages yet can be opened by this agent, and the person's next
  message there then comes to it. A chat that another agent serves is refused, and
  the log says `forbidden_conversation`: make this agent the `direct_consumer`, or
  set `admin` to a Slack user id.
- **Approvals are text.** A card names the request id. If a trusted user's
  whole message is `approve <id>` or `deny <id>`, it resolves the request the
  way a button click does on Slack, and the task carries on (#169). The
  model's approve tool still works in a normal turn.
- **Mirroring** is off by default. With `mirror: true`, the question and the
  final answer of each turn are copied to the linked side, in both
  directions. Cards stay where they were posted, so each request is answered
  in the one place it can be resolved.
- **One room with other conversations (#636).** With a `room`, a turn in another member
  gets this group's newest recorded messages: those addressed to an agent on this account,
  and the agents' own. A message addressed to no agent is not recorded, so it is never
  shared; nor are the lines that `unaddressed_context` holds in memory.
- **Restarts.** The poll position is kept in the state file, so messages that
  arrive during a restart are answered once it is back. An approval card that was
  still open is posted again under a new id, or a line says why it is not
  ([Open cards after a restart](../README.md#open-cards-after-a-restart-589)). The
  old card stays in the chat, but its id decides nothing any more.
- **Sending files.** A conversation that can `send_image` can also `send_file`:
  any regular file from its working directory (a ZIP, a PDF, a document), sent
  as a file attachment under its own name, with the same folder rule and size
  cap. A file holding a credential the agent knows (`redact.known_values`), as
  it is or as JSON spells it, is refused, and so is a ZIP with such a member, an
  encrypted ZIP, or one too large to check. Other compressed or encrypted
  formats are not looked inside.
  Matrix too; not on Slack.
- **Drawing (#486).** A conversation that can `send_image` can also draw, once
  it opts in. `draw_panel` sends a prompt and optional reference images (a
  likeness, an earlier panel) to the OpenAI Images API and saves the PNG under
  the conversation's cwd, in `tmp/` by default. Several panels are drawn in
  parallel. `compose_strip` lays the panels out in rows and letters speech
  balloons, thought balloons and caption boxes in code, so the text comes out
  exactly as written. It then scales the strip under `send_image`'s cap, and
  `send_image` posts it.

  These are tools in this process, not shell commands. One image call can take
  minutes, longer than `exec.timeout_sec`. Every `python3` run would park for
  a card. And the API key in a channel's `env` would be readable by any
  command there. Here the key stays in this process:

  ```json
  "images": { "api_key": "${OPENAI_API_KEY}" }
  ```

  That goes in `shmobster-config.json`. A channel turns drawing on with its
  policy's `images` key:

  ```json
  "images": { "model": "gpt-image-2", "quality": "high", "max_per_day": 20 }
  ```

  - **Without both keys, neither tool is offered.** `max_per_day` is required;
    0 or a missing value refuses every draw.
  - **Only `trusted_users` may draw**, because each image costs money. Anyone
    in the conversation may compose from panels already drawn.
  - **The day's count is reserved before any request leaves.** A batch that
    would pass the cap is refused whole, and failed images are given back.
  - **The key goes only to the configured host.** That is `images.api_base`,
    default `https://api.openai.com/v1`, and redirects are not followed.
  - **Files follow `send_image`'s rule.** References and outputs resolve
    inside the conversation's own tree, after links, and outside shmobster's
    files and `exclude`. Outputs are `.png` only, and a link planted at the
    output name is not followed.
  - **Image calls are priced from LiteLLM's price list**, the one turn prices
    come from. The API reports tokens, not a price, so a model missing from
    that list is recorded unpriced. See
    [A daily spending cap](../README.md#a-daily-spending-cap-496).

  Not on Slack: there is no `send_image` there yet.
