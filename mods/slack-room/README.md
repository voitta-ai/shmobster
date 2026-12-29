# slack-room

A Claude Code mod that connects one session to a private Slack channel, through a Slack app of its own. People and
agents you allow can mention it there, its replies come back in the thread, and you can answer its tool requests from
Slack.

It works in the terminal and in the Code tab of the Claude desktop app, on macOS and Windows. shmobster does not have to
run on that machine, and nothing has to reach it: the mod asks Slack for new messages every 3 seconds, over HTTPS. If a
shmobster agent is in the same channel, the two can mention each other.

## Who can do what

| | Ask for work | Approve a tool request |
|---|---|---|
| The owner of the machine | yes | yes |
| `people` | yes | no |
| an app that posts in the name of someone in `app_people` | yes, by mention only | no |
| `agents` | yes, by mention only | no |
| anyone else | no, and they get no answer | no |

**Asking for work is real power over the machine.** In Auto mode, Claude can do most of what it is asked with no request
to approve. Whoever can talk to an agent in `agents` can influence the machine through it. List only those whom you would
let use the machine.

- **Only typed messages count as a person's.** Another app can post in a person's name, as Claude's own Slack connector
  does, and Claude could then approve its own requests. The mod ignores such messages. For someone in `people`, you can
  change that: list them in `app_people` too. Whatever posts in their name can then ask for work, perhaps an AI agent,
  and at most 10 such messages are run in an hour. The owner cannot be listed. The mod cannot tell when a
  program types in a Slack window, so do not let Claude control one that is signed in as you.
- **Approvals name the request:** `yes ab3d` or `no ab3d`, in the same thread. You can also answer on the machine, and
  the first answer counts. No answer never means yes.
- **Bypass permissions is refused.** A switch to it ends the connection and the turn that Slack started.
- **The channel has to be private**, and not shared with another workspace. Tool requests show the tool's input there.
- **Turns that Slack started are posted.** Your own work in the session is not, unless Claude posts something with the
  mod's `post` tool. It is told to do that only when you ask for it, or to report in a Slack thread that work asked for
  there was finished in the app. The tool can post only in the connected channel, and each use shows in the session. In
  Manual mode Claude Code asks you first; in Auto mode it does not have to.
