# Slack

How to create the Slack app shmobster connects as, and which scopes it needs. Slack is the
direct ingest: shmobster talks to it over Socket Mode itself, with no gateway in between.
Back to the [README](../README.md); for the media that go through voitta-gateway, see
[Signal](signal.md) and [Matrix](matrix.md).

## Contents

- [Create the Slack app](#create-the-slack-app)
- [Slack scopes](#slack-scopes)
  - [What a live app actually holds](#what-a-live-app-actually-holds)
  - [Attachments (#68)](#attachments-68)

## Create the Slack app

Shmobster connects over Socket Mode, so it needs its own Slack app (a bot token
and an app-level token). A workspace can host more than one -- e.g. a
`Shmobster Dev` app for testing next to a live one -- so give each a distinct
name and, ideally, a dedicated test channel to avoid cross-talk.

1. Edit [`deploy/slack-app-manifest.yaml`](../deploy/slack-app-manifest.yaml): set `display_information.name` and
   `features.bot_user.display_name` to the name you want (e.g. `Shmobster Dev`).
2. https://api.slack.com/apps -> **Create New App** -> **From a manifest** ->
   pick the workspace -> paste [the manifest](../deploy/slack-app-manifest.yaml) -> **Create**.
   Pick the workspace **before** pasting: the dialog has been seen to reset a
   manifest pasted first. If it still rejects or drops the YAML, switch the
   dialog to JSON and paste the manifest as JSON on a single line.
   On Slack's free plan a workspace holds at most 10 apps and integrations. At
   the limit, creating or installing this one fails until another is removed
   (workspace settings -> **Manage apps**).
3. **OAuth & Permissions** -> **Install to Workspace** -> Allow. Copy the
   **Bot User OAuth Token** (`xoxb-...`) into `slack.bot_token`. If the
   button is hard to find, the same page is
   `https://api.slack.com/apps/<app id>/install-on-team`, with the app id
   (`A...`) from **Basic Information**.
4. **Basic Information** -> **App-Level Tokens** -> **Generate Token and Scopes**
   -> add scope `connections:write` -> **Generate**. Copy the token
   (`xapp-...`) into `slack.app_token`. Ignore the **Verification Token** and
   **Signing Secret** on the same page: Socket Mode uses neither, and the
   config has no place for them.
5. In Slack, invite the bot: `/invite @<app name>` in **each** channel it
   should answer in. Nothing adds it for you, and until it is a member a
   mention there does nothing.
6. Get the channel ID: right-click the channel -> **Copy link** and take the
   `C...` segment. Optionally put `{ "name": "...", "id": "C..." }` into
   `slack.channels` (log labels; announcement fallback).
7. Run it ([Config & run](../README.md#config--run) in the README) and mention `@<app name>` in that channel.

> One app = one running process, and nothing else may connect with its app-level
> token. Slack spreads an app's events across *all* of that app's open Socket
> Mode connections, and each event goes to only one of them. A second consumer
> -- a dev instance, or another tool reusing the `xapp-` token, such as an
> approval-button listener -- takes its share of the mentions. If it ignores
> them, they vanish: no `:eyes:`, nothing in `agent.log`, and a watchdog that
> stays green, because this process's own connection is healthy. Use a
> *separate* app for dev vs. the live bot, and give every other tool that needs
> Socket Mode its own app.
>
> Symptom: identical mentions, some answered and some silently not, with the
> same watchdog `session=` across both. To check, hash-compare (never print) the
> `xapp-` value of every env var that other tools' configs name against
> `slack.app_token`, and look for other long-running Socket Mode jobs
> (`launchctl list`). An incoming webhook cannot be the cause: it only posts.

> The manifest includes `reactions:write` (for the `:eyes:` "on it" ack and the end-of-turn mark). Apps
> created from the manifest get it automatically; an app that predates the scope
> must **reinstall** to grant it (OAuth & Permissions -> add the scope ->
> Reinstall to Workspace) -- until then the reaction just no-ops.

## Slack scopes

Every bot scope the loop actually uses, all granted by
[the manifest](../deploy/slack-app-manifest.yaml):

| Scope | Buys |
|---|---|
| `app_mentions:read` | receive the `app_mention` events the agent answers |
| `chat:write` | post replies, rewrite approval-button messages, and write to a person's DM (#584; the app's Messages tab must be on, and `im:write` is not needed) |
| `channels:history` | read thread / channel context in public channels |
| `groups:history` | the same, in private channels, and what was sent there while the agent was offline ([#676](../README.md#an-always-on-machine-or-a-laptop-676)) |
| `im:history`, `mpim:history` | both, in DMs and group DMs |
| `message.im` event | receive direct messages, which are answered without a mention (#23); **not** in the manifest, see [Direct messages are off](#direct-messages-are-off-with-this-manifest) |
| `reactions:write` | the `:eyes:` "on it" ack, and the end-of-turn mark that replaces it (#475) |
| `files:read` | download image and text attachments on a mention (#68) |
| `channels:read`, `groups:read` | list the public and private channels the bot is a member of (`users.conversations`), which is where the upgrade announcement goes, and what the agent reads after it was offline (#676); and read whether a channel is private before serving it (`conversations.info`, #524) |
| `mpim:read` | the same privacy read for a group DM; without it a group DM is refused |

### Channel messages arrive, and only mentions are answered

The manifest subscribes `message.groups` (from v0.134.0), so Slack sends the app
every message in the private channels it is in. The agent uses them for one
thing: when a question it copied into its summit is edited or deleted, the copies
follow (#781). A message is still answered only when it mentions the agent. An
`@here` or `@channel` is a turn too only with `"broadcast_turns": true` under
`slack` in the config (#260); it is off by default.

An app made from an older manifest gets the event by adding `message.groups` under
**Event Subscriptions > Subscribe to bot events** and saving. If Slack asks to
reinstall, the tokens stay the same.

### Direct messages are off with this manifest

The manifest grants `im:history`, but it does not turn direct messages on. The
app's **Messages tab is read-only**, and the app does not
subscribe to `message.im`. Three things follow:

- The agent can write to a person there. That is how a trusted user hears about
  a new release (#584).
- Nobody can write to the bot's DM. Slack shows no message box, and an app that
  posts there with a person's token gets `restricted_action_read_only_channel`.
  An agent using a Slack connector hits the same error.
- The bot never hears a DM, so the "answered without a mention" behaviour in the
  table above does not apply.

**An app created before #584 has the Messages tab off**, because its manifest had
no `app_home` section, and then the agent cannot write there either: the log says
`releases: could not tell ...: messages_tab_disabled`. Turn it on at
api.slack.com/apps -> the app -> **App Home** -> **Show Tabs** -> **Messages
Tab**, and leave **Allow users to send Slash commands and messages from the
messages tab** off. It adds no scope, so it needs no reinstall and no restart.

A read-only tab is a fine setup for a deployment that works only in channels: DMs would
fall back to `default_policy`, not to a channel's policy, and nobody else would
see them. To turn DMs on, make two edits to the manifest's existing sections (or
the same settings in the app), then **reinstall**. Do not paste a second
`features:` or `settings:` block: the manifest already has both, and a duplicate
key is either rejected or silently replaces the existing block, dropping
`socket_mode_enabled` and `interactivity`.

```diff
 features:
   app_home:
     home_tab_enabled: false
     messages_tab_enabled: true
-    messages_tab_read_only_enabled: true
+    messages_tab_read_only_enabled: false
 ...
 settings:
   ...
   event_subscriptions:
     bot_events:
       - app_mention
+      - message.im
```

Then give the DM channel (`D...`) a policy, or accept `default_policy`.

One the manifest deliberately leaves out:

- **`users:read`** -- needed for three things. The `slack_member` tool uses it
  to say whose a member id is (a person, an app, a deleted account), in a
  turn that a trusted user started; without
  it the tool answers that the scope is missing. [The weekly roast](../README.md#the-weekly-roast)
  uses it to tell people from bots; without it, a Slack channel with a `roast`
  gets none, and the log says `missing_scope`. And if you leave `agent.label`
  empty, the label is auto-derived from the app's display name (#8); without
  the scope that lookup fails and the label falls back to the bot handle,
  usually the same string. With no roast and `agent.label` set, only
  `slack_member` misses it.

An app created before `channels:read` / `groups:read` were in the manifest
must add them and **reinstall**: api.slack.com/apps -> the app -> **OAuth &
Permissions** -> **Scopes** -> **Bot Token Scopes** -> **Add an OAuth Scope**
-> `channels:read`, then again for `groups:read` -> **Reinstall to Workspace**
(the banner at the top of the page) -> **Allow**. The bot token stays the same,
so no config change and no restart is needed beyond the next boot, and the bot
stays in its channels. To check what a token holds, read the `x-oauth-scopes`
header of an `auth.test` call (never print the token). Until it has them the
agent logs `announce: cannot list the channels this bot is in` at startup and
announces to `slack.channels` instead, and reads only those after it was offline.

When debugging membership without those scopes, call `conversations.history`
and read the error -- `channel_not_found` there means **not a member**, not a
bad token and not a bad channel ID. Fix it with `/invite @<app name>` in that
channel.

### What a live app actually holds

Exporting an app's manifest (`apps.manifest.export`) needs an *app
configuration token*, which a running instance does not have. The granted
scopes are readable anyway: Slack returns them in a response header on every
API call, so with the two tokens from the config:

    curl -s -D - -o /dev/null -X POST https://slack.com/api/auth.test \
      -H "Authorization: Bearer $SLACK_BOT_TOKEN" | grep -i ^x-oauth-scopes
    curl -s -D - -o /dev/null -X POST https://slack.com/api/auth.test \
      -H "Authorization: Bearer $SLACK_APP_TOKEN" | grep -i ^x-oauth-scopes

Checked against the first instance on 2026-08-29: the bot token held **33
scopes** against the manifest's 8, and the app token `authorizations:read`
next to `connections:write`. The 25 extras (`channels:join`,
`chat:write.customize`, which the manifest has asked for since #642, `files:write`, `groups:write`, `im:write`,
`mpim:write`, `pins:*`, `bookmarks:*`, `calls:*`, `assistant:write`,
`commands`, `users:read`, `*:read` for channels/groups/im/mpim,
`links:read`, `reactions:read`, `search:read.*`, `incoming-webhook`) are
accumulated grants from before the manifest existed; nothing in the loop
calls an API that needs them. Two are worse than unused: `files:write` and
the `*:write` channel scopes let a compromised token post files and manage
channels, and `incoming-webhook` is what makes every reinstall stop at a
channel picker. The manifest is the reference, not the live app; bring an
old app down to it in **OAuth & Permissions** (remove the scopes, then
**Reinstall to Workspace** -- the bot token survives a reinstall).

### Attachments (#68)

Mention the agent with a file attached and it reads it: images go to the model
as images, text files as text. Video, audio, PDF, Microsoft Office,
OpenDocument, RTF, JSON, XML, YAML and CSV files are not shown to the model, but
are saved like the rest (below), so the agent can commit or convert them
(`attachments._saved_only`). Anything else (an archive, an executable, an
unlabelled binary), or a saved-only file with nowhere to save it, comes back as
a one-line note in the reply saying what was skipped and why -- the agent never
silently answers as though the message were text-only.

Only files on the *mentioning* message are read. Earlier in the thread, images
from the last few messages are shown again (#568), and the files that earlier
*mentions* of the agent carried are saved and their paths given, without being
shown (#580): "commit the file I sent above" needs no new upload, even when the
file arrived while its type was refused or its turn failed. A file already
saved is not downloaded again, at most 10 are handled per turn, and a file in a
message that mentioned nobody stays unsaved. A forwarded message or a link to
one carries no file, so it does not count.

Each file that passes those caps is also saved, byte-identical, under the
channel's working directory at `.attachments/<file id>/<name>` (files 0600,
directories 0700), and the turn names that path relative to the working
directory (#372), so the agent copies the file instead of retyping it. The
directory carries its own `*` `.gitignore`, so it is never committed and the
repo's own `.gitignore` is left alone. Nothing prunes it; delete it by hand when
it grows.

Nothing is saved for a conversation without a working directory of its own:
its policy (directly or through its `link`) must set `cwd`, and that must not be
`default_policy`'s or `exec.cwd`. Every other conversation shares those, so one
person's file would be readable from another's turn. Nothing is saved when the cwd is
inside shmobster's own checkout, venv or runtime files, or is the directory
holding its config, policies or workspace spine -- `exec.cwd` defaults to `.`,
the deployment itself. In those cases, and when a save fails, the turn tells
the model the file was not saved, so it says so instead of retyping it.

An app created before `files:read` landed in the manifest must **reinstall** to
grant it (same flow as `reactions:write` above). Until it does, attachments come
back as `got Slack's sign-in page instead of the file` -- Slack answers an
unauthorized file fetch with a **200 and the HTML login page**, not an error, so
that string is the scope being missing rather than a network problem.
