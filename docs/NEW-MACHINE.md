# Bringing up shmobster on another machine

Written 2026-09-15 for a session that has none of the context from the day that
produced the current master. The README is the reference; this is the delta --
what is true right now, what will surprise you, and what not to do.

One instance per machine, each with its own Slack app and its own gitignored
config. Different machines need nothing special from each other (same-machine
pairs do, and that is #16, still open).

## Contents

- [State of the tree](#state-of-the-tree)
- [The version floor, and why it moved](#the-version-floor-and-why-it-moved)
- [Install](#install)
- [Steps a first install on someone else's machine needed by hand](#steps-a-first-install-on-someone-elses-machine-needed-by-hand)
- [Config keys this machine will need that older notes do not mention](#config-keys-this-machine-will-need-that-older-notes-do-not-mention)
- [First boot: what the log should say](#first-boot-what-the-log-should-say)
- [Smoke test, in a channel, in this order](#smoke-test-in-a-channel-in-this-order)
- [Behavior that surprises people](#behavior-that-surprises-people)
- [Do not](#do-not)
- [Where to look next](#where-to-look-next)

## State of the tree

- **Master is ahead of the last release.** `v0.7.2` is what is tagged; master
  carries eleven merged changes since, including four security fixes. The next
  release is **v0.8.0** and it is held -- see **The version hold** below.
- `docs/HANDOFF.md` is the standing plan: what is next, why in that order, what
  the release owes operators, and what `1.0.0` is waiting for.
- `selfcheck.py` is the whole test surface and runs offline. Run it before and
  after anything.

## The version floor, and why it moved

**voitta-yolt must be `>= 2.0.1`.**

History: shmobster now pins one exact yolt tag (`yolt_gate.YOLT_PIN`), and step
1 of the README's New instance setup checks it out. The floor below is why 2.x was
adopted at all, not the version to install.

This replaces an earlier hold that said the opposite -- "do not upgrade past
1.6.0" -- so if you are working from memory or from a machine set up before
2026-09-16, read this section rather than trusting it.

Two things changed. The first is that **2.0.x stopped answering "is this
read-only", by design.** Phase 3 cut `rules/shell.json` from 136 entries to 28;
it now carries only what YOLT refuses to delegate. For the Claude Code hook that
costs nothing, because `safe` and `unknown` are both a silent exit. Here they
are opposite verdicts, so under 2.x `cat`, `ls`, `grep`, `git status` and
`gh pr list` all come back `unknown` and would park for a human. That was the
reason for the hold.

It is no longer a reason, because **the read-only set now lives in this repo**
(`grant.READ_VERBS`, #177) rather than being asked of the classifier. Waiting
for upstream to separate "delegated" from "unclassifiable" turned out to be
waiting for something that cannot arrive: delegation there is defined by the
*absence* of a rule, so `cat` and a command YOLT never heard of are the same
answer, and telling them apart would mean restoring the list 2.0.0 deleted.

The second is `--cwd`, which arrived in **2.0.1** (voitta-yolt#145) together
with the `deny` verdict becoming reachable from the CLI. `deny` comes from
git-state predicates read from the directory the command would run in, so
without the flag the classifier judges whichever directory the agent process
happens to be in -- a false deny naming a branch from a repository the channel
never mentioned, or no deny at all from a non-git directory. Neither announces
itself. This is why the floor is 2.0.1 and not 2.0.0.

Everything inherited from the old floor still holds: four write-target fixes
closed between 1.2.0 (where `--no-user-allow` landed) and 1.6.0, one of which
mattered here -- voitta-yolt#128 (1.3.0) read `$HOME/...` as a redirect target,
and before it `echo x > $HOME/.ssh/authorized_keys` classified **safe**, which
in this agent means auto-run with no card. All four are below the new floor.

Check both ends before you start:

    grep '"version"' /path/to/voitta-yolt/.claude-plugin/plugin.json     # expect >= 2.0.1
    .venv/bin/python /path/to/voitta-yolt/hooks/grammar_classifier.py \
        --no-user-allow --cwd / 'rm -rf /tmp/probe'                      # expect "unsafe"

The second is the real check, and startup runs it too (`yolt_gate.preflight`).
It asks about a command no version has ever called anything but unsafe, so the
only way to get another answer is for `--cwd` to have been taken as the command:
a classifier predating 2.0.1 replies `unknown | no rule: --cwd`, having never
looked at the `rm` at all. Checking a version string would not catch it.

## Install

Follow **New instance setup** in the README. Nothing in it has changed. The
parts worth knowing before you get there:

- `gh` must be logged in **with a working keychain**, not a token in
  `~/.config/gh/hosts.yml`. Every channel's git runs over https using `gh auth
  git-credential`; a file-backed token is denied to every channel on purpose
  (the sandbox would otherwise let a read-only `cat` post it into Slack), and
  startup warns when it finds one.
- `gh auth status` reports a broken token when run **inside** a channel's
  sandbox on some hosts. Ignore it: test `git ls-remote` instead, which is the
  path that actually matters.
- Secrets in both config files are `${VAR}` references, never literals, and an
  unset one fails startup loudly. Under launchd that means `launchctl setenv`
  (or the plist's `EnvironmentVariables`) -- launchd does not read
  `~/.bash_profile`.

## Steps a first install on someone else's machine needed by hand

Recorded from the first install on a machine that was not the maintainer's
(#587). Each is either fixed in the tree or written here.

- **Secrets into launchd.** Put each secret in the environment under the name
  the config references, then run `deploy/service.sh secrets`. It reads every
  `${VAR}` that `shmobster-config.json` and `shmobster-policies.json`
  reference, skips the ones launchd already has, asks for the rest with hidden
  input, and hands them to launchd (`launchctl setenv`) without echoing them.
  That lasts until logout or reboot. To make it permanent, keep the secrets in
  `~/.bash_profile` and sync them into launchd at login (osx-env-sync does
  this), or put them in the plist's `EnvironmentVariables`. That plist then
  holds them in two places, `deploy/ai.shmobster.plist` in the checkout and the
  installed copy under `~/Library/LaunchAgents`: `chmod 600` both, the source
  before you add the first secret. Move a secret by a one-time link from a password manager,
  never in Slack or email.
- **The codex subscription rung** needs `codex login` once, as the user the
  service runs as. It writes `~/.codex/auth.json`, which the rung reads.
- **A daily cap with a subscription rung.** A subscription call (a `codex/`
  model) has no price, so under `max_usd_per_day` alone it counts at
  `spend.model_call_reserve_usd` (0.25): a $30 cap is then about 120 calls a
  day, which a busy channel reaches. Set `max_subscription_calls_per_day` in
  the channel policy as well, and subscription calls count against that
  instead of the dollars (see the README's spending-cap section).
- **`images` needs `OPENAI_API_KEY`.** The example config's `images` block
  references it, and any unset `${VAR}` stops startup on purpose. Without an
  OpenAI key, delete the whole `images` block: the agent then cannot draw, and
  says so.
- **A clone of its own.** Point each channel's `cwd` at a clone made for the
  agent, never at the operator's own working checkout (#540). The agent
  commits, switches branches and leaves files in its tree, and a checkout
  someone is working in gets those changes underneath them.
- **GitHub access for a channel.** Either `gh auth login` on the host, kept
  in the keychain (see Install above), or a token for the channel: the
  policy's `env` passing `GH_TOKEN` as a `${VAR}` reference. Use the token
  when the channel must not act as the host's login, or when the host has
  none. Add the reference only with the token at hand, and run
  `deploy/service.sh secrets` after: an unset reference stops startup. Either
  way the repo must also be in the channel's `github_repos`.
- **The install itself.** `pip install --require-hashes -r requirements.txt`
  into `.venv`, and voitta-yolt checked out detached at the tag
  `shmobster/yolt_gate.py` pins (`YOLT_PIN`, v3.1.0 as of this writing).
  Both are steps 1 and 2 of the README's New instance setup. Do them as
  written rather than with a newer yolt or an unhashed install.
- **Claude sessions** (`claude_sessions: true`, policy file only). A channel
  sees no session until a trusted user grants it in that channel. Ask the
  agent to `list_claude_sessions`, then to grant each one by its exact name.
  Before that, a request to message a session is refused with "this channel has
  no grant for session ...", and that is the step it needs.
- **DMs to the agent** are off in the shipped manifest: the app's Messages tab is
  read-only, for the agent's own messages (a new release, #584), and a person's
  post there fails with `restricted_action_read_only_channel`. The README's "Talking to
  it" section lists the two settings that turn them on, and why the channel
  is the better place.

## Config keys this machine will need that older notes do not mention

In `shmobster-policies.json`, per channel:

- **`allow_domains`** -- hosts this channel's `curl`, `wget` and remote-contacting
  `git` subcommands may reach without an approval card, as globs. **A channel
  with no list cards every fetch.** That is the right default for a channel
  nobody has thought about and a surprise for one whose work pulls from GitHub,
  so set it deliberately:
  `"allow_domains": ["github.com", "api.github.com", "*.githubusercontent.com"]`.
- `env` -- credentials injected only for that channel, as `${VAR}` references.
- `env_passthrough` -- **names** of host variables the channel may inherit. A
  command's environment is built from a floor, not inherited, so anything not
  named here is absent. Check with `printenv | wc -l` in a channel: expect a
  two-digit number.
- `skills` -- must not resolve under the channel's writable tree, or it is
  ignored with a warning (a granted write could otherwise plant instructions).

In `shmobster-config.json`:

- **`logging.path`** -- set it. Without it, logging goes to stderr and launchd's
  redirect grows forever: the first deployment reached 185 MB at mode 0644. With
  it, the agent owns a 0600 file in a 0700 directory, rotated by size. If you
  adopt it on a machine that already has a log, `chmod 600` that file once --
  the plist's `Umask` only governs files launchd creates.
- `learning.trajectory_days` -- default 14, pruned at startup. The first restart
  after enabling it deletes older day files.

## First boot: what the log should say

    agent: <label> (<bot id>) -- shmobster 0.7.2+<sha>
    yolt: 0 inherited allow patterns; 'safe' means YOLT's own rules (#148)

If instead you see any of these, stop and fix before using it:

| line | meaning |
|---|---|
| `yolt called 'rm -rf ...' ... rather than unsafe` | yolt predates `--cwd` (2.0.1). It classified the flag, not the command; every command will park |
| `yolt exited <n>: <message>` | the classifier refused its arguments. The message is its own, from stderr |
| `yolt does not report allow_patterns` | yolt predates 1.2.0; the opt-out cannot be confirmed |
| `git preflight: gh is not logged in` | every channel's `git push` will fail |
| `gh keeps its token in ~/.config/gh/hosts.yml` | re-run `gh auth login` on a host with a working keychain |
| `skills: <channel> ignores its skills entry` | that path resolves under a writable root; point it at the catalog clone |

## Smoke test, in a channel, in this order

1. `@agent what can you do here?` -- it calls `describe_capabilities` and
   answers from the policy: cwd, repo and AWS scope, allow_domains, the **names**
   of injected credentials, the skill menu, what runs without a card. If it
   improvises prose instead, the tool is not reaching it.
2. `@agent show me the first line of the README` -- a read; should just run.
3. `@agent create a file called scratch.txt with "hello"` -- an in-tree write;
   the grant layer runs it with no card.
4. `@agent delete scratch.txt` -- mutating; parks with an id and a card.
   **Approve it** and watch the turn continue on its own (#169). If the card
   shows the output and nothing else happens, the ingest is not calling
   `handler.resume`.
5. `@agent fetch https://example.com` -- cards unless `example.com` is in that
   channel's `allow_domains`.

## Behavior that surprises people

- **Mutating commands park, including ones that used to run silently elsewhere:**
  `gh pr create`, `gh pr merge`, `git push`, `codex exec`. That is #148 -- the
  auto-run set is YOLT's own rules, no longer whatever the operator allowed
  themselves in a terminal.
- **An approval continues the task.** Approving runs the command *and* resumes
  the turn with its output; a denial resumes too, saying it did not run. When one
  turn parks several commands, the thread resumes once, on the click that leaves
  nothing parked.
- **A refusal looks different from a question.** If the classifier refuses
  outright it renders as `:no_entry: Refused by the classifier`, skips the grant
  layer, and still keeps both buttons -- a human remains the last word.
- **The deployment cannot edit itself.** `shmobster-config.json`,
  `shmobster-policies.json` (#147) and the `workspace/*.md` spine (#174) are
  refused by policy and denied in the kernel. Reads of the spine are fine;
  reads of the config are not.
- **`printenv` is short.** 20 variables, not 150 (#112).

## Do not

- Run voitta-yolt below 2.0.1 (above).
- Write `~/.claude/yolt/shell.json` to change this agent's behavior -- it is the
  operator's own global config and changes their interactive hook too.
- Put a channel's `skills` directory inside that channel's writable tree.
- Paste a literal secret into either config file; both take `${VAR}`.

## Where to look next

`docs/HANDOFF.md` for what is next and why, `README.md` for how any of it works,
and the open issues -- #177 (the yolt hold), #23, #62, #140 (the queue), and
#150-#152, #155's siblings (the security re-audit's remainder).
