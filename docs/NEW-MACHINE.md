# Bringing up shmobster on another machine

The README is the reference; this is the delta -- what will surprise you, and
what not to do.

One instance per machine, each with its own Slack app and its own gitignored
config. Different machines need nothing special from each other (same-machine
pairs do; see #16).

## Contents

- [Install](#install)
- [Steps a first install on someone else's machine needed by hand](#steps-a-first-install-on-someone-elses-machine-needed-by-hand)
- [Config keys this machine will need that older notes do not mention](#config-keys-this-machine-will-need-that-older-notes-do-not-mention)
- [First boot: what the log should say](#first-boot-what-the-log-should-say)
- [Smoke test, in a channel, in this order](#smoke-test-in-a-channel-in-this-order)
- [Behavior that surprises people](#behavior-that-surprises-people)
- [Do not](#do-not)
- [Where to look next](#where-to-look-next)

## Install

Follow **New instance setup** in the README. The parts worth knowing before you
get there:

- `gh` must be logged in **with a working keychain**, not a token in
  `~/.config/gh/hosts.yml`. The agent's own `gh` calls use that login (the pull
  request for a learned skill, #129). A file-backed token is denied to every
  channel on purpose (the sandbox would otherwise let a read-only `cat` post it
  into Slack), and startup warns when it finds one.
- That login does not reach a channel's commands on macOS 27 (#799). The sandbox
  denies reads under the home directory, and that hides the keychain from `gh`.
  A channel that needs GitHub gets `GH_TOKEN` in its policy `env`. Without it
  `gh` runs anonymous there: a public repository reads, every other call
  answers 401, and `gh auth status` says "The token in default is invalid".
  That message means the missing `GH_TOKEN`, not a broken token. `git ls-remote`
  on a public repository passes without a login, so it is no test.
- Secrets in both config files are `${VAR}` references, never literals, and an
  unset one fails startup loudly. Under launchd that means `launchctl setenv`
  (or the plist's `EnvironmentVariables`) -- launchd does not read
  `~/.bash_profile`.

## Steps a first install on someone else's machine needed by hand

Recorded from the first install on a machine that was not the maintainer's
(#587). Each is either fixed in the tree or written here.

- **Secrets into launchd.** Put each secret in the environment under the name
  the config references, then run `deploy/service.sh secrets`. It reads every
  `${VAR}` that the config and policy files reference (`shmobster-config.json`
  and `shmobster-policies.json`, or the files that `SHMOBSTER_CONFIG` and
  `SHMOBSTER_POLICIES` name), skips the ones launchd already has, asks for the
  rest with hidden input, and hands them to launchd (`launchctl setenv`) without
  echoing them.
  That lasts until logout or reboot. To make it permanent, sync them into
  launchd at login from your shell profile with a tool of your own, or put them
  in the plist's `EnvironmentVariables`. That plist then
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
- **GitHub access for a channel.** A token for the channel: the policy's `env`
  passing `GH_TOKEN` as a `${VAR}` reference. Do not count on `gh auth login`
  on the host for this, because on macOS 27 it does not reach a channel's
  commands (see Install above). Add the reference only with the token at hand,
  and run `deploy/service.sh secrets` after: an unset reference stops startup.
  The repo must also be in the channel's `github_repos`.
- **The install itself.** `pip install --require-hashes -r requirements.txt`
  into `.venv`, and voitta-yolt checked out detached at the tag that `YOLT_PIN`
  names in `shmobster/yolt_gate.py`.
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

    agent: <label> (<bot id>) -- shmobster <version>+<sha>
    yolt: 0 inherited allow patterns; 'safe' means YOLT's own rules (#148)

With `logging.path` set, as the example config sets it, these lines are in that
file, not in the launchd stderr log.

If instead you see any of these, stop and fix before using it:

| line | meaning |
|---|---|
| `yolt called 'rm -rf ...' ... rather than unsafe` | yolt predates `--cwd` (2.0.1). It classified the flag, not the command; every command will park |
| `yolt exited <n>: <message>` | the classifier refused its arguments. The message is its own, from stderr |
| `yolt does not report allow_patterns` | yolt predates 1.2.0; the opt-out cannot be confirmed |
| `git preflight: gh is not logged in` | the host has no `gh` login, so the agent's own `gh` calls fail; a channel's commands need `GH_TOKEN` in its `env` in any case on macOS 27 |
| `gh keeps its token in ~/.config/gh/hosts.yml` | re-run `gh auth login` on a host with a working keychain |
| `skills: <channel> ignores its skills entry` | that path resolves under a writable root; point it at the catalog clone |
| `yolt: the classifier clone is at ..., but this release is tested against ...` | a warning, so startup goes on; check out the tag `YOLT_PIN` names, as the line says |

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

- Run voitta-yolt at any tag other than the one `YOLT_PIN` names.
- Write `~/.claude/yolt/shell.json` to change this agent's behavior -- it is the
  operator's own global config and changes their interactive hook too.
- Put a channel's `skills` directory inside that channel's writable tree.
- Paste a literal secret into either config file; both take `${VAR}`.

## Where to look next

`docs/HANDOFF.md` for what is next and why, and `README.md` for how any of it works.