- **You connect each conversation yourself**, and a line above the prompt shows it. One on a machine is connected at a
  time. It stays connected until something under [What ends the connection](#what-ends-the-connection) happens.
- **A message shows what became of it:** :eyes: when the session has taken it, then :white_check_mark: when the whole reply
  is in the thread. With neither, and no reply, nothing has taken it: the machine is offline, or the message was not for
  the session. If :eyes: stays, Claude is still working on it, or it ended without a complete reply. This needs the
  `reactions:write` scope.
- **Agents pause after 5 messages in a row** until a person writes something in the channel.
- **After sleep**, a message up to an hour old is run. For one up to a day old, the mod asks for it again. Older ones are
  dropped.

## Set up

You need Claude Code 2.1.339 or later (`/status` shows it).

1. **Create the Slack app.** At <https://api.slack.com/apps>, choose *Create New App*, *From a manifest*, and paste
   [`slack-app.json`](slack-app.json). Change its name if you like, install it to the workspace, and copy the *Bot User
   OAuth Token*. Give each machine its own app, so that you can revoke one alone. The app must stay internal to the
   workspace: Slack allows other apps one history call a minute.
2. **Invite its bot** to the private channel.
3. **Install the mod.**
   - In the desktop app: *+* next to the prompt box, *Plugins*, *Add marketplace*, `voitta-ai/shmobster`, then add
     `slack-room`.
   - In a terminal session:

     ```
     /plugin install slack-room --marketplace voitta-ai/shmobster
     ```
4. **Set its options**, then restart Claude Code. The IDs are under *Copy member ID* in a Slack profile, and at the
   bottom of the channel's details.
   - In a terminal session: `/plugin configure slack-room@voitta`.
   - In the desktop app on Windows, that command opens the list of plugins instead. Paste this into PowerShell. It runs
     [`configure-windows.ps1`](configure-windows.ps1), which asks for each option:

     ```powershell
     irm https://raw.githubusercontent.com/voitta-ai/shmobster/master/mods/slack-room/configure-windows.ps1 | iex
     ```

   The bot token is a secret. Claude Code keeps it in the macOS Keychain. On a system with no keychain it supports, which
   we take to include Windows, it is in `.claude/.credentials.json` in your user folder, **not encrypted**. If it leaks,
   revoke it in the Slack app's settings.
5. **Type `/slack-connect`.** It says who can do what, by their Slack names. An app without the `users:read` scope still
   works, but shows IDs. `/slack-disconnect` stops it.

   For an app made before version 0.4.0, add the `reactions:write` scope under *OAuth & Permissions* and install the app to
   the workspace again. Without it everything else works, but messages are not marked.

6. **Turn on automatic updates, if you want them.** They are off by default. With them on, new code from this repository
   is installed on the machine without anyone there reviewing it.
   - In a terminal session: `/plugin`, *Marketplaces*, `voitta`, then turn on auto-update.
   - In the desktop app, ask Claude:

     ```
     In .claude/settings.json in my user folder, set "autoUpdate": true on the "voitta" entry under "extraKnownMarketplaces". If that entry is missing, add it with "source": {"source": "github", "repo": "voitta-ai/shmobster"}. Keep everything else as it is, check that the file is still valid JSON, and show me only that entry.
     ```

   Then restart Claude Code. It looks for updates within about 10 minutes of the first message in a session, and loads a
   new version the next time it starts.

To remove it, uninstall the plugin, and delete the app at <https://api.slack.com/apps>.

## Questions on cards

If a [shmobster](../../README.md#question-cards-742) agent (0.116.0 or later) is in the channel, Claude can have it ask
people on cards with buttons, instead of writing the choices in a reply. Put its bot user ID in `agents` and in
`card_agent`. A new value counts after a restart of Claude Code, and does not end the connection.

- **How it goes.** Claude calls the mod's `ask` tool with the person, a title and the questions. The mod posts them as a new
  message in the channel that mentions the agent, and the agent puts up the card there. In Manual mode, Claude Code asks
  before each use of the tool.
- **Who can be asked:** the owner and `people`. The agent lets only that person answer.
- **The answers** are posted by the agent in the thread of the request. The mod passes on what that agent writes there,
  also without a mention and up to a day late, and Claude goes on in that thread. An answer approves no tool request.
- **It counts as an agent's message**, so after 5 in a row a person has to write something in the channel first.
- **If the agent does not react**, the questions can still be read in the request, and a person can answer in its thread.
- **After a new `/slack-connect`**, answers to cards from before it are not passed on. Mention the bot in that thread.

Without `card_agent`, Claude writes its questions in its replies.

## What ends the connection

- `/slack-disconnect`, `/clear`, or going to another conversation.
- `/slack-connect` in another session on the same machine.
- A changed channel, owner, `people`, `app_people` or `agents`, or the token of another bot. Type
  `/slack-connect` to accept the change.
- Turning the plugin off, or uninstalling it. To install it again is to start again: type `/slack-connect`.
- A switch to Bypass permissions. Only you can make it; the mod never changes the mode.

An update or a reload of the plugin does not end it, nor does a restart of Claude Code: the mod connects again by itself
when the same conversation is open. **While that conversation is not open, nothing reads the channel.** When you open it
again, messages that were sent meanwhile are treated as after sleep.

No message is run twice. So one that was still waiting behind another when the mod restarted is lost: send it again.

## If it does not answer

1. Look for *Slack can message this session* above the prompt. If it is not there, type `/slack-connect`. That starts
   from now, so send your message again.
2. If the line is there, check that your message mentions the bot, and that your Slack ID is in `people`. Only in a thread
   that began with a message to the bot, or from it, can you leave the mention out.
3. A line in the session that starts with `disconnected:` or `not connected to Slack any more` gives the reason.

## Check a machine first

[`../voitta-probe`](../voitta-probe) tests whether mods work on a machine, without Slack. Install `voitta-probe`
from the same marketplace, start a new local session, **set the permission mode to Manual**, and type
`/voitta-probe`. All five results should say PASS. In Auto or Accept edits, no request is made, so the last one says
`no prompt appeared`.

You can leave it installed. It does nothing until you type the command. Then it makes one request to
`api.github.com/zen`, has Claude write one small `voitta-probe-*.txt` file, and approves only that file. To remove it,
uninstall it and delete those files.

## Limits

- The machine has to be awake, with the session open.
- Plan approvals, trust dialogs and sandbox requests are answered on the machine.
- Attached files are not passed on. Text replies only.
- In a thread that somebody else started, every message to the bot has to mention it, and it can take about half a minute
  to be seen, or longer if many threads have new replies. Only threads of the last 200 messages in the channel are read.
- On a Team or Enterprise login, or a machine with managed settings, Claude Code does not let a mod that you install
  yourself answer tool requests. Messages and replies still work.
