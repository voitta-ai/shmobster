# shmobster -- repo rules

Scoped to this repo. General rules live in the user-level CLAUDE.md.

## Adding an ingest mode

The loop is deliberately ingest-agnostic: `handler.handle()` knows nothing about
Slack, and neither does `announce`. A new ingest (email #25, CLI, anything else)
owns the transport and must wire the same cross-cutting pieces the Slack ingest
does:

- **Upgrade announcement (#77)** -- call `announce.check(post)` once at startup,
  where `post(text)` delivers to that mode's channels. On the first
  announcement with this feature and on each new major version, `announce`
  calls `post(text, dance=True)` instead (#642): send the text as usual, then
  the mascot's dance (`mascot.dance_url()` for a surface that shows a URL,
  `mascot.dance_file()` for one that sends the file), and return whether any
  channel got the dance. A failed dance must not fail the text: only a text
  that reached nobody raises. Skipping it does not
  break anything visibly; it just means operators on that mode stop hearing
  which version they were upgraded to. Do not reimplement the version
  comparison or the state file -- `announce` owns both, so every mode announces
  on the same event.
- **New-release message (#584)** -- call `releases.start(dm)` once at startup,
  where `dm(user_id, text)` sends one person a direct message and raises when it
  did not go out. `trusted_users` mixes transports, so `dm` has to route every
  kind of id in it, as `slack_app._dm` does. It must reach a person and never a
  channel, because it makes no privacy check. Skipping it does not break
  anything visibly; operators on that mode never hear that a release is out. Do
  not reimplement the schedule, the version comparison or the state --
  `releases` owns all three.
- **Resuming after an approval (#169)** -- when a parked request resolves,
  call `handler.resume(req_id, approved, command, result, ...)` and deliver the
  reply the same way a normal turn's reply is delivered, then surface whatever
  that turn parked. Skipping it does not look broken: the command runs and its
  output reaches the surface, and then the task silently stops, one human
  re-mention per step. `handler.resume` owns the "is anything else still
  parked in this thread" rule and returns None when the answer is yes -- do not
  re-implement that check, and do pass the thread id to
  `approvals.claim_unsurfaced(channel, thread_ts)` when surfacing cards, or it
  has nothing to reason about. When a card fails for a reason that may pass,
  call `approvals.unsurface(req_id, retry_after=...)`: it holds the card back
  for a backoff and returns False once it has failed long enough to give up.
  While it returns True, schedule your own surfacing pass for that thread
  `approvals.retry_delay(req_id)` seconds on -- a mention inside the backoff
  does not retry it, and without the timer a quiet thread never sees the card
  again. When it returns False, or the surface rejects the card itself, call
  `approvals.withdraw(req_id)`, say so in the thread, and
  resume from `approvals.take_deferred(channel, thread_ts)` if it returns an
  outcome. A parked request no human can see still counts as parked, and holds
  the thread's resume forever.
- **Asking again after a restart (#589)** -- once the mode can post, call
  `reissue.deliver(mine, cards, line)` once. `mine(channel)` accepts this mode's
  conversations. `cards(channel, thread_ts)` is the surfacing pass a turn ends
  with. `line(row)` posts `reissue.text(row)` and `reissue.excerpt(row)` in the
  row's thread, and returns whether they went out. In the surfacing pass, call
  `approvals.note(req_id, posted=True)` when a card is up (with `card_ts=` if a
  card can be edited later), and show the id in `req["replaces"]` on a card that
  has one. If the thread id alone does not lead back to the thread, pass
  `anchor=` to `approvals.claim_unsurfaced`; it comes back on the request and the
  row. When a card is given up or rejected, call `approvals.unsurface` (for a
  rejected one too) and then `approvals.owe(req_id, reissue.CARD_FAILED)`, before
  `approvals.withdraw`. True means that the request was a re-issued one and is
  such a row now: withdraw nothing and say nothing yet. Once `line` got a row
  out, resume from `approvals.take_deferred` as above, on a thread of its own. A
  bare "approve" must not decide a card that has `replaces`: it may have been
  typed under the old one. Skipping all this does not look broken: the requests
  are parked again, but their cards wait for the next turn in the thread, and a
  request that was lost is never mentioned. Do not save or re-judge a request
  yourself: `approvals` owns the saved copy, and `reissue.take_over()` the
  judging, once per process and before any ingest starts.
- **Answers to cards hold them (#620)** -- the moment a message arrives,
  before reading history or files, call `handler.answer_hold(text, channel,
  thread_ts, user_id, via_app)` and pass what it returns to
  `handler.end_answer_hold()` once that message's turn is over. While it holds,
  no turn can withdraw a card the person may be answering. Skipping it does not
  look broken: a concurrent turn can withdraw the card a trusted person just
  typed "approve" for, and the card they meant is gone when their turn reads
  the thread.
- **Messages sent while the agent was offline (#676)** -- keep the mode's
  position in the state file, and a record of each message taken, written before
  its turn starts, so that a restart neither skips nor repeats one. Once contact
  is back, go by the age of a message sent before that: up to
  `handler.FRESH_SEC`, answer it, and take no `answer_hold` for it; up to a day,
  only ask in its thread whether it is still wanted; older, only log it. Pass
  every turn's `handler.handle()` a `late` function that says whether the agent
  was offline after the message was sent, for an outage or a sleep can also come
  while the turn runs. `slack_catchup.admit` does this for Slack. Give a
  message back only when its turn never started. Skipping it does not look
  broken: a message is lost and nobody is told, or an `approve` typed hours ago
  decides a card. The gateway ingest keeps a position and nothing else.
- **Skill proposals (#129)** -- after a turn, render `proposals.claim_unsurfaced(channel)`
  the way you render `approvals.claim_unsurfaced`: a card or a line naming the id,
  and a way for a trusted user to answer by id (`propose_skill` / `decline_skill`).
  The trajectory record is written by `handler`, so nothing to do there.
- **Question cards (#742)** -- Slack only so far: `handler` offers `ask_questions`
  where the surface has a Slack client, so a mode without cards owes nothing. One
  that grows them renders `questions` sets its own way, lets only the set's
  `person` answer, and gives the turn that the answers start no asker.
- **Settings notices (#583)** -- at startup, call
  `policy_notice.register(post, channels)` and then `policy_notice.check()`,
  where `post(channel, text)` delivers to one channel and returns True only once
  it did, and `channels()` lists the ids that mode serves. A failed post must
  return False so it is retried; do not record anything yourself.
- **Rooms (#636)** -- register how one of the mode's conversations is read:
  `rooms.set_reader(medium, fn)`, once at startup, where `medium` is the part of the
  conversation id before the colon. `fn(channel, asker)` first makes the mode's own
  closed-conversation check, and returns `(None, why)` when it fails or there is
  nothing to read by; else `(rows, None)`, each row `(epoch seconds, speaker, text, file
  names)`, oldest first. Return only what a turn in that conversation would be given,
  store nothing, and leave out this agent's own mirrored copies. It may raise and it may
  be slow: `rooms` turns both into a line that says the member was left out. Skipping it
  does not break anything visibly: a `room` in such a conversation's entry does nothing,
  apart from a line at boot.
- **The weekly roast** -- once at startup, call `roast.register(medium, members, said)`
  for the mode's conversations, and see that the `post` given to `roast.start` reaches
  them. `members(channel)` lists the ids of the people in one, as `trusted_users` spells
  them, and no agent: a tagged agent starts a turn. `said(channel, since)` gives
  `(epoch seconds, member id or None for an agent, text)` rows, oldest first. Both make
  the mode's own closed-conversation check and return None when it fails; raise rather
  than guess. Skipping it does not break anything visibly: a `roast` in such a
  conversation's entry does nothing. Do not keep a schedule or a record yourself --
  `roast` strikes each one off before it is posted, so that a restart cannot repeat it.
- **Summits (#781)** -- register `summits.set_reader`, `set_checker` and
  `set_poster` for the mode's conversations, and after a turn's answer is out,
  call `summits.copy(channel, who, question, answer, thread=, message=, quoted=,
  answer_ids=, mentioned=)`; after a resumed answer, `summits.copy(channel, None,
  None, answer, thread=)`. A real mention in the question of one of the
  operator's people is `summits.MENTION` in the text, with their `persons` id in
  `mentioned`; the poster gets them as `people` and mentions only such a person
  who is in its conversation. Pass the question's files as `files=` and what the
  answer sent as `answer_files=` (`{"name", "mime", "part", "fetch"}`); a poster
  that cannot post a file names it. The poster returns every id it posted and quotes
  only this agent's own messages. Register `summits.set_editor` and
  `set_deleter` for its own messages, and when a question of the mode is edited
  or deleted, call `summits.edit(channel, message, who, text)` or
  `summits.delete(channel, message)`. Skipping it does not look broken: the mode's
  conversations simply never join a summit, or a follow-up lands outside its
  exchange. `summits` owns the closed check and the record; do not repeat either.
- **Identity** -- resolve the agent label and self id before serving, so history
  can be labelled by real speaker (#60).
- **Version reporting** -- the build string comes from `shmobster.build()`; do
  not hardcode it.

## One Socket Mode consumer per Slack app

Nothing but this process may connect with this deployment's app-level token
(`slack.app_token`). Slack hands each event to one of an app's open Socket Mode
connections, so a second consumer silently takes a share of the mentions. On
2026-10-06 an agents-framework approval-button listener configured with this
app's `xapp-` token acked and dropped them. The miss looks like the #66 wedge,
but the watchdog stays green, because this process's own connection is fine.
When wiring any other tool that needs inbound Slack events or button clicks
(approvals, cards, listeners), give it its own app; never point it at this one.
The "Create the Slack app" note in docs/slack.md has the symptom and the check.

## Posting into a channel on an operator's behalf

Never post through this agent's own Slack token when the point of the message is
to make the agent act. Slack does not deliver `app_mention` for a message posted
by the same app, so the mention never reaches `on_mention` and the turn simply
never happens -- and the post reads as the agent talking about itself. An
incoming webhook belonging to this app is the same identity and fails the same
way. A bot or webhook post also carries no human `user`, so `identity.speaker`
reads it as another agent and it can never satisfy a `trusted_users` check.

A Slack MCP server or helper script on the deployment host is usually configured
with this agent's app, so check whose token it holds before using it. Post as
the person instead (the `slack-xoxc-session-client` skill), or hand them the
text to paste. The full reasoning and the verification steps are in the
`slack-agent-cannot-wake-itself` skill.

## Secrets

Config values are `${VAR}` references (#73), never literals -- including in a
running deployment's own `shmobster-config.json`, not just the example. Never
print a config value, and never echo one into a log, a commit, or a channel.

## Deploy only a release

The live deployment runs a released version, never master between releases.
To ship a merged change, cut a release first (the version-bump PR with its
`docs/release-notes/vX.Y.Z.md`; `release.yml` tags it on merge), then move the
live clone to that commit and restart. A master-only deploy also skips the
upgrade announcement, which is keyed on `__version__` (#77), so channels never
hear what changed.

A release that touches the grant walk (`shmobster/grant.py`, or the parser it
uses) runs `.venv/bin/python scripts/execdiff.py generated` on a Mac first, and
`scripts/execdiff.py corpus <deployment-dir>` on the deployment host. Both must
exit 0. A finding is a vulnerability: it goes to a private advisory
(`SECURITY.md`), never into an issue, a PR or the handoff file (#650).

## Open conversations are refused unless the operator lists them

Decided by the maintainer (2026-12-02, #524, replacing the earlier "Signal
closed groups only, never a setting" rule), and not open to argument in a PR.
Channel permission is shmobster's first gate: it is built for private
conversations, and the agent answers whoever is in one. So on every platform
it refuses a conversation anyone can walk into, refuses when it cannot find
out, and says why there at most once an hour:

- **Slack** (`slack_privacy.closed`): a public channel, or a Slack Connect one
  (externally shared, or a share pending -- the other organization's admins add
  its members). DMs pass.
- **Signal** (`gateway_app._closed`): a group the gateway reports as open -- a
  group link on, or members other than admins able to add members.
- **Matrix** (`gateway_app._closed`, #566): a room the gateway reports as open --
  not invite-only, members other than admins able to invite, history readable by
  anyone, guests able to join, or not end-to-end encrypted.
- **Any other gateway medium**: refused, since its openness cannot be read. DMs
  pass on every medium.

The one exception is `allow_open_channels` in the config file: a list of
conversation ids (Slack channel id, `signal:<label>`, `matrix:<label>`) the operator has chosen to
serve while open. It is per conversation, never a global switch; file-only like
`trusted_users`, never a channel policy key, so neither `set_policy` nor the
agent can add to it; and absent means none. The example config must not contain
it, not even commented out -- an operator who wants it reads the README. Do not
add any other route to serving an open conversation, and do not weaken the
default to "warn".

Everything that posts goes through the check: through the gateway (Signal,
Matrix), `gateway_app.send` withholds a post while the group is not closed, an approval card withheld that
way is withdrawn for good (one re-issued after a restart only once the group is
known to be open; until then it is tried again through the same check, #589), and
nothing resumes a task because of it; on Slack, the turn, the resume after an approval, the cards and lines after a restart
(#589), the upgrade announcement, the mirror from the gateway, the weekly roast and the
agent's own post tool each check first. The new-release
message (#584) makes no check because it cannot reach a channel: `slack_app._dm`
takes only user ids, and `gateway_app.dm` only a person's address. The fix for a
refused conversation is in the platform: make the Slack channel private and
unshared; in Signal turn the group link off and set Add members to Only
admins; in Matrix make the room invite-only and set Invite users to Admin.
