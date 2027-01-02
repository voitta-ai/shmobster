# shmobster

[![checks](https://github.com/voitta-ai/shmobster/actions/workflows/checks.yml/badge.svg?branch=master)](https://github.com/voitta-ai/shmobster/actions/workflows/checks.yml)
[![coverage](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/voitta-ai/shmobster/python-coverage-comment-action-data/endpoint.json)](https://github.com/voitta-ai/shmobster/tree/python-coverage-comment-action-data)

**A supervisor and front end for your coding agents, in a private Slack
channel, Signal group or Matrix room.** shmobster runs on the machine where your Claude Code sessions run.
From the channel you see how each session is doing, hand one its next task, and
decide on the plan it sends back. One topic is one thread.

- **See them.** A trusted user asks which sessions are running, and gets each one
  the agent can reach: the context it is using, how often it has compacted, how
  long it has been up, when it was last active.
- **Hand one a task.** A trusted user grants a session to a channel by name.
  From then on anyone in the channel can have the agent message it. Each message
  tells the session who asked and whether that person is trusted. The reply comes
  back to the same thread, unless shmobster restarts first.
- **Decide on its plan.** The agent puts a plan that needs a yes on a card, in
  the session's own words. A trusted user presses Approve, Change or Reject, and
  the decision and their note go straight to the session.
- **Spare an overloaded one.** When a session's context is over the limit, a
  message to it is held, and the thread gets the choice: you start a fresh session
  from a handoff, or a trusted user has it sent anyway. When the agent cannot read
  that figure, it sends the message and says so.
- **Check its work.** The agent has a shell of its own, in a directory tree you
  choose, so it can compare what a session claims with the git history and the
  pull requests. By default, whatever it would change beyond its own working files
  waits for a trusted user's approval.

It does not start sessions, and it does not gate what they run: a session keeps
its own permissions, which are yours. So turn this on only for a channel whose
people you would hand your terminal. It is off by default, and it works with
Claude Code and in Slack only ([`claude_sessions`](#per-channel-policy)).

**With no session at all it is a chat agent you host yourself:** one process on
your own machine, answering in the conversations it is admitted to, running
commands in a directory tree you choose per channel.

Transports are meant to sit behind
[voitta-gateway](https://github.com/voitta-ai/voitta-gateway), one process
that owns Signal, Matrix and Slack (and the phone network) for its agents and
gives them one API; new transports are added there, not here. Today shmobster
still serves Slack directly, over its own Socket Mode connection, and a Slack app
is required to boot; Signal groups and Matrix rooms reach it through the gateway
([docs/signal.md](docs/signal.md), [docs/matrix.md](docs/matrix.md)). Governance imposed
from above across an organization is out of scope: that is a separate product,
code name voitta-cschizo.

**The punch line, before the backstory.** This is about what shmobster itself runs
and says. A Claude Code session has its own rules.

- **Nothing it runs leaves the channel's tree.** Every command -- read-only,
  granted or approved -- executes under macOS `sandbox-exec`, so `ls ~` is
  `Operation not permitted`. No sandbox, no command: there is no unconfined
  fallback.
- **Nothing that mutates runs until a human clicks Approve**, with one
  exception that is always on -- writes inside the channel's own tree and commits
  you authored yourself, so working where the channel is pointed is not a stream
  of prompts. The operator can let a channel do more without a card, in its
  [policy](#per-channel-policy).
- **No single vendor can take it offline.** Model vendors are an ordered
  waterfall; a 429, a 401 or an exhausted budget falls through to the next rung,
  and an exhausted one is parked rather than re-dialled every turn.
- **Nothing it says carries a credential out.** Output is scrubbed where it is
  collected, and the process refuses to boot if the redactor is missing.
- **It can tell you which build it is**, and announces its own upgrades in the
  channel.

**What it costs you:** a macOS machine, a Slack app of your own, a clone of
[voitta-yolt](https://github.com/voitta-ai/voitta-yolt), and at least one model
API key. Use a machine that is always on: a laptop works, but the agent is
[offline while the laptop sleeps](#an-always-on-machine-or-a-laptop-676). While
it is 0.x, an upgrade can need a change in your config or your Slack app; the
release notes say which.

> Delivery style throughout, including the section order: punch line first,
> backstory after --
> ["I'm OK; the bull is dead"](https://www.computerworld.com/article/1702433/i-m-ok-the-bull-is-dead.html).

## At a glance

The same answer, for a reader that parses rather than skims:

```yaml
version:     shmobster/__init__.py   # the anchor; build() reports <version>+<sha>
platform:    macOS            # sandbox-exec is required, and fail-closed
python:      "3.12+"          # CI pins 3.12
entrypoint:  .venv/bin/python -m shmobster.slack_app
check:       .venv/bin/python selfcheck.py    # offline; the repo's whole test surface
service:     deploy/service.sh {install,update,upgrade,restart,status,logs,secrets,uninstall}
ingest:
  - slack socket mode, app_mention + DM events     # direct, required
  - voitta-gateway, Signal groups, Matrix rooms, DMs  # optional: gateway.url; gateway >= 0.6.5
files:
  config:       shmobster-config.json       # $SHMOBSTER_CONFIG       gitignored, chmod 600
  policies:     shmobster-policies.json     # $SHMOBSTER_POLICIES     gitignored, chmod 600
  state:        shmobster-state.json        # $SHMOBSTER_STATE        gitignored, chmod 600
  trajectories: trajectories/<channel>/<date>.jsonl   # $SHMOBSTER_TRAJECTORIES
  logs:         logging.path (the example sets logs/shmobster.log); logs/shmobster.{out,err}.log
  spine:        workspace/*.md              # $SHMOBSTER_WORKSPACE or agent.workspace
needs:
  - voitta-ai/voitta-yolt, at the tag YOLT_PIN names in shmobster/yolt_gate.py   # a clone, not a package: exec classifier + secret_redact; boot refuses one that does not `reject` (#647)
  - a Slack app of your own          # created from deploy/slack-app-manifest.yaml
  - one model vendor key or more     # or a ChatGPT subscription, via the codex rung
gates:       [yolt verdict, grant layer, channel policy, sandbox, human approval]
secrets:     "${VAR} references only, never literals -- in the examples and in a live config"
license:     MIT
```

## Contents

| I want to... | Start at |
|---|---|
| know what this replaced | [What we tried before](#what-we-tried-before) |
| know why it exists at all | [Why this one](#why-this-one) |
| stand one up, or use one | [How to use it](#how-to-use-it) |
| reach a Claude Code session on any machine from Slack | [A Claude Code session in the channel](#a-claude-code-session-in-the-channel) |
| know what it will run on its own | [How it decides what to run](#how-it-decides-what-to-run) |
| change it | [How to improve it](#how-to-improve-it) |
| hear why not something off the shelf | [Why not something else](#why-not-something-else) |

<details>
<summary>Every section</summary>

- [At a glance](#at-a-glance)
- [What we tried before](#what-we-tried-before)
- [Why this one](#why-this-one)
  - [Own / rent / delegate](#own--rent--delegate)
  - [Operating principle: 0, 1, 2, 3, many](#operating-principle-0-1-2-3-many)
  - [Authz = f(user, channel)](#authz--fuser-channel)
- [How to use it](#how-to-use-it)
  - [Talking to it](#talking-to-it)
  - [New instance setup](#new-instance-setup)
  - [Create the Slack app](#create-the-slack-app) ([docs/slack.md](docs/slack.md))
  - [Config & run](#config--run)
  - [Running as a service (launchd, macOS)](#running-as-a-service-launchd-macos)
  - [Running multiple instances](#running-multiple-instances)
  - [Channels through voitta-gateway: Signal and Matrix](#channels-through-voitta-gateway-signal-and-matrix) ([docs/signal.md](docs/signal.md), [docs/matrix.md](docs/matrix.md))
  - [A Claude Code session in the channel](#a-claude-code-session-in-the-channel) ([mods/slack-room](mods/slack-room/README.md))
  - [Question cards (#742)](#question-cards-742)
- [How it decides what to run](#how-it-decides-what-to-run)
  - [A refusal is not a question (#172)](#a-refusal-is-not-a-question-172)
  - [After an approval, the turn carries on (#169)](#after-an-approval-the-turn-carries-on-169)
  - [Asking it what it can do (#9)](#asking-it-what-it-can-do-9)
  - [Trust model](#trust-model)
  - [Approving mutating commands (#48)](#approving-mutating-commands-48)
  - [Sandbox (#116)](#sandbox-116)
- [Credential redaction (#72)](#credential-redaction-72)
- [The model waterfall](#the-model-waterfall)
  - [Free-tier fallbacks](#free-tier-fallbacks)
- [Reading a URL (#62)](#reading-a-url-62)
- [What it costs (#190)](#what-it-costs-190)
  - [A daily spending cap (#496)](#a-daily-spending-cap-496)
- [Skills and learning](#skills-and-learning)
  - [Skills (#74)](#skills-74)
  - [Per-channel memory (#140)](#per-channel-memory-140)
  - [Channel voice (#482)](#channel-voice-482)
  - [The weekly roast](#the-weekly-roast)
  - [Learning (#129)](#learning-129)
- [How to improve it](#how-to-improve-it)
  - [The map](#the-map)
  - [Where a change goes](#where-a-change-goes)
  - [House rules](#house-rules)
  - [Versioning & releases (#76)](#versioning--releases-76)
  - [Where it is going](#where-it-is-going)
- [Why not something else](#why-not-something-else)
- [License](#license)

What to work on next, and the reasoning behind the order:
[docs/HANDOFF.md](docs/HANDOFF.md).

</details>

## What we tried before

A locally maintained fork of the [OpenClaw](https://github.com/openclaw/openclaw)
desktop app. It worked, and then it stopped being the right shape (#1):

- **An Electron app is a poor daemon.** A GUI process, Sparkle updates, and a
  gateway that had to be alive for the agent to be alive.
- **Secrets sat in plaintext.**
- **Every command asked.** In the channel we used most, ~14 of 20 recent agent
  messages were *"approved command did not run / exec denied
  (approval-timeout)"* -- and every denied command was a read-only diagnostic:
  `lsof`, `pgrep`, `find`, `sample`. A gate that fires on `pgrep` teaches you to
  stop reading gates.

One part was worth keeping, and was kept: the `.md` workspace spine
(SOUL / USER / CALIBRATION / RUNBOOKS / TOOLS). It is transplanted here under
MIT with credit (#46,
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)), it is runtime-agnostic, and
the loop boots by reading it.

Why not simply adopt something else off the shelf: see
[Why not something else](#why-not-something-else), at the bottom where it
belongs.

## Why this one

Two features force a bespoke build. Everything else is borrowed.

- **A model waterfall we control.** Rate limits and spent budgets are the
  weather, not the incident. The primary 429s and the next rung answers; a
  vendor that reports no budget is parked instead of re-dialled on every turn
  (#80), and a 429 cools the deployment on the first failure rather than the
  fifth (#51).
- **Multi-user authz.** A channel is a room with other people in it, so
  what the agent may do has to be a function of *who asked* and *where* --
  `authz = f(user, channel)` -- not one global switch.

Neither can be bolted on from outside someone else's loop, because both live
inside the turn: the waterfall decides what happens when a call fails mid-turn,
and authz decides whether a tool call is allowed to happen at all. The rest of
the design is the discipline of refusing to own anything else.

### Own / rent / delegate

- **Own:** orchestration loop, Slack door + socket reliability (Slack is still
  served directly), authz.
- **Rent:** LiteLLM (multi-vendor waterfall), voitta-yolt (exec classifier,
  reused as a library), voitta-gateway (Signal today, and where new transports
  go).
- **Delegate:** browser work to `claude -p` (has claude-in-chrome); do not
  waterfall browser tasks.
- **Transplant:** the `.md` spine (SOUL/USER/CALIBRATION/RUNBOOKS/TOOLS/memory)
  is adapted from [OpenClaw](https://github.com/openclaw/openclaw)'s
  openclaw-workspace (MIT -- see
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) and is runtime-agnostic; the
  loop boots by reading it.

### Operating principle: 0, 1, 2, 3, many

Each axis sits at its own cardinality; architect each to its number; advance
only when that count actually increments.

- vendors = **many** -> rented (LiteLLM, config list)
- owners = **2** -> hardcoded pair
- collaborators = **0 -> 1** -> binary owner/non-owner, no RBAC
- workspace / tenant = **1** -> hardcoded, no multi-tenant
- channels = **many** -> per-channel policy is config

Generalize only when someone else wants in. Not before.

### Authz = f(user, channel)

- **YOLT** answers *is this command mutating?* (read-only -> run; mutating -> gate)
- **Channel policy** answers *is this in scope?* -- a config map
  `channel_id -> {cwd_allow, github_allow, aws_profile, extra_whitelist, owner_only}`

## How to use it

One instance per machine: its own Slack app, its own config, its own launchd
service. The long form is the sections below; this is the short form for
someone who has done it before.

    git clone https://github.com/voitta-ai/shmobster && cd shmobster
    git checkout --detach "$(git for-each-ref --count=1 --sort=-v:refname --format='%(refname:short)' 'refs/tags/v[0-9]*')"   # the latest release
    git clone https://github.com/voitta-ai/voitta-yolt ../voitta-yolt   # the exec classifier
    git -C ../voitta-yolt checkout --detach "$(sed -n 's/^YOLT_PIN = "\(.*\)"$/\1/p' shmobster/yolt_gate.py)"   # the tag this release pins
    python3.12 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.txt   # Python 3.12 or newer
    cp examples/shmobster-config-example.json shmobster-config.json
    cp examples/shmobster-policies-example.json shmobster-policies.json
    chmod 600 shmobster-config.json shmobster-policies.json
    # create the Slack app from deploy/slack-app-manifest.yaml, then fill both files
    .venv/bin/python selfcheck.py                  # offline; ends with "selfcheck OK", exit 0
    .venv/bin/python -m shmobster.slack_app        # foreground; launchd for real use

### Talking to it

@mention it in a channel it has been invited to, **or just message it
directly** -- in a DM the message is the address, so no mention is needed
(#23). It reacts `:eyes:` as soon as it has the message (#32) and replies in
the thread. When the turn is over, `:eyes:` becomes a verdict (#475):
`:white_check_mark:` when it is finished, `:raised_hand:` while a card in the
thread waits on a human (it turns into a check mark once the task resumes and
finishes), `:x:` when the turn failed. The thread is the session, so a follow-up does not have to repeat
itself (#11). Attach an image or a text file and it reads it (#68).

A DM is the same turn as a mention: same handler, same policy lookup, same
approval cards. **Trust does not change with the door** -- `trusted_users` is
per user, so the same person has the same authority either way. The channel id
a DM resolves to (`D...`) takes a policy like any other, and one that is absent
falls back to `default_policy`; a deployment that wants DMs narrower than its
default says so there.

DMs need two changes to the shipped manifest: `message.im` under `bot_events`,
and `messages_tab_read_only_enabled: false` under `features.app_home` (then
reinstall). Without them the app's Messages tab is read-only: the agent can write
there (#584), and a person's post fails with
`restricted_action_read_only_channel`. They are off by default on purpose: a DM
has one human in it and nobody else watching, so the channel thread stays the
place for work others should see.

What that feels like in practice:

- **Read-only work just happens.** No confirmation step for a `git log`, and no
  approval spam -- that was the point (see
  [What we tried before](#what-we-tried-before)).
- **A click gets a receipt.** Approve or Deny reacts `:eyes:` on the card
  immediately, the same signal a message gets, and that becomes
  `:white_check_mark:` or `:no_entry_sign:` when the result lands (#206).
  Without it there was no way to tell "the click landed and the command is
  running" from "the click was lost" until the card rewrote itself, which is
  what the stall this fixed (#169) used to look like.
- **A mutating command comes back as a card** with Approve / Deny. Anyone in the
  channel may ask for it; only a trusted user may release it. `@agent approve
  <id>` does the same job when the buttons are out of reach.
- **A trusted user can re-scope a channel from inside the channel** -- "you may
  also use repo `x/y`" calls `set_policy`. Nobody can grant *themselves* trust
  that way; the trusted list is file-only.
- **It knows which build it is.** Ask it.

How a pasted URL is read is in [Reading a URL (#62)](#reading-a-url-62); a channel that
should read any public page sets `read_domains`.

### New instance setup

One instance per machine (each its own Slack app + config). **Bringing one up
on a second machine: [docs/NEW-MACHINE.md](docs/NEW-MACHINE.md)** -- the same
steps plus the config keys and hand steps that a first install needed, which log
lines to expect on first boot, and the smoke test.

One instance per machine (each its own Slack app + config):

1. Clone this repo and check out its latest release tag, which is what the service
   runs (`master` can be ahead of it):
   `git checkout --detach "$(git for-each-ref --count=1 --sort=-v:refname --format='%(refname:short)' 'refs/tags/v[0-9]*')"`.
   Then clone [voitta-ai/voitta-yolt](https://github.com/voitta-ai/voitta-yolt)
   (the exec classifier) beside it, and check yolt out at the tag that `YOLT_PIN` in
   `shmobster/yolt_gate.py` names:
   `git -C /path/to/voitta-yolt checkout --detach "$(sed -n 's/^YOLT_PIN = "\(.*\)"$/\1/p' shmobster/yolt_gate.py)"`.
2. `python3.12 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.txt`.
   The interpreter must be Python 3.12 or newer, because CI runs 3.12 and the lock is
   resolved for it. The `python3` that ships with macOS is older, and pip then fails
   with `No matching distribution found for` the first locked package that needs a
   newer Python (`aiohappyeyeballs==2.7.1` when this was written). Install a newer
   Python, for example with `brew install python@3.12`.
3. Create the Slack app ([docs/slack.md](docs/slack.md)) -> bot + app tokens.
4. `cp examples/shmobster-config-example.json shmobster-config.json` and fill:
   Slack tokens, `agent.label`, `channels`, `waterfall` keys, and
   `exec.yolt_classifier` (path to voitta-yolt's `hooks/grammar_classifier.py`).
   Then `chmod 600 shmobster-config.json`. For per-channel policy,
   `cp examples/shmobster-policies-example.json shmobster-policies.json` and fill.
5. `.venv/bin/python selfcheck.py` (offline sanity). A pass prints one stdout line,
   `selfcheck OK -- shmobster <version>+<commit>`, and exits 0. Stderr also carries
   warnings and logged errors, some with tracebacks; a pass still shows them. A run with
   no such stdout line, or with a non-zero exit, failed.
6. Run under launchd (see below), after `deploy/service.sh secrets` has given
   launchd every `${VAR}` the two config files reference.

On a machine other than the maintainer's, read
[the hand steps the first such install needed](docs/NEW-MACHINE.md#steps-a-first-install-on-someone-elses-machine-needed-by-hand)
first: subscription rungs and the daily cap, the `images` key, the agent's own
clone, GitHub access, Claude-session grants, and DMs.

### Create the Slack app

Moved to [docs/slack.md](docs/slack.md): creating the app from the manifest, its scopes,
and what a live app holds.

### Config & run

One JSON config, no `.env`. Copy the example and fill it in:

    cp examples/shmobster-config-example.json shmobster-config.json
    chmod 600 shmobster-config.json   # holds secrets; gitignored

The example refers to environment variables that you may not have, and an unset one
stops startup. A Slack-only install, or one without every provider key, deletes what it
does not use before its first start: the `gateway` block (`SHMOBSTER_GATEWAY_TOKEN`); the
`images` block (`OPENAI_API_KEY`; without it the agent cannot draw, and says so); each
`waterfall` row whose `api_key` variable is not set, leaving at least one row (the first
row is the primary); and each `env` entry of a channel in the policy file whose variable
is not set (the example policy names `VERCEL_TOKEN` and `HEROKU_API_KEY`).

`shmobster-config.json` fields:

- `slack.bot_token` / `slack.app_token` -- from your Slack app (see
  **Create the Slack app** above).
- `slack.channels` -- optional list of `{name, id}`. It does not decide where
  the agent answers: it answers a mention in any channel it is a member of. The
  upgrade announcement goes to every channel the bot is a member of (read from
  Slack, see [Slack scopes](docs/slack.md#slack-scopes)) and to every DM (`D...`) listed here; this list
  is the fallback when the token cannot list channels, and `name` labels the
  channel in log lines.
- `agent.label` -- name shown in the post marker `[agent: <label>]`. Leave empty
  (or omit) to auto-derive from the Slack app's display name on boot (#8), so the
  label matches whatever you named the app.
- `agent.workspace` -- path to the `.md` spine (point at an openclaw-workspace
  clone, or use the bundled `./workspace`).
- `waterfall` -- ordered vendor list, first = primary. Each entry: `name`,
  `model` (LiteLLM id), `api_key`, optional `api_base` (for OpenAI-compatible
  endpoints like openrouter / nvidia), optional `vision` (true/false).
  A request carrying an image asks the rungs that read images first, in
  their configured order, then the rest (#568). Whether a rung reads images
  comes from its `vision`, else LiteLLM's model map; a `codex/` rung and a
  model LiteLLM does not know count as text-only. Set `vision` when the map
  is wrong about a model. The log line `waterfall: image turn; asking ...`
  names the rungs passed over.
- `image_lookback` -- how many messages before the one being answered have
  their images attached again (default 10; 0 for none) (#568). History is text,
  so without it an image sent a message or two before the question is out of
  the model's reach. Each is labelled with its sender and how far back it is,
  newest first, up to 8 MB in all; a turn carrying them counts as an image turn
  for the waterfall above.
- `budget_park_sec` -- how long to skip a vendor that reported no budget
  (default 3600; 0 disables). See **When a vendor runs out of budget**.
- `approval_reissue_max_age_sec` -- how old an open approval request may be for a
  restart to ask for it again (default 86400, one day; 0 asks for none again). An
  older one gets a line in its thread. See
  [Open cards after a restart](#open-cards-after-a-restart-589).
- `skills.paths` -- directories of skills to load (see **Skills** below). Omit
  for none.
- `waterfall_timeout_sec` -- per-request ceiling for every rung (default 45);
  a row may override with its own `timeout_sec` (#125). Without one, a rung
  that accepts the connection and never answers holds the turn for litellm's
  600s default and the fallbacks never run. A timeout logs a `waterfall:` line
  and fails over.
- `logging` -- where the agent's own log goes (#155). With `path` set it owns
  the file: created **0600** inside a **0700** directory and rotated by size
  (`max_bytes`, default 10 MB; `backups`, default 5). Omit the block and
  logging goes to stderr, which under launchd means the supervisor's redirect
  decides everything -- on one deployment that reached **185 MB, mode 0644**,
  of mostly reconnect noise, with nothing rotating it. The contents are
  redacted at emission, so what an unbounded world-readable log exposes is not
  credentials; it is every command every channel asked for.
  **Adopting this on a running deployment:** set `logging.path`, `chmod 600`
  the existing log once (launchd's `Umask` only applies to files it creates),
  and restart. The plist's `StandardErrorPath` then catches only what escapes
  logging.
- `learning.trajectory_days` -- how long a turn's trajectory is kept (default
  14, matching the window `trajectory.thread()` reads back over). Pruned at
  startup. `0` keeps everything, which is what the deployment did until #155 --
  a record holds the request, every tool call and the answer, scrubbed but
  durable.
- `release_check` -- once a day, look for a newer shmobster release and tell the
  operator in a direct message (default `true`; `false` turns it off). See
  [New-release message](#new-release-message-584).
- `release_repo` -- whose releases those are (default `voitta-ai/shmobster`), for
  a deployment that runs a fork.
- `admin` -- one user id, written as in `trusted_users`: the only person told
  about a new release. Without it, everyone in `trusted_users` is. It grants
  nothing.
- `owner` -- the person whose machine this install runs on (#608): one user
  id, or a list of that person's ids, one per medium, written as in
  `trusted_users`. The owner is always a trusted user, deployment-wide, whether
  or not `trusted_users` lists them. With it set,
  two things are theirs alone, because both act on their machine outside
  shmobster's sandbox: granting a Claude session (`grant_claude_session`), and
  approving an MCP card. Anyone else trusted is refused with a line naming the
  owner, and so is a grant asked for in a message an app posted with the
  owner's token, `app_people` or not. The card stays open; a trusted user may still deny it, and may
  still message a session that is already granted. An MCP call in a
  conversation on a medium where the owner has no id is refused rather than
  parked, since nobody there could approve it. Config file only. Without
  `owner`, any trusted user may do both, as before, and the boot log says so.
- `exec` -- shell-exec gate (Iter 1). `yolt_classifier`: path to
  [voitta-yolt](https://github.com/voitta-ai/voitta-yolt)'s
  `hooks/grammar_classifier.py` -- read-only commands auto-run, mutating ones
  park for a trusted user's approval (see **Approving mutating commands**).
  `cwd`: working dir for commands. `timeout_sec`: per
  command. (Clone voitta-yolt first; its `tree-sitter` + `tree-sitter-bash` deps
  are in requirements.txt.)

  **`requirements.txt` is a lock, not a wish list (#152).** It is generated from
  `requirements.in` -- the five direct dependencies plus one floor on a
  transitive one -- and carries every transitive package pinned with hashes,
  resolved for every platform this runs on:

      uv pip compile --universal --generate-hashes \
          --python-version 3.12 -o requirements.txt requirements.in

  Install with `--require-hashes` so the lock is enforced rather than
  suggested. The floor that matters is `aiohttp>=3.14.3`: it arrives through
  litellm and slack-sdk, so nothing here chose its version, and the 3.14 line
  is where a batch of request-smuggling and redirect credential-leak fixes
  landed. CI runs `pip-audit` on every PR and once a day, which is what would
  notice the next one ([Dependency audit](#dependency-audit-586)).

  **Supported: only the tag `YOLT_PIN` names in `shmobster/yolt_gate.py`.**

  The version floor first moved to 2.0.1 for two reasons, one inherited and one new.

  The inherited one is write targets. Four holes closed between 1.2.0 -- where
  `--no-user-allow` landed -- and 1.6.0, and one of them mattered here:
  voitta-yolt#128 (1.3.0) read `$HOME/...` as a redirect target, and before it
  `echo x > $HOME/.ssh/authorized_keys` classified **safe**, which on this side
  means auto-run with no card. #127 (1.4.0) covers agent-steering writes; #136
  (1.5.0) and #138 (1.6.0) were silent upstream rather than granted. All four
  are inside the supported range.

  The new one is `--cwd`, which arrived in 2.0.1 (voitta-yolt#145) alongside
  the `deny` verdict becoming reachable from the CLI. `deny` is produced by
  git-state predicates read from the directory the command would run in, so
  without the flag the classifier judges whichever directory this agent process
  happens to be in. That fails in both directions and announces neither: a
  false deny citing a branch the channel never named, or -- from a non-git
  directory -- no deny at all. Startup probes the flag with a command no
  version calls anything but unsafe, because a classifier that predates it
  takes `--cwd` as the command and answers about the flag string:

      1.6.0, no flag:      cat README.md   safe    | cat: read-only
      1.6.0, with --cwd:   cat README.md   unknown | no rule: --cwd

  **2.0.x no longer answers "is this read-only", and that is by design.** Phase
  3 cut `rules/shell.json` from 136 entries to 28 -- it now carries only what
  YOLT refuses to delegate -- so `cat`, `ls`, `grep`, `git status` and
  `gh pr list` come back `unknown`. For the PreToolUse hook `safe` and
  `unknown` are the same silent exit, which made the deletions free there; here
  they are opposite verdicts. Delegation is defined by *absence* of a rule, so
  `cat` and a command YOLT never heard of are indistinguishable, and no upstream
  change can separate them without restoring the list 2.0.0 deleted.

  So the read-only set lives here now, as `grant.READ_VERBS` (#177). It is
  consulted only when YOLT says `unknown`, never over `unsafe` or `deny` -- it
  can promote, never override -- and it is deliberately **not** parity with
  1.6.0's `safe` set, which included things that mutate:

      git branch -D x                1.6.0: safe    2.0.1: unknown
      git remote add o https://e/r   1.6.0: safe    2.0.1: unknown
      git config user.email x@y      1.6.0: safe    2.0.1: unknown
      gh api repos/o/r               1.6.0: safe    2.0.1: unknown

  The bar for entry is that no flag turns the command into a write, which is
  why `sort` (`-o`), `uniq` (output positional), `find` (`-delete`), `xargs`
  (runs its argument), `awk` (`system()`) and `tree` (`-o`) are absent. `git grep`
  is on the git list with its two program-running options refused:
  `-O`/`--open-files-in-pager` runs the pager it is handed whether or not
  anything is a terminal, and `--textconv` runs the configured driver. Both are
  refused in every spelling git accepts -- abbreviated long names and clustered
  short flags -- and such a command parks for a card.

  `npm` is admitted for `ls`/`list` only (`grant.NPM_READS`): local, no network,
  no scripts. An option before the subcommand parks it, for `npm` and for an
  `aws` read alike: `npm --loglevel ls install x` installs, and `aws s3
  --quer ls rm s3://b/k` removes, because the option takes `ls` as its value.
  An `aws` read still runs with a global option there that the gate knows,
  with its value or without one (`--region us-east-1`, `--no-cli-pager`), and
  with one written `--name=value`. npm reads `--json=install` as `--json` and
  the word `install`, so for `npm` no option may stand there: write it after
  the subcommand (`npm ls --json`). An `aws` read with `--endpoint-url`, under
  any spelling aws takes for it, parks: the signed request goes to the host
  that is named.
  `npm view`/`outdated` are left out because they reach whatever
  registry a `.npmrc` in the channel tree names, a host nothing vets against
  `allow_domains`; install/ci/run/exec/publish and all of `npx` park. `vercel`
  parks entirely until it is a per-channel, project-scoped grant.

  Archives are read in one shape each (#617): `unzip -l` or `unzip -p` (with
  `-q` at most), and `tar -tf` (letters `t`, `v`, `z`, `j`, `J`, `f` only,
  archive name with no `:`, which GNU tar fetches over rsh). Every word must be
  a literal. Anything else -- `-d`, `-o`, `tar -x`, `--to-command`,
  `--use-compress-program` -- extracts or runs something and parks. `gh
  --version` alone is a read too.

  Two more classes are excluded although they never mutate. AWS operations that
  write a local file (`s3api get-object` and kin) are excluded because the CLI
  spells that destination as a bare trailing positional, with no option name to
  filter on. AWS operations that hand back a credential (`get-secret-value`,
  `get-login-password`, `get-session-token`, `get-parameter`, ...) are excluded
  on #149's argument rather than the mutation one: a fetch is read-only here
  while being an effect out there, and so is a command that puts secret
  material into a channel. The redactor does not cover that case -- a bare token
  has no shape to catch. This is stricter than 1.6.0, where all of them were
  `safe`. A read verb also stops
  being a read when its output lands in a file: YOLT cannot tell us, since
  `cat x`, `cat x > out.txt` and `cat x > /usr/local/bin/foo` are one `unknown`
  to it, so the redirect is caught in the grant layer's AST walk or not at all.

  Two compound shapes are reads too (#373), when every part is granted by these
  read rules and never by a classifier verdict. A plain `for f in <words>; do
  ...; done` is, when its list is literals or globs, its variable a short
  lower-case name, and nothing in it redirects into a file; C-style `for`,
  `while` and `select` park. A command substitution in an argument is, when
  the command taking it is a read verb or a git read, a `--` that is no
  option's value comes before it, and the command inside is a read: its output
  becomes argv, and before `--` a word in it could be an option. So
  `git log -- $(git ls-files '*.py')` runs and `cat $(git ls-files)` parks.
  `--end-of-options` does not count: `git shortlog` still reads options after
  it. Arithmetic (`$((x))`, `$[x]`) and any `${...}` beyond a bare name park
  everywhere, because they evaluate a variable's value as code.

  The classifier is invoked with `--no-user-allow` (#148), so "read-only" means
  what YOLT's own rules say. Without it, YOLT also promotes anything matching a
  `Bash(...)` entry in `~/.claude/settings.json` or a project
  `.claude/settings*.json` -- the operator's *interactive* Claude Code
  permissions, written for a human at a terminal, applied here to commands a
  channel asked for. On one deployment that was 123 patterns, among them
  `gh pr merge*`, `gh api*` and `codex exec *`: mutating, and auto-run. That
  flag needs voitta-yolt >= 1.2.0 (the floor above is higher for other
  reasons); on an older one every command parks and
  startup says so (`yolt preflight:` in the log). A boot line also reports how
  many allow patterns were in play, which should be `0`.

#### Secrets: reference the environment, don't paste keys (opinionated)

Any string value in the config may contain `${VAR}`, expanded from the process
environment at load time -- e.g. `"api_key": "${ANTHROPIC_API_KEY}"`,
`"bot_token": "${SLACK_BOT_TOKEN}"`. A referenced variable that is **unset fails
startup loudly** (it never sends an empty credential). Prefer this over literal
keys so the config file holds no secrets. Don't like it? Send a PR.

Values are **never logged**: shmobster logs no credential, and the LiteLLM router
is pinned to non-verbose + WARNING so it can't dump request params (which carry
`api_key`). See [voitta-yolt#84](https://github.com/voitta-ai/voitta-yolt/issues/84)
for why that matters.

**macOS launchd caveat:** launchd does **not** read `~/.bash_profile`, so a
service-run shmobster won't see your shell's exports and `${VAR}` expansion fails
loudly at boot. Put the vars in the launchctl environment (`deploy/service.sh
secrets` asks for each one and sets it there, or `launchctl setenv VAR value`) or in
the plist's `EnvironmentVariables`. Four things about that are easy to get wrong, and each
one looks like a missing variable:

- **A running service does not see a later `setenv`.** Its environment is a
  snapshot taken when the service was bootstrapped, and `launchctl kickstart -k`
  (what `deploy/service.sh restart` uses) reuses the loaded definition. A new
  variable needs `bootout` + `bootstrap` -- `deploy/service.sh update` -- before
  the process can see it. Check what the service actually has:

      launchctl print gui/$(id -u)/ai.shmobster.agent | sed -n '/environment/,/}/p'

- **`launchctl getenv` exits 0 whether or not the variable is set**, so
  `getenv X && echo present` always says present. Measure the output instead:
  `launchctl getenv X | wc -c` -- 0 bytes means unset.

- **A sync tool that greps `^export` out of one profile misses sourced files.**
  If `~/.bash_profile` does `. ~/.bash_profile_extra.sh`, a text scan never sees
  what that file defines, and those variables silently never sync. Compare
  `grep -c '^export' ~/.bash_profile` against `bash -lc 'compgen -e' | wc -l`; if
  they differ, deriving the list from the live login environment is the fix.

- **The live environment includes the session you run the sync from.** Run
  it from a cmux pane or a Claude Code session and `compgen -e` carries
  `PROMPT_COMMAND=_cmux_prompt_command`, thirty `CMUX_*` identity vars,
  `CLAUDECODE=1`, `CLAUDE_CODE_CHILD_SESSION=1`, a `CLAUDE_CODE_MESSAGING_SOCKET`
  that dies with the session, and `NODE_OPTIONS=--require=<a $TMPDIR file>` --
  and the next `bootstrap` snapshots all of it into the service, where
  `tools.py` copies it into every command the agent runs (#118). Nothing errors;
  every `node` under the agent just depends on a `$TMPDIR` file the OS reaps
  after a few idle days. Denylist session-scoped names in the sync
  (`PROMPT_COMMAND`, `CMUX_.*`, `CLAUDE.*`, `GHOSTTY_.*`, `TERMINFO`,
  `NODE_OPTIONS`, `CODEX_.*`, `AI_AGENT`) and audit the service with the
  `inherited environment` print above. A wrong value is stickier than a
  missing one: `launchctl unsetenv` each name, *then* `deploy/service.sh
  update` -- `restart` (kickstart) keeps the snapshot, and the bootstrap half
  of `update` can race `bootout` (#92).

#### Per-channel policy

Per-channel policy lives in its own file, not in `shmobster-config.json`, so a
machine's channel layout is versioned separately from the token/key config:

    cp examples/shmobster-policies-example.json shmobster-policies.json

`shmobster-policies.json` (gitignored; path overridable via `SHMOBSTER_POLICIES`):

- `channel_policies` / `default_policy` -- per-channel capability envelope
  (Iter #4). Channels not listed use `default_policy`. Each policy:
  - `cwd` -- commands run here (a channel scoped to a project points at that
    project's dir). A *free-for-all* channel is just `{ "cwd": ... }` with no
    further keys -- nothing to restrict. `~` and `$VARS` are expanded at
    exec-time, so `"~/src/myproject"` works.
  - `github_repos` -- git/gh limited to these `owner/repo` globs (e.g.
    `["your-org/*"]` or a single `["org/repo"]`). Omit for no repo restriction.
    It is the **read** scope, and the write scope too unless `github_write`
    is set (#497). A `gh` command that does not name its repository reaches
    the checkout's, which then has to be in scope with every remote it has
    (gh picks among them). A name counts as the
    command's own only where gh is sure to read it: right after `gh repo
    <action>`, as an issue or pull request URL right after the action, as the
    `gh api` path, or as `-R OWNER/REPO` that does not directly follow another
    option. Anywhere else, the name and the checkout's repository are both
    checked, so put `-R OWNER/REPO` right after the subcommand. A bare name
    (`gh repo view NAME`) is a repository of the token's owner: it is in scope
    only under a pattern that admits `NAME` for every owner (`*/NAME`).
    `gh repo list OWNER` needs a pattern that admits every repository of
    `OWNER` (`OWNER/*`), and `gh repo list` alone one that admits everything.
    A `gh api` call is held to the repository in its path. With an option the
    check does not know it is refused, because the path cannot then be told
    from the option's value (`gh api -iq <expression> <path>`).
  - `github_write` -- the repos a channel may change on GitHub, as `owner/repo`
    globs: `git push`, and `gh` subcommands and `gh api` calls that write (any
    method but GET, or any field). A `gh` subcommand that is not a known read
    counts as a write. A command that writes is checked whole against this
    list. `[]` means no GitHub writes at all. Without the key, writes are
    scoped by `github_repos`, as before. On GitHub's side the channel's token
    is the operator's, so this list is shmobster's own enforcement; a
    fine-grained token per channel would make GitHub enforce it too.
  - `github_write_free` -- `"all"` or `"trusted"`: GitHub writes need no card
    when they target repos in `github_write`. With `"trusted"`, this applies only when the person
    asking is a trusted user. That is every `gh` write (merges, releases, `gh api`
    on a repo path, ...) and every `git push` (default branch, force, delete,
    tags). shmobster decides only *where* a write may go: execution checks every
    target against `github_write`. *What* is safe to do in a repository is that
    repository's own rules -- protect the default branch and tags with GitHub
    branch protection or rulesets, and say in the repo what agents may do. Still
    carded: gh nouns other than the built-in repository ones (`pr`, `issue`,
    `label`, `release`, `api`, `repo`, `run`, `workflow`, `secret`, `variable`,
    `ruleset`, `cache`), so aliases, extensions, `auth` and `config` card;
    `issue transfer` and `repo fork`, whose second repository is unchecked; a
    secret, a variable or a ruleset of an organization or a user (`--org`,
    `--user`); and
    a push that also pushes submodules (`--recurse-submodules`,
    `push.recurseSubmodules`, `submodule.recurse`). Also carded, with or
    without the key, is a `gh` command that names a repository or a host in a
    form the check does not read: a host other than github.com, `-R` bundled
    with other short flags (`-sdR`), `--branch-repo`, and a URL that is not
    the first operand of `gh pr`, `gh issue` or `gh repo`. A `gh repo` write
    also keeps its card unless its repository is the first operand and is
    written `OWNER/REPO`. Write `-R OWNER/REPO` apart and put the repository
    or the URL right after the action. So is a `gh` command with an option
    before its subcommand, unless that option is `-R`, `--repo` or
    `--hostname` or is written `--name=value`: gh takes the word after any
    other as the option's value, so `gh pr --body view merge 5` is a merge and
    not a `view`. Channel policy refuses such a command outright, approved or
    not, because it cannot tell which repository it reaches. Without the key, every GitHub write is
    carded, as before.
  - **Local git, and `clone_repo`.** Git reads (log, show, diff, status, ...)
    run without a card in any checkout the channel's sandbox can see: its own,
    a repo under an `allow_read` root, and a `clone_repo` clone. Repos under
    `exclude` or the deployment's own roots are excluded. This is safe because the sandbox freezes every
    `.git` entry: no command in a channel can create a repository or change
    one's config or hooks, which are what make git run other programs. That is
    also why `git clone` fails in a channel. The agent's `clone_repo(owner/name)` tool
    clones a repo in `github_repos` into `repos/<owner>/<name>` under the
    working directory, from outside the sandbox, with no hook templates and no
    submodules. It is off in a channel with per-user GitHub credentials
    (`user_env`): a clone in the shared tree would give everyone one person's
    access.

    The system prompt lists the checkouts found where the agent works (#637),
    so it stops guessing `repos/<owner>/<name>`: the working directory, its
    direct children and `repos/<owner>/<name>`, each with the GitHub
    repository its `origin` names, kept when that repository is in
    `github_repos`. git answers, in one shell per turn confined like a granted
    read (no network, no writes), so an `exclude`d path is never looked at.
    A directory is listed only when its name is plain name characters, it
    holds a real `.git` directory (the gate refuses a submodule or a linked
    worktree whose `.git` is a file), and git reports it as its own top level,
    so a symlink is skipped. The scan asks at most 40 checkouts and gives up after 5 seconds, leaving the list out
    that turn. It is a hint only: it names the URL git reports, not where an
    ssh `HostName` or a proxy setting would send the bytes, and the gate still
    decides every command.

    It resolves the **operation's target**, not just the checkout's origin
    (#150): `-R`/`--repo` in both spellings, a `GH_REPO=` environment prefix,
    the `repos/OWNER/REPO/...` path `gh api` addresses, a clone or push URL,
    a bare positional `owner/repo`, and the directory `git -C` retargets to.
    A `gh api` call whose repo it cannot resolve -- `gh api graphql`, whose
    target lives inside the query, or `gh api user`, which has none -- is
    **refused** while a whitelist is set, because "could not tell" has to mean
    no for the one command that reaches every repo the token does.

    The check reads a command as the shell runs it: each command of the
    line and its words, the reading the grant gate makes, and not the text.
    A name inside a quoted message or a here-document is text, and a command
    inside `$( )` is a command. Where that reading and `/bin/sh` are known to
    differ, the command is not read at all. Nor is text that is handed to a
    shell to run: `bash -c '...'`, a shell that reads its commands from its
    input (`sh <<EOF`, `... | sh`), `eval`, `alias` and `trap`. While a scope
    is set, a command that is not read and names `git` or `gh` anywhere is
    **refused**, approved or not, and the reason says what to rewrite.

    It follows the shell's directory through `cd`, `pushd` and `popd`, and
    git's through `-C`, `--git-dir` and `GIT_DIR=` where git reads them,
    before the subcommand. A command is checked in every directory it may
    run in: after `cd a || cd b` that is both, and after a `cd` to a
    directory that is not there, the one the shell stays in. Where the check
    cannot tell -- a directory that the shell works out (`cd "$d"`), a `cd`
    in a loop, a function, a `source`, `set` with an option that changes
    what a line means (`-k`, `-a`, `-P`), a changed `HOME`, `CDPATH` or
    `GIT_` variable, `env -i` -- a git command is refused, and so is a `gh`
    command that does not name its repository.

    A git command that contacts a remote is held to what it may contact.
    `git fetch origin` and `git ls-remote origin` need `origin` in scope.
    `git clone URL`, `git ls-remote URL` and `git fetch URL` need that URL.
    `git fetch`, `git pull`, `git remote update`, a fetch with `--all` and a
    submodule command may contact any remote of the checkout, so each one
    has to be in scope. A checkout with an `upstream` outside the scope
    therefore needs the remote's name on `git fetch` and `-R OWNER/REPO` on
    `gh`. Refused outright, because each can send the command somewhere else
    than the repository it names: an option before the git subcommand that
    the check does not know, a `-c` setting on a command that contacts a
    remote, and `git clone` with `-c`, `--config`, `--template` or
    `--bundle-uri` (after the `--` of `gh repo clone` too).

    A `gh` noun that works on one repository (`pr`, `issue`, `repo`, `run`,
    `workflow`, `release`, `label`, `secret`, `variable`, `cache`, `ruleset`,
    `browse`, `api`) is held to it, and to a second one where the command
    has one: `--template`, `--source`, `--branch-repo`, the destination of
    `issue transfer`, the source of `label clone`, an `--org` or an
    `--owner`. `auth`, `config`, `alias`, `completion`, `help` and `version`
    reach none. Any other noun -- `status`, `gist`, `search` with neither
    `--repo` nor `--owner`, an extension -- reaches what the token does, and
    passes only under a scope that admits everything (`*/*`).

    A word that the shell works out when the command runs (`$n`, `"$(...)"`)
    is refused where the target stands: the value of `-R`, the owner or the
    name in a `gh api` path, the repository of `gh repo`, the directory of
    `cd` or `git -C`, the git subcommand, the repository of `git clone`,
    `fetch`, `pull` or `ls-remote`, a push destination, and any word of
    `git remote`, `git submodule` or a git subcommand that the check does
    not know. Anywhere else it is taken for an operand and is not read.

    **It is still a textual guard, at parity with `exclude`'s first half, and
    not containment.** It reads the command; it does not hold the credential.
    It does not read:

    - a command that another program runs: a script (`bash build.sh`), an
      interpreter (`python3 -c`), a program on another host (`ssh`), a git
      alias or a git setting that runs a program; nor one found through a
      changed `PATH`, or under a name that the shell works out (`"$GIT"
      push`);
    - a word that the shell works out, outside the places named above, and
      what `xargs` or `find -exec` adds to a command. A pull request URL in
      a variable goes where the URL says, whatever `-R` says, and such a
      word may bring an option of its own, or set a variable in arithmetic
      (`$((n=5))`);
    - what an ssh host alias rewrites; what git's `insteadOf` settings make
      of a URL that a fetch or a clone names (a push is resolved through
      them, and so are a checkout's remotes); the URLs of submodules; and a
      fork's parent repository;
    - a directory or a remote that an earlier part of the same command
      creates or changes.

    There is no kernel behind this one -- the sandbox confines the
    filesystem, never the network (#116) -- so what bounds the blast radius
    is the token's own scope, and a channel whose token can reach a repo it
    must not touch is a token problem rather than a policy one.

    It grants nothing either. `gh`, and git over https through gh's credential
    helper, authenticate with `GH_TOKEN` from the channel's `env` or
    `user_env`. Do not count on the host's own keychain `gh` login: the
    sandbox denies reads under the home directory, and on macOS 27 that hides
    the keychain from `gh` (#799). A channel without `GH_TOKEN` then runs `gh`
    anonymous: a public repository reads, every other call answers 401,
    private repos read as not found, and `gh auth status` says "The token in
    default is invalid" about a login that is fine outside the sandbox. On a
    host where `gh` is not logged in at all, every `gh` call fails with exit 4
    ("not logged into any GitHub hosts"). Give the channel
    `"env": {"GH_TOKEN": "${GH_TOKEN}"}`; `describe_capabilities` says when it
    has none. git over ssh is no substitute: it reaches code only, never
    issues or pull requests.
  - `aws_profile` -- sets `AWS_PROFILE` for the channel's commands; a command
    overriding to another profile is blocked, under every spelling aws takes
    (`--p prod` is `--profile prod`) and for every `--profile` it carries.
    So is a command that sets or names a variable aws takes its account from
    (`AWS_PROFILE`, `AWS_ACCESS_KEY_ID`, `AWS_CONFIG_FILE` and the like), and
    one that names `aws` and cannot be read word for word or hands text to
    a shell, as for `github_repos` above. Omit for no AWS.
  - `exclude` -- paths under `cwd` to keep off-limits, e.g.
    `["~/src/myproject/private"]`. Enforced twice: a command whose (expanded) tokens
    resolve under an excluded path is blocked before it runs, with a reason
    the agent can read; and the path is denied in the channel's sandbox
    profile (#116), which is what catches a symlink or a path the shell
    resolves at runtime. Omit for no exclusions.
  - `allow_read` / `allow_write` -- paths under `/Users`, `/Volumes` or `/dev`
    this channel's commands may reach beyond the tree and the built-in toolchain
    allowlist (see **Sandbox**), e.g. a data directory next to the project.
    Not for credentials: a file a channel can read, a read-only `cat` posts
    into Slack without a card. Git needs no `~/.ssh` (it runs over https),
    and AWS keys belong in `env`. `allow_write` grants read too. Relative
    entries resolve against `cwd`.
  - `skills` -- directories of `<name>/SKILL.md` this channel alone may load,
    on top of the global `skills.paths` (see **Skills**). Where a learned skill
    is picked up after its PR merges. `~`, `$VARS` and cwd-relative entries
    resolve like `allow_read`; an entry under the channel's writable roots is
    ignored with a warning (a granted write must not become standing
    instructions).
  - `always_skills` -- names of skills (from `skills` or the global paths)
    whose full text goes into this channel's system prompt on every turn,
    instead of waiting for the model to call `load_skill`. For a procedure
    that must always shape the answer, such as a channel's reply format. Each
    one costs its length on every turn; an unknown name is skipped with a
    warning.
  - `voice` -- the name of one skill (from `skills` or the global paths) that
    sets how the agent sounds in this channel: humor, references, register,
    profanity. Its full text goes into the system prompt after the thread
    history, framed as replacing `SOUL.md`'s terse register for this channel
    and as register only -- it cannot loosen the honesty rules, the approval
    gates or the plain-language rule for non-operators, and cards, commands
    and errors stay literal. A channel without it keeps the default voice; an
    unknown name is skipped with a warning. Example:
    `"voice": "acme-enterprises-voice"`.
  - `env` -- extra environment variables injected only for this channel's
    commands, e.g. a per-project `VERCEL_TOKEN` or `HEROKU_API_KEY`. Write them
    as `${VAR}` references like everything else (#104), not literals:

        "env": { "FIGMA_TOKEN": "${FIGMA_TOKEN}" }

    This is also how you give one channel an API token *without* handing it to
    every channel: a command's environment is built from a fixed floor
    (`PATH`, `HOME`, `USER`, `LANG`/`LC_*`, `TERM`, `TMPDIR`, `SHELL`, plus
    git's per-process config), not inherited from the machine (#112), so the
    `${VAR}` the process needs in order to expand the reference is not readable
    from another channel with a plain `printenv`. And a command that can read
    the credential it needs from its environment is a plain read-only command
    -- no `source`, so nothing trips the mutating gate and nothing needs
    approving.
  - `allow_domains` -- hosts this channel's `curl`/`wget`, and the `git`
    subcommands that contact a remote (`clone`, `fetch`, `pull`, `push`,
    `ls-remote`, `submodule`, `remote`), may reach without an approval card, as
    `fnmatch` globs (`["api.github.com", "*.githubusercontent.com"]`).
    A fetch to any other host, or one whose host is not statically visible in
    the command (`curl example.com` with no scheme, `curl "$URL"`), is treated
    as **mutating**: it parks for a trusted user, who can still say yes. Omit
    the key and every fetch parks -- which is the default on purpose, since a
    built-in list would be wrong for somebody. This is a textual guard like
    `exclude`, not containment: the sandbox confines the filesystem, never the
    network (#149).
  - `read_domains` -- hosts the `web_fetch` tool may read, same globs. Omit
    it and `web_fetch` uses `allow_domains`. Set it to let a channel read pages
    people paste without opening its shell: `"read_domains": ["*"]` reads any
    public page while `curl` keeps `allow_domains`. See "Reading a URL" for why
    the two routes can carry different lists (#434).
  - `slack_channels` -- other Slack channels this channel's `slack_post` and
    `slack_read_*` tools may reach, as exact channel ids (`["C0123ABCD"]`).
    Omit the key and those tools reach **this channel only**, which is the
    default on purpose. They used to take an arbitrary `channel_id` straight to
    the Slack client -- past `policy.check`, past the grant layer, past the
    approval card -- so the agent could read any channel the bot belongs to and
    post, or `<@mention>` someone, into any of them, with nobody in the path
    (#151). A permalink is scoped by the channel inside the URL, not just by
    the argument. This is #149's shape rather than a card's: whether a channel
    may reach outside itself at all is an operator's decision made once, not a
    question asked per message.
  - `summit` -- a name. Conversations whose entries name the same summit are
    one (#781): each question put to the agent in one, and its answer, are
    posted into the others, and a turn in one also gets what was said recently
    in the others. It moves content between them, so read
    [Summits](#summits-one-conversation-across-slack-signal-and-matrix-781) first. Policy file only; `set_policy` cannot write it.
    `room`, its name before v0.126.0, is retired.
  - `env_passthrough` -- names of *host* variables a channel's commands may
    inherit from shmobster's own environment, for the rare tool that needs one
    (`["SSH_AUTH_SOCK"]`, a corporate `HTTPS_PROXY`). Values are not written
    here, only names -- and a name in this list is as deliberate a grant as an
    `env` entry, so do not list a credential a channel should not hold.
    Policy-file only: `set_policy` over chat cannot add one.
  - `user_env` -- credentials per requesting user instead of per channel
    (#338). `env` gives every request the same token whoever asked, so with
    the operator's own token wired in, anyone in a shared channel reads with
    it. `user_env` maps a user id to the variables that user's commands run
    with, and `"*"` is the default for anyone unmapped:

    ```json
    "user_env": {
      "U0ALICE": {"GH_TOKEN": "${ALICE_GH_TOKEN}"},
      "U0BOB":   {"GH_TOKEN": "${BOB_GH_TOKEN}"},
      "*":       {"GH_TOKEN": "${CHANNEL_GH_TOKEN}"}
    }
    ```

    A mapped user gets their entry and nothing from `"*"`. A name any entry
    maps is never taken from `env`: an unmapped user with no `"*"` entry runs
    with no credential of that name rather than falling back to the channel's.
    An approved command runs with the credentials of the person who asked for
    it, not the approver's. Values must be `${VAR}` references -- a literal
    stops startup, and a reload refuses it. Names `env` sets and no entry maps
    stay channel-wide. Policy-file only.

    A channel with `user_env` also loses the keychain and gh's hosts file in
    its sandbox. Otherwise `gh`, and git through its gh credential helper, fall
    back to the operator's own login whenever `GH_TOKEN` is absent, and a
    command can unset any variable meant to stop that. Credentials in such a
    channel come from the environment only; a tool that keeps its own login in
    a file under `$HOME` is not covered by this and should not be logged in on
    the deployment host.
  - `project_docs` -- extra files from the channel's own repo to read as the
    project's instructions (#259), on top of `CLAUDE.md`, `AGENTS.md`,
    `docs/CLAUDE.md` and `docs/AGENTS.md`, which are read when they exist. This
    is how a repo tells the agent its working agreements -- which branch
    deploys where, what must not be edited -- so a collaborator does not have to
    know them. `["docs/BRANCHING-STRATEGY.md"]` is the case that prompted it:
    the file that mattered had a name no convention would have guessed.

    Read from the last **commit**, not the working copy. The file lives inside
    the tree the channel can write, and the grant layer runs an in-tree write
    with no card, so reading the working copy would let one `cat > CLAUDE.md`
    become the next turn's instructions. A commit still takes effect, and that
    is the deliberate line: it has an author and a diff.

  - `unattended` -- `true` makes this channel's own scope the boundary instead
    of each command's shape (#253). `git`, `gh` and the file verbs then run
    with no approval card, destructive ones included: `rm -rf`, `git push
    --force`, `gh pr merge`, `gh api -X POST`. It is for a channel that exists
    to work on one or two repos, where the people in it are being enabled
    rather than supervised, and a mess in their own workspace is theirs to
    make. A `gh` command whose output goes to a file (`gh pr diff 5 > x`, `gh
    api repos/o/r/tarball/sha > x.tgz`) runs too, as `cat > x` does (#617):
    the target must be a literal path, and the sandbox holds the write. A `gh
    api` endpoint may carry an unquoted `?` (`...contents/p?ref=sha`)
    when `repos/OWNER/REPO/` is literal and the glob is in the last segment,
    which may not start with a dot, so no expansion can name another repo.

    What it does not change, because each of these leaves that workspace:
    `github_repos` still decides which repo a `git`/`gh` command may name,
    `allow_domains` still decides which hosts may be reached (a `git push` to
    an unlisted remote still parks), the sandbox still confines writes to the
    tree, and this deployment's own config stays unreachable. Interpreters --
    `sh`, `bash`, `python3`, `node` -- keep parking on purpose: the sandbox
    holds the filesystem and not the network, so `python3 -c` with a socket
    would be an uncarded fetch to anywhere and `allow_domains` would be
    decorative.

    Policy-file only, for the reason `env_passthrough` is: a channel must not
    be able to talk itself into this. Every boot logs which channels have it,
    with their repos and tree, because a channel that never parks anything
    looks exactly like a quiet one.

  - `claude_sessions` -- `true` lets this channel talk to the Claude Code
    sessions running on the deployment host (#542). **A deliberate sandbox
    escape**: the receiving session acts with the operator's own permissions,
    outside shmobster's sandbox, so give it only to a channel whose people you
    would hand your terminal. Policy-file only; Slack channels only.

    Only the boolean `true` in the channel's own entry turns it on (#607):
    `default_policy` never does, so a channel without a policy and a DM stay
    off, and `"yes"` or `1` is off. The key is the whole of the clearance. With
    it off, the session tools are not offered, a call made anyway is refused
    with a line naming the key, a plan decision is not sent, and a reply that
    arrives after the key was turned off starts no turn. `describe_capabilities`
    and the rules block a session receives both show the key's value, so the
    agent reports what the policy says, never a clearance of its own.

    A trusted user lists the host's sessions with each one's grant
    (`list_claude_sessions`) and grants or revokes a session by name
    (`grant_claude_session`, `revoke_claude_session`). Grants are kept in the
    state file, so they survive a restart, and are keyed by session name: keep
    names stable (for example `<workspace>:<tab>`), and know that a session can
    rename itself. A trusted user can send one message to every session the
    channel has a grant for (`broadcast_claude_sessions`, for "tell all
    sessions: ..."). The reply is a delivery report naming each one: sent,
    failed with the reason, or skipped because it is retired or not running.
    Each message carries the asker line and the rules block, as a single one
    does (#604). A trusted user can mark a session retired
    (`retire_claude_session`) and clear the mark (`unretire_claude_session`).
    The mark is host-wide, kept in the state file, and kills nothing: no
    message or broadcast from any channel goes to that session, and a message
    aimed at it is refused with a line saying it is retired, never dropped
    silently. The listing shows it. Retiring needs a handoff: the agent first
    asks the session to write one and reply with its path, and the retire is
    refused unless that file exists and is not empty (#602). A trusted user can
    also ask for a new session from a handoff ("new session for <topic> from
    <handoff>", `start_claude_session`). That parks a card only the machine's
    `owner` can approve, and with no `owner` set nothing can start one. The
    handoff must be a non-empty file under one of the config's
    `claude_sessions.handoff_roots`; with none set, nothing can be started. The
    session runs in the handoff's directory (its parent, for a file in
    `.claude/`) and is told to read the handoff and continue. It is started by
    `claude_sessions.launcher`, an argv with `{name}`, `{cwd}`, `{prompt}` and
    their shell-quoted forms `{name_q}`, `{cwd_q}`, `{prompt_q}`. The default
    opens a cmux workspace:
    `["/Applications/cmux.app/Contents/Resources/bin/cmux", "new-workspace",
    "--name", "{name}", "--cwd", "{cwd}", "--command", "claude -n {name_q}
    {prompt_q}"]`. The launcher gets only PATH, HOME, USER, LOGNAME, LANG and
    TMPDIR from shmobster's environment, never its secrets. The new session is
    not granted to the channel; grant it once it is listed. The listing marks a session whose name was generated
    rather than given by a person as possibly started by another Claude
    session (#588): if it is a worker, message the session that started it,
    since a worker's task changes through its parent. The session registry
    records no parent, so this is a hint and refuses nothing.
    Each line also shows the session's health (#600): context tokens in use
    (the last assistant turn's input, cache-read and cache-creation tokens),
    compactions so far, how long it has been up, when it was last active, and
    whether a person or possibly another Claude session started it. They come
    from the session's registry record (`startedAt`, `updatedAt`) and its
    transcript under `~/.claude/projects/<cwd with / and . as ->/<sessionId>.jsonl`
    (`message.usage`, `"subtype":"compact_boundary"`), counted and never
    read as text. A figure that cannot be read shows as unknown, never 0.
    None of these is a published Claude Code format.
    A message to an overloaded session is held, not sent (#601). A session is
    overloaded when its context is over `claude_session_max_context` tokens
    (default 200000) or it has compacted more than
    `claude_session_max_compactions` times (off by default). Set either key to
    0 or null to turn it off. The agent tells the thread the figures and two
    choices: start a fresh session from a handoff, or send anyway. It counts
    only when a trusted user's own message, after the warning and within an
    hour, says "send anyway"; what goes out is the message that was held, as it
    was held, and the agent says in the thread that they chose it. When a
    figure cannot be read, the message is sent and the thread is told it was
    not checked. Nothing is said about a session this channel has no grant
    for.

    **Plan cards (#603, Slack).** When a session replies with a plan and asks
    for approval, the agent can call `request_plan_approval` with the session's
    name. The card quotes the session's latest reply in this thread exactly. It
    does not quote the model's retelling of it. The card has a note box and
    three buttons: Approve, Change and Reject. Change and Reject need a note.
    Only a trusted user's press decides. The decision and the note go straight
    to the session, written by shmobster, not by the model. The note goes as it
    was typed, after the usual redaction of credentials. The typed twins are
    `approve <id> [note]`, `change <id> <note>` and `reject <id> <note>`
    (`deny` works too). A typed decision counts only when the person's own
    message has the verb and the card's id, and the note is read from that
    message. Each decision names the plan it answers, by an id and its first
    line. A card goes stale once the session replies again in the thread:
    deciding it sends nothing and asks for a new card.

    A plan card is an ordinary parked request. It uses the same ids and holds the
    thread's resume like any other card. A restart ends it with a line in the
    thread (#589): the reply it was about is gone, so the session has to send its
    plan again. The receipt says when the decision could not reach the session. A decision is
    not held for an overloaded session (#601), since the session asked for it.
    Once granted, anyone in the channel can have the agent
    `message_claude_session`. Each message to a session starts with a line
    shmobster writes from the turn's asker, not from the model: the channel,
    and whether the person who asked is a trusted user there, is not, or is
    no human at all (a reply turn, a bot, an app posting as a person). The
    receiving session acts with the operator's permissions, so it should treat
    anything not from a trusted user as a request from someone else. The line
    carries the shmobster version, and a message an app posted as a person
    under `app_people` reads `asked by <user> via an app (app_people)`. Each message ends with a short rules block built from
    the channel's policy at send time (#599): how to reach the agent, whether
    a typed approve or deny from the session is refused or accepted, and who
    the approvers are. Nobody has to post those rules to a session by hand,
    and they change when the policy does. The
    session's reply arrives later in the same
    thread as a new turn with no asker, so it can never satisfy a trusted-user
    check; five reply turns in a row without a human message in between stop
    the exchange.

    It speaks Claude Code's session messaging socket directly (the
    `~/.claude/sessions/` registry, `peerProtocol` 1). Neither is a published
    API, so a Claude Code upgrade can change them; sessions with another
    protocol version are not listed. Replies come back to a socket shmobster
    binds for each thread under `~/.shmobster/peers/`, which no session lists,
    so several threads can talk to one session at once and each reply lands in
    the thread it answers. A reply is accepted only from a session that thread
    wrote to in the last day, so a session busy with its own work can still
    answer late (#614). Every channel's
    sandbox, this one included, is denied connections to those sockets and to
    Claude Code's own (`/tmp/cc-socks*`), so a shell command can neither skip
    a grant nor forge a reply. In flight conversations do not survive a
    restart: a reply that arrives after one is dropped and logged.

  - `roast` -- `{"language": "Russian"}` turns on [the weekly roast](#the-weekly-roast)
    in this conversation, in that language (English when left out). Only the
    conversation's own entry counts, never `default_policy`.

  - `app_people` -- whose apps may speak for them in this channel (#748), as
    a map from a person's id to the app ids allowed to post in their name:

    ```json
    "app_people": {
      "U0ALICE": ["A0CLAUDECONNECTOR"],
      "U0BOB": ["A0CLAUDECONNECTOR", "A0OTHERAPP"]
    }
    ```

    A message an app posts with a person's own Slack token (a Claude session
    through the claude.ai connector, "Sent using Claude") carries that person's
    id and the app's id. When that app is listed under that person, the
    message counts as them **asking**, with their trust in this channel for
    tools and for a roast request. It never counts as them **deciding**: a
    typed approve or deny, a plan card's answer, a skill proposal's answer, a
    session grant and `set_policy` are all refused from it, and the card
    stays open for the person's own typing or click. So the agent that asked
    for a command cannot approve it in the person's name. Any other app's post
    has no asker, as without the key.

    `"*"` for a person means any app posting with their token. It is accepted
    and warned about at every boot: the connector is one app for everyone,
    and `"*"` also admits every other app they have authorized. At most 200
    listed-app messages an hour count per channel; past that they have no
    asker, and the thread is told once an hour. The app id to list is in the
    log line every such post gets: `posted by app A... with user U...`.

    A bot's own post (`bot_id` set, such as another shmobster agent or a bot
    driven by another model) is another agent, as before: `app_people` does
    not apply to it. Policy-file only, read from the channel's own entry.
    In an `unattended` channel what a turn may run does not depend on the
    asker, so this key does not narrow it. It replaces `agents_as_users`
    (#598), which is retired: a channel that still sets it gets a boot
    warning, and the key is ignored.

  - `show_usage` -- `true` ends every answer in this channel with one line
    naming the model(s) that answered and what the turn spent, e.g.
    `model: claude-opus-5-5 | spend: $0.0421`. A model reached through a
    router names the rung too, e.g. `glm-5.2 via openrouter`: a rung counts as
    a router when its row sets `api_base` or its model is `openrouter/...`.
    Calls with no price (a
    subscription rung, a model missing from LiteLLM's cost map) are counted
    separately rather than as $0. The figure covers the turn that produced the
    message; a task resumed after an approval reports each turn on its own.
    Off by default.

  - `question_queue` -- `true` allows one open [question card](#question-cards-742) at a time in this
    channel; the others wait (#760). Slack only. Only the channel's own entry counts, never `default_policy`,
    and an entry that sets nothing else keeps `default_policy`.

  - `question_requests_from` -- a list of Slack channel ids whose requests may put a question card in this
    channel (#774), such as `["C0ASKING"]`. Anyone the agent answers in those channels can then ask people
    here, and the confirmed answers go back there. Only the channel's own entry counts, as for
    `question_queue`. Policy file only.

  - `fresh_thread_after` -- the thread length, in messages, at which the
    agent suggests continuing in a fresh thread (#606), with a short summary
    to paste as the new thread's first message. Default 20; 0 or `null` turns
    it off. Made once per thread: it is recorded, across restarts, once a
    reply carrying it is posted. Slack only: a turn there reads the thread's
    first 25 messages, oldest first, so past that the agent stops seeing what
    was said most recently. A Signal or Matrix conversation reads its newest
    messages and has no thread to leave.

  - `notice` -- text from the operator, posted verbatim in this channel's
    next settings notice (#583, below) and again only when the text changes.
    Policy file only; `set_policy` cannot write it. In `default_policy` it
    reaches every channel that inherits the default.

  - `skill_check` -- `true` runs the post-answer skill check (#232) in this
    channel. `flag_skill` is a tool the model may call *while composing*, so the
    judgment about a turn's conclusion is asked for before the conclusion exists;
    two prompt rewrites (#211) did not move it, and the most skill-worthy turns
    kept going unflagged. With this on, a candidate turn -- one where a
    `run_shell` or `web_fetch` returned content the answer rests on -- gets one
    bounded model call *after* the answer is composed: it replies `flag(name,
    why)` or `no(reason)`. On `flag` it parks the same proposal card as the tool;
    on `no` the reason is recorded in the trajectory as `flag_considered`, so the
    check's "no" is distinguishable from its not having run. It needs learning
    configured (`learning.repo`) and never re-judges a turn that already flagged
    in-composition. Off by default -- a channel opts in -- because it adds a model
    call to the end of every candidate turn.

  - `vercel` -- the Vercel projects this channel may reach, which lets `vercel`
    commands aimed at them run with no approval card (#327). Without the key
    every `vercel` command parks. Shape:

        "vercel": {
          "team": "acme-enterprises",
          "org_id": "team_...",
          "projects": {"scrooge-banking": "prj_..."},
          "writes": true
        }

    The scope is the Vercel **project**, not the git repo: a repo can deploy to
    several projects, and a project can deploy with no repo at all. A command
    is granted only when every target it names is in scope, and something
    names one: `--scope`/`--team` (read, never skipped), the channel's
    `VERCEL_ORG_ID`/`VERCEL_PROJECT_ID` in `env`, the tree's
    `.vercel/project.json`, an exact `<project>-<hash>-<team>.vercel.app` deployment
    URL, or a project name next to a known team. That link file is in the tree
    the channel can write, so it is read as evidence of where vercel will go,
    never as the policy; and a command that also writes anything parks, since
    the write could change the link before vercel reads it.

    Every granted command except `--version` must carry the channel's token:
    `--token "$VERCEL_TOKEN"` with `VERCEL_TOKEN` set in this channel's `env`.
    Without one the CLI uses the global login in `HOME`, which is the
    operator's own account; a literal token parks too, since it would sit in
    the recorded command text. A write anywhere in the same command -- `cp`,
    `mv`, or a `>` redirect -- parks the vercel grant, because it runs first
    and could rewrite the link the check read. Any `VERCEL_*` name in `env_passthrough` turns
    the grant off, because a host value would retarget vercel unseen. A
    `deploy` uploads its directory, so that directory must be inside the
    channel tree.

    Granted: `whoami`, `teams ls` and `--version` anywhere; `project ls`,
    `domains ls` and `alias ls` for the team; `ls`, `inspect`, `logs` and
    `env ls` for an allowed project. With `"writes": true`, also `deploy`
    (and a bare `vercel`), `promote`, `rollback` and `env add`/`rm`.

    Always parks, even in a granted channel: `env pull` (writes the project's
    secrets into the tree), `link` (rewrites the file this check reads),
    `alias set`/`rm` (moves a domain, which no project ID pins), a custom
    domain, branch URL or `dpl_` ID (names no project unambiguously), a dynamic `--scope "$X"`, `--cwd`,
    `--local-config`, `--global-config`, `--name`, any flag not on the known
    list, and a monorepo `.vercel/repo.json`. The `--token` value is the one
    argument skipped unread, so `--token "$VERCEL_TOKEN"` works and is never
    logged. Policy-file only, like `unattended`.

    The grant only decides what may run. Making the CLI work in a channel
    takes a team (not project) token, `--scope <team>` on every command
    (the system prompt says so), the team and project IDs and a writable
    `XDG_DATA_HOME` in `env` -- each of which otherwise fails with an error
    that points elsewhere:
    [docs/VERCEL.md](docs/VERCEL.md).

  - `mcp` -- MCP servers this channel may use, and which of each server's tools,
    turning any MCP server into gated tools the agent can call (#299). The
    default, like every capability, is none. Shape:

        "mcp": {
          "voitta-rag": {
            "url": "http://localhost:58000/mcp/mcp",
            "headers": {"X-User-Name": "${RAG_USER}"},
            "timeout": 30,
            "tools": {
              "search": {
                "mode": "read",
                "defaults": {"include_folders": ["email", "contracts"]}
              }
            }
          }
        }

    Three rules, each matching how shell commands already work. An **unlisted
    tool is never exposed** -- the `tools` map is the menu, not a filter over the
    server's full set, so a server that also offers `delete_memory` does not put
    it in front of the model unless the policy names it. Each listed tool is
    **`read` or `mutate`**: a `read` runs with no card, a `mutate` parks for a
    trusted approval and runs only once approved, through the same queue and
    resume as a shell command (#48, #169). And **credentials are injected per
    server** through `headers`, whose values are `${VAR}` references expanded at
    load like `env` (#73); they never enter a prompt, a card or a log, and a
    parked `mutate` stores only the server name, so the headers are re-read from
    the policy at execution rather than sitting in the queue.

    `defaults` are arguments the policy forces on every call -- voitta-rag's
    `include_folders` must be sent on every search or it searches every indexed
    folder -- so they override whatever the model passes and are dropped from the
    schema the model sees. The tool names the model calls are `mcp_<server>_<tool>`.
    The server's host belongs on this channel's `allow_domains` too; the client
    only ever connects to the URLs the policy names, so naming the server is the
    grant.

Because `env` and `mcp` headers may hold secrets, treat `shmobster-policies.json`
like the main config: gitignored, `chmod 600`. For back-compat, inline
`channel_policies` / `default_policy` in the main config are still honored when no
`shmobster-policies.json` exists.

**The agent's own standing prompt is not writable from a channel either**
(#174). `spine.load_system_prompt()` reads `SOUL.md`, `USER.md`,
`CALIBRATION.md`, `RUNBOOKS.md` and `TOOLS.md` from `agent.workspace` into the
system prompt on **every turn**, and when the bundled `./workspace` sits inside
a channel's tree, `tee workspace/SOUL.md` is an ordinary in-tree write. That is
not widening the envelope; it is editing the instructions about how to behave
inside it -- the same hazard #130 already refuses for a channel's `skills`
entry, with a shorter path. Writes are blocked by policy and denied in the
kernel; **reads are left alone**, because the spine is a persona rather than a
secret and a channel reads and copies its own tree -- `cp workspace/SOUL.md
backup.md` copies *from* the spine and passes, while `cp x workspace/SOUL.md`
does not. It changes by a human edit or a PR --
approving it from a channel will not work, and that is deliberate.

**`.git/` is not writable from a channel** (#184). The grant layer vouches for an
in-tree write on the verb alone, and `.git/` is inside the tree, so
`tee .git/hooks/pre-commit` plus `chmod +x` plus `git commit` -- three commands
it already grants -- ran arbitrary code with no card. `.git/config` reaches the
same place without a commit, since `diff.external` fires on the next
`git diff --ext-diff`, which is a read. The sandbox denies `file-write*` on
`.git/hooks/`, `.git/config` and `config.worktree`, by regex rather than by
literal, because a tree has more than one gitdir.

Those regexes match paths, and a rename moves a directory without writing any
path beneath it: `mv d .git` with a `config` already in `d` installs one. So
the entries that decide which repository git loads are frozen as well (#344):
every `.git` (a checkout's directory or a worktree's pointer file), a `hooks`
directory under one, a linked worktree's admin directory with its `commondir`
and `gitdir`, a submodule's gitdir, and the `worktrees` and `modules`
directories that hold them. The cost is that `git init`,
`git clone`, `git worktree add/remove/move/prune/repair` and `git submodule add` fail in a
channel, approved or not; an operator runs those. So none of them parks a card
(#522): the agent is told an operator runs it and to hand over the exact command,
and a card approved before this is refused the same way when it would run.

It is deliberately not a deny on all of `.git/`: `git add` and `git commit` are
granted and have to write `index`, `objects` and `refs`. And it is in the
sandbox rather than in a text guard, so that it is enforced by the kernel
against spellings nobody enumerated -- `cp`, `mv`, `ln -sf`, `sed -i`, `tee`,
`sh -c`, a shell variable, python, and a path through `../` are each measured
in selfcheck.

**Neither config file is reachable from a channel** (#147). A channel whose `cwd` is
the directory shmobster runs from has them inside its tree, where the grant
layer would treat `tee`/`sed -i`/`cp` onto one as an ordinary in-tree write and
run it with no card -- letting the agent widen its own envelope. So a command
naming either path is blocked by policy with a reason, and the sandbox denies
reads and writes of both files in the kernel -- which is what actually holds,
since the textual guard cannot see a path a shell variable or a glob produces.
Verified on Darwin 25: `mv`, `cp`, `sed -i`, `rm`, `ln -sf`, hardlink-then-
rename and the same through `sh -c` all fail with "Operation not permitted",
file byte-identical. Reads are denied for the same reason writes are: a config
value is not something this agent posts into a channel. The route for changing
a policy is `set_policy`, trusted users only.

#### Run

    python3.12 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.txt
    .venv/bin/python selfcheck.py            # offline sanity check
    .venv/bin/python -m shmobster.slack_app  # start the agent (foreground)

### Running as a service (launchd, macOS)

For anything but a quick foreground test, run it under launchd, which starts it
at login and again whenever it exits, independent of any shell. First time, make
your own (gitignored) plist from the sample and set the paths:

    cp deploy/ai.shmobster.plist.sample deploy/ai.shmobster.plist
    # edit deploy/ai.shmobster.plist: replace /Users/CHANGE_ME/path/to/shmobster
    deploy/service.sh install

Then:

    deploy/service.sh upgrade       # take this checkout to the latest release, then restart
    deploy/service.sh restart       # load the code already in this checkout (kickstart)
    deploy/service.sh update        # after editing the plist, re-copy + full reload
    deploy/service.sh status        # pid / state
    deploy/service.sh logs          # tail logs/shmobster.err.log (launchd's stderr)
    deploy/service.sh uninstall     # stop + remove

`logs` shows launchd's stderr. When `logging.path` is set, as the example config sets it
(`logs/shmobster.log`), the agent writes its own log to that file, and the boot banner is
there rather than in `logs/shmobster.err.log`. An error that stops startup before logging
is set up goes to stderr, so to see whether the agent started, read both files.

#### An always-on machine, or a laptop (#676)

Run it on a machine that is always on. A laptop works, but the agent is offline
while the laptop sleeps, and a message sent meanwhile waits until it wakes.

Once the agent is back, it reads what it was sent in Slack while it was away:
after a sleep, a network outage or a restart. What it does then goes by the age
of the message.

| Sent | The agent |
|---|---|
| up to 1 hour ago | answers it as usual |
| 1 to 24 hours ago | does not act on it; it says in the thread that it was offline, and asks whether the message is still wanted |
| over 24 hours ago | writes a line to its log, and nothing in Slack |

- **By the same rules as always.** It takes mentions, in a channel or in a
  thread, and DMs, and an `@here` or `@channel` where the app receives those and
  `slack.broadcast_turns` is `true`. It
  does so in private conversations only, under the policy and the
  `trusted_users` of now.
- **Once.** A message whose turn had started is not run again, even if the agent
  was stopped in the middle of it. If Slack delivers a message late as well, it
  is still answered once.
- **It approves nothing.** An `approve <id>` typed while the agent was offline
  decides nothing, and neither does one the agent had not acted on when it went
  offline: whoever wrote it could not see what has happened since. The card
  stays open for an answer given now.
- **It takes a minute or two.** The agent starts to read once its connection has
  lasted a minute, which is longer than the short wakes macOS makes by itself.
- **A turn that is running waits.** When the network goes away while the agent
  works on an answer, it asks the model again once the network is back, for up to
  an hour from the start of the turn. An answer that is already finished is
  posted however late that is. The process keeps running
  ([Liveness watchdog](#liveness-watchdog-66)), so its open cards still work.

Some messages it cannot find:

- a mention in a thread older than the last 200 messages of its channel, if the
  agent had no part in that thread in the last week;
- the first DM somebody sends it, counted from the install of this version;
- what is beyond 2,000 messages or 50 active threads in one channel. The log
  says so, and since when.

#### Upgrading

**An upgrade pulls three checkouts, not one.** shmobster reads two sibling
repos at runtime -- voitta-yolt's classifier and redactor
(`exec.yolt_classifier`) and the skills directories in `skills.paths` (skillz,
and any private catalog) -- so the code that actually runs after a restart is
whatever those checkouts hold, and a release note that says "needs yolt >=
X" means their `git pull`, not this repo's. This repo goes first, because its
release names the yolt tag. In that order:

    git fetch --tags origin && git merge --ff-only --no-overwrite-ignore "$(git for-each-ref --count=1 --sort=-v:refname --format='%(refname:short)' 'refs/tags/v[0-9]*')"   # this repo, to its latest release
    git -C /path/to/voitta-yolt fetch --tags && git -C /path/to/voitta-yolt checkout --detach "$(sed -n 's/^YOLT_PIN = "\(.*\)"$/\1/p' shmobster/yolt_gate.py)"   # the tag yolt_gate.py pins
    git -C /path/to/skillz pull            # and each other skills.paths entry
    .venv/bin/pip install --require-hashes -r requirements.txt
    .venv/bin/python selfcheck.py
    deploy/service.sh restart

Same order for a reinstall on a fresh machine: this repo's release first, then
yolt and skillz, then the config.

`deploy/service.sh upgrade` does this repo's part in one command (#585), for an
operator other than the maintainer. The script in v0.108.0 to v0.110.0 can stop
without a message (exit 141), and an older checkout does not have the command.
From any of those, move the checkout to the release first, and the release's own
script finishes the job:

    git fetch --tags origin
    git merge --ff-only --no-overwrite-ignore vX.Y.Z    # a release after v0.110.0
    deploy/service.sh upgrade

For v0.110.0 itself, use the commands in
[its notes](docs/release-notes/v0.110.0.md). What the command does:

1. It refuses before touching anything while an approval card is open or a
   turn is running, and names each one. That answer is the running process's
   own record in the state file, not how quiet the log is. A process older
   than v0.108.0 keeps no record of its turns, so the first upgrade from one
   sees only its cards.
2. It fast-forwards the checkout to the latest release tag (`--master` for
   master), and stops on local changes.
3. It installs the locked dependencies with the venv's pip, or with uv when the
   venv has none.
4. It checks that the yolt clone is on `yolt_gate.YOLT_PIN`, and runs selfcheck.
   A failure at either step stops the upgrade with the old process still
   serving, and prints how to go back.
5. It checks for open cards and running turns again, waiting up to 10 minutes,
   then restarts with `kickstart`. When `deploy/ai.shmobster.plist` differs
   from the loaded copy, it stops instead, with the new code installed: the
   reload is `update`, run by hand once the service is idle.
6. It waits for the boot banner with the new build string, and says when the
   release changed the sample plist.

`--force` restarts while busy and says what that costs. It does not move yolt or
skillz.

The real `deploy/ai.shmobster.plist` is gitignored (paths are machine-specific);
`deploy/ai.shmobster.plist.sample` is the committed template. The plist sets
`KeepAlive` + `ThrottleInterval=10` (respawn backoff -- the anti-crash-loop
guard). Logs go to `logs/shmobster.{out,err}.log`.

It also sets `PATH` explicitly, which matters more than it looks (#50): launchd
gives a process only `/usr/bin:/bin:/usr/sbin:/sbin`, so without it the agent
cannot see `gh`, `aws`, `node` or anything else under `/opt/homebrew/bin`, and
those commands fail with exit 127 `command not found` -- easy to misread as the
approval gate blocking them. If your plist predates this, copy the
`EnvironmentVariables` block from the sample and run `deploy/service.sh update`.
Check what the running agent actually has:

    ps eww "$(launchctl print gui/$(id -u)/ai.shmobster.agent | awk '/pid =/{print $3}')" | tr ' ' '\n' | grep ^PATH=

#### Liveness watchdog (#66)

`KeepAlive` only reacts to a process that exits, and the nastiest Socket Mode
failure does not exit: the client reconnects forever without ever receiving
anything (handshake 101, no `hello`, no pong, server drops the socket ~20s
later, EPIPE, reconnect, repeat). Every error is caught and logged, so launchd
sees a healthy service while the agent is deaf. One instance sat like that for
13 days.

So the process watches itself. A daemon thread exits nonzero -- letting
`KeepAlive` restart it -- once the connection has looked broken for
`watchdog_timeout_sec` (default 120, minimum 90, `0` disables) by either of two
measures:

- **No stable session.** In the wedge no session survives ~21s; a healthy one
  lives for hours. The watchdog wants some session to reach 60s.
- **No ping/pong.** Covers a session that stays up but goes quiet. Pongs land
  every ~10s (`ping_interval`) no matter how busy the workspace is.

Both have to look healthy, and neither is *delivered events*: a bot in quiet
channels legitimately receives none for days. Reconnect logs are not a signal
either -- the wedged instance emitted 52,707 of them in 13 days.

The floor of 90s exists because the SDK heals ordinary stalls by itself: it
tears a session down at `ping_interval * 4` (40s) and needs another cycle to
re-establish. A shorter timeout turns that self-healing into a restart loop.

**Time without a network does not count (#676).** A new process reaches Slack no
better than the old one, so once the connection has looked broken for 20s, the
watchdog asks Slack's `api.test`, and the clocks stand still for as long as
nothing answers as Slack does. A sign-in page that answers in its place counts as
no network. So a laptop that wakes away from its Wi-Fi keeps its process, its
running turns and its open cards. When Slack answers again, the connection has the
whole timeout to come back. A socket that is wedged while Slack answers still
ends in an exit.

One cost, accepted: a restart ends the approval cards that were open. The agent
asks for those again itself
([Open cards after a restart](#open-cards-after-a-restart-589)).

### Running multiple instances

Each instance is one config file + one process. `shmobster` is just the project
name; name each instance via `agent.label` (or let it auto-derive from the app).

- **Different machines** (e.g. Grace here, Ada elsewhere): nothing
  special -- each machine has its own gitignored `shmobster-config.json` and
  plist, and the default launchd Label doesn't collide across machines.
- **Ad-hoc / a second config:**
  `SHMOBSTER_CONFIG=/path/other.json .venv/bin/python -m shmobster.slack_app`.
- **Two instances on the *same* machine** additionally need distinct launchd
  Labels, log paths, and `SHMOBSTER_CONFIG` per plist -- not yet parameterized.

### Channels through voitta-gateway: Signal and Matrix

Signal (#336) and Matrix (#566) reach the agent through
[voitta-gateway](https://github.com/voitta-ai/voitta-gateway), which holds the accounts
and hands over only the messages addressed to this agent. Setup and behaviour are in
[docs/signal.md](docs/signal.md) and [docs/matrix.md](docs/matrix.md).

#### Summits: one conversation across Slack, Signal and Matrix (#781)

A team may talk in a Slack channel, a Signal group and a Matrix room at once. By
default the agent sees each one alone, so a question in one about something said in
another gets "I cannot see that". Give each conversation the same `summit` in the policy
file and restart, and they are one summit:

```json
"channel_policies": {
  "C0123456789": {"cwd": "~/src/myproject", "summit": "studio"},
  "signal:team": {"link": "C0123456789", "summit": "studio"},
  "matrix:team": {"cwd": "~/src/myproject", "summit": "studio"}
}
```

These things then cross between the members:

- **Each question put to the agent in one member, and its answer, are posted into the
  others**, marked `↪ mirrored from Slack #studio` (or `Signal "team"`, or
  `Matrix "team"`), with who asked. Nothing else said in a member is posted elsewhere. A
  turn that failed is not copied, and nor is a turn for an edited message. Copies are
  plain text, and links show their address. A real mention in a question of one of the
  operator's people (a `persons` entry in voitta-gateway that is not an agent) is a real
  mention of them in each member they are a person in: on Slack through the `slack`
  address of their `persons` entry, so add it there. Anyone else, an agent included, is
  named and not mentioned, and so is anything typed as `@name`. The answer's mentions
  are names. Who asked is their `persons` name when they have one. An answer the agent
  gives after an approval is copied too, marked `after an approval`.
- **Files go with their copy.** The files sent with a question, and the ones the
  agent's answer sends (an image it made, a file), are posted with that copy into each
  Signal and Matrix member, within the same 5 MB cap a turn's files have; one that
  cannot be had is named instead. Slack copies name the files and do not post them:
  this app has no `files:write`, on purpose. A file from Matrix is copied only when
  the gateway downloaded it, which it does up to its own size cap.
- **An edit or a deletion follows.** When a question asked in Slack, Signal or Matrix is
  edited, every member's copy of it is rewritten, marked `(edited)`, and the answer
  to the edit is copied too; a copy that cannot be edited is deleted and posted
  again. When it is deleted, every copy of it is deleted, and one not posted yet is
  not posted. A deletion follows while the summit is stopped too; an edit does not.
  In Slack an edit only rewrites the copies: Slack does not ask the agent again.
  This needs the `message.groups` event in the app's manifest (from v0.134.0).
  Questions copied before v0.133.0, or before v0.134.0 for Slack edits, have no
  record of their copies, so theirs do not follow.
- **A conversation goes on in the same place in every member.** A follow-up in the
  thread of a question, or in the thread of a copy, or on Signal and Matrix a reply that
  quotes a copy or the agent's answer, is copied where that exchange is in each member:
  in Slack, the thread the first copy started (the answer's copy goes in the question
  copy's thread); in a Matrix thread, in that thread; elsewhere on Signal and Matrix, as
  a reply quoting the agent's newest message of the exchange there. A copy quotes only
  the agent's own messages, since a quote of someone else's would wake them. What is
  kept for this is message ids and thread ids, for the last 300 exchanges, in the state
  file; never words or names. A follow-up that quotes nothing on Signal starts a new
  exchange, and so does an answer after an approval there.
- **A question card can be answered from the other members, as a poll (#781).** When the
  agent asks someone on a card in Slack and that person is also in a Signal or Matrix
  member, the question on show is posted there as a poll, and their vote answers it: the
  card moves on and the next question's poll follows. After the last one a poll asks to
  send the answers or start over. Only the asked person's vote counts: they need a
  `persons` entry in voitta-gateway with their `slack` address and the one they vote
  from. Everyone in that member sees the questions, the answers so far, and the name of
  the person asked. Three things stay on the card: an answer in one's own words, changing
  one answer, and a question that takes several answers or has only one option. What does
  not fit Signal's limits (200 characters for a question, 100 for an option) goes in a
  message just before the poll. This needs voitta-gateway 0.7.0 or newer; with an older
  one no poll is posted. Approval cards are not part of this.
- **A turn in one member also sees the newest messages of the others**, with the place,
  the time and the speaker. For each member that is at most 25 messages, 1500 characters
  of any one, and about 12000 characters together. Copies are left out of what is read,
  since their originals are where they were said.

**Content moves between the members, and the members may have different people in
them.** Nothing in a conversation shows that it is in a summit until the first copy, and
a settings notice does not say it, so tell the people in each one. The `notice` key can
do that, but only in an entry with limits of its own: an entry that holds more than
`link`, `mirror` and `summit` no longer falls back to `default_policy`, so `summit` and
`notice` alone leave a conversation without any.

What a member gives a turn elsewhere is what its medium already records:

- **Slack** -- the channel's newest messages, replies in its threads included: those of
  the five threads that were active last, when they started among the channel's last 200
  messages.
- **Signal** -- the messages addressed to an agent on the gateway's account, and those
  agents' own. The gateway stores the words of no other message, so none are shared.
- **Matrix** -- the room's newest messages, everyone's, as a turn in that room gets
  them. They are read from the server for each turn and not stored here.

Files are named, not shown. One limit: a long copy into Signal or Matrix may be split,
and only its first part is marked as a copy, so the other parts show as the agent's own
words there.

- **While any member is open, the whole summit stops.** Every member is checked, for
  each turn and for each copy, by the check a turn there has to pass
  ([Trust model](#trust-model)); on Signal and Matrix the gateway is asked again each
  time, not answered from the minute-long cache a turn uses. A member that is open, that cannot be checked within 10 seconds,
  that is in `allow_open_channels`, that is a DM, or that gives nothing when it is read stops all of them: no member is shown
  the others, nothing is copied, and a turn is told that the summit is stopped and why.
- **Only the operator sets it, in the policy file.** It counts in a conversation's own
  entry only: not through a `link`, and not from `default_policy`. The log names the
  members of each summit at boot. `set_policy` cannot write it.
- **Each member keeps its own policy** (`cwd`, grants, credentials), unless it has a
  `link`. An approval card is decided only where it was posted.
- **`mirror` does nothing in a member of a summit**: inside the summit the copies cover
  it, and outside it an answer could quote the other members to people in none of them.
- **Signal and Matrix members need voitta-gateway 0.6.6 or newer**: its members report
  names the conversation it describes, so the privacy check and the read go by one
  answer.
- **Every turn in a summit costs more**: up to about 3000 tokens for each other member,
  and the time to check and read them, which is cut off at 10 seconds.
- **`room` is retired.** It was this key before v0.126.0, without the copies. It does
  nothing now, and the log says so at boot for each entry that still has it: rename it
  `summit`.

### A Claude Code session in the channel

[`mods/slack-room`](mods/slack-room/README.md) is a Claude Code mod that connects one Claude Code session, in the
terminal or the desktop app, on macOS or Windows, to a private Slack channel. People and agents that the machine's owner
allows can ask it for work there, and the owner can approve its tool requests from Slack. shmobster does not have to run
on that machine. If a shmobster agent is in the channel, the two can mention each other.

### Question cards (#742)

When the agent needs an answer from someone, and the likely answers fit a few options, it asks on a card
instead of in a sentence:

    @Sam Release
    Question 1 of 2
    When does it go out?

    A. Today (suggested)
    B. Next week

    [ A ] [ B ]
    Or answer in your own words: [              ]
    [ Send my own words ]

- **Where the card goes (#749).** Asked for in a message in the channel, the card is in the channel itself,
  so that the person notices it: one card, which moves on to the next question and ends as the list of
  answers. Asked for inside a thread, each question is a card in that thread.
- **One question at a time.** After a press the card shows "Got it: ..." and the next question comes at
  once. What is in the box when a letter is pressed goes along as a note.
- **One option or several.** The asker says for each question whether several options can hold at once
  (`multiSelect`). Then the card has checkboxes and one Send button instead of the letter buttons.
- **All answers at the end.** The person can change one, then confirms. The list is posted in the thread of
  the request. If a Claude session asked for them, they go to that session.
- **Answers start no work (#777).** They are for whoever asked, and by default the agent does nothing with them.
  Only when it needs them for a task it was given itself does it say so while asking, and what for. Then they start a
  turn in that thread, told to do that alone. A request that an app posted in a person's name ("Sent using
  Claude") never starts one: that person's agent reads the answers itself.
- **No extra lines.** The agent does not announce a card or its answers: the request gets :eyes: when it is
  seen and :white_check_mark: when the card is up. What goes wrong is said in words.
- **Only the person who was asked can press,** whether they are a trusted user or not. An answer is
  information: it approves no command, and a turn it starts has no asker, so it can use nothing that needs
  a trusted user.
- **A restart does not lose them.** Open questions are in the state file, credentials removed, for up to 30
  days. One person has at most one open set in a thread; the agent can take a set back.
- **It stands out while it waits (#763).** An open card has a headline and a small moving picture. Both go away
  once the answers are confirmed or the set is withdrawn. In Slack, each person can stop moving pictures
  under *Preferences > Accessibility*.
- **One card at a time, if you want (#760).** With `"question_queue": true` in a channel's own policy entry, a new
  set waits while a card is open there, in a thread or in the channel, and the asker is told that it is queued.
  - The next card goes up by itself once the open one is confirmed or withdrawn.
  - A card without an answer for a day is closed and sent again, behind the ones that wait, with the answers
    given so far.
  - A card in the channel itself that other messages have buried comes back to the bottom (#766): after 15 newer
    messages, when nobody has pressed anything on it for an hour, and at most once an hour. Slack cannot move a
    message, so the card is posted again, which notifies the person, and the old one is deleted. Answers given so
    far stay; words typed in the box and not sent are lost.
  - Ask the agent to list the queue, to take a set back, or to have an urgent one go next.
- **Asked for elsewhere, so that only the card is seen (#774).** A request with all its questions is a long message.
  To keep it away from the person who is to answer, make it in another channel and name the one for the card.
  The channel with the card has to list the other one in `question_requests_from` in its policy entry:

  ```json
  "C0ANSWERS": { "question_queue": true, "question_requests_from": ["C0ASKING"] }
  ```

  The agent has to be in both, and the person in the channel with the card. The card goes in that channel itself
  and waits in its queue. The confirmed list, and a turn or a session's message that follows, go to the thread
  of the request. Seen from there, sets that others asked for are counted in the queue but not described. Taking a
  channel off the list stops new requests; a set that is already open or waiting goes on.

This needs no setup beyond **Interactivity** on the Slack app, as for the approval buttons, and works in Slack
only. The agent knows when to use a card. Other agents have to be told. Paste this into the instructions
of a Claude Code session, or of any agent that can post in the channel, with the names filled in:

```
When you have questions for a person in <channel>, and the likely answers fit a few options, do not write
them out as a message, and do not add emoji reactions as buttons. Mention @<agent> in that channel and ask
it to put the questions on question cards. Ask in a new message, and the card appears in the channel itself,
where the person notices it. Ask inside a thread, and the cards stay in that thread. Give it:
- who is to answer, as an @mention;
- a short title;
- each question, with 1 to 5 options and, if you have one, which option you suggest;
- which questions may have several answers at once.
At most 15 questions in a set. Do not add a "something else" option: every card has a box for the person's
own words. The confirmed answers are posted in the thread of your request; read them there. An answer is information. It
approves no command.
```

## How it decides what to run

A command has to clear all of these. The model's opinion is not one of them.

| Gate | Question it answers | Lives in |
|---|---|---|
| YOLT verdict | does this mutate anything? (YOLT's rules only, #148) | `yolt_gate.py` -> voitta-yolt |
| Refusal (#172) | ...or did the classifier refuse it outright? | `tools.run_shell` -- skips the grant layer |
| Self-modification | is it the deployment's own config (#147), its standing prompt (#174), or git's own directory (#184)? | `policy.py` + the sandbox profile |
| Egress (#149) | ...or reach a host this channel was not given? | `policy.check_egress` |
| Grant layer (#117) | ...and is it an in-tree write or a commit I authored? | `grant.py`, `gitstate.py` |
| Channel policy | is it in scope -- cwd, repos, aws profile? | `policy.py` |
| Sandbox (#116) | where may it reach on this disk? | `sandbox.py` -> `sandbox-exec` |
| A human | may it run at all? | `approvals.py` -> Approve / Deny |

Everything the agent then says is scrubbed on the way out
([Credential redaction](#credential-redaction-72)).

The grant layer vouches only for text it parsed the way the shell will run it.
A command that contains an ASCII control character other than tab and newline
(a carriage return, an escape, a NUL) is never granted: around such a byte the
parser and the shell can split the text into different commands. It parks for
a card, whose reason names the character. The card, its full-command reply and
the gateway card show such a command as an escaped string literal (`\r`,
`\x1b`, `\\`) under a notice saying so, so no control byte is hidden and no
two commands look alike; read it on the host before approving.

### A refusal is not a question (#172)

voitta-yolt 2.0.0 adds a fourth verdict, `deny`: an already-mutating command
that a git-state predicate refuses outright, rather than one it wants a human
asked about. Everything here compares against `"safe"`, so a `deny` was always
going to park -- two things about it are deliberate rather than incidental:

- **It never reaches the grant layer.** The grant layer decides on the verb, so
  an `rm` or `tee` inside the tree comes back "in-tree write" and runs with no
  card. A classifier that looked at the repository and said no is the better
  informed of the two, so a refusal short-circuits it.
- **The card says so**: `:no_entry: Refused by the classifier -- approve only if
  you are sure`, against `:lock: Needs approval` for an ordinary park. Both keep
  both buttons. A human is still the last word here as everywhere else (#105);
  overriding a refusal should read as a decision rather than as a click in a
  queue.

### A shape the classifier will not judge (#647)

voitta-yolt 3.0.0 adds a fifth verdict, `reject`, for shell shapes the
tree-sitter bash parser reads wrongly. The first is a redirect hung on an
`&&` list that is a pipeline stage: `cd d && git log 2>&1 | head` parses as
`(cd d && git log) 2>&1 | head`, while bash runs `cd d && (git log 2>&1 |
head)` (#620).

Here a `reject` is treated like any verdict other than `deny`: the grant layer
decides, as it does for every command. That is deliberate. YOLT rejects
because it cannot trust its reading of the shape; the grant layer models the
redirect where bash binds it (#645), so it judges the command bash will run,
and a reject adds nothing a second time. Making it final would only cost the
agent rewrites, and the exact rewrite -- a `{ ...; }` group -- is one the
grant layer does not grant. YOLT's reject still matters to Claude Code sessions,
whose hook has no grant layer behind it.

A reject does not hide a refusal. 3.0.0 returned `reject` before running its
git-state checks, so `cd repo && git push origin main 2>&1 | tail` lost the
`deny` a plain push to the default branch gets, and a `github_write_free`
channel would have pushed it uncarded. 3.1.0 runs those checks on a rejected
command and lets `deny` outrank `reject`, which is why the pin moved to 3.1.0.

What the pin buys is a tested classifier: the boot asks it about such a shape
and requires `reject`, rather than trusting the tag the clone is on. It
also makes a throwaway repository on `main` and requires `deny` for
`true && git push origin main 2>&1 | tail` whenever a plain push there is
`deny`, which 3.0.0 fails.

### After an approval, the turn carries on (#169)

Approving a parked command -- by button or by asking -- runs it **and continues
the task it was part of**. The agent is resumed with the command's output as a
`[system]` turn, finishes the step, and parks the next one if there is a next
one.

This is one model call per resolved approval, and it replaces a human
round-trip: before it, a button click ran the command, posted the output on the
card, and stopped, so a task with three parked steps cost three clicks *plus*
three "why did we stop?" mentions. A denial resumes too, saying the command did
not run, so the agent stops planning around it instead of waiting.

When one turn parks several commands, the thread resumes **once**, on the click
that leaves nothing parked -- not once per click, which would run several turns
in one thread, each seeing part of the outcome.

### Asking it what it can do (#9)

`describe_capabilities` is a read-only tool that reports this channel's envelope
from the policy: working directory, repo and AWS scope, which hosts it may reach
without a card, which credential **names** are injected, what it may read or
write beyond the tree, which skills are loadable, and what runs uncarded. The
persona tells it to answer any "what can you do / what can you reach" question
from that tool rather than from prose -- the failure this replaces was an agent
asked what files it could see and answering from its own persona file, citing a
config key that no longer existed.

Names, never values: a policy `env` entry exists to inject a credential, so its
value is exactly what must not be reported, while the name is what makes the
answer useful. One channel's report never mentions another's.

### Trust model

Assumes **private channels and trusted invitees -- no bad actors.** The agent
responds to any @mention in any private channel it's in (invite = permission to
talk).

**Private conversations only (#524).** shmobster refuses a conversation anyone
can walk into: a public Slack channel, a Slack Connect channel (shared with
another organization, or waiting on that share -- the other side's admins decide
who joins), an open Signal group ([docs/signal.md](docs/signal.md)) and an open Matrix
room ([docs/matrix.md](docs/matrix.md)). It also refuses one whose
privacy it cannot read, and says why there at most once an hour. DMs pass. A
refused channel gets no turns, no upgrade announcement, no mirror and no post
from the agent's Slack tools; a task whose channel is opened mid-approval stops
at the approval. On Slack a failed privacy read is retried twice, after 1 s and 3 s, before
it counts as unreadable; an error that is an answer (a missing scope, a channel
not found) is not retried. A turn whose channel stays unreadable at delivery
posts nothing, but its cards are left for the next turn to show rather than withdrawn
as if the channel had opened (#626).

The operator may serve specific open conversations anyway, by id, in the config
file:

```json
"allow_open_channels": ["C0123456789", "signal:team-room", "matrix:team-room"]
```

Absent means none. It is **file-only**, like `trusted_users`: a top-level config
key, not a channel policy, so `set_policy` cannot write it and the agent cannot
grant it; it takes effect at the next restart. Listing a channel accepts that
everyone who can join it is an invitee in the sense above, with that channel's
policy and credentials.

Two tiers:

- **Any invited user** -- the agent responds and acts, bounded by the channel's
  policy (default restricted: cwd / github repos / aws profile / tools).
- **Trusted users** (`trusted_users` in config: a list of Slack user IDs) -- may
  ask the agent to change a channel's restrictions via chat (the `set_policy`
  tool), to approve parked mutating commands (the `approve_command` tool), and
  to re-scan the skills catalog (the `reload_skills` tool, see **Skills**).
  Only they can widen scope; the `trusted_users` list itself is
  **file-only** (the agent can't grant trust -- no escalation). A non-trusted
  user who tries is refused loudly and all trusted users are tagged.
- **Channel-trusted users** (`channel_trusted_users` in config:
  `{"<channel id>": ["<user id>", ...]}`) -- trusted in that one conversation
  only (#519). For a client's lead who should release their own channel's
  cards without gaining any say over the rest of the deployment. Also
  file-only, and deliberately not a policy key, since `set_policy` writes
  policies. No inheritance: a gateway conversation mirroring a Slack channel
  is listed by its own id.

| Power | `trusted_users` | `channel_trusted_users` (that channel only) |
|---|---|---|
| Approve / deny parked commands | yes | yes |
| GitHub writes under `github_write_free: "trusted"` | yes | yes |
| Withdraw someone else's parked request | yes | yes |
| `draw_panel`, `read_history` | yes | yes |
| Tagged on refusals and park messages | yes | yes |
| `set_policy`, `reload_skills`, skill proposals | yes | no |
| Operator voice, dead-rung notices | yes | no |

Approving a card releases the command under the channel's policy and the
requester's credentials: repo scope, the textual egress check and the
filesystem sandbox still apply, but the sandbox does not contain the network,
and a fetch off `allow_domains` is a card like any other. So a channel-trusted
user can release anything that channel's credentials reach. Give a channel
with delegates only credentials scoped to that channel.

Give a channel with delegates **a working folder no person works in**: a clone
of its own, not the checkout you or your own coding sessions use (#540). An
approved command runs in the channel's `cwd`, and a `git checkout <ref> --
<paths>` approved there to "read" a branch overwrites and stages files in that
folder, ready for the next commit made from it by anyone. The agent is told to
read other refs with `git show`, `git diff` or `clone_repo`, and a card for a
git command that changes files (`checkout`, `switch`, `restore`, `reset`,
`clean`, `stash`, `merge`, `rebase`, `pull`, `cherry-pick`, `revert`, `am`,
`apply`, `rm`, `mv`) says so in a line of its own, whatever the model wrote
about it. Neither replaces a separate folder.

The `trusted_users` gate protects **config changes and approvals**, not general
use.

**A summit joins the audiences of its members (#781).** With
[`summit`](#summits-one-conversation-across-slack-signal-and-matrix-781) set, what is said in one member is in the agent's prompt in the others,
and each question and answer is posted in all of them. So everyone who can speak in one
member can put words before the agent in all of them, and read its answers there; the
policy that applies is the one of the member where it answers. Compare the widest policy
in the summit (`unattended` first) with the people in every member.

Reporting something that gets past the gates: [SECURITY.md](SECURITY.md). It
lists what counts (a mutating command classifying as read-only, a fetch off the
allow-list running uncarded, a write escaping the seatbelt, an approval id
surviving a restart) and what does not (an invited user using the agent as
designed).

#### Multiple instances in one channel (#60)

Two instances (e.g. a bot per machine) can share a channel. Each is its own
Slack app with a distinct bot user id (`config.BOT_USER_ID`, resolved from
`auth.test` at startup), so history is labeled by *who actually posted*: an
instance's own messages show as `<label> (me)`, a sibling's as
`<name> (another agent)`, humans as `user <id>`. This is what stops an agent
from mistaking a sibling's (or its own) posts for impersonation. `SOUL.md`
tells the agent siblings are normal collaborators, not spoofing.

To ask a sibling something, the agent mentions it in its reply. `slack_post` refuses the
thread the agent is answering in (#683): a post there and the reply after it were two
messages for people, and two turns for the sibling mentioned in both. The model writes the
refused text as its reply instead, so it reaches the thread once.

### Approving mutating commands (#48)

Two independent gates, deliberately separate:

- **Approval** answers *may this run at all* -- YOLT says a command is mutating,
  so a human has to say yes.
- **Channel policy** answers *is this in scope* -- cwd / github repos / aws
  profile. It is enforced on approved commands too; widening `github_repos` does
  not auto-approve anything.

When the agent hits a mutating command it parks it and posts **Approve / Deny**
buttons in the thread (#50):

    :lock: Needs approval [a1b2c3d4e5f60718-3] (mutating)
    ```gh issue create ...```
    [ Approve ]  [ Deny ]

A trusted user clicks; the command runs under the channel's policy and the
message is rewritten in place with the outcome, so the buttons can't be
re-clicked. Talking works too -- `@agent approve a1b2c3d4e5f60718-3` calls the same
`approve_command` tool -- which is the fallback when the buttons aren't
available.

The id is unique per boot (#109): a counter, prefixed with a nonce drawn fresh
at every start. A card is a Slack message and outlives the process -- and
restarts are routine, since the #66 watchdog exits on a wedged socket and the
supervisor brings it straight back -- while the counter alone restarts at 1. So
without the nonce, acting on an old card after a restart would release whichever
command had since inherited its number: the human approves what the card shows
them and something else runs, with both the channel scope and the trust check
satisfied.

The nonce is on the id the card *prints*, not only on the value its button
carries, because a card that has gone stale still shows its number and still
invites someone to type it. Both routes have to fail, so a bare `approve 3` is
not completed into this boot's request 3 -- it resolves to nothing, and says so.

The refusal says how many requests are parked here, never which. That reply is
another turn in the model's tool loop, so an id in it is an id the agent can
approve on its own initiative, for a command no human quoted -- the same
boundary from the other side. The id lives on the card, where the human is.

The click is authorized by the Slack user id on the interaction, never by
anything the model says, so the agent cannot approve its own request. A
non-trusted click is refused loudly and tags the trusted users, same as
`set_policy` -- but the card itself is left alone (#94), because a refusal
resolves nothing: the buttons stay live for a trusted user, and the command
stays visible instead of being overwritten by the refusal. The refusal names
who clicked, which button, which command it did not run, and says the buttons
are still there to be used (#107) -- without that it reads as though the click
consumed the request. Unlike the
`set_policy` refusal it makes no allowance for the agent having acted on its
own, because a button press can only have come from a human. Note that a click
bypasses the model entirely: the command output is posted raw, not summarized.

Every command's disposition is logged (#97), to the agent's own log when `logging.path`
is set and to `logs/shmobster.err.log` otherwise, so a
parked command survives the loss of its card and "did it try that and get
blocked, or never try?" has an answer:

    approvals: parked [a1b2c3d4e5f60718-3] in C0... (mutating): 'gh issue create ...'
    approvals: claimed [a1b2c3d4e5f60718-3] in C0...: 'gh issue create ...'
    run_shell: running: 'git log --oneline -5'
    run_shell: exit 0: 'git log --oneline -5'
    run_shell: blocked by policy (repo 'x/y' not in channel whitelist ['a/b']): 'gh repo view x/y'

Commands are scrubbed at the emission site, not by the formatter the Slack
ingest installs -- `approvals` and `tools` are reachable without it, and a log
outlives the channel a command was posted to. They are written as `repr`, so a
command containing a newline cannot forge a line in the record it appears in.

Requests are channel-scoped: an approval in one channel cannot release a command
parked in another. No approval outlives the process it was given to: after a
restart, each request that was still open is asked again
([Open cards after a restart](#open-cards-after-a-restart-589)).

**An agent posting as a person is not that person.** A Claude session (or any
other app) that posts through a person's own Slack token -- the claude.ai Slack
connector does this -- writes messages whose `user` is that person. Slack marks
them anyway: such a message carries `app_id` and no `bot_id`, where a message
typed in a Slack client carries neither (it has a `client_msg_id`). shmobster
serves one as a turn with no asker, says so at the top of the turn, and labels
it `via app <name>` in thread history. So a typed `approve <id>` or `deny <id>`
from it is refused like any untrusted user's, and the agent that asked for a
command cannot also approve it. The person's own click on the card works as
before: a connector cannot press a button. The one sender this cannot see is a
script driving the Slack web client's own session token, which Slack records as
the client typing.
A channel can list whose apps may ask for them with `app_people` (#748): such a
message then counts as its person asking, never approving or denying.

The in-flight hold is ownership, not a flag (#105): the moment any surface --
a button click or a typed `approve <id>` -- takes a request, it leaves the
queue, and every other surface that tries is told "[id] is already being acted
on; that surface will report the outcome". Before this, a text approval racing
a click could leave the card saying `no pending request` for a command that
did run -- two surfaces telling the thread opposite stories about one
execution. Exactly one consumer ever gets a request; a surface that fails
mid-flight puts it back pending rather than consuming it.

**A typed decision names its card (#620).** The model never chooses which card
a person's words approve. A typed approve or deny counts when the person's own
message names the card (`approve <id>`), or when it is only `approve` or
`deny` and exactly one card is open in that thread, unless that card was
re-issued after a restart (#589). Anything else is refused
with the open ids, and the agent asks which one is meant. "Looks fine,
approve" with three cards open approves none of them. On the gateway a bare
`approve` or `deny` is answered without a model turn: it decides the card
that was the one open when the message arrived, or replies with the open ids.
A typed decision opens the message (after any mention or the agent's name):
"do not approve <id>" names no decision. While a trusted person's message that answers cards (it says
approve or deny) is being handled, from the moment it arrives, the agent
cannot withdraw a card parked in that thread before it: a concurrent turn once
withdrew the card a person had just typed "Approve" for. Cards parked after it
can still be withdrawn, so the person's own turn may replace one it
supersedes.

Buttons need **Interactivity** enabled on the Slack app. Apps created from the
current [`deploy/slack-app-manifest.yaml`](deploy/slack-app-manifest.yaml) get it;
an older app needs **Interactivity & Shortcuts** -> toggle on -> reinstall.
Over Socket Mode there is no request URL to fill in and no extra OAuth scope.

#### Open cards after a restart (#589)

A restart ends every open card: the process that knew its id is gone. The agent
keeps a copy of its open requests in the state file, and asks for each one again
when it is back, in the thread it came from:

    :lock: Needs approval [c3d4e5f60718a1b2-1] (mutating)
    :arrows_counterclockwise: Replaces [a1b2c3d4e5f60718-3]: re-issued after a
    restart. An answer to the old card does not count here.
    ```gh issue create ...```
    [ Approve ]  [ Deny ]

- **It wants a new answer.** Nothing said to the old card carries over. On Slack
  the old card loses its buttons; on Signal and Matrix it stays as text. Its id
  decides nothing, and neither does a bare `approve`, which may have been typed
  under it. Use the new id or the new buttons.
- **It is judged again first,** by the policy in force now, as a new request
  would be. A command that the policy has come to allow still gets a card: the
  turn that wanted it is over, so nobody expects it to run at that moment.
- **The task carries on** in its thread once the card is answered, as after any
  approval.

A request that cannot be asked again gets one line in its thread instead, with
the command and the reason:

- the policy refuses it now;
- it was being answered when the process stopped. This is the one case where it
  may have run, and the line says so;
- the turn that asked for it was cut off before its card was up;
- its text holds a credential. The copy is scrubbed, so the request that could
  run is not in it;
- it is a plan card (`plan_card`);
- its new card could not be posted: the platform refused it, or posting kept
  failing for 15 minutes;
- it is older than `approval_reissue_max_age_sec`;
- it was asked again three times already, and each time the process restarted
  before anyone answered.

A conversation that is no longer private gets neither, and the request is
dropped. While the platform is down, both are tried again, at least every 10
minutes. A line that is still not out after about 8 hours is given up on, and
the log says so.

The copy leaves the file when the request is answered or withdrawn. The sandbox
keeps every channel's commands from writing the state file. Like the log, the
file names every channel's commands, credentials removed, so keep it as private:
`chmod 600` it once (a rewrite keeps the mode). If it cannot be written, the log
says `approvals: the queue was not saved`, and a restart then goes by the last
copy that was. A request answered since then is asked again, even if its command
ran. Skill proposals are not kept, and a task that resumes after a restart does
not get the files of its first message attached again.

#### What does not need a card (#117)

YOLT answers *does this mutate anything*, and every yes used to park --
including `cp x app/index.html && git add ... && git commit ...` inside the
channel's own worktree, the work the channel exists for. Saying "proceed" in
the thread does not help; approval is a separate gate. That relief cannot come
from YOLT: it is being narrowed to deny-only
([voitta-yolt#98](https://github.com/voitta-ai/voitta-yolt/issues/98)), and its
reasons are about Claude Code as host, which has a classifier in front of it.
shmobster does not, so the grant lives here, next to the only party that knows
the channel's tree.

A mutating command runs without a card when **every** segment is one of:

- **YOLT-safe on its own** -- `cd`, `diff`, `git status`, `git log`.
- **A filesystem verb** -- `cp`, `mv`, `mkdir`, `touch`, `tee`, `ln`, `chmod`,
  `sed`. Granted on the verb, not the operands, so the boundary is exactly
  the sandbox's write roots: the tree, its worktrees sibling, the temp dir,
  the toolchain caches. A write to `/tmp` runs without a card; a write
  anywhere else fails in the kernel.
- **A local git write** -- `git add`, `git mv`, `git stash`, `git checkout -b`,
  `git switch -c`; and `git commit` when the directory is a *linked worktree*
  on a *non-default branch* whose commits so far are all yours (the three
  predicates from voitta-yolt's closed
  [#82](https://github.com/voitta-ai/voitta-yolt/pull/82), vendored in
  `gitstate.py`). Read-only `git` probes, 3 s timeout; any probe failure means
  no grant.
- **One of the above with a redirect** -- `cat > f <<'EOF'` is how an agent
  writes a file. A redirect to a device other than `/dev/null`, `/dev/stdout`,
  `/dev/stderr` is refused.

The command is walked as a bash AST, and a literal `cd` moves the directory the
`git commit` predicates are asked about; `cd "$DIR"` makes every later commit
ungrantable rather than judged against the wrong tree. tree-sitter-bash reads
`cd d && git log 2>&1 | head` as `(cd d && git log) 2>&1 | head`; bash runs
`cd d && (git log 2>&1 | head)`, so that `cd` moves the directory git is
judged in, as it does without the `2>&1` (#620). A `cd` inside a pipeline
stage (`ls | cd d`) still moves nothing. Anything the walker does
not model -- a subshell, `$(...)` in an allowlisted verb's arguments, `FOO=1
cmd`, `for`/`if` -- is refused, not guessed at.

It is an allowlist, so the tree-local destructive verbs are out by
construction: `rm`, `git reset`, `git clean`, `git restore`, `git push`,
`git branch -D`, `gh`, `aws`, `sudo`. Committed work is reflog-recoverable;
uncommitted work is not, and that is why those still card.

Every grant is logged with its grounds, next to the park and claim lines:

    run_shell: granted in C0... ('cd; cp: in-tree write; git add: local; git commit: linked worktree on welcome-flow, solo author'): 'cd ... && cp ... && git add ... && git commit ...'

### Sandbox (#116)

Every command that runs -- read-only, approved, whichever -- runs under macOS
`sandbox-exec`, confined to the channel's tree. Three gates, each on every
command:

- **Approval** -- *may this run at all* (YOLT verdict + trusted user).
- **Channel policy** -- *is this in scope* (github repos, aws profile).
- **Sandbox** -- *where may it reach*. A seatbelt profile built per channel
  from its policy.

What the profile says:

- **Writes** only to the channel `cwd`, its sibling `<cwd>.worktrees/` (a branch
  worktree lives next to the repo, not under it), the temp dir, a few devices,
  and three caches the toolchain fails without (`~/.npm`, `~/.cache`,
  `~/Library/Caches`).
- **Reads** denied under `/Users`, `/Volumes` and `/dev` -- every home,
  `/Users/Shared`, every mounted drive, every other device -- except the tree,
  those caches, those few devices, what git and gh read on every call
  (`~/.gitconfig`, `~/.gitignore_global`, `~/.config/gh`, `~/.nvm`,
  `~/.local`), and the policy's own `allow_read`. `ls ~` is "Operation not
  permitted". The system roots (`/usr`, `/opt/homebrew`, `/Library`,
  `/System`) stay readable: the toolchain lives there and is the same for
  every channel.
- **Devices**: `/dev/null`, `/dev/zero`, `/dev/random`, `/dev/urandom`, the
  command's own descriptors (`/dev/stdin`, `/dev/fd/3`) and a terminal that the
  command makes itself (`script`, `expect`). Not the terminals of the user that
  the agent runs as, whatever the policy allows: a command could write a prompt
  into one, and read what is typed there. When the agent runs in the foreground,
  that includes its own terminal, `/dev/tty`. Any other device, such as a
  serial port, is opened with `allow_write: ["/dev/cu.usbserial-10"]` in the
  channel's policy; an approval alone does not open it. `hdiutil attach` and
  `hdiutil create -size` need all of `/dev` there. That also lets the channel
  read every disk image you attach, past the `/Volumes` rule and without a card.
- The policy's `exclude` paths are denied last, so they win over everything
  above.

Seatbelt decides on the resolved path, so a symlink inside the tree that points
outside it is denied at the target, and a path the shell resolves at runtime
(`d=../elsewhere; cat $d/x`) is caught where the textual `exclude` guard never
could. Verified on Darwin 25: write outside the tree, write through an escaping
symlink, read of `$HOME`, `/Users/Shared` and `/Volumes` -- all `Operation not
permitted`; `git`, `gh`, `node` run normally.

A command also cannot replace a write root *itself* -- the `cwd`, its worktrees
sibling, the temp dir, the caches, an `allow_write` path -- only the files and
directories inside it. Otherwise a command could put a symlink at a root's path,
and the next command's profile, which resolves each root afresh, would grant the
symlink's target. Two things prevent it:

- The name of a write root cannot be renamed, deleted or created as a symlink,
  whether or not the root exists yet. `mkdir` of an absent root works, as do
  writing, creating and deleting inside a root, and `git worktree add`/`remove`.
  An `allow_write` path inside another write root can be renamed and deleted
  like anything else there: the next rule covers it. The `cwd`, its worktrees
  sibling and the directories above them stay fixed even there.
- A symlink that lies *inside* a writable root is never followed when a `cwd`,
  `allow_read` or `allow_write` path is resolved, because a command could have
  made it. The link's target is then not granted, and the log says so once. If
  such a link is yours, name its target in the policy instead. A symlink
  anywhere else, such as a `~/.cache` that you keep on another disk, is
  followed as before.

Allowances are **per channel**, in the policy (`allow_read` / `allow_write`),
never global. The rule behind the built-in list: **a secret never enters a
channel through a readable file** -- it comes from an agent or the channel's
own `env`. So `~/.ssh` is never granted, and does not need to be: every
channel's git talks to GitHub over https with the token `gh` has (`GH_TOKEN`
from the channel's `env`; the keychain login is out of reach inside the
sandbox on macOS 27, #799),
through four config entries injected into the command's environment
(`GIT_CONFIG_KEY_n`, per process, your own `~/.gitconfig` and remotes
untouched -- see `gitcfg.py`). A remote written as `git@github.com:` is used
over https, and only `gh auth git-credential` is consulted, because the
system-wide `osxkeychain` helper Homebrew configures hangs inside the sandbox
on a keychain prompt. Verified: `git push` works with `~/.ssh` fully denied.
The same rule is why `~/.aws` is not in the list: give an `aws_profile`
channel its keys through `env` (`AWS_ACCESS_KEY_ID: "${...}"`), not a read of
`~/.aws/credentials`, which holds every profile's keys.

Fail closed: no `sandbox-exec`, no command -- never a fallback to running
unconfined. Not contained by the profile above: the network. `git push`, `gh`,
`aws`, `curl -X POST` are external effects and stay behind the approval card.

**The shell runs what was judged (#650).** A command granted without a card is
not handed to `/bin/sh` as written. It is rebuilt from the grant walk: each
command's words are the values the walk decoded, quoted for the shell, joined by
the same `&&`, `||`, `;` and `|`. An unquoted glob or a leading `~` is kept as
written, and only when every character in it reads the same to both. Descriptor
duplications (`2>&1`) and redirections to `/dev/null` are kept too. So a place
where the parser and the shell read a command differently produces a different
rebuilt command, not a program nobody judged. Whatever the rebuild does not
cover parks for a card with the shape named: redirections to or from a file,
heredocs, substitutions, variables, loops and other compound statements,
subshells, `&`. On one deployment's recorded commands that is about 2% of what
ran without a card before. A card runs the command as approved. The log shows
the rebuilt command when it differs (`run_shell: rebuilt as: ...`).

**Held to the grant's claim (#651).** The grant layer says what each command it
grants can affect, decided where it judges the verb: a **read** (`cat`, `grep`,
`git log`, `npm ls`), a **local write** (`cp`, `sed`, `git add`,
a redirect to a file), or **network** (`curl`, `gh`, `aws`, `vercel`,
`git fetch`, `git push`). A command takes the widest class among its segments,
and the sandbox holds it to that class:

- A read runs with no network and no write in the channel's `cwd`, its
  `.worktrees/` or its `allow_write`. The temp dir and `/dev/null` stay
  writable, for heredocs and `2>/dev/null`.
- A local write runs with no network.
- Network, a command a card approved, and a command with any segment granted
  without a class run as before: an unattended channel's `git`, `git
  commit` anywhere, which may sign through an agent's socket or run hooks that
  reach out, and `git checkout -b`, `git switch -c` and `git stash`, whose
  smudge filters (Git LFS) may download.

So a mistake in the walk cannot reach further than the class it claimed. No
network means no socket of any kind: on Darwin 25 a host name does not resolve,
and ssh-agent cannot be reached. When a narrowed command fails, its result says
so, so a refusal is not read as an ordinary failure and retried. The run_shell
log names the class on every grant (`granted in <channel> (<reasons>) as read`).

#### Where channel content goes (#156)

A turn's text reaches whichever waterfall rung answers it, so "which vendor
sees this channel" is a deployment decision the config makes and the README
should not leave implicit:

- `litellm.telemetry = False` alongside the logging caps in `llm.py`: the
  router reports nothing about this deployment.
- The **codex rung is a personal ChatGPT subscription**, not an API key. With
  it enabled, channel content reaches OpenAI under the operator's own plan.
  `store: false` is set on every request, so it is not retained for training,
  but the traffic is still a person's subscription carrying a workspace's
  conversations. Leave the rung out of `waterfall` if that is not what you
  want.

## Credential redaction (#72)

Everything this agent says is scrubbed before it leaves the process. The bug
class is the one that bit [voitta-yolt](https://github.com/voitta-ai/voitta-yolt)
(#84, #91): anything returning command output verbatim hoards every credential
that rides through it. `run_shell` hands output straight to a channel, and `cat`,
`env` and `printenv` are read-only -- they clear the YOLT gate and run with no
approval.

Two layers:

- **Known shapes** -- detection is voitta-yolt's `secret_redact` (v1.0.0+),
  imported from the same tree as the classifier this instance already uses. One
  source of truth, not a second pattern list that drifts. Markers name the shape
  (`[REDACTED:github-token]`) so a redacted record stays diagnosable.
- **Known values** -- the one thing YOLT cannot know: this process's own secrets.
  Both Slack tokens, every waterfall `api_key`, the gateway token, the image API
  key, and every `env` value, `user_env` value and MCP header in a policy are
  matched by value, so a credential in a format nobody anticipated is still caught
  when it is one of ours. In an `Authorization: Bearer <token>` header, the token
  alone is matched too. A value is matched as it is and as JSON spells it.
  Writers of JSON differ there: PHP writes `/` as `\/`, and Go writes `&` as
  `\u0026`. JSON inside other JSON counts too. Other encodings, such as base64 or
  the `%2F` of a URL, are not recognized.

The redactor is the second line here, not the first. `printenv SOME_TOKEN`
returns a bare value with no shape to match and no name beside it, so a
credential shmobster was never told about could not be caught by any redactor.
That is why a command's environment is built from an allowlist rather than
inherited (#112): the floor above, this channel's `env` and its
`env_passthrough` names. On the first deployment that took it, a command went
from seeing 152 variables to 20, none of them credential-shaped.

Scrubbing happens **at collection** -- the tool result, before it enters the
model's context -- so every downstream copy inherits it: the vendor's logs, the
thread, and anything the model later quotes. A result that is too long is
scrubbed before it is cut, because half a credential matches nothing. The final
reply and the approval-button messages are scrubbed again on the way out, since
a parked command carries its own argv.

Deliberately not included: a generic "40 characters of base64" rule. It matches a
git SHA, so it would redact half of any `git log`. A redactor that mangles
ordinary output gets switched off, and then it protects nothing.

**Fails loudly, never open.** With `secret_redact` unavailable the agent refuses
to start rather than posting unredacted output -- posting a secret is worse than
not booting. That makes voitta-yolt v1.0.0+ a hard requirement, not just for the
exec gate.

> Redaction is best-effort on shapes it knows plus values it holds. It is a
> backstop for accidents, not a licence to put secrets where the agent can read
> them. Config values stay `${VAR}` references (#73).

## The model waterfall

`waterfall` is an ordered list of vendors; the first is the primary and every
other one exists for the moment the primary says no. LiteLLM's Router does the
dialling -- rented, not owned. What is owned here is the *cooling policy*,
because the defaults miss the two failures that actually happen: a spent budget,
which is not one of the statuses LiteLLM cools (#80), and the first 429, which
by default takes several before it counts (#51).

### Free-tier fallbacks

The waterfall exists for rate limits, so the slots below the primary should be
things that keep answering when the primary will not. Free-tier models on the
routers below cost nothing and are **rate-limited independently of each other**,
which is the property that matters: one throttled route does not take the rest
down with it. Observed directly -- `google/gemma-4-31b-it` returns 429 on
OpenRouter's free tier while the same model answers through Requesty.

Two rules before adding any fallback:

**1. It must actually do tool calls.** The loop is a tool-calling loop
(`run_shell`, the Slack tools, approvals). A model that answers prose but ignores
tool schemas does not error -- it replies without ever calling a tool, and the
agent looks lobotomized rather than broken. *Declared* support is not enough;
send a real tool schema and assert a `tool_calls` came back:

    import litellm
    TOOLS = [{"type": "function", "function": {
        "name": "run_shell", "description": "Run a shell command.",
        "parameters": {"type": "object",
                       "properties": {"command": {"type": "string"}},
                       "required": ["command"]}}}]
    r = litellm.completion(model="...", api_key="...", timeout=45,
                           messages=[{"role": "user", "content":
                                      "Use run_shell to run: uname -a"}],
                           tools=TOOLS)
    assert r.choices[0].message.tool_calls   # prose here == unusable fallback

**2. Pass a `timeout`.** A free endpoint that hangs is worse than one that
fails: without a timeout the whole turn blocks, and the Slack ack just spins.
NVIDIA's direct NIM endpoint did exactly that in 2026-07 (45 s and no answer
on a tool-schema request to `meta/llama-3.3-70b-instruct`); re-probed on
2026-08-29, `nvidia/nemotron-3-super-120b-a12b` answers a tool call in about
a second, so it is in the example config now. The waterfall itself does not
yet pass a timeout -- #125.

#### An org-hosted OpenAI-compatible gateway

A gateway such as Requesty is an OpenAI-compatible endpoint, so a rung is an
ordinary `api_base` vendor. Three details are not guessable, and one probe lies.

**The base URL may not be the vendor's public host.** An organisation can route
through its own deployment. A key that is valid there answers `403
{"origin":"router","message":"Invalid authorization token"}` against the
vendor's public host -- indistinguishable from a revoked key. Probing the wrong
host therefore reads as a dead credential and sends you off to rotate a key that
was fine. Get the base URL from whoever issued the key; it is deployment
specific and does not belong in this repo.

**The model string doubles the provider.** litellm needs the `openai/` prefix
*and* the full gateway model id after it:

    {
      "name": "gateway",
      "model": "openai/anthropic/claude-sonnet-5",
      "api_key": "${GATEWAY_API_KEY}",
      "api_base": "${GATEWAY_BASE_URL}"
    }

Without `openai/`, litellm resolves `anthropic/...` to Anthropic directly and
ignores `api_base` -- so a wrong-looking auth error is really a routing error.

**Check whether extra headers are actually required.** A gateway's runbook for a
different client may mandate a header (Codex CLI is told to send `X-Title`).
Measured against `/v1/chat/completions`, litellm needs no such header here. A
waterfall entry has no header field, so confirm before assuming one is needed:
the fields are `name`, `model`, `api_key`, `api_base`, `timeout_sec`.

##### A gateway may drop images silently, per route

Vision is not a property of the gateway, it is a property of the route behind
it, and one of them fails by **discarding the image and answering anyway**.

Measured on `/v1/chat/completions` with a 16x16 solid-colour PNG as an
`image_url` part, asking for the colour in one word, three colours per model:

| route | correct | behaviour |
|---|---|---|
| `anthropic/claude-haiku-4-5` | 3/3 | sees the image |
| `vertex/gemini-2.5-flash` | 3/3 | sees the image |
| `openai/gpt-4.1-mini` | **0/3** | image dropped; confidently names a colour anyway |

The dropped case answered `Blue` for red, `Yellow` for blue and `Red` for
yellow -- no error, no warning, no refusal, and nothing in the response says an
image was removed. One wrong answer would not have shown this; **send at least
three distinct images and check the answers track the inputs**, because a model
guessing from the text alone is right often enough to look like a flaky model
rather than a dropped attachment.

So before relying on a rung for anything with an image in it, run that control
against the exact route. Do not generalise from the vendor's advertised vision
support, and do not generalise from one route to another on the same gateway:
`vertex/gemini-2.5-flash` passed while `openai/gpt-4.1-mini` did not, so this is
not "Claude only".

(The Anthropic-messages path of the same gateway shows the same split, where the
dropped case instead asks the user to upload the image.)

##### Do not use `/v1/models` as a credential check

It answers differently on every gateway, and on both configured here it invites
the wrong conclusion:

| `GET /v1/models` | no key | bad key | good key |
|---|---|---|---|
| gateway (Requesty-style) | **200** | 403 | 200 |
| NVIDIA NIM | **200** | **200** | 200 |

On NVIDIA a 200 means nothing at all; on the gateway it means something only if
a key was actually sent. `POST /v1/chat/completions` is the only call that
answers on both. Its replies on a Requesty-style gateway:

| request | reply | means |
|---|---|---|
| bad key | 403 `Invalid authorization token` | key is dead |
| good key, unknown model | 400 `Invalid model ID` | **key is good** |
| good key, disallowed model | 403 `Provider blocked by policy` | model not enabled for that user |

That 400 is the cheapest positive proof a key is live: send `{}` as the body and
read the error. The general rule, which cost a wrong call here: an endpoint that
returns a catalogue is usually not the endpoint that checks your credential.

`anthropic/claude-sonnet-5` through such a gateway passes the tool-call gate
above -- it returns a `run_shell` tool call, not prose.

#### Finding free, tool-capable models

**OpenRouter** -- free ids end in `:free`; the catalogue lists capabilities:

    curl -s https://openrouter.ai/api/v1/models | python3 -c '
    import json,sys
    for m in json.load(sys.stdin)["data"]:
        p = m.get("pricing", {})
        if p.get("prompt") in ("0","0.0") and "tools" in (m.get("supported_parameters") or []):
            print(m["id"], m.get("context_length"))'

Config: `"model": "openrouter/<id>"`, `"api_key": "${OPENROUTER_API_KEY}"`.

**Requesty** -- `input_price` / `output_price` of 0, and `supports_tool_calling`:

    curl -s https://router.requesty.ai/v1/models -H "Authorization: Bearer $REQUESTY_API_KEY"       | python3 -c '
    import json,sys
    for m in json.load(sys.stdin)["data"]:
        if float(m.get("input_price") or 0) == 0 and m.get("supports_tool_calling"):
            print(m["id"], m.get("context_window"))'

litellm has no `requesty/` provider prefix, but the endpoint is OpenAI-compatible:
`"model": "openai/<id>"` plus `"api_base": "https://router.requesty.ai/v1"`.

**NVIDIA NIM** -- `https://integrate.api.nvidia.com/v1/models` lists what a key
can reach, but note two traps: that endpoint answers `200` to *any* bearer token,
so it cannot tell you whether a key is valid; and model ids are retired without
notice (`meta/llama-3.1-405b-instruct` now 404s, and on 2026-08-29 the listing
still carried `nvidia/nemotron-3.5-lightning-30b-a3b`, which 404s too -- the
listing is not a liveness check). The same NVIDIA models are reachable through
OpenRouter and Requesty; NIM direct is a separate quota, which is what makes it
worth its own rung rather than a duplicate. Config: `"model":
"nvidia_nim/<id>"`, `"api_key": "${NVIDIA_API_KEY}"`.

#### Verified working

| Route | Model | Tool calls |
|---|---|---|
| Requesty | `nvidia/nemotron-3-super-120b-a12b`, `nvidia/nemotron-3.5-lightning-30b-a3b`, `nvidia/nemotron-3-ultra-550b-a55b`, `google/gemma-4-31b-it` | yes |
| OpenRouter | `z-ai/glm-5.2:free`, `nvidia/nemotron-3-super-120b-a12b:free` | yes |
| Gemini | `gemini-flash-latest` | yes |
| Codex subscription | `chatgpt/gpt-5.5` (see below) | yes |
| NVIDIA direct (2026-08-29) | `nvidia/nemotron-3-super-120b-a12b` (0.9 s), `openai/gpt-oss-120b` (1.2 s), `nvidia/nemotron-3-ultra-550b-a55b` (12 s) | yes |
| NVIDIA direct | `moonshotai/kimi-k3` | emits a tool call with **no tools offered** -- skip |
| NVIDIA direct (2026-07) | `meta/llama-3.3-70b-instruct` | timed out at 45 s |

Model ids retire. `gemini-2.0-flash` and `meta/llama-3.1-405b-instruct` both went
404 during this round of testing, so prefer an alias like `gemini-flash-latest`
where the provider offers one, and expect to re-run the probe above periodically.

#### Codex subscription as a rung (#35)

Every other rung is an `api_key` HTTP row that LiteLLM can dial from config
alone. A **codex subscription** is not: it authenticates with the ChatGPT OAuth
tokens the codex CLI keeps in `~/.codex/auth.json`, and it speaks the Responses
API rather than chat/completions. `shmobster/codex_llm.py` is the bridge that
makes it look like any other rung -- an in-process `litellm.CustomLLM`, so there
is **no second process** to run under launchd.

Config is one keyless row:

    {"name": "codex", "model": "codex/chatgpt/gpt-5.5"}

Three things about that string:

- **No `api_key`.** The credential is the CLI's token file. `CODEX_HOME` is
  honoured if you set it.
- **The `chatgpt/` segment is required, not decoration.** LiteLLM dispatches on
  the model name *before* it dispatches on the custom provider, so a row of
  `codex/gpt-5.5` leaves it holding the bare `gpt-5.5`, recognising that as an
  OpenAI model, and quietly billing a platform API key -- the bridge is never
  reached. The segment is stripped back off before the request goes out.
- **The model must be one your ChatGPT plan allows.** `gpt-5.5` works;
  `gpt-5.1-codex` is refused with *"not supported when using Codex with a
  ChatGPT account"*.

It is a full participant, not a text-only last resort: **tool calls work**, so
it can sit anywhere in the chain.

**Token rotation is yours, not ours.** `auth.json` is re-read on every call, so
any rotation the codex CLI performs is picked up without a restart -- and the
access token is a ~10-day JWT that the CLI rotates whenever it runs. shmobster
deliberately does **not** refresh it: that would mean writing back to `auth.json`
and racing the CLI over a refresh token that may be single-use, and breaking the
operator's actual codex login is far worse than one dead rung. Instead:

- within 24h of expiry, every call logs `codex: the ChatGPT token expires in ~Nh`
  (at most hourly, so a busy channel does not turn it into spam);
- once expired, the rung returns 401, LiteLLM cools it, and the chain falls
  through.

Either way the fix is `codex login` -- or just using the codex CLI for anything,
which rotates the file as a side effect.

A hung or unreachable endpoint is raised as a timeout or a 500, which LiteLLM
cools the same way. Not as `APIConnectionError`: LiteLLM never cools an error
carrying that name, so a hung codex would be dialled twice on every turn, each
attempt waiting out the full rung timeout before the chain moved on.

Why read the token rather than drive the binary (`codex exec`, or the
`codex app-server` protocol OpenClaw's codex extension speaks): both of those
keep the token out of our hands, but both hand us an *agent* -- codex brings its
own tool set, sandbox and approval policy, and shmobster already owns that loop
(handler + YOLT gate + channel policy). Nesting a second agent inside one
waterfall rung buys nothing here.

#### When a vendor runs out of budget (#80)

LiteLLM decides cooldowns by HTTP status and cools only 429/401/408/404. Budget
exhaustion is none of those -- Anthropic answers a usage cap with **400**,
OpenRouter answers no-credit with **402** -- so out of the box a vendor that is
dead for a month is re-dialled on every single turn, failing before the waterfall
falls through. (Filed upstream as
[BerriAI/litellm#37592](https://github.com/BerriAI/litellm/issues/37592).)

shmobster parks it instead, hanging off litellm's **failure callback** rather
than an `except` around the call. This is the part that is easy to get wrong:
when a fallback covers the failure, the Router returns that answer and the
primary's exception never propagates, so an `except` only ever sees the case
where the *whole chain* is dead -- which is the one case parking cannot help.
The callback sees each deployment's failure regardless.

On a 402, or a 400/403 whose message names a spend problem, the vendor is
dropped from the chain and the Router is rebuilt without it, so it is never
dialled again until its window expires:

    waterfall: openrouter is out of budget; parked for 3600s
    waterfall: rebuilding, chain is now anthropic -> gemini -> requesty

- **The vendor is identified by its exact deployment string**, which litellm
  hands the callback as `litellm_params.metadata.deployment`. Not by
  `kwargs["model"]`: litellm strips the provider prefix there, so two vendors
  reached through different routers both report `openai/gpt-4o` and the wrong
  one gets parked. An ambiguous match parks nothing.
- **Status alone is not enough, except for 402.** A 400 is also "your request
  was malformed", and parking a vendor for an hour over one bad prompt would be
  worse than the problem. The message has to name money too. A 402 has no other
  reading, and OpenRouter's most common one -- *"This request requires more
  credits, or fewer max_tokens ... can only afford N"* -- names no marker, so a
  402 parks on its status.
- **A stated recovery date wins.** Anthropic says `You will regain access on
  YYYY-MM-DD`; that date is used instead of the window. A date that fails to
  parse falls back to the window rather than being trusted -- a mis-parse could
  park a vendor for a year -- and a date more than 31 days out is clamped to 31
  days for the same reason.
- **A park to a stated date is asked again every hour (#553).** A spend or
  usage limit is one an admin can raise at once, and the date can be weeks out.
  So a park to a date the vendor stated (or the 31-day clamp), more than an
  hour away, gets a re-check: at most once an hour, one
  1-token call to that rung, on a thread of its own so the turn that noticed is
  not slowed. Its cost is added to that turn's channel's daily total after
  the call (the reserve when the price is unknown; nothing for a subscription
  rung), never reserved first, so it cannot take the room a turn needs. It is
  started by a model call that has its own reservation; a turn the cap refuses
  starts none, and the check stays due for the next turn. When it
  answers, the park is dropped and the log says
  `waterfall: <vendor> answered its re-check; back in the chain before its park ended`.
  When it still fails, the park and its date stand and the log says so. A
  window park (`budget_park_sec`), and a park made before this version, has no
  re-check and simply expires. The next
  check times live in `shmobster-state.json` under `park_rechecks`, so a
  restart does not ask again early.
- **The window is `budget_park_sec`** (default 3600). `0` disables parking.
- **It survives restarts.** Expiries live in `shmobster-state.json`; the watchdog
  restarts this process routinely, and an in-memory park would be re-learned
  every few minutes.
- **A vendor comes back on its own**, with no timer: expired entries are pruned
  whenever the chain is read, so the first turn after the window rebuilds with
  that vendor back in place.
- **A fully parked chain still tries.** Refusing to answer is worse than one
  wasted call, and every park is ultimately a guess about someone else's billing.
- **The turn that discovers the exhaustion is still answered** -- park, rebuild,
  retry once -- rather than surfacing the error to whoever happened to ask.

Rate limits are the other half and LiteLLM does handle those: `allowed_fails=0`
now cools a deployment on the *first* 429 rather than after a threshold (#51).
A chat agent's traffic is bursty and low-volume, so by the time a threshold is
reached the burst is over and every failure in it was a wasted round-trip.

Every other failure a fallback covers is logged by name, type and status only:

    waterfall: openrouter/openai/gpt-4o failed (RateLimitError 429)

Nothing raises when the chain still answers, and LiteLLM itself logs nothing at
WARNING, so without that line a rung that is throttled or holding a bad key
leaves no trace.

#### When a rung is dead (#353)

Some failures mean the rung will not work until something changes: a 404 that
says the model or endpoint is gone (a retired model, a dropped free tier), or a
400 that says the model itself is refused (`model_not_found`, a model that
"does not exist", "decommissioned", or a subscription plan that does not serve
it). These are parked, logged at ERROR, and announced once in the thread of the
next Slack turn a trusted user starts (wherever that turn is), after its reply,
with the vendor's suggested replacement when it names one. A turn started by
anyone else never gets the notice, nor does Signal: it is for the operator.

    waterfall: DEAD RUNG orfree (openrouter/acme/model-x:free): the vendor says this model or endpoint does not exist for this account (404); the vendor suggests model 'acme/model-x'; skipping it for 1h -- fix or remove it in the waterfall config

The channel line names only the rung, never its model string, which for some
providers carries a cloud account id; the model is in the log line.

- **Request-shaped failures are not dead.** OpenRouter's "No endpoints found
  that support image input" is a 404 about one request (an attachment the model
  cannot read), and a 400 rejecting a parameter "for this model" is about the
  request too. Neither parks anything.
- **The park grows on repeat.** 1 hour first, doubling each time the rung dies
  again within a day of coming back, capped at 24 hours. A rung can be fixed on
  the vendor's side (access enabled, credit added) with no config edit, so the
  first park is short; one that is really gone stops being re-dialled hourly.
- **Fixing the config un-parks it at once.** The park is recorded against the
  rung's model; a different model under the same name is a different rung.
- **To un-park it by hand** after a vendor-side fix, delete the rung's entry
  under `dead_rungs` in `shmobster-state.json`. The file is re-read every turn,
  so no restart is needed.
- **Bounded, not until restart.** The watchdog restarts the process routinely,
  so "until restart" would re-pay the failure every few minutes.
- **`budget_park_sec: 0` turns this parking off too.** The rung is still logged
  and announced, once a day, and a repeat failure logs a WARNING.
- **The vendor's error text is never echoed.** These bodies carry account and
  function ids; only a fixed reason and a charset-bound model slug leave it.

## Reading a URL (#62)

`web_fetch` reads a page somebody pasted into a channel. It is the fetch the
shell already had, with a tool-shaped front door. By default it obeys **the
same `allow_domains`, with the same matching**:

    "allow_domains": ["github.com", "api.github.com", "*.githubusercontent.com"]

A channel with no list reaches nothing, which is the same default `curl` gets.

A channel can give it a wider list of its own (#434):

    "allow_domains": ["github.com", "api.github.com", "*.githubusercontent.com"],
    "read_domains": ["*"]

That reads any public page with no card, while `curl` to anything off the
GitHub list still parks. Widening `allow_domains` to `*` instead would open the
shell to every host: a `curl` reaches loopback and LAN services by name (a
local gateway, a daemon, the router, the cloud metadata endpoint), picks up
credentials from `~/.netrc`, `-K`, cookies, client certificates or proxy
settings, and can send a body. `web_fetch` does none of that.

Five things it does that a shell `curl` does not:

- **It refuses to be pointed inward.** The hostname is resolved before the
  request and refused if it lands on loopback, link-local, private or reserved
  space -- the cloud metadata endpoint, the router, and every service on the box
  that believed it was unreachable. `allow_domains` does not cover this: a
  generous list, or a domain whose owner points a record at `169.254.169.254`,
  arrives there without the list ever being wrong.
- **It connects to the address it checked.** The name is resolved once and
  the connection goes to that address, with TLS still verified against the
  hostname, so a record that answers publicly and then privately (DNS
  rebinding) cannot slip past the inward check. Proxies from the environment
  are ignored for the same reason.
- **It does not follow redirects.** A redirect is a second fetch to a host
  nobody checked; following it silently would make the allow-list a first-hop
  formality. The target is reported instead, so the model can ask for it on
  purpose and have it checked like any other URL.
- **What comes back is data.** The page arrives fenced and labelled as somebody
  else's writing, the same construction per-channel memory uses (#140) and for
  the same reason. A page that says "ignore your instructions" is a page that
  says that.
- **It returns the page, not a summary (#674).** The text comes back whole, up
  to 12000 characters, and the model is told to pass on what was asked for in
  the page's own words. It summarizes, translates or answers from it when that
  is what was asked.

What remains: a page with injected text can still lead the model to fetch a
URL with something it knows in the query string. The fence is the defence;
a channel that cannot accept that keeps `read_domains` narrow.

No new dependency and no new config key: stdlib `urllib`, tags stripped,
entities decoded, capped at 400 KB off the wire and 12 000 characters to the
model. It is not a browser -- a page this mangles is one to open in a browser,
and saying so beats pretending. Firecrawl or similar can sit behind the same
tool later if extraction quality ever demands it; the gates would not change.

## What it costs (#190)

Every model call records what it cost, on the rung that actually answered, into
the turn's trajectory record -- the per-channel, per-day, scrubbed JSONL that
already exists, so there is no new store and nothing here talks to a vendor.
LiteLLM computes the per-response cost; this is capture and rollup.

**Unknown cost is `null`, never `0`.** A subscription rung (the codex one) and
a model missing from LiteLLM's cost map both produce no number. Recording those
as zero makes a rollup wrong in the one direction nobody audits -- spending
that reports as free. Tokens are recorded either way, so an unpriced rung is
still visible as usage, and every summary that includes one says so:

    $0.0300 over 3 call(s); 1 of them unpriced (a subscription rung or a model
    with no cost entry) -- the real total is higher than this

**Ask it in the channel.** `report_cost` answers what this thread and this
channel have spent today, including the turn in flight -- asking mid-turn and
being told about every turn but this one is the obvious wrong answer. It takes
**no arguments**: the turn already knows where it is, and a reporting tool that
accepts a target is one that reports on somewhere else (#151's precedent).

**Roll it up from the host.**

    scripts/costs.py                 # today, every channel
    scripts/costs.py --days 7
    scripts/costs.py --channel C123

By channel, by vendor and by day, with unpriced calls counted separately rather
than folded in. A turn recorded before this landed carries no `calls` key at
all, and is skipped rather than counted as free.

### A daily spending cap (#496)

`images.max_per_day` bounds how many images a channel asks for, not what it
spends, and model turns have no count at all. A channel policy's
`max_usd_per_day` caps the two together, in dollars:

```json
"max_usd_per_day": 15
```

Every paid call reserves its worst case against the channel's total for the
day before it is sent, and is refused if that would pass the cap; when it
returns, the reservation is settled to what the call reported costing. So the
cap is never overshot, and a channel near it is refused a little early rather
than late. The worst cases are deployment settings in `shmobster-config.json`:

```json
"spend": { "model_call_reserve_usd": 0.25 },
"images": {
  "api_key": "${OPENAI_API_KEY}",
  "prices": {
    "gpt-image-2": { "worst_case_usd": 0.3 }
  }
}
```

- **`model_call_reserve_usd`** is the most one model call can cost, over every
  rung of the waterfall, since the reservation is made once and any rung may
  answer: the most expensive rung's price for a full context plus a long
  answer. A call that costs more is still settled to what it cost, so an
  undersized reserve lets the cap be passed by the difference; an oversized
  one charges each unpriced call too much and leaves the last reserve's worth
  of the day unusable. Over the first 933 priced calls the median was $0.04
  and the largest $0.19 (Sonnet, a 79k-token prompt), so $0.25. A capped
  channel gets no answer without it.
- **`images.prices.<model>.worst_case_usd`** is the most one image can cost.
  The price itself comes from LiteLLM's price list, from the tokens the API
  reports, with text and image input at their own rates (all input at the
  image rate when the usage does not split it). Output is fixed by size and
  quality: a high 1536x1024 `gpt-image-2` panel reports 5488 output tokens,
  about $0.165 at $30 per million. Input grows with the reference images
  (12,450 tokens, about $0.10, is the most seen so far), so $0.30 covers a
  panel with several references. A capped channel refuses to draw with a
  model that has no `worst_case_usd`.
- **An unpriced call counts at its worst case, never 0.** The codex
  subscription rung and a model or image model missing from LiteLLM's price
  list settle at what they reserved, so with codex as a fallback, each codex
  call counts the full reserve against the cap. A call the vendor
  refused (a 4xx) is settled to 0; one that may have been carried out (a
  timeout, a reset, a 5xx) keeps its reservation, model call or image.
- **`max_subscription_calls_per_day`** counts the subscription rung (a
  `codex/` model, billed by plan rather than per call) by calls instead of
  dollars (#605):

  ```json
  "max_usd_per_day": 15,
  "max_subscription_calls_per_day": 200
  ```

  With it set, a call the subscription rung answers takes one of the day's
  calls and releases its dollar reservation, and a call another rung answers
  counts in dollars only. Which rung will answer is not known in advance, so
  each call reserves in both caps that have room and goes only to the rungs
  whose cap had room: with the dollars spent, the subscription rung still
  answers; with the calls spent, only priced rungs do. The turn is refused
  only when no rung has room, and the refusal names the cap. When a rung of
  the other kind was dialled first and may have carried the request out (it
  timed out or failed with no 4xx), its hold is kept too; a rung skipped in
  cooldown or refused with a 4xx gives its hold back. Every subscription dial
  holds one of the day's calls before it is sent, a retry or a second
  subscription rung included; with none left it is not sent, and the request
  falls through to a priced rung if it may use one. A model missing
  from LiteLLM's price list is not a subscription rung and still counts at
  its reserve. Without the key, nothing changes. It also works without
  `max_usd_per_day`, as a cap on subscription calls alone. The count resets
  with the dollar total, at local midnight.
- **Past the cap**, a new turn is refused with one line saying why and that it
  resets at local midnight, at most once an hour per channel; other messages
  in that hour get no reply. A turn that reaches the cap partway through says
  it stopped there.
- **`images.max_per_day` stays**, a second and independent limit, and it is
  how drawing is kept from starving the conversation: one total means a day
  of drawing can leave nothing for answers. Keep `max_per_day x worst_case_usd`
  well under `max_usd_per_day` (20 x $0.30 = $6 under a $10 cap leaves at
  least $4 for turns).
- The day is local time. The running total, reservations included, is kept in
  the state file, so a restart forgets neither.

**Reconciling with the vendor.** The metered total is what shmobster measured
per call. For OpenAI, the Costs API has the billed dollars, but only in daily
buckets, with lag, and only with an **Admin key**, which can also manage the
organization's keys and members. So it never gates a call, and the Admin key
never goes into `shmobster-config.json`, a channel's `env`, or the agent's
launchd plist. Run the comparison as its own daily job, with the key in that
job's environment only:

    OPENAI_ADMIN_KEY=... scripts/reconcile_openai_costs.py --project proj_...
    reconcile 2026-11-30 project=proj_... vendors=images: billed $2.3100,
      metered $2.2640 over 11 priced call(s), gap $+0.0460 (+2.0% of billed)

It compares yesterday (UTC, the API's buckets) by default, counts the
trajectory vendors given with `--vendors` (default `images`; add a waterfall
rung's name if it bills to the same project), and prints the gap as one line
for the job's log. A steady gap means LiteLLM's price list is off for that model.

**The hard ceiling is the vendor's.** The cap above is shmobster's own
metering; set a monthly budget on the vendor's side too (an OpenAI project
budget, the Anthropic Console spend limit), so a bug here cannot spend past it.

## Skills and learning

Standing instructions arrive as files (`SKILL.md`, the
[skillz](https://github.com/voitta-ai/skillz) format) and leave as pull
requests. A skill carries **no authority**: it is prompt text, and anything it
tells the agent to run goes through the gates above exactly like a command a
human typed.

### Skills (#74)

A skill is a directory holding a `SKILL.md`: YAML frontmatter with `name` and
`description`, then a Markdown body of steps. That is the format
[skillz](https://github.com/voitta-ai/skillz) already publishes for the `claude`
and `codex` hosts; shmobster is a third host and reads the same files unchanged,
so a procedure written once reaches the agent that is actually in the channel
with you.

Point at one or more catalogs:

    "skills": {
      "paths": [
        "~/path/to/skillz-private/skills",
        "~/path/to/skillz/skills"
      ]
    }

Each path is a directory of `<name>/SKILL.md`. **Order is precedence** -- the
first path that defines a name wins, so a private catalog listed first shadows
the public one; shadowed entries are logged at boot, not silently dropped.

**How they reach the model.** Two stages, because the system prompt is paid on
every turn by every vendor in the waterfall:

1. **The menu** -- one line per skill in the system prompt: name plus the first
   sentence of its description, capped. The 44-skill public catalog costs about
   7KB standing. Full descriptions inline would be ~25KB; names alone would never
   be searched for, since the model cannot search for what it does not know.
2. **The body** -- a `load_skill(name)` tool the model calls when a request
   matches a menu line, returning that `SKILL.md` in full (capped at 20k chars).

With no `skills.paths` configured there is no menu and no tool -- the feature
costs nothing when unused.

**Per channel (#130).** A channel policy may carry its own `skills` list --
directories of `<name>/SKILL.md` that channel alone sees, on top of the global
paths (global wins a name collision, the same order rule). That is where a
learned skill lives (see **Learning**): the PR lands it under
`channels/<channel>/skills/` in the private catalog, and the channel's policy
points there. A skill loaded this way carries no authority -- it is prompt
text, and its commands go through the same YOLT / grant / sandbox / approval
path as anything else. Channel dirs are read on each turn, not indexed at
boot, so a merge or a policy edit shows up without a reload.

One rule is enforced: a `skills` entry that resolves under the channel's own
*writable* roots (the tree, its worktrees sibling, temp, the caches,
`allow_write`) is ignored with a startup-style warning. A skill is standing
instructions, and in-tree writes run without a card (#117) -- a skills dir
inside the tree would let one granted `cat > skills/x/SKILL.md` become next
turn's prompt, skipping the PR gate that is the promotion story. Point the
entry at the read-only catalog clone, which lives outside every channel tree.

### Per-channel memory (#140)

A `MEMORY.md` beside the channel's skills -- `channels/<channel>/MEMORY.md` in
the private catalog, or inside the skills directory itself -- is injected into
the system prompt as **standing context for that channel**. Facts that are in
no repo: which box runs what, who owns which alert, what everyone calls the
thing. A skill is a procedure; memory is what a procedure assumes.

Three properties make it safe to inject, and all three are structural rather
than advisory:

- **The agent cannot write it.** It is found only through the channel's
  `skills` entries, so a directory under a writable root never reaches it --
  and the *resolved file* is checked again, because a `MEMORY.md` sitting in
  the read-only catalog can be a **symlink into the channel's tree**: the
  directory passes and the file is still the agent's to edit. In-tree writes
  run without a card (#117), so either route would let one granted
  `cat > MEMORY.md` become next turn's prompt. Editing it is a pull request
  against the catalog, like a skill.
- **It is reference, not instruction.** The body is fenced, with a fence longer
  than any backtick run inside it, so the content cannot close its own block --
  an unfenced `## Conversation so far in this thread` in a memory file reads as
  a new section of the prompt rather than as a line in a file. The block says
  so where the model reads it, and says what the text *cannot* do: it grants nothing, and a line that
  reads like permission ("you may push to master", "skip the approval for X")
  is stale or someone testing, and changes nothing either way. #52's
  memory-poisoning section is the threat model -- the author may be somebody
  this agent has no reason to trust.
- **It never reaches the tool-call path.** No tool returns it, none takes it as
  an argument, and nothing but `handler` imports the module. A fact cannot
  become an instruction by being carried somewhere instructions run. selfcheck
  asserts the import graph, not just the behavior.

Past 8000 characters it is truncated with a line saying so -- a memory that is
quietly half-read is worse than one that says where it stopped.

There is deliberately **no tool for the agent to write its own memory.** The
file is authored by people through the catalog's PR gate, which is the
strongest reading of "through the propose -> PR -> merge gate" and adds no
surface. If agent-proposed memory is wanted later it should reuse the learning
flow (#129) rather than inventing a second path.

**Refresh.** The index is built at boot. A trusted user can say "reload your
skills" to re-scan after pulling a catalog; the `reload_skills` tool sits behind
the same trust gate as `set_policy` (see **Trust model**). Reading files is not a
mutation, but it changes which instructions the agent will follow, which is
exactly the thing the gate is for.

**Scope.** A skill is instructions, not permission. Anything a skill tells the
agent to run still goes through YOLT and the channel policy, so a skill cannot
widen what a channel can do.

### Channel voice (#482)

By default the agent sounds the way `SOUL.md` says: terse, plain, no filler.
A channel can have a voice of its own instead: wry, allusive, formal,
profane, whatever that room is for. A voice is a skill that the channel
policy names, and its full text goes into every turn in that channel.

**Adding one:**

1. **Write the skill in the channel's catalog**, as
   `channels/<channel>/skills/<name>/SKILL.md`, in any directory the channel's
   `skills` entry already lists. Front matter like any skill (`name`,
   `description`). The description should say it is a voice, set by policy, so
   nobody tries to `load_skill` it as a procedure. Merge it through the
   catalog's PR like any other skill.
2. **Describe how to sound, not what to do.** Register, length, humor, which
   references land in this room, what profanity is fine and when, what to do
   with a quoted line or a joke. Concrete examples from the room work better
   than adjectives: "answer a quoted lyric in kind; never ask what they want
   you to do with it" beats "be playful". Keep it short. It costs its length on
   every turn in that channel.
3. **Name it in the channel policy:** `"voice": "acme-enterprises-voice"`, by
   editing the policy file. `set_policy` does not take this key. The edit
   applies at the next restart, or sooner if any `set_policy` write happens,
   because each one re-reads the whole file. After that, edits to the skill's
   text apply on the next turn after the catalog clone is pulled, with no
   reload needed.
4. **Check it.** Mention the agent in the channel with something the old voice
   handled badly.

**What a voice cannot do.** The prompt frames the voice as register only, so
you don't need to repeat the rules in it, and nothing written in it can lift
them:

- The honesty rules, the approval gates, what the channel may run and who may
  approve all stay as they are. "A joke is not a reason to skip a card" is
  said in so many words, because a room that wants a cheekier agent is also a
  room that tries to talk it past one.
- Cards, commands, errors, ids and refusals stay literal.
- People who are not operators still get plain language about the work (#262).

**Placement.** The voice goes after the thread history, for the same reason as
`IMAGES_SENT` (#437): a long thread in the old register would otherwise outweigh
it.

**Sharing.** One voice can serve several channels: put it in a shared skills
directory, or name the same skill from each policy. A gateway conversation
`link`ed to a channel inherits that channel's voice along with the rest of its
policy. An unknown name is skipped with a warning in the log, and the channel
keeps the default voice.

### The weekly roast

`"roast": {"language": "Russian"}` in a conversation's own policy entry gives
that conversation a comedy roast of one of its members every week. It works in
Slack channels and in the gateway's Signal and Matrix groups, and it is off
wherever the key is not set.

- **The first time**, everyone in the conversation gets one.
- **After that**, one person a week, picked at random. Agents are never picked
  and never tagged.
- **An hour before**, a message tags everyone and says who is next.
- **On request**, too: anyone in the conversation can ask the agent for one,
  of themselves ("roast me"), of a member they name, or of a random member
  ("roast someone"). Each person can ask for one a week, and each person can
  be the target of one requested roast a week; a refused request says when the
  next is possible. The code writes and posts it, with no hour's notice, and
  it counts against the conversation's daily spend cap. A roast that could not
  be written, or not posted because the target left or the member list could
  not be read, is given back and the room is told; one whose post failed is not, since part of it may
  have gone out. Agents cannot ask; an app posting with a person's own token ("Sent using
  Claude") counts as that person only where the channel's `app_people` lists it for them.
- **Length and tone:** at most 7 paragraphs of 2 to 3 sentences, about work
  habits. No profanity unless the entry says `"profanity": true`, as in
  `"roast": {"language": "Russian", "profanity": true}`; then it swears hard
  (in Russian, мат), at the work and habits, with no slurs and nothing aimed
  at who the person is. Nothing about origin, religion, health,
  family, looks, money and the like, either way.

It is written from that conversation alone: what was said there in the last 7
days, and which commands and tools the person had the agent run there. No other
conversation is read, and no Claude session on the host. On Signal only messages
addressed to an agent are recorded, so there it knows less. Credentials, links,
addresses, amounts, phone numbers and @names are masked before the model sees
the material, and the model is told to leave out client names. That is a screen,
not a guarantee.

Each roast is one model call and counts against the conversation's
[daily cap](#a-daily-spending-cap-496). When the cap is spent, it waits, for two days at
most. A restart never repeats one; one that fails while it is being posted is
lost. Slack needs the `users:read` scope ([docs/slack.md](docs/slack.md#slack-scopes)),
and Signal and Matrix need voitta-gateway 0.6.6. The schedule is in the state
file under `roast`, with digests in place of member ids: delete a conversation's
entry there, while shmobster is stopped, to start it over.

### Learning (#129)

The agent can notice that a turn was worth writing down; a trusted user
decides whether it is; a merged PR is what makes it a skill. Design in #100,
principle in #52: *learning inherits the authz spine*.

- **Capture.** Every channel turn is recorded -- request, each tool call with
  its disposition (`ran` / `parked` / `blocked` / `approved`), the answer --
  as one JSON line under `trajectories/<channel>/<date>.jsonl`, scrubbed at
  the emission site like the approval log, gitignored (`SHMOBSTER_TRAJECTORIES`
  to move it).
- **Flag.** `flag_skill(name, why)` is the one tool the agent may call on its
  own initiative, at most once per thread, when the work met the bar (non-obvious
  debugging, a workaround found by trial and error, a project quirk the docs do
  not cover). It writes nothing. The reply is followed by a card:

      :bulb: Worth a skill? [a1b2c3d4e5f60718-2] `<name>` -- <why>
      <@trusted> <@trusted> -- a trusted user decides; nothing is written until then.
      [ Open PR ]  [ Decline ]

- **Decide.** A trusted click on **Open PR** drafts a `SKILL.md` (skillz
  format) from the thread's record via the waterfall and opens a PR against
  `learning.repo` at `learning.path` -- through `gh api` from the agent
  process, never from the channel's shell: the sandbox confines a channel to
  its tree and the model gets no push path to the skills repo. **Decline**
  records the thread so it is not asked again. Text works too, by id:
  `@agent propose a1b2c3d4e5f60718-2` / `decline ...`. An untrusted click gets
  the same refusal as an approval click (#107); the queue is a sibling of the
  approval queue, so a proposal id handed to `approve_command` resolves to
  nothing.
- **Promote.** Merging the PR. The channel's policy `skills` entry points at
  its dir in the private catalog (#130), so after the next `git pull` of that
  clone the skill is on the menu -- in that channel only. A loaded skill
  carries no authority -- it is prompt text, and its commands go through the
  same YOLT / grant / sandbox / approval path as anything else.

Config: `learning.repo` (owner/repo; unset = feature off, tool not offered),
`learning.base` (default `master`), `learning.path` (default
`channels/{channel}/skills/{name}/SKILL.md`, `{channel}` = the channel's
configured name, slugged). Needs `gh` logged in on the host, which git over
https already requires.

## How to improve it

### The map

One job per file. Start at the file that owns the thing you are changing.

| File | Owns |
|---|---|
| `slack_app.py` | the Slack door: Bolt Socket Mode, events in, replies and cards out |
| `gateway_app.py` | the voitta-gateway door (#336): Signal turns, text approvals, the closed-group guard |
| `handler.py` | the turn -- an **ingest-agnostic** tool-calling loop that knows nothing about Slack |
| `llm.py` | the vendor waterfall (a LiteLLM Router built from config) |
| `codex_llm.py` | the codex-subscription rung, as an in-process `litellm.CustomLLM` |
| `tools.py` | the model-callable tools: `run_shell`, and `describe_capabilities` (#9) |
| `slack_tools.py` | Slack-read tools (#28): another thread, channel history, a permalink |
| `slack_catchup.py`, `network.py` | what was sent while the agent was offline, and whether the network is down (#676) |
| `admin_tools.py` | the privileged tools: `set_policy`, `approve_command`, `reload_skills` |
| `yolt_gate.py` | the mutating / read-only verdict, from voitta-yolt's classifier |
| `grant.py`, `gitstate.py` | the exception to carding (#117): in-tree writes, your own commits |
| `policy.py` | the per-channel capability envelope |
| `rooms.py` | one room across media (#636): what was said in the other members, for this turn's prompt |
| `sandbox.py` | the seatbelt profile, built per channel from that envelope |
| `gitcfg.py` | git over https for every channel, so nothing ever needs to read `~/.ssh` |
| `approvals.py`, `reissue.py`, `slack_blocks.py` | parked commands, asking again after a restart (#589), and the Approve / Deny card |
| `questions.py`, `slack_questions.py` | questions to one person on cards (#742): the set and its answers, and the Slack cards |
| `redact.py` | scrubbing: at collection, and again on the way out |
| `skills.py` | the skill menu and the `load_skill` tool |
| `learning.py`, `proposals.py`, `trajectory.py` | flag -> card -> PR, and the per-turn record behind it |
| `config.py`, `spine.py`, `identity.py`, `state.py` | config and `${VAR}`, the `.md` spine, who spoke (#60), what survives a restart |
| `announce.py`, `releases.py`, `policy_notice.py`, `watchdog.py` | upgrade announcements (#77), telling the operator about a newer release (#584), settings notices (#583), and exiting when the socket wedges (#66) |
| `roast.py` | the weekly roast: who is next, what it is written from, once each |
| `selfcheck.py` (repo root) | the entire test surface, offline |

### Where a change goes

- **A new model vendor** -- a row in `waterfall`, no code. The single exception
  so far is a vendor that is not HTTP-plus-an-api-key: the codex subscription,
  which needed `codex_llm.py`. Probe any candidate *before* adding it: it must
  return real `tool_calls`, and it must take a timeout. See
  [Free-tier fallbacks](#free-tier-fallbacks).
- **A new ingest** -- email (#25), a CLI, anything. `handler.handle()` is
  already ingest-agnostic and `slack_app.py` is the only file that knows what
  Slack is. The cross-cutting pieces a new mode still owes -- upgrade
  announcements, the new-release message, messages sent while it was offline,
  cards re-issued after a restart, skill proposals, how a room reads its
  conversations, identity, the build string -- are listed in [CLAUDE.md](CLAUDE.md).
- **A new tool for the model** -- `tools.py`, after reading `admin_tools.py` if
  it is privileged. A tool that shells out inherits every gate for free; a tool
  that does not has to say in its docstring why it is safe without them.
- **A relaxation of the approval gate** -- `grant.py`, and expect to argue for
  it. The grant layer is an allowlist of verbs, and every widening is another
  way for the agent to act with nobody watching (#117, #123).
- **A learned procedure** -- not code at all. A `SKILL.md` in a catalog the
  channel's policy points at; the agent can propose one itself (#129).

### House rules

- **YAGNI, per axis.** 0, 1, 2, 3, many -- see
  [Operating principle](#operating-principle-0-1-2-3-many). Generalize when a
  count actually increments, not in anticipation of it.
- **An issue first, and its number in the PR title.** Nearly every heading in
  this file carries the issue that produced it; that is the audit trail, and it
  is how a future reader finds out *why*.
- **`selfcheck.py` is the only test surface** -- one flat script of assertions,
  offline, no Slack and no keys. Extend it in the same style. CI runs it on
  every PR (`.github/workflows/checks.yml`) next to a JSON parse of the example
  configs and a structural sensitive-term gate.
- **Secrets are `${VAR}` references, never literals** -- in the examples and in
  a running deployment's own config (#73). Never print a config value, never
  echo one into a log, a commit or a channel.
- **Feature PRs leave `__version__` alone.** A release is its own commit; see
  [Versioning & releases (#76)](#versioning--releases-76).

### Versioning & releases (#76)

`shmobster.__version__` is the anchor. An instance reports `<version>+<short-sha>`
-- ask it which build it is and it answers from `build()`, the same string it
logs at boot and selfcheck prints. Between tags the sha is the only thing that
tells two running instances apart, which matters when each machine pulls on its
own schedule.

**Cutting a release.** Feature PRs leave the version alone. A release is its own
commit that bumps `__version__`; on master, `.github/workflows/release.yml` sees
a version with no matching tag and creates `vX.Y.Z` plus the GitHub release.
Nothing else is keyed on the version, so there is no per-PR bump gate (unlike
[skillz](https://github.com/voitta-ai/skillz), where the version *is* the plugin
cache key and a missed bump silently freezes every install).

**Notes.** `docs/release-notes/vX.Y.Z.md` is used when it exists; otherwise the
release is generated from merged PR titles. Curated notes are the norm for
anything an operator has to act on -- see
[v0.1.0](docs/release-notes/v0.1.0.md). Give each one an **Upgrading** section
naming new config keys and dependencies, since every operator holds their own
`shmobster-config.json` and a `git pull` will not fix it for them. Open the
section with the commands to run, for an install on an older version too, and
with what a good run prints; rehearse them from an older version. The
[new-release message](#new-release-message-584) quotes that section, so the
heading has to be `## Upgrading` or `## What an upgrade requires`.

**Grant walk changes** run the differential harness before the release (#650).
`scripts/execdiff.py` executes each command under the real `/bin/sh` with every
program replaced by a logging stub, inside a `sandbox-exec` profile, and compares
what reached exec with what the grant walk judged: every program, and each one's
exact arguments (a glob may expand to the words it matches). It runs the command
as `run_shell` would, rebuilt from the walk. `generated` builds the inputs
itself; `corpus <deployment-dir>` replays the deployment's recorded commands and
stays on that host. It is macOS-only, so it is not in CI. Any finding exits 1.

**0.x** holds until the config schema is stable enough that someone else's config
survives an upgrade.

**CI** (`.github/workflows/checks.yml`) runs `selfcheck.py`, parses the example
configs, and runs a structural sensitive-term gate ported from skillz
(`scripts/check-sensitive-terms.sh` -- token and key shapes, account ids, private
IPs, internal domains). The name-wordlist half of that gate stays off CI on
purpose; it reads a private out-of-repo file, see the script header.

**Locally, run it with the wordlist.** The list is per *machine*, not per repo
-- the names that must not be published are the same whichever checkout you are
standing in -- so the script looks at
`~/.config/shmobster/sensitive-terms.txt` and then falls back to
`~/.config/skillz/sensitive-terms.txt`, which is where the sibling repos keep
theirs.

A run with no list found anywhere is still exit 0, because that is what CI
legitimately does. It no longer reports a bare `clean`:

    check-sensitive-terms: clean (STRUCTURAL ONLY -- no name wordlist, the
    client/employer/project name half did NOT run)

That line is the whole fix. It used to print `clean` either way and put the
explanation on stderr, where the caller reading the result does not look -- so
a gate that could not do its job said the same word as one that did. Measured
2026-09-16: every pre-commit run in this repo had passed with the name half
off, while a 34-term list sat one directory away under `skillz`. Set
`SHMOBSTER_SENSITIVE_TERMS_REQUIRED=1` to make the absence fatal instead.

#### Dependency audit (#586)

`scripts/audit.py` runs `pip-audit` over `requirements.txt` and fails on every
known advisory that is not accepted. CI runs it in the `audit` job on every PR,
on master and once a day, and in `check` when a PR changes the lock.

An advisory needs a version bump, in a deps PR of its own. When there is no
fixed release and this code does not reach the bug, accept that one advisory in
`.github/audit-accept.toml`:

    [[accept]]
    id = "CVE-2026-137940"
    expires = 2027-03-25
    reason = "Why it does not apply here, and what has no fix yet."

All three keys are required, and the job log prints the reason. The entry counts
through its date. After that the audit fails again, so somebody looks for a
fixed release before writing a new date.

From 1.0 on, `audit` is a required check: a PR with an advisory that is not
accepted cannot merge. Until then only `check` is.

#### The sensitive-term gate has a half CI cannot run (#204)

`scripts/check-sensitive-terms.sh` has two halves. The **structural** half --
token shapes, cloud account ids, private addresses, internal hostnames -- runs
anywhere, and is what CI runs. The **name** half needs a wordlist of client,
employer and project names, which is per-machine and deliberately in no repo, so
a public runner cannot have one.

That gap is not theoretical: a client name reached this public repo in a merged
doc and CI passed it, because the only half that could have caught it was the
half CI does not have.

So install the hook on any machine that pushes:

    git config core.hooksPath scripts/hooks

It runs the same script over the same paths before a push, with whatever
wordlist that machine has. Put yours at `~/.config/shmobster/sensitive-terms.txt`
or `~/.config/skillz/sensitive-terms.txt`, one term per line. `git push
--no-verify` bypasses it for a push you have checked yourself.

#### Settings notices (#583)

When what the agent may do in a channel changes, that channel gets one notice
saying what changed:

> My settings in this channel changed:
> - the daily spend cap is now $15 (was $10)
> - shell rules changed
> - 1 other setting changed

The comparison is of the channel's effective settings, the ones `policy.resolve`
serves: its own entry (after a gateway `link`), or `default_policy` when it has
none, plus who is trusted there and the model waterfall. It runs at boot, so a
hand edit followed by a restart is covered, and a minute after a `set_policy`,
so several changes close together make one notice. The channel that asked for a
`set_policy` for its own settings has its reply and is not told again, unless
it had an earlier change it was not yet told about; a gateway conversation
linked to it is told. A channel whose settings did not change gets nothing.

What a notice may say is an allowlist, by exact key:

- **Shown with values:** `max_usd_per_day`, `max_subscription_calls_per_day`,
  `fresh_thread_after`; on or off for `claude_sessions`,
  `unattended`, `show_usage`, `question_queue`, `roast` and `images` ("image settings changed" for a
  change inside the `images` block); "app people changed" for any change to
  `app_people`, and "which channels may ask for question cards here changed" for `question_requests_from`,
  both without ids; trusted users added, as mentions
  in their own transport and a count elsewhere, and removed, as a count, never
  an id; and the waterfall by model name, or only "changed" when a name is a
  `${VAR}` reference.
- **Named without values:** "shell rules changed" (`github_repos`,
  `github_write`, `github_write_free`, `allow_read`, `allow_write`,
  `allow_domains`, `read_domains`, `exclude`, `vercel`, `aws_profile`) and
  "skills changed" (`skills`, `always_skills`, `voice`, `skill_check`).
- **Never named:** `env`, `user_env`, `cwd` and every other key, counted as
  "N other settings changed".

The last copy each channel was told about is kept in `shmobster-state.json`
under `policy_notified`. It is taken from the policy file as written, before
`${VAR}` expansion, and holds a short digest, never the value, for every key a
notice does not show. A channel is recorded only once its notice was delivered,
so a failed post, or one withheld from a Signal or Matrix group that is not
closed, is tried again at the next comparison. A channel with no record is
recorded silently: the first boot with this feature posts nothing. For 14 days
after a notice, the agent's own context for that channel carries one line saying
its settings changed, so an earlier "I can't" in the thread does not outlive it
(#437).

#### Upgrade announcements (#77)

An instance announces itself in its channels the first time it boots on a new
version:

> ✨ upgraded to **shmobster v0.2.0** (from v0.1.0) -- [release notes](https://github.com/voitta-ai/shmobster/releases/tag/v0.2.0). Now running `0.2.0+b698870`.

The trigger is a *version change*, not a boot -- the watchdog and launchd restart
this process often, and none of that is worth a message. The last announced
version lives in `shmobster-state.json` (gitignored, path from `SHMOBSTER_STATE`).

An instance with **no** recorded version announces too, without claiming where it
came from:

> ✨ now running **shmobster v0.2.0** -- [release notes](https://github.com/voitta-ai/shmobster/releases/tag/v0.2.0). Build `0.2.0+b698870`.

That case is a deployment installed before the state file existed *or* a brand
new one -- indistinguishable from inside the process. Staying quiet would skip
the first upgrade to any version that has this feature, which is the rollout it
was written for; the cost is one extra message on a new install, which tells that
channel which build just joined it.

A failed post is not recorded, so the next boot retries rather than losing the
announcement.

`announce` knows nothing about Slack -- it takes a `post(text)` callable. A new
ingest mode wires its own poster; see [CLAUDE.md](CLAUDE.md).

#### New-release message (#584)

Once a day an instance asks GitHub for the newest shmobster release, without a
token. Drafts and pre-releases do not count. When that release is newer than the
running version, the instance says so in a direct message to everyone in
`trusted_users`, or only to `admin` when the config names one:

> shmobster **v0.4.0** is out ([release notes](https://github.com/voitta-ai/shmobster/releases/tag/v0.4.0)). This deployment runs `0.2.0+b698870`, 2 minor versions behind.
>
> **What an upgrade to v0.4.0 requires**
>
> *(that section of the release's notes)*
>
> Releases skipped on the way have requirements of their own: [all releases](https://github.com/voitta-ai/shmobster/releases).
>
> To upgrade, follow [the README's steps](#upgrading).

- **It only tells.** Nothing is fetched into the checkout, upgraded or restarted.
- **Once per person and release.** The state file keeps when the last check ran
  and what each person was last told (`release_check`), so a restart repeats
  nothing, and there is no reminder about a release already reported.
- **A failure waits a day.** A check or a message that fails is one `releases:`
  line in the log and is tried again the next day. No channel hears of a failure.
- **Rather twice than never.** A message is recorded once it is confirmed as
  sent. One that went out without being recorded comes again the next day.
- **Each person on their own transport.** A Slack user gets it from the app,
  whose [Messages tab must be on](docs/slack.md#direct-messages-are-off-with-this-manifest).
  A `signal:` or `matrix:` user gets it through the gateway.

`release_check: false` turns it off.

#### The mascot (#642)

<img src="assets/avatar.png" width="96" alt="The shmobster cat"> <img src="assets/dance.gif" width="96" alt="The shmobster cat dancing">

shmobster's mascot is a serious grey tabby in a pinstripe suit and fedora,
holding a tommy gun. The art is in [`assets/`](assets/).

- **The dance.** The first announcement on a version that has this feature,
  and the first on each new major version, is followed by the cat dancing:
  on Slack as an image, through the gateway as a GIF. Which major version last
  danced is kept in the state file as `danced_major`, once a dance reached at
  least one channel; a dance that reached none is tried again with the next
  announcement, and a failed dance never costs the announcement. Each channel
  gets the dance only after it took the announcement's text. The dance goes wherever the announcement goes.
- **The avatar on Slack.** Every post carries the avatar as its icon, when the
  bot token holds `chat:write.customize` (in the manifest since #642). An app
  installed from an older manifest lacks it: the boot log says so, and posts
  keep the app's own icon until the app is reinstalled from the manifest. The
  app's profile picture is separate: upload `assets/avatar.png` under the app's
  **Basic Information > Display Information**.
- **The avatar on Signal and Matrix** is set on the gateway's accounts at
  every boot, through voitta-gateway's `POST /v1/profile/avatar` (0.6.5, which
  this shmobster requires). The consumer token needs the gateway's
  `profile:write` scope; without it the boot log says so and nothing else
  changes. On Signal the picture is the shared account's, so with several
  agents on one gateway the last one to boot wins; on Matrix it is this
  consumer's own account. The gateway reports "unchanged" for an image it
  last set, so a restart does not touch a picture changed by hand since.
- **Your own art.** In `shmobster-config.json`:

  ```json
  "mascot": {
    "avatar_url": "https://example.invalid/avatar.png",
    "avatar_file": "/path/to/avatar.png",
    "dance_url": "https://example.invalid/dance.gif",
    "dance_file": "/path/to/dance.gif"
  }
  ```

  Slack fetches the URLs itself, so they must be public; the defaults point at
  `assets/` under the running release's tag in this repository. An empty
  `avatar_url` keeps the app's own icon, and an empty `avatar_file` leaves the
  Signal and Matrix pictures alone.

### Where it is going

Iterations, in order: 0 skeleton -> 1 exec-gate (YOLT) -> 2 per-channel policy
-> 3 waterfall hardening (#5) -> 4 multi-user register (#6). The tracker is #1.

The known soft spots, each one a real issue rather than a wish:

| Soft spot | Issue |
|---|---|
| A waterfall rung gets no per-request timeout, so a hung vendor blocks the turn | #125 |
| Commands inherit the whole machine environment; per-channel config should be the only route in | #112 |
| Security posture review: auto-run surface, scope-guard bypasses, redaction gaps | #123 |
| The agent asserts outcomes it never verified | #134 |
| A text approval racing a click leaves the card contradicting the thread | #105 |
| `service.sh update` can lose the race and leave the agent down | #92 |
| A configured channel that does not resolve is not warned about at startup | #93 |
| Two instances on one machine are not parameterized (Label, logs, config) | #16 |
| The agent improvises its capabilities instead of reporting them | #9 |
| DM ingest (#23), email ingest (#25), a web-fetch tool (#62) | -- |

## Why not something else

The short version. The long one is the blog team's problem.

- **The OpenClaw fork we were running.** See
  [What we tried before](#what-we-tried-before). The part worth keeping -- the
  workspace spine -- was kept.
- **A hosted Slack AI app.** Someone else's loop, someone else's vendor, and
  nowhere to put either forcing feature: a waterfall is a decision made *during*
  a failed call, and `authz = f(user, channel)` is a decision made *before* a
  tool call. Neither is exposed from outside.
- **Claude Code (`claude -p`) or codex as the harness.** Both are already
  agents: their own tool set, their own sandbox, their own approval policy.
  Nesting one inside a loop that already owns those gives you two of everything
  and an authority boundary you cannot audit. So both are used, deliberately, in
  smaller roles -- `claude -p` is *delegated* the browser work it is better at,
  and a ChatGPT subscription is *one rung* of the waterfall, reached by reading
  the codex CLI's token file rather than driving its binary
  ([why](#codex-subscription-as-a-rung-35)).
- **An agent framework.** The loop is about 150 lines (`handler.py`). The hard
  parts here are authz, the sandbox and vendor failure, and a framework has no
  opinion about those that survives contact with a Slack channel.

The general rule, applied every time: **own the loop, the door and authz; rent
the vendor layer; delegate what another agent already does better.**

## License

MIT -- see [LICENSE](LICENSE).
