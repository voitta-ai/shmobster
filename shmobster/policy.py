"""Per-channel policy (Iter #4): the capability envelope keyed by channel.

resolve(channel, user_id) -> policy dict {cwd, aws_profile, github_repos, ...},
with `env` resolved for the requesting user when the channel maps credentials
per user (`user_env`, #338).
check(command, policy) -> (ok, reason): enforces the parts that need command
inspection -- github repo whitelist and aws-profile override guard. cwd and
AWS_PROFILE themselves are applied at exec time (tools.run_shell)."""
import fnmatch
import os
import re
import shlex
import subprocess

from . import config, gitcfg, spine


def resolve(channel, user_id=None):
    # A gateway conversation linked to a Slack channel shares that channel's
    # policy (#336): one capability envelope, set in one place.
    # The ROUTING_KEYS are not envelope. A `link` is followed first, to the
    # linked channel's policy; an entry left with nothing else (mirror
    # only) has no policy of its own and falls back to default_policy, as an
    # absent one does. Read truthily, `{"mirror": false}` would be an empty
    # envelope -- no github_repos bound at all -- which is wider than the default.
    channel = linked(channel) or channel
    own = {k: v for k, v in (config.CHANNEL_POLICIES.get(channel) or {}).items() if k not in ROUTING_KEYS}
    retval = for_user(own or config.DEFAULT_POLICY, user_id)
    return retval


def app_people(channel):
    """This channel's `app_people` (#748): {person id: [app ids] or "*"}.

    A message an app posts with a listed person's own token, by an app listed
    under them, counts as that person asking -- never answering a card. Read
    from the channel's own entry (after a `link`), never from default_policy:
    a default would widen every channel without a policy of its own. A
    malformed value counts as empty, and so does a malformed person's entry."""
    channel = linked(channel) or channel
    raw = (config.CHANNEL_POLICIES.get(channel) or {}).get("app_people")
    retval = {}
    if isinstance(raw, dict):
        for person, apps in raw.items():
            if apps == "*" or (isinstance(apps, list) and all(isinstance(a, str) for a in apps)):
                retval[person] = apps
    return retval


def app_speaks_for(channel, user_id, app_id):
    """Whether app `app_id`, posting with `user_id`'s token, is listed under them here (#748)."""
    apps = app_people(channel).get(user_id) if user_id and app_id else None
    retval = apps == "*" or (isinstance(apps, list) and app_id in apps)
    return retval


def claude_sessions(channel):
    """Whether this channel itself sets `claude_sessions` to true (#542, #607).

    The one answer to "may this channel talk to Claude sessions": the tools,
    the gate, a late reply, describe_capabilities and the rules block all read
    it here, so an agent's own account of its clearance can only repeat it.
    Read like app_people: the channel's own entry, never default_policy,
    and only the boolean true counts."""
    channel = linked(channel) or channel
    retval = (config.CHANNEL_POLICIES.get(channel) or {}).get("claude_sessions") is True
    return retval


USER_DEFAULT = "*"


def for_user(policy, user_id):
    """`policy` with its credentials resolved for the person whose request runs
    the command (#338).

    A channel's `env` gives every request the same token, whoever asked, and the
    token easiest to wire in is the operator's own -- so anyone in a shared
    channel could read with it. `user_env` maps a user id to the credentials
    that user's commands get, with `"*"` as the default for anyone unmapped:

        "user_env": {"U0ALICE": {"GH_TOKEN": "${ALICE_GH_TOKEN}"},
                     "*":       {"GH_TOKEN": "${CHANNEL_GH_TOKEN}"}}

    A mapped user gets their own entry and nothing from `"*"`. A name any entry
    maps is never taken from the channel `env`, even if it is also there: an
    unmapped user with no default gets no credential of that name, never the
    channel's -- which is where the operator's token would have been.

    The result is an ordinary policy with no `user_env`, so the grant layer,
    child_env and describe_capabilities all see one `env` -- the one this user's
    commands run with. A policy without `user_env` is returned unchanged."""
    per_user = policy.get("user_env")
    if not per_user:
        return policy
    managed = {name for entry in per_user.values() for name in (entry or {})}
    entry = per_user[user_id] if user_id in per_user else per_user.get(USER_DEFAULT)
    env = {k: v for k, v in (policy.get("env") or {}).items() if k not in managed}
    env.update(entry or {})
    retval = {k: v for k, v in policy.items() if k != "user_env"}
    retval["env"] = env
    # Kept so describe_capabilities can say the names are this asker's, not
    # everyone's here.
    retval["per_user_env"] = sorted(managed)
    return retval


ROUTING_KEYS = ("link", "mirror", "room", "summit", "question_queue", "question_requests_from")


def question_queue(channel):
    """Whether this channel itself allows one open question card at a time (#760).
    Not part of the envelope: an entry that sets only this keeps default_policy."""
    retval = (config.CHANNEL_POLICIES.get(channel) or {}).get("question_queue") is True
    return retval


def question_requests_from(channel):
    """The other channels whose requests may put a question card in this one (#774):
    only what this channel's own entry names, never default_policy. Not part of the
    envelope either."""
    raw = (config.CHANNEL_POLICIES.get(channel) or {}).get("question_requests_from")
    raw = [raw] if isinstance(raw, str) else raw   # one id, not a haystack
    retval = {str(c).strip() for c in raw} if isinstance(raw, (list, tuple)) else set()
    return retval


def question_targets(channel):
    """The other channels that take question cards asked for in this one, sorted."""
    retval = sorted(c for c in config.CHANNEL_POLICIES if c != channel and channel in question_requests_from(c))
    return retval


def linked(channel):
    """The Slack channel id a gateway conversation (`<medium>:<label>`) is
    linked to by its policy entry's `link`, or None. Slack ids have no colon,
    so a Slack channel never links."""
    channel = str(channel or "")
    retval = (config.CHANNEL_POLICIES.get(channel) or {}).get("link") if ":" in channel else None
    return retval


def summit(channel):
    """The name of the summit this conversation is a member of (#781), or None.

    From its own entry only: through a `link`, or from default_policy, a
    conversation would show its messages elsewhere without being named for it.
    `room`, its name before, is retired and read by nothing."""
    name = (config.CHANNEL_POLICIES.get(channel) or {}).get("summit")
    retval = (name.strip() or None) if isinstance(name, str) else None
    return retval


def cwd_for(policy):
    # Expand ~ and $VARS at use-time (#54): a policy cwd like "~/src/myproject"
    # is stored verbatim (set via chat, JSON, etc.), but subprocess needs a real
    # absolute path -- an unexpanded "~" makes every command fail with ENOENT
    # before it runs.
    raw = policy.get("cwd") or config.EXEC_CWD
    retval = os.path.expanduser(os.path.expandvars(raw))
    return retval


def _slug(url):
    # git@github.com:owner/repo.git  or  https://github.com/owner/repo(.git)
    m = re.search(r"[:/]([^/:]+/[^/\s]+?)(?:\.git)?/?$", url.strip())
    retval = m.group(1) if m else None
    return retval


def _remote_names(cwd, policy=None):
    """The configured remote names in `cwd`, or None."""
    try:
        proc = subprocess.run(["git", "-C", cwd, "remote"], capture_output=True,
                              text=True, timeout=5, env=_git_env(policy))
    except Exception:
        return None
    retval = proc.stdout.split() if proc.returncode == 0 else None
    return retval


def _git_push_targets(cwd, policy=None, only=None):
    """Every repository a bare `git push` in `cwd` could reach: the push URLs
    of every configured remote, after `insteadOf`/`pushInsteadOf` rewriting
    (`git remote get-url --push --all` applies both). None when any of them is
    not a GitHub repo this can name -- the push could then go somewhere no
    scope covers (#500 review). A push names its remote (or takes it from
    branch config), so all of them are checked rather than guessing which."""
    try:
        names = subprocess.run(["git", "-C", cwd, "remote"], capture_output=True,
                               text=True, timeout=5, env=_git_env(policy))
        if names.returncode != 0:
            return None
        out = []
        for name in ([only] if only else names.stdout.split()):
            proc = subprocess.run(["git", "-C", cwd, "remote", "get-url", "--push", "--all", name],
                                  capture_output=True, text=True, timeout=5, env=_git_env(policy))
            if proc.returncode != 0:
                return None
            for url in proc.stdout.split():
                if not _GITHUB_URL.match(url):
                    return None
                out.append(_slug(url))
        retval = out if out and all(out) else None
    except Exception:
        retval = None
    return retval


def _git_origin(cwd):
    try:
        proc = subprocess.run(
            ["git", "-C", cwd, "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5,
        )
        retval = _slug(proc.stdout) if proc.returncode == 0 else None
    except Exception:
        retval = None
    return retval


# `gh api` addresses a repo by path: `repos/OWNER/REPO/...`, with or without a
# leading slash, and optionally as a full URL.
_GH_API_PATH = re.compile(
    r"^(?:https://api\.github\.com/)?/?repos/([\w.-]+/[\w.-]+)(?:/|$)"
)


_GH_ITEM_URL = re.compile(r"^https?://(?:www\.)?github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull|pulls)(?:/|$)")


# gh issue/pr options that take a value in every subcommand that has them, so
# their value is not the selector. One that is a boolean in any of them (`-c`
# is `--comments` in `view` and `--comment <text>` in `close`) is left out on
# purpose: its next word may be the selector.
_GH_ITEM_VALUE_FLAGS = frozenset((
    "-R", "--repo", "-b", "--body", "-F", "--body-file", "-t", "--title",
    "--label", "--assignee", "--milestone", "-B", "--base", "-H", "--head",
    "--reviewer", "-p", "--project", "-T", "--template", "--add-label", "--remove-label",
    "--add-assignee", "--remove-assignee", "--add-reviewer", "--remove-reviewer",
    "--add-project", "--remove-project", "--state", "-L", "--limit", "-q", "--jq",
    "--json", "-S", "--search", "--reason", "-A", "--author",
    "--add-blocked-by", "--add-blocking", "--add-sub-issue", "--app", "--attach", "--author-email",
    "--blocked-by", "--blocking", "--branch", "--branch-repo", "--color", "--duplicate-of",
    "--exclude", "--interval", "--match-head-commit", "--mention", "--name", "--parent", "--recover",
    "--remove-blocked-by", "--remove-blocking", "--remove-sub-issue", "--subject", "--type",
    "--worktree", "-i", "-n"))


# The options this reads before a gh command's action, each with its value.
_GH_HEAD_FLAGS = frozenset(("-R", "--repo", "--hostname"))
# gh nouns that are commands themselves, with no action after them.
_GH_LEAVES = frozenset(("api", "browse", "status"))


def _gh_head(tokens):
    """(noun, action, after) for a gh command: its first word, its second, and
    the position just past them. `action` is None where there is none.

    None when gh may run another subcommand than the words spell
    (GHSA-2mg2-67qh-j46g). gh passes over the word after any option it does
    not know at that level, so `gh pr --body view merge 5` is `gh pr merge 5
    --body view`. Before the action, then, only `-R`, `--repo` and
    `--hostname` are read, each with its value, and a `--name=value`, which
    has its own. Any other option there, or an empty word (gh passes over
    that too), followed by a word, is a command this cannot name."""
    start = next((k for k, t in enumerate(tokens) if os.path.basename(t) == "gh"), None)
    if start is None:
        return None
    noun, action, after, odd = None, None, len(tokens), False
    i = start + 1
    while i < len(tokens):
        t = tokens[i]
        if t in _GH_HEAD_FLAGS:
            i += 2
            continue
        if t.startswith("--") and "=" in t:
            i += 1
            continue
        if not t or t.startswith("-"):
            odd = True
            i += 1
            continue
        if odd:
            return None
        i += 1
        if noun is None:
            noun = t
            if t in _GH_LEAVES:
                after = i
                break
        else:
            action, after = t, i
            break
    retval = (noun, action, after)
    return retval


# gh reads a repository argument as `OWNER/REPO`, and also with its host in
# front or as a URL (GHSA-2mg2-67qh-j46g). The scope lists hold `OWNER/REPO`,
# so the forms that name github.com outright are read down to that.
_GH_QUALIFIED = re.compile(
    r"^(?:https?://(?:www\.)?github\.com/|ssh://git@github\.com/|git@github\.com:|github\.com/)"
    r"([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.IGNORECASE)

# `gh repo` options that take a value in every subcommand that has them (gh
# 2.107), so their value is not the repository operand. One that is a boolean
# anywhere under `gh repo` (`--template`, `--source`, `--remote`, `-u`) is
# left out on purpose: its next word may be the operand.
_GH_REPO_VALUE_FLAGS = frozenset((
    "-d", "--description", "-h", "--homepage", "--default-branch", "--add-topic", "--remove-topic",
    "--visibility", "-b", "--branch", "--json", "-q", "--jq", "-t", "-L", "--limit", "-l",
    "--language", "--topic", "-g", "--gitignore", "--license", "--team", "--title",
    "-R", "--repo", "--fork-name", "--hash-algorithm", "--org", "-o", "--output", "--ref",
    "--remote-name", "--upstream-remote-name", "--squash-merge-commit-message", "-p", "-r", "-s"))
# The four that take a value in some `gh repo` actions and are booleans in
# others (`--source` in `list`, `--remote` in `fork`, `--template` in `edit`,
# `-u` in `set-default`), by the actions where they take one.
_GH_REPO_ACTION_FLAGS = {
    "create": ("--template", "--source", "--remote"),
    "sync": ("--source",),
    "clone": ("-u",),
    "view": ("--template",),
    "list": ("--template",),
}
# `gh repo` actions that take their repository from `-R` or the checkout, or
# take none. Their operand is something else: a new name, a path, a key, an id.
_GH_REPO_BY_FLAG = frozenset(("rename", "read-file", "read-dir", "autolink", "deploy-key",
                              "gitignore", "license"))
# `gh repo` actions whose operand is the one repository they reach. An action
# in neither list is one this does not know: its operand is checked, and the
# checkout's repository too.
_GH_REPO_BY_OPERAND = frozenset(("view", "clone", "fork", "delete", "archive", "unarchive",
                                 "edit", "sync", "create", "set-default"))


def _gh_repo_flags(action):
    """The `gh repo` options whose next word is their value, for one action."""
    retval = _GH_REPO_VALUE_FLAGS | frozenset(_GH_REPO_ACTION_FLAGS.get(action, ()))
    return retval


def _gh_repo_arg(value):
    """`owner/repo` for a repository argument of gh: `OWNER/REPO`, or one of
    the forms that name github.com outright. None for anything else: another
    host, a port, a user, a `.` or `..` for a name, a part that the shell works
    out. The caller refuses that. gh reads more forms than these, and a target
    this cannot read is not "no target" (GHSA-2mg2-67qh-j46g)."""
    m = _GH_QUALIFIED.match(value)
    m = re.fullmatch(r"([\w.-]+)/([\w.-]+?)(?:\.git)?", m.group(1) if m else value)
    retval = None
    if m and not ({m.group(1), m.group(2)} & {".", ".."}):
        retval = m.group(1) + "/" + m.group(2)
    return retval


# Short options of gh that take a value, under any subcommand. In a cluster
# (`-wRo/r`), one of these takes the rest of the cluster for itself.
_GH_SHORT_VALUE = frozenset("fFHXqtpbBLSAdgloTin")


def _gh_short_repo(t):
    """What `-R` takes in a word of short options: the text after it (`-Ro/r`,
    `-wR=o/r`), or "" when it stands last and takes the next word (`-R`,
    `-sdR`). None when the word holds no `-R` that gh would read."""
    retval = None
    if re.match(r"-[A-Za-z]", t):
        for k, c in enumerate(t[1:], 1):
            if c == "R":
                retval = t[k + 1:]
                retval = retval[1:] if retval[:1] == "=" else retval
                break
            if not c.isalpha() or c in _GH_SHORT_VALUE:
                break
    return retval


def _gh_short_has(t, letter):
    """True when the word of short options `t` holds the option `letter`,
    before any option of it that takes the rest of the word as its value."""
    retval = False
    if re.match(r"-[A-Za-z]", t):
        for c in t[1:]:
            if c == letter:
                retval = True
                break
            if not c.isalpha() or c in _GH_SHORT_VALUE:
                break
    return retval


def _gh_option_values(tokens, after, names):
    """The values given to the options `names` (such as `-o`, `--org`) from
    `after` on, in every spelling gh takes: the next word, `--org=X`, `-oX`,
    and `-o` in a cluster of short options (`-po X`). "" for one with no
    value after it. A letter read as the option although an earlier letter of
    its cluster took it as a value is a value too many, which only refuses."""
    short = [n[1] for n in names if len(n) == 2]
    long = [n for n in names if n.startswith("--")]
    retval = []
    for i in range(after, len(tokens)):
        t = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if t in long:
            retval.append(nxt)
        elif t.startswith(tuple(n + "=" for n in long)):
            retval.append(t.split("=", 1)[1])
        elif re.match(r"-[A-Za-z]", t):
            for k, c in enumerate(t[1:], 1):
                if not c.isalpha():
                    break
                if c in short:
                    rest = t[k + 1:]
                    retval.append((rest[1:] if rest[:1] == "=" else rest) or nxt)
                    break
    return retval


# gh subcommands that reach no repository.
_GH_NO_TARGET = frozenset(("auth", "help", "version", "completion", "config", "alias"))
# gh subcommands that work on one repository: the one they name, or the
# checkout's. Any other subcommand -- `search`, `status`, `gist`, `project`,
# `org`, an alias, an extension -- is read as reaching every repository the
# token does (`*/*`), which only a scope that admits everything allows.
_GH_ONE_REPO = frozenset(("pr", "issue", "repo", "run", "workflow", "release", "label", "secret",
                          "variable", "cache", "ruleset", "browse", "api"))
# Options that name one more repository a command reaches, by (noun, action).
_GH_ALSO_REPO = {("repo", "create"): ("-p", "--template"), ("repo", "sync"): ("-s", "--source"),
                 ("issue", "develop"): ("--branch-repo",)}
# Options that name an owner, all of whose repositories the command may then
# reach: by (noun, action), or by noun for each of its actions.
_GH_ALSO_OWNER = {("repo", "fork"): ("--org",), "secret": ("-o", "--org"),
                  "variable": ("-o", "--org"), "ruleset": ("-o", "--org"), "search": ("--owner",)}


def _gh_operands(tokens, after, value_flags):
    """(position, word) for each word of a gh command from `after` on that is
    not an option, nor the value of one in `value_flags`."""
    retval = []
    i = after
    while i < len(tokens):
        t = tokens[i]
        if t in value_flags:
            i += 2
            continue
        if not t.startswith("-"):
            retval.append((i, t))
        i += 1
    return retval


def _gh_repos(tokens):
    """(repos, unresolvable, certain) for a `gh` command.

    **Every** target named, not the first one found. A command can name two --
    `gh api repos/other/secret/issues -R mine/repo` -- and returning either one
    alone lets the other through: whichever is checked, the command still
    reaches the one that was not. So they are all collected and the caller
    requires all of them to be in scope.

    A `*` in a name stands for what the command leaves to the token: `gh repo
    view NAME` is the token owner's `NAME`, read as `*/NAME`, and `gh repo list
    OWNER` is every repository of `OWNER`, read as `OWNER/*`. Such a name is
    in scope only where a pattern admits it under every owner, or every name.
    A subcommand that works on no one repository (`gh search`, `gh status`,
    one this does not know) is read as `*/*`.

    `unresolvable` is True when a target is named in a way this cannot read:
    a path with a `..` segment in it, a repository argument or an issue URL in
    a form `_gh_repo_arg` and `_GH_ITEM_URL` do not take, a value that the
    shell works out. The repo the text shows is then not necessarily the repo
    the request reaches (GHSA-2mg2-67qh-j46g).

    `certain` is True when the command names its target where gh is sure to
    read it, so that it does not reach the checkout's origin as well
    (GHSA-2mg2-67qh-j46g). A repository-shaped word can be collected above
    and still not be the target: `gh pr merge 5 --body repos/mine/repo/x` and
    `gh pr merge 5 --body --repo=mine/repo` both merge in the checkout's
    repository. So a name counts here only as the `gh api` endpoint, as the
    word right after `gh repo|issue|pr <action>`, as a `GH_REPO=` prefix of
    `gh`, or as a `-R`/`--repo` that no option before it can have taken as its
    own value. Under `gh repo` only the actions in _GH_REPO_BY_FLAG have `-R`;
    the others ignore it and GH_REPO, and with no operand reach the checkout.

    The words are the ones `grant.read` gives. A target that is written is
    read, also where it is the written start of a word that the shell goes on
    to complete (`repos/o/r/pulls/$n`), and one that the shell works out
    whole is unresolvable. A word that the shell works out elsewhere is taken
    for what it stands as: this does not presume that it brings an option or
    a target of its own."""
    repos = []
    unresolvable = False
    certain = False
    start = next((k for k, t in enumerate(tokens) if os.path.basename(t) == "gh"), None)
    head = _gh_head(tokens)
    noun, action, after = head if head else (None, None, len(tokens))
    by_flag = head is not None and (noun != "repo" or action in _GH_REPO_BY_FLAG)
    end = tokens.index("--") if "--" in tokens else len(tokens)
    # `GH_REPO=o/r gh ...` sets it for gh. Behind another command's name it is
    # that command's argument, and what it does with it is not known here.
    prefixed = start is not None and all(re.match(r"[A-Za-z_]\w*=", t) for t in tokens[:start])
    for i, t in enumerate(tokens):
        value = None
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        sure = False
        if t.startswith("GH_REPO="):
            # `GH_REPO=o/r gh issue list` -- an environment prefix retargets the
            # whole command.
            value = t.split("=", 1)[1]
            sure = by_flag and prefixed and i < start
        elif t == "--repo":
            value = nxt
        elif t.startswith("--repo="):
            value = t.split("=", 1)[1]
        elif start is not None and i > start and _gh_short_repo(t) is not None:
            # `-R o/r`, `-Ro/r`, and `-R` in a cluster of short flags (`-sdR
            # o/r`, `-wRo/r`).
            value = _gh_short_repo(t) or nxt
        if value is not None:
            name = _gh_repo_arg(value)
            unresolvable = unresolvable or name is None
            repos += [name] if name else []
            certain = certain or sure or (
                by_flag and start is not None and start < i < end
                and (t in ("-R", "--repo") or t.startswith(("--repo=", "-R")))
                # An option with no `=` in it may take the next word.
                and not (tokens[i - 1].startswith("-") and "=" not in tokens[i - 1]))
    # `gh api repos/o/r/...` reaches any repo the token reaches, which is the
    # whole of this issue: read or write, and never through -R. Not gated on
    # the literal `api` token -- a user-defined `gh alias` expands to it inside
    # gh, so the word need never appear here. We are already inside a `gh`
    # command, so a token spelling `repos/OWNER/REPO` is an API path rather
    # than a coincidence.
    endpoint = _gh_api_endpoint(tokens) if noun == "api" else None
    for t in tokens:
        m = _GH_API_PATH.match(t)
        if m:
            # `repos/mine/repo/../../other/secret` reads as `mine/repo` and is
            # not it. Rather than normalise -- and have to be sure the
            # normalisation matches whatever the API does -- refuse the shape.
            if ".." in t:
                unresolvable = True
            else:
                repos.append(m.group(1))
                certain = certain or t == endpoint
    if noun in ("issue", "pr"):
        # An issue or PR given as its URL names its repo (#505 review). gh
        # takes it as an operand, wherever it stands among the options, and
        # reads far more spellings of it than one: another letter case, a
        # port, a user, `%6f` for a letter, words after it. So an operand that
        # begins like a URL has to be one this reads, or the command is
        # refused (GHSA-2mg2-67qh-j46g).
        operands = _gh_operands(tokens, after, _GH_ITEM_VALUE_FLAGS)
        for i, t in operands:
            if re.match(r"https?:", t, re.IGNORECASE):
                m = _GH_ITEM_URL.match(t)
                unresolvable = unresolvable or not m
                if m:
                    repos.append(m.group(1))
                    certain = certain or i == after
        if (noun, action) == ("issue", "transfer"):
            # `gh issue transfer 5 o/r`: the issue goes to the second operand.
            for _, word in operands[1:]:
                name = _gh_repo_arg(word)
                unresolvable = unresolvable or name is None
                repos += [name] if name else []
    operands = []
    if noun == "repo" and action not in _GH_REPO_BY_FLAG:
        operands = _gh_operands(tokens, after, _gh_repo_flags(action))
    elif (noun, action) == ("label", "clone"):
        # The source repository; the labels go to `-R` or the checkout.
        operands = _gh_operands(tokens, after, _GH_HEAD_FLAGS)
    if (noun, action) == ("repo", "list"):
        # `gh repo list [OWNER]` takes one word. More than one, and one of them
        # is the value of an option this does not know: each is checked.
        for _, word in operands:
            unresolvable = unresolvable or not re.fullmatch(r"[\w.-]+", word)
        repos += [word + "/*" for _, word in operands] or ["*/*"]
        certain = True
    elif operands:
        # `gh repo clone o/r dir` and `gh repo fork o/r -- <git flags>` take
        # one repository, and what follows it is none (#505 review). Of any
        # other action every operand is read: the second may be the real one,
        # behind the value of an option this does not know.
        if noun == "repo" and action in ("clone", "fork"):
            operands = operands[:1]
        for i, word in operands:
            name = _gh_repo_arg(word)
            if name is None and re.fullmatch(r"[\w.-]+", word) and word not in (".", ".."):
                name = "*/" + word
            unresolvable = unresolvable or name is None
            if name:
                repos.append(name)
                certain = certain or (noun == "repo" and action in _GH_REPO_BY_OPERAND and i == after)
    # One more repository, or an owner, that an option names.
    for value in _gh_option_values(tokens, after, _GH_ALSO_REPO.get((noun, action), ())):
        name = _gh_repo_arg(value)
        unresolvable = unresolvable or name is None
        repos += [name] if name else []
    owners = _GH_ALSO_OWNER.get((noun, action), _GH_ALSO_OWNER.get(noun, ()))
    owned = _gh_option_values(tokens, after, owners) if owners else []
    for value in owned:
        unresolvable = unresolvable or not re.fullmatch(r"[\w.-]+", value)
        repos.append(value + "/*")
    if noun == "secret" and any(t == "--user" or _gh_short_has(t, "u") for t in tokens[after:end]):
        # `gh secret ... --user` is the account's own secrets, not a repository's.
        repos.append("*/*")
    if head is not None and noun in _GH_NO_TARGET:
        certain = True
    elif head is not None and noun is not None and noun not in _GH_ONE_REPO:
        # `gh search`, `gh status`, and whatever this does not know.
        if noun == "search":
            # A qualifier in the query names a target as `--repo` does.
            unresolvable = unresolvable or any(
                re.search(r"(?:^|[\s(\"'-])(?:repo|org|user|owner):", t) for t in tokens[after:])
        if noun != "search" or not (repos or owned):
            repos.append("*/*")
        certain = True
    retval = (repos, unresolvable, certain)
    return retval


# `gh` reads, by subcommand (#497). Anything not listed -- a write, or a
# subcommand this does not know (an alias, a new verb) -- counts as a write,
# so it is checked against the write scope: unknown is never "read".
_GH_READS = {
    "pr": {"list", "view", "diff", "checks", "status"},
    "issue": {"list", "view", "status"},
    "repo": {"view", "list"},
    "release": {"list", "view", "download"},
    "run": {"list", "view", "watch", "download"},
    "workflow": {"list", "view"},
    "label": {"list"},
    "gist": {"list", "view"},
    "search": None,       # every form reads
    "browse": None,
    "status": None,
    "auth": {"status"},
    "variable": {"list", "get"},
    "secret": {"list"},
    "cache": {"list"},
    "ruleset": {"list", "view", "check"},
}
# Flags of gh's own that take a value, so the value is not read as a word.
_GH_VALUE_FLAGS = frozenset(("-R", "--repo", "--hostname", "-H", "--header", "-X", "--method",
                             "-q", "--jq", "-t", "--template", "--json", "--cache", "--preview", "-p",
                             "-f", "--raw-field", "-F", "--field", "--input"))


def _gh_writes(seg):
    """Whether a `gh` segment (tokens from `gh` on) may change GitHub. `gh api`
    reads only as an explicit or default GET with no fields and no --input:
    gh switches to POST as soon as a field is given."""
    start = next((k for k, t in enumerate(seg) if os.path.basename(t) == "gh"), None)
    if start is None or _gh_head(seg) is None:
        # gh may run another subcommand than the words spell: never a read.
        return True
    words, method, fields = [], None, False
    i = start + 1
    while i < len(seg):
        t = seg[i]
        if t in ("-X", "--method") and i + 1 < len(seg):
            method = seg[i + 1].upper()
        elif t.startswith("--method="):
            method = t.split("=", 1)[1].upper()
        elif t.startswith("-X") and len(t) > 2:
            method = t[2:].upper()
        # pflag spellings: `-f k=v`, `-fk=v`, `--field k=v`, `--field=k=v`,
        # and short-flag clusters (`-iXDELETE`, `-pf k=v`): any cluster that
        # holds X, f or F may set a method or a field, so it counts as a
        # write (#505 review).
        if t in ("-f", "--raw-field", "-F", "--field", "--input") or t.startswith(
                ("--raw-field=", "--field=", "--input=")) or (
                len(t) > 2 and t[0] == "-" and t[1] != "-" and set(t[1:]) & set("XfF")):
            fields = True
        if t in _GH_VALUE_FLAGS:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        words.append(t)
        i += 1
    if not words:
        return False
    if words[0] == "api":
        retval = fields or (method not in (None, "GET", "HEAD"))
        return retval
    reads = _GH_READS.get(words[0], set())
    if reads is None:
        return False
    retval = not (len(words) > 1 and words[1] in reads)
    return retval


# git subcommands that cannot change a GitHub repository (#500 review): local
# reads and writes, and fetches. Anything else -- push, send-pack, an alias
# (which can expand to a push), an external `git-foo` -- counts as a write.
_GIT_NOT_REMOTE_WRITES = frozenset((
    "add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch", "bundle",
    "cat-file", "check-attr", "check-ignore", "check-ref-format", "checkout", "cherry",
    "cherry-pick", "clean", "clone", "commit", "commit-tree", "config", "count-objects",
    "describe", "diff", "diff-files", "diff-index", "diff-tree", "fetch", "for-each-ref",
    "format-patch", "fsck", "gc", "grep", "hash-object", "help", "init", "log", "ls-files",
    "ls-remote", "ls-tree", "merge", "merge-base", "merge-tree", "mv", "name-rev", "notes", "pull",
    "range-diff", "read-tree", "rebase", "reflog", "remote", "reset", "restore", "rev-list",
    "rev-parse", "revert", "rm", "shortlog", "show", "show-branch", "show-ref", "sparse-checkout",
    "stash", "status", "switch", "symbolic-ref", "tag", "update-index", "update-ref", "var",
    "verify-commit", "verify-tag", "version", "whatchanged", "worktree", "write-tree",
))


# `gh api` options that take no value (gh 2.107).
_GH_API_LONE = frozenset(("-i", "--include", "--paginate", "--silent", "--slurp", "--verbose",
                          "--allow-escape-sequences"))


def _gh_api_option(t):
    """How many words a `gh api` option takes up: 1, or 2 with the next word
    as its value. 0 for one this does not know: the word after it may be its
    value and not the endpoint. `gh api -iq repos/mine/repo/x user/repos` asks
    for `user/repos`, because `-iq` is `-i -q <expression>`
    (GHSA-2mg2-67qh-j46g)."""
    name = t.split("=", 1)[0]
    if t in _GH_VALUE_FLAGS:
        retval = 2
    elif name in _GH_API_LONE or ("=" in t and name in _GH_VALUE_FLAGS):
        retval = 1
    elif t.startswith("--") or len(t) < 2:
        retval = 0
    else:
        # A cluster of short flags. The first that takes a value takes the
        # rest of the cluster, or the next word when it stands last.
        retval = 1
        for k, c in enumerate(t[1:], 1):
            if "-" + c in _GH_VALUE_FLAGS:
                retval = 2 if k == len(t) - 1 else 1
                break
            if "-" + c not in _GH_API_LONE:
                retval = 0
                break
    return retval


def _gh_api_endpoint(seg):
    """The endpoint operand of a `gh api` segment: the first word after `api`
    that is not an option or an option's value (#500 review). None when there
    is none or it cannot be told apart."""
    start = next((k for k, t in enumerate(seg) if os.path.basename(t) == "gh"), None)
    if start is None:
        return None
    i, seen_api = start + 1, False
    while i < len(seg):
        t = seg[i]
        if t == "--":
            return seg[i + 1] if i + 1 < len(seg) and seen_api else None
        if t.startswith("-"):
            width = _gh_api_option(t)
            if not width:
                return None
            i += width
            continue
        if not seen_api:
            if t != "api":
                return None
            seen_api = True
            i += 1
            continue
        return t
    return None


# `git push` options that take the next word as their value.
_PUSH_VALUE_OPTS = frozenset(("--repo", "--receive-pack", "--exec", "-o", "--push-option"))


def _push_dest(seg):
    """(destination, position) for a `git push`: the destination it names --
    `--repo=<r>` or the first operand after `push` -- and how many of the
    words after `push` stand before it or are it. (None, all of them) when it
    names none (#500 review)."""
    opts, sub, args, odd = _git_parts(seg)
    retval = (None, len(args))
    i = 0
    while sub in ("push", "send-pack") and i < len(args):
        t = args[i]
        if t.startswith("--repo="):
            retval = (t.split("=", 1)[1], i + 1)
            break
        if t in ("--repo", "--") and i + 1 < len(args):
            retval = (args[i + 1], i + 2)
            break
        if t in _PUSH_VALUE_OPTS:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        retval = (t, i + 1)
        break
    return retval


# git's own options that take no value. Before the subcommand, an option that
# is neither one of these, nor one `_git_writes` knows to take the next word,
# nor written `--name=value`, may take the next word itself; then the
# subcommand is not the word read: `git --shallow-file fetch push origin main`
# pushes (GHSA-2mg2-67qh-j46g).
_GIT_LONE_OPTS = frozenset((
    "-p", "--paginate", "-P", "--no-pager", "--no-replace-objects", "--no-lazy-fetch",
    "--no-optional-locks", "--no-advice", "--bare", "--literal-pathspecs", "--glob-pathspecs",
    "--noglob-pathspecs", "--icase-pathspecs", "--version", "--help", "-h", "-v"))


def _git_writes(seg):
    """Whether a `git` segment may change a remote repository: `push` and
    `send-pack`, any subcommand not known to be local or a fetch, and any
    subcommand behind an option this does not know."""
    start = next((k for k, t in enumerate(seg) if os.path.basename(t) == "git"), None)
    if start is None:
        return True
    retval = False
    i, odd = start + 1, False
    while i < len(seg):
        t = seg[i]
        if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env",
                 "--super-prefix", "--attr-source", "--shallow-file"):
            i += 2
            continue
        if not t.startswith("-"):
            retval = odd or t not in _GIT_NOT_REMOTE_WRITES
            break
        odd = odd or not (t in _GIT_LONE_OPTS or "=" in t)
        i += 1
    return retval


# git's own options that take the next word as their value.
_GIT_VALUE_OPTS = frozenset(("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path",
                             "--config-env", "--super-prefix", "--attr-source", "--shallow-file"))


def _git_parts(seg):
    """(options, subcommand, arguments, odd) for a git command: the words
    between `git` and its subcommand, the subcommand, and the words after it.
    `odd` is True, and the subcommand None, when it cannot be told which word
    the subcommand is: an option this does not know stands before it and may
    take the next word (see _GIT_LONE_OPTS), or a word there is worked out by
    the shell."""
    start = next((k for k, t in enumerate(seg) if os.path.basename(t) == "git"), len(seg))
    i, odd = start + 1, False
    while i < len(seg) and seg[i].startswith("-"):
        t = seg[i]
        if t in _GIT_VALUE_OPTS:
            i += 1
        else:
            odd = odd or not (t in _GIT_LONE_OPTS or "=" in t)
        i += 1
    odd = odd or not all(_fixed(t) for t in seg[start + 1:i + 1])
    sub = seg[i] if i < len(seg) and not odd else None
    retval = (seg[start + 1:i], sub, seg[i + 1:], odd)
    return retval


# git subcommands that contact no remote. `config` is one: it can change
# where a later command goes, and that command is checked when it runs.
_GIT_LOCAL = _GIT_NOT_REMOTE_WRITES - frozenset(("archive", "clone", "fetch", "ls-remote", "pull", "remote"))
# The options of the git subcommands that name the repository they contact, by
# whether one takes the next word as its value (git 2.50). They decide which
# word is the repository: `git ls-remote -b origin URL` asks `origin`, since
# `-b` there takes no value. An option that is in neither list is one this
# does not know, and for `fetch` and `pull` that includes the ones that widen
# what is contacted: `--all`, `--multiple`, `--recurse-submodules`.
_GIT_FETCH_LONE = frozenset((
    "-q", "--quiet", "-v", "--verbose", "-p", "--prune", "-P", "--prune-tags", "-t", "--tags", "-n",
    "--no-tags", "-f", "--force", "-k", "--keep", "-u", "--update-head-ok", "--dry-run", "--atomic",
    "--progress", "--no-progress", "--unshallow", "--update-shallow", "--no-recurse-submodules",
    "-4", "--ipv4", "-6", "--ipv6", "--auto-gc", "--no-auto-gc", "--show-forced-updates",
    "--no-show-forced-updates", "--write-fetch-head", "--no-write-fetch-head", "--auto-maintenance",
    "--no-auto-maintenance", "--prefetch", "--refetch", "-a", "--append"))
_GIT_FETCH_VALUED = frozenset((
    "--depth", "--deepen", "--shallow-since", "--shallow-exclude", "-j", "--jobs", "--refmap",
    "-o", "--server-option", "--negotiation-tip", "--upload-pack"))
_GIT_NAMING_OPTS = {
    "clone": (frozenset((
        "-v", "--verbose", "-q", "--quiet", "--progress", "-n", "--no-checkout", "--bare", "--mirror",
        "-l", "--local", "--no-local", "--no-hardlinks", "-s", "--shared", "--recurse-submodules",
        "--recursive", "--no-recurse-submodules", "--dissociate", "--single-branch",
        "--no-single-branch", "--tags", "--no-tags", "--shallow-submodules", "--no-shallow-submodules",
        "--remote-submodules", "--no-remote-submodules", "--sparse", "--reject-shallow",
        "--no-reject-shallow", "--also-filter-submodules", "-4", "--ipv4", "-6", "--ipv6")),
        frozenset((
            "-b", "--branch", "-o", "--origin", "--depth", "-j", "--jobs", "--filter",
            "--shallow-since", "--shallow-exclude", "--reference", "--reference-if-able",
            "--separate-git-dir", "--revision", "--ref-format", "--server-option", "-u",
            "--upload-pack"))),
    "ls-remote": (frozenset((
        "-h", "--heads", "-b", "--branches", "-t", "--tags", "--refs", "-q", "--quiet", "--exit-code",
        "--get-url", "--symref")),
        frozenset(("--upload-pack", "--exec", "--sort", "-o", "--server-option"))),
    "fetch": (_GIT_FETCH_LONE, _GIT_FETCH_VALUED),
    "pull": (_GIT_FETCH_LONE | frozenset((
        "-r", "--rebase", "--no-rebase", "--ff", "--no-ff", "--ff-only", "--squash", "--no-squash",
        "--commit", "--no-commit", "-e", "--edit", "--no-edit", "--stat", "--no-stat", "--autostash",
        "--no-autostash", "--verify", "--no-verify", "--signoff", "--no-signoff",
        "--allow-unrelated-histories", "--verify-signatures", "--no-verify-signatures", "--log",
        "--no-log", "-S", "--gpg-sign", "--no-gpg-sign")),
        _GIT_FETCH_VALUED | frozenset(("-s", "--strategy", "-X", "--strategy-option", "--cleanup"))),
}
# Options of `git clone` that can send it somewhere else than the repository
# it names: a setting, a template that carries settings, a bundle to fetch.
_GIT_CLONE_REDIRECTS = ("--config", "--template", "--bundle-uri")


def _git_named(sub, args):
    """The repository a `git clone`, `ls-remote`, `fetch` or `pull` names: its
    first operand. None when there is none, or when it cannot be told which
    word it is, or whether it is the only one contacted: an option this does
    not know stands before it and may take it, or, for a `fetch` or a `pull`,
    stands anywhere (git reads an option after the operands too)."""
    lone, valued = _GIT_NAMING_OPTS.get(sub, (frozenset(), frozenset()))
    retval, known = None, sub in _GIT_NAMING_OPTS
    i = 0
    while known and i < len(args):
        t = args[i]
        if t == "--":
            retval = retval if retval is not None else (args[i + 1] if i + 1 < len(args) else None)
            break
        if not t.startswith("-"):
            retval = t if retval is None else retval
            if sub in ("clone", "ls-remote"):
                break
            i += 1
        elif t in valued:
            i += 2
        elif t in lone or (t.startswith("--") and "=" in t and t.split("=", 1)[0] in lone | valued):
            i += 1
        else:
            known = False
    retval = retval if known else None
    return retval


def _git_worked_out(sub, args):
    """Whether a word that the shell works out is, or may be, the repository
    that a git command contacts. `git clone "$u"` goes where the variable
    says, and no list was asked about it (GHSA-2mg2-67qh-j46g).

    For a `clone`, an `ls-remote`, a `fetch` and a `pull` that is the first
    operand: such a word there, one before it that is not the quoted value of
    an option this knows, and any such word after an option this does not
    know, which may take the word before it. After the repository such a word
    is a directory, a pattern or a refspec. For a `remote`, a `submodule` and
    a subcommand this does not know, it is any word. Not for a push, whose
    destination `_push_refusal` reads, nor for `archive`: GitHub serves no
    `git archive --remote`."""
    lone, valued = _GIT_NAMING_OPTS.get(sub, (frozenset(), frozenset()))
    retval, i = False, 0
    if sub not in _GIT_NAMING_OPTS:
        retval = not (sub in _GIT_LOCAL or sub in ("push", "send-pack", "archive")
                      or all(_fixed(t) for t in args))
        i = len(args)
    while i < len(args) and not retval:
        t = args[i]
        known = t.startswith("--") and "=" in t and t.split("=", 1)[0] in lone | valued
        if t == "--":
            retval = not all(_fixed(w) for w in args[i + 1:i + 2])
            break
        if not _fixed(t):
            # `--depth="$n"` is one word, and the option's.
            retval = not known or SPLIT in t
        elif not t.startswith("-"):
            break
        elif t in valued:
            # Unquoted, the value may bring the repository with it.
            retval = SPLIT in "".join(args[i + 1:i + 2])
            i += 1
        elif not (t in lone or known):
            retval = not all(_fixed(w) for w in args[i + 1:])
            break
        i += 1
    return retval


def _clone_redirect(args):
    """The first of `git clone`'s own words `args` that can send the clone
    somewhere else than the repository it names, or None: `-c`, `--config`,
    `--template`, `--bundle-uri`, under any spelling git takes for them."""
    retval = None
    for t in (args[:args.index("--")] if "--" in args else args):
        name = t.split("=", 1)[0]
        if (re.match(r"-[A-Za-z]*c", t) and not t.startswith("--")) or (
                len(name) >= 3 and any(d.startswith(name) for d in _GIT_CLONE_REDIRECTS)):
            retval = t
            break
    return retval


def _url_forms(word):
    """The texts of `word` that may be a repository's address: the word, and
    the value of a `--name=value`."""
    retval = [word]
    if word.startswith("--") and "=" in word:
        retval.append(word.split("=", 1)[1])
    return retval


def _git_reach(seg):
    """What a git command reaches through the checkout it runs in.

    None for one that reaches only the repository it names: `git clone URL`,
    `git ls-remote URL`, `git fetch URL`, where the URL is the repository
    operand and one that `_GITHUB_URL` reads. A URL anywhere in the command
    used to do, so `git ls-remote origin https://github.com/o/r` asked the
    checkout's own remote unchecked (GHSA-2mg2-67qh-j46g).

    "origin" for a command that contacts no remote, and for a push, whose
    destination `_push_refusal` resolves: the checkout's origin has to be in
    scope, as before. The name of a remote for a `fetch`, a `pull` or an
    `ls-remote` that names the one it contacts: that remote has to be in
    scope as well. "every" for the rest, which may contact any remote of the
    checkout: `git pull` goes where the branch is set to, and that used to be
    checked against `origin` alone."""
    opts, sub, args, odd = _git_parts(seg)
    named = _git_named(sub, args) if all(_fixed(t) for t in args) else None
    if named is not None and _GITHUB_URL.match(named):
        retval = None
    elif sub in _GIT_LOCAL or sub in ("push", "send-pack", "clone") or sub is None:
        # What a clone reads is the word it names, not a remote of the checkout.
        retval = "origin"
    elif sub in ("fetch", "pull", "ls-remote") and named is not None and re.fullmatch(r"[\w.-]+", named):
        retval = named
    elif sub == "remote" and not any(t in ("update", "prune", "show", "set-head") for t in args):
        retval = "origin"
    else:
        retval = "every"
    return retval


def _git_refusal(seg):
    """Why a git command cannot be checked against a GitHub scope, or None.

    A command that contacts a remote, or sets one up (`config`, `remote`), is
    refused when a word of it names github.com in a form `_GITHUB_URL` does
    not read: `https://github.com:443/o/r`, `git://github.com/o/r`,
    `github.com:o/r`. git goes there all the same, and the scope lists were
    never asked (GHSA-2mg2-67qh-j46g). One that contacts a remote is refused
    with a `-c` or `--config-env` too, and a clone with a setting of its own:
    `git clone -c url.<other>.insteadOf=<named> <named>` clones the other.
    And one whose repository the shell works out (`_git_worked_out`)."""
    opts, sub, args, odd = _git_parts(seg)
    start = next((k for k, t in enumerate(seg) if os.path.basename(t) == "git"), len(seg))
    retval = None
    if odd:
        retval = ("git: an option this policy does not know, or a word that the shell works out, "
                  "stands before the subcommand, so it cannot read which subcommand runs, or where")
    elif sub not in _GIT_LOCAL or sub == "config":
        odd_url = next((v for t in seg[start + 1:] for v in _url_forms(t)
                        if _GITHUB_HOST.search(v) and not _GITHUB_URL.match(v)), None)
        if odd_url is not None:
            retval = (f"git: {show_controls(odd_url)} names github.com in a form this policy cannot "
                      "read; write it as https://github.com/OWNER/REPO")
        elif sub != "config" and any(t in ("-c", "--config-env") or t.startswith("--config-env=") for t in opts):
            retval = "git: a config override on a command that contacts a remote cannot be checked"
        elif sub == "clone" and _clone_redirect(args) is not None:
            retval = (f"git clone: {show_controls(_clone_redirect(args))} can send the clone somewhere "
                      "else than the repository it names, so it cannot be checked")
        elif _git_worked_out(sub, args):
            retval = (f"git {sub}: a word that the shell works out when the command runs may be the "
                      "repository it contacts, so it cannot be checked. Write the remote's name or "
                      "the URL")
    return retval


_REMOTE_LINE = re.compile(r"^(\S+)\t(.+?) \((?:fetch|push)\)", re.MULTILINE)


def _git_remotes(cwd, policy=None, only=None):
    """The repository of every remote of the checkout in `cwd` that is on
    GitHub, fetch and push URL alike, after git's own URL rewriting; of the
    remotes named in `only`, when it is given, and of them all when one of
    those names is no remote (it may be a group of them). None when git
    cannot list them, or when one names github.com in a form `_GITHUB_URL`
    does not read."""
    try:
        proc = subprocess.run(["git", "-C", cwd, "remote", "-v"], capture_output=True, text=True,
                              timeout=5, env=_git_env(policy))
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    rows = _REMOTE_LINE.findall(proc.stdout)
    if only is not None and all(name in [row[0] for row in rows] for name in only):
        rows = [row for row in rows if row[0] in only]
    retval = []
    for _name, url in rows:
        m = _GITHUB_URL.match(url)
        if m:
            retval.append(m.group(1))
        elif _GITHUB_HOST.search(url):
            return None
    return retval


_ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.DOTALL)
# Variables that decide where `cd` goes, or which repository and which
# settings git uses. A command that sets one, in any way, is one after which
# this does not know where git runs.
_PLACE_VAR = re.compile(r"(HOME|CDPATH|OLDPWD|PWD|DIRSTACK|XDG_CONFIG_HOME|GIT_[A-Z0-9_]+)(?:=|$)")
# The GIT_ variables that change neither.
_GIT_ENV_PLAIN = frozenset((
    "GIT_TERMINAL_PROMPT", "GIT_PAGER", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_MERGE_AUTOEDIT",
    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE", "GIT_COMMITTER_NAME",
    "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE", "GIT_WORK_TREE", "GIT_OPTIONAL_LOCKS",
    "GIT_LFS_SKIP_SMUDGE", "GIT_INDEX_FILE"))
# Commands after which the words of a command are not all the shell runs, or
# not where it runs them.
_RECAST = frozenset(("alias", "eval", "source", ".", "shopt", "enable"))
# What `set` may be given and leave that so: how errors and tracing go.
# `set -k` makes an assignment of every `NAME=value` on a line, `set -a`
# exports what an expansion assigns, and `set -P` moves `cd` another way.
_SET_PLAIN = frozenset(("pipefail", "errexit", "nounset", "xtrace", "verbose", "noglob", "noclobber",
                        "errtrace", "functrace"))
# Options of a program that runs git or gh for the command (`env`, `sudo`)
# with which it runs somewhere else, or without the variables above.
_ELSEWHERE_OPTS = ("-C", "--chdir", "-i", "--ignore-environment", "-u", "--unset")


def _inner(words):
    """The command `words` from the word that the shell itself runs: without
    the keyword `time`, the assignments, and `command` and `builtin` before
    it, as far as /bin/sh hands the rest on (`time -p cd d`, `command -p --
    cd d`; measured on bash 3.2.57). After another option (`command -v cd`)
    and behind `command time` no `cd` runs, and `time -- cd d` fails: there
    the words are given from that point, and the first is no builtin's
    name."""
    k = 1 + (words[1:2] == ["-p"]) if words[:1] == ["time"] else 0
    while k < len(words) and _ASSIGN.match(words[k]):
        k += 1
    while words[k:k + 1] in (["command"], ["builtin"]):
        k += 1 + (words[k:k + 2] == ["command", "-p"])
        k += words[k:k + 1] == ["--"]
    retval = words[k:]
    return retval


def _set_recasts(args):
    """True unless `set` with the words `args` only changes how errors and
    tracing go (see _SET_PLAIN)."""
    retval, k = False, 0
    while k < len(args) and not retval and _fixed(args[k]) and args[k][:1] in ("-", "+") and args[k] != "--":
        letters = args[k][1:]
        retval = bool(set(letters) - set("euxvfCETo"))
        if "o" in letters:
            k += 1
            retval = retval or args[k:k + 1] == [] or args[k] not in _SET_PLAIN
        k += 1
    # A word that the shell works out may be any option.
    retval = retval or (k < len(args) and not _fixed(args[k]))
    return retval


def _places_var(word):
    """True when `word` names or sets a variable that decides where git runs."""
    m = _PLACE_VAR.match(word)
    retval = bool(m) and m.group(1) not in _GIT_ENV_PLAIN
    return retval


def _home_path(word, home):
    """`word` with a leading `~` or `~/` as the shell expands it; None for
    `~name` and the like, and where there is no home to go by."""
    retval = word
    if word[:1] == "~":
        retval = None
        if home and (word == "~" or word[:2] == "~/"):
            retval = home + word[1:]
    return retval


def _cd_to(args, cur, last, home, cdpath):
    """Where `cd` with the words `args` may leave the shell, from the
    directories `cur` it may be in: a list, with None in it where this cannot
    tell. An option, a second word, a pattern, a word the shell works out and
    a search through CDPATH are all "cannot tell"."""
    if args[:1] == ["--"]:
        args = args[1:]
    word = args[0] if args else "~"
    path = _home_path(word, home) if _fixed(word) else None
    retval = []
    if word == "-" and len(args) == 1:
        retval = list(last) if last else [None]
    elif (len(args) > 1 or path is None or word[:1] == "-" or re.search(r"[*?\[]", word)
            or (cdpath and not os.path.isabs(path) and not re.match(r"\.\.?(?:/|$)", path))):
        retval = [None]
    else:
        for at in cur:
            if at is None:
                new = [None]
            else:
                there = os.path.normpath(os.path.join(at, path))
                # A `cd` to a directory that is not there fails, and the shell
                # stays; unless an earlier part of the command makes it.
                new = [there] if os.path.isdir(there) else [at, there]
            retval += [d for d in new if d not in retval]
    return retval


def _placed(items, policy):
    """[(words, directories)] for every command in `items` that invokes git
    or gh: the directories it may run in, with None among them where this
    cannot tell.

    `items` is what `grant.read` gives. The shell's directory is followed
    through `cd`, `pushd` and `popd`, the way the shell moves: a subshell, a
    part of a pipeline and a background job give theirs back ("("); what
    stands after `&&` or `||`, or in an `if`, may not have run, so the shell
    may be where it was or where that left it ("?", "*"); in a loop a `cd`
    repeats, and after a function, a `source` or a `shopt` nothing is known.
    A command is then checked in every directory it may run in. The earlier
    reading took each `cd` as done, so `cd other; true || cd mine; gh pr
    list` was checked in `mine` and ran in `other` (GHSA-2mg2-67qh-j46g).

    A `cd` to a directory that is not there fails, and leaves the shell, the
    directory `cd -` goes back to and the stack of `pushd` as they were. So
    that directory and the stack are known only after a `cd` that is sure to
    have worked: `cd other; cd mine; cd nowhere; cd -; git push` runs in
    `other`, and the earlier reading checked it in `mine`.

    git's own `-C` and `--git-dir`, and a `GIT_DIR=` before the command, are
    read where git reads them: before the subcommand. Anywhere else such a
    word is an argument, and reading it as the directory let a command name a
    directory it does not run in."""
    from . import tools  # deferred: tools imports this module
    env = tools.child_env(policy)
    home, cdpath = env.get("HOME"), env.get("CDPATH")
    out = []
    cur, last, stack = [cwd_for(policy)], None, []
    frames, loops, lost = [], 0, False
    for it in items:
        if it in ("(", "?", "*", "@"):
            frames.append((it, cur, last, stack, loops))
            loops = 0 if it == "(" else loops + (it == "*")
            lost = lost or it == "@"
            stack = list(stack) if stack is not None else None
            continue
        if it == ")":
            mark, was, was_last, was_stack, loops = frames.pop() if frames else ("(", [None], None, None, 0)
            if mark == "(":
                cur, last, stack = was, was_last, was_stack
            else:
                # What stood there may not have run.
                cur = was + [d for d in cur if d not in was]
                last = last if last == was_last else None
                stack = stack if stack == was_stack else None
            continue
        words = it
        k = next((i for i, w in enumerate(words) if os.path.basename(w) == "git"), None)
        if k is None:
            k = next((i for i, w in enumerate(words) if os.path.basename(w) == "gh"), None)
        if k is None:
            rest = _inner(words)
            name, args = (rest[0], rest[1:]) if rest else (None, [])
            lost = lost or name in _RECAST or (name == "set" and _set_recasts(args))
            if any(_places_var(w) for w in words):
                cur, last, stack = [None], None, None
            elif name == "dirs":
                stack = None
            elif name in ("cd", "pushd", "popd"):
                was = cur
                if name == "popd":
                    sure = bool(stack) and not args
                    cur, stack = (stack[-1], stack[:-1]) if sure else ([None], None)
                elif name == "pushd" and (not args or args[0][:1] in ("+", "-")):
                    cur, stack, sure = [None], None, False
                else:
                    cur = _cd_to(args, cur, last, home, cdpath)
                    sure = None not in cur and not set(cur) & set(was)
                    if name == "pushd":
                        stack = stack + [was] if (sure and stack is not None) else None
                if loops or words[0] == "time":
                    # In a loop it repeats. And `time` is the shell's own
                    # word only where it is written bare; quoted, it is a
                    # program, and the `cd` it runs moves nothing.
                    cur, stack, sure = [None], None, False
                last = was if sure else None
            continue
        dirs = list(cur)
        gitdir = None
        for w in words[:k]:
            m = _ASSIGN.match(w)
            if m and m.group(1) == "GIT_DIR":
                gitdir = m.group(2)
            elif _places_var(w) or w.startswith(_ELSEWHERE_OPTS) or not (
                    _fixed(w) or (_ASSIGN.match(w) and SPLIT not in w)):
                # A variable with a value that the shell works out is still
                # one word, and still that variable.
                dirs = [None]
        chain = []
        if os.path.basename(words[k]) == "git":
            opts, _sub, _args, odd = _git_parts(words[k:])
            for i, t in enumerate(opts):
                if t == "-C" and i + 1 < len(opts):
                    chain.append(opts[i + 1])
                elif t == "--git-dir" and i + 1 < len(opts):
                    gitdir = opts[i + 1]
                elif t.startswith("--git-dir="):
                    gitdir = t.split("=", 1)[1]
            if odd:
                dirs = [None]
        # git goes through each `-C` in turn, and reads `--git-dir` from where
        # the last one leaves it. It follows links as the kernel does.
        steps = [_home_path(t, home) if _fixed(t) else None for t in chain + ([gitdir] if gitdir is not None else [])]
        if lost or None in steps:
            dirs = [None]
        for step in steps:
            dirs = [d if d is None else os.path.realpath(os.path.join(d, step)) for d in dirs]
        out.append((words, dirs))
    retval = out
    return retval


# A GitHub repo named as a URL, in the three forms git accepts for it.
_GITHUB_URL = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?$"
)
# github.com as the host of an address, in any form: with a port, a user,
# another scheme or letter case, a trailing dot, a name under it. What matches
# this and not `_GITHUB_URL` is an address git follows and this cannot read.
_GITHUB_HOST = re.compile(r"(?:^|[/@.])github\.com\.?[:/]", re.IGNORECASE)


def _invokes(tokens, name):
    """True when `name` is invoked, however it is spelled. `/usr/bin/git`,
    `./git` and `git` are one command, and comparing the token verbatim said
    otherwise -- which skipped the whitelist rather than applying it."""
    retval = any(os.path.basename(t) == name for t in tokens)
    return retval


def _tokens(command):
    try:
        retval = shlex.split(command)
    except ValueError:
        retval = command.split()
    return retval


def _fixed(word):
    """True for a word that is all written: no part of it is worked out by
    the shell when the command runs."""
    retval = COMPUTED not in word and SPLIT not in word
    return retval


def _read(command):
    """(items, why) from `grant.read`: the commands as the shell runs them,
    word for word, or None and what stands in the way. The scope checks read
    these words and nothing else (GHSA-2mg2-67qh-j46g)."""
    from . import grant  # deferred: grant imports this module
    retval = grant.read(command)
    return retval


# Programs that run the text they are handed as shell commands, and the
# shell's own words for doing so.
_SHELLS = frozenset(("bash", "sh", "zsh", "dash", "ksh", "ash", "csh", "tcsh", "fish"))
_TEXT_RUNNERS = frozenset(("eval", "alias", "trap"))
_HANDED_OVER = ("a command that hands text to a shell to run (`bash -c`, a shell that reads its "
                "input, `eval`, `alias`, `trap`)")


def _hands_over(cmd):
    """True when the command `cmd` hands text to a shell to run: `eval`,
    `alias`, `trap`, a shell with `-c` wherever it stands in the command
    (`sudo bash -c`, `xargs sh -c`), and a shell that reads its commands
    from its input (`sh <<EOF`, `... | sh`, `bash -s`).

    That text is not read. A here-document used to be, by accident of the
    old lexer, whoever it was for; and reading what `-c` is given would not
    be reading what runs, for `xargs -I{} sh -c 'gh pr view {}'` runs what
    its input makes of the text. `bash build.sh` is not this: what a file
    holds is not in the command at all. Nor is `bash "$dir/build.sh"`: a
    word that the shell works out is taken for the file, as such a word is
    taken for an operand everywhere but in a target's place."""
    rest = _inner(cmd)
    retval = rest[:1] != [] and rest[0] in _TEXT_RUNNERS
    for i, w in enumerate(cmd):
        if retval or os.path.basename(w) not in _SHELLS:
            continue
        args, k, operand, named = cmd[i + 1:], 0, False, False
        while k < len(args) and not operand and not retval:
            t = args[k]
            if not _fixed(t):
                # The file to run, or an option: a `-c` after it still counts.
                named = True
            elif t in ("--rcfile", "--init-file"):
                k += 1
            elif t[:1] in "-+" and len(t) > 1 and not t.startswith("--"):
                retval = t[0] == "-" and bool(set(t[1:]) & set("cs"))
                k += t[-1] in "oO"
            elif not t.startswith("--") and t != "-":
                operand = True
            k += 1
        # With no file to run, a shell reads its commands from its input.
        retval = retval or (not operand and not named and rest[:1] == [w])
    return retval


def _unread(command, names, why, scope):
    """The refusal for a command that `grant.read` does not read, when it
    names one of the programs `names`; else None. No reading of such a
    command is the shell's, so a scope cannot be checked on it."""
    tokens = _tokens(command)
    retval = None
    if any(_mentions(command, n) or _invokes(tokens, n) for n in names):
        retval = (f"this channel's {scope} cannot be checked on a command that this policy cannot read "
                  f"word for word: {why}. Write it as plain commands")
    return retval


# What ends a command for the segment scan: the list and pipe separators, a
# newline, and the edges of a subshell, a `$( )` or a backquote, so that
# `echo ok;gh ...` and `echo $(gh ...)` each give gh a segment of its own.
_SEG_PUNCT = ";&|\n()`"


# git subcommands that change files in the working tree, or what is staged
# there (#540). Not a gate: a card that carries one of these says so in plain
# words, whatever the model wrote about the command.
_TREE_CHANGING_GIT = frozenset({
    "checkout", "switch", "restore", "reset", "clean", "stash", "merge", "rebase",
    "pull", "cherry-pick", "revert", "am", "apply", "rm", "mv",
})
_STASH_READS = frozenset({"list", "show"})
_GIT_OPTS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                                  "--super-prefix", "--attr-source", "--shallow-file"})


def changes_tree(command):
    """The git subcommands in `command` that rewrite files in the folder it
    runs in, in order, e.g. ['checkout']. Empty when there are none. A command
    that will not lex is matched on its text, so the warning errs toward being
    shown."""
    segs = _gh_segment_tokens(command, "git")
    if segs is None:
        found = re.findall(r"(?<![\w.-])git\b[^;&|]*?\b(" + "|".join(
            re.escape(s) for s in sorted(_TREE_CHANGING_GIT)) + r")\b", command)
        return list(dict.fromkeys(found))
    retval = []
    for seg in segs:
        i = next(k for k, t in enumerate(seg) if os.path.basename(t) == "git") + 1
        while i < len(seg) and seg[i].startswith("-"):
            i += 2 if seg[i] in _GIT_OPTS_WITH_VALUE else 1
        if i >= len(seg):
            continue
        sub = seg[i]
        if sub == "stash" and i + 1 < len(seg) and seg[i + 1] in _STASH_READS:
            continue
        if sub in _TREE_CHANGING_GIT and sub not in retval:
            retval.append(sub)
    return retval


# Every ASCII control character but tab and newline. The grant layer never
# grants a command that holds one (grant.check), and a card shows such a
# command escaped, so an approver sees every byte of it.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

# What stands, in the words `grant.read` gives the scope checks, for a part of
# a word that the shell works out when the command runs. COMPUTED is a part
# inside double quotes: the word stays one word. SPLIT is a part outside them:
# the word may become several, or none, so what follows it may not stand where
# it is written. No real word holds either: `read` takes no command with a
# control character in it.
COMPUTED = "\x00"
SPLIT = "\x01"

CONTROL_NOTICE = ("This command contains control characters, so it is shown as an escaped "
                  "string literal (\\r is a carriage return, \\x1b an escape, \\\\ a "
                  "backslash). Read it on the host before approving.")


def show_controls(text):
    """`text` as a card shows it. Unchanged unless it holds a CONTROL
    character; then the whole of it as a Python string literal, where every
    control byte, backslash and invisible character is spelled out, so no two
    different commands can look alike. Only the display changes."""
    retval = repr(text) if CONTROL.search(text) else text
    return retval

def tree_warning(command):
    """One plain sentence for an approval card when `command` changes files in
    the folder it runs in, else None (#540). Written for an approver who does
    not use git, and independent of the model's own description."""
    subs = changes_tree(command)
    if not subs:
        return None
    retval = ("This command CHANGES FILES in the folder it runs in (git "
              + ", ".join(subs) + "): files there are overwritten or staged, and "
              "anyone working in that folder sees the change. It is not a read.")
    return retval


def _mentions(command, name):
    """True when `name` appears as a word anywhere in the raw text, glued to a
    separator or not. Over-reports on purpose (`grep gh f` counts): it only
    decides whether the repo checks run, and shlex keeps `ok;gh` one word."""
    retval = re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", command) is not None
    return retval


def _gh_segment_tokens(command, name="gh"):
    """The segments of `command` that invoke gh, each a token list, or None
    when the command cannot be split into segments. Only `changes_tree` reads
    these now, for what a card says: this lexer is not the shell's, so no
    check goes by it (GHSA-2mg2-67qh-j46g; see `_read`).

    The repo scans in `_gh_repos` read a `-R` value and a positional
    `owner/repo`. Run over the whole command, they read other commands'
    arguments as gh's: `jq . app/data.json` beside a `gh run list` was refused
    as repo 'app/data.json', and `grep -R pat dir; gh pr list` would read `pat`
    as one. A newline separates commands as `;` does, which `shlex.split` alone
    treats as plain whitespace."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=_SEG_PUNCT)
        lex.whitespace = " \t\r"
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return None
    out, seg = [], []
    for t in tokens + [";"]:
        if t and set(t) <= set(_SEG_PUNCT):
            if _invokes(seg, name):
                out.append(seg)
            seg = []
        else:
            seg.append(t)
    retval = out
    return retval


def _check_github(command, policy):
    tokens = _tokens(command)
    # By basename: `/usr/bin/git push` and `./gh api ...` are the same commands
    # as `git` and `gh`, and an exact token match answered "no git here" to
    # both, skipping the whitelist entirely. Pre-dates #150 and #186; found by
    # the third adversarial pass on #195.
    scoped = bool(policy.get("github_repos")) or "github_write" in policy
    if not scoped or not any(_invokes(tokens, n) or _mentions(command, n) for n in ("gh", "git")):
        return (True, "")
    # The words the shell runs, and nothing else (GHSA-2mg2-67qh-j46g). The
    # checks below used to read the text with a lexer of their own, which
    # took a quoted `;` for the end of a command and a `#` inside a word for
    # a comment; a command it read one way and the shell another went to a
    # repository that no list was asked about. A command that cannot be read
    # word for word is refused: no other reading of it is the shell's.
    items, unread = _read(command)
    if items is None:
        return (False, _unread(command, ("gh", "git"), unread, "GitHub scope"))
    cmds = [it for it in items if isinstance(it, list)]
    if any(_hands_over(cmd) for cmd in cmds):
        return (False, f"this channel's GitHub scope cannot be checked on {_HANDED_OVER} when the "
                       "command names git or gh. Run the commands themselves")
    words = [w for cmd in cmds for w in cmd]
    gh_cmds = [cmd for cmd in cmds if _invokes(cmd, "gh")]
    git_cmds = [cmd for cmd in cmds if _invokes(cmd, "git")]
    # Reads are scoped by `github_repos`; writes by `github_write` when the
    # policy sets it, else by `github_repos` as before (#497). A command that
    # writes is checked whole against the write scope: every target it names,
    # read or write, has to be in it.
    is_write = any(_gh_writes(cmd) for cmd in gh_cmds) or any(_git_writes(cmd) for cmd in git_cmds)
    if is_write and "github_write" in policy:
        allowed = policy.get("github_write") or []
        if not allowed:
            return (False, "this channel may not write to GitHub (github_write is empty)")
    else:
        allowed = policy.get("github_repos") or []
    scope = "github_write" if (is_write and "github_write" in policy) else "github_repos"
    if not allowed or not (gh_cmds or git_cmds):
        return (True, "")

    def _in_scope(repo):
        # GitHub owner and repo names are case-insensitive, so `mine/*` has to
        # admit `MINE/Repo`; the comparison was case-sensitive and refused it.
        r = repo.lower()
        return any(fnmatch.fnmatch(r, pat.lower()) for pat in allowed)

    def _out(repo):
        star = (" (`*` is the part the command leaves to the token: name the owner and the "
                "repository)") if "*" in repo else ""
        if repo == "*/*":
            star = " (the command may reach every repository the token does)"
        retval = f"repo '{repo}' not in this channel's {scope} {allowed}{star}"
        return retval

    # A git command that names a GitHub URL outright (`git ls-remote
    # git@github.com:o/r`, `git push https://github.com/o/r`) targets that
    # repo, not the checkout's origin -- and since #122 every channel's git
    # carries the operator's credential over https, so the named repo is what
    # the whitelist has to be checked against. Every such word of the whole
    # command, whichever command it stands in: it may be handed to git.
    for w in (words if git_cmds else []):
        for form in _url_forms(w):
            m = _GITHUB_URL.match(form)
            if m and not _in_scope(m.group(1)):
                return (False, _out(m.group(1)))
    gh_repos, gh_unresolvable, gh_api_bare, gh_unsure = [], False, False, False
    for w in (words if gh_cmds else []):
        # `export GH_REPO=o/r; gh pr list` retargets gh from another command,
        # so such a value is one more target to check. So does a `GH_REPO` or
        # `GH_HOST` that a command sets in a way this does not read (`read
        # GH_REPO`, `unset GH_HOST`): then where gh goes is not known.
        m = re.fullmatch(r"(GH_REPO|GH_HOST)(?:=(.*))?", w, re.DOTALL)
        if m and m.group(2) is None:
            return (False, f"a command that names {m.group(1)} may change where gh goes; "
                           "blocked by channel policy")
        if m and m.group(1) == "GH_HOST" and m.group(2) != "github.com":
            return (False, "GH_HOST: this channel's GitHub scope is for github.com; another host "
                           "cannot be checked against it")
        if m and m.group(1) == "GH_REPO":
            name = _gh_repo_arg(m.group(2))
            gh_unresolvable = gh_unresolvable or name is None
            gh_repos += [name] if name else []
    # Where each command runs, and what it has to find there: "origin" when
    # the checkout's own repository has to be in scope, "every" when each of
    # its remotes has to be, and the name of a remote when that one has to be.
    need = {}
    pushes = []
    for cmd, dirs in _placed(items, policy):
        levels = set()
        if _invokes(cmd, "gh"):
            if _gh_head(cmd) is None:
                # Which subcommand runs decides what the command reaches, and
                # which scope applies to it.
                return (False, "gh: an option before the subcommand, so this policy cannot read "
                               "which subcommand runs; put options after it")
            noun, action = _gh_head(cmd)[:2]
            start = next(k for k, t in enumerate(cmd) if os.path.basename(t) == "gh")
            if noun == "repo" and action in ("clone", "fork") and "--" in cmd and _clone_redirect(
                    cmd[cmd.index("--") + 1:]) is not None:
                # What follows `--` goes to `git clone`.
                return (False, "gh repo: an option after `--` can send the clone somewhere else than "
                               "the repository it names, so it cannot be checked")
            hosts = _gh_option_values(cmd, start + 1, ("-h", "--hostname") if noun in ("auth", "config")
                                      else ("--hostname",))
            if any(h != "github.com" for h in hosts):
                return (False, "gh --hostname: this channel's GitHub scope is for github.com; "
                               "another host cannot be checked against it")
            seg_repos, seg_bad, seg_sure = _gh_repos(cmd)
            gh_repos += seg_repos
            gh_unresolvable = gh_unresolvable or seg_bad
            # A gh command that names a repository, but not where gh is sure
            # to read it, is checked both ways; a refusal over the checkout
            # then says so.
            gh_unsure = gh_unsure or (bool(seg_repos) and not seg_sure)
            # A gh command that names no repo reaches the checkout it runs
            # in. gh picks among that checkout's remotes, and not always
            # `origin`, so each of them has to be in scope.
            levels |= set() if seg_sure else {"every"}
            # Per command, like the targets: an allowed repo named elsewhere
            # says nothing about where this command's `gh api` goes.
            # An api request's repo is its path: `repos/o/r/...`, or the
            # `repos/{owner}/{repo}/...` placeholder gh fills from -R /
            # GH_REPO. A -R or GH_REPO beside any other path -- `graphql`,
            # whose target is a node id in the body -- binds nothing, so it
            # is no evidence of where the request goes (#500 review).
            endpoint = _gh_api_endpoint(cmd)
            api_bound = endpoint is not None and (bool(_GH_API_PATH.match(endpoint)) or (
                seg_sure and endpoint.lstrip("/").startswith("repos/{owner}/{repo}")))
            gh_api_bare = gh_api_bare or (noun == "api" and not api_bound)
        if _invokes(cmd, "git"):
            why = _git_refusal(cmd)
            if why:
                return (False, why)
            levels |= {_git_reach(cmd)} - {None}
            if _git_writes(cmd):
                pushes.append((cmd, dirs))
        for d in (dirs if levels else []):
            need[d] = need.get(d, set()) | levels
    if gh_unresolvable:
        return (False, "gh names a repo path this policy cannot resolve; blocked by channel policy")
    # `gh api` that names no repo -- `gh api graphql`, `gh api user` -- is
    # refused rather than waved through when a whitelist exists. The target may
    # be inside a GraphQL document or absent entirely, and "I could not tell"
    # has to mean no while `github_repos` is set, or the one command that
    # reaches every repo is the one command that is never checked.
    if gh_api_bare:
        return (False, "gh api names no repo this policy can resolve; blocked by channel policy")
    # Every named target, not the first: a command naming two reaches both.
    for repo in gh_repos:
        if not _in_scope(repo):
            return (False, _out(repo))
    # A push is checked against where it actually goes (#500 review).
    for cmd, dirs in pushes:
        why = _push_refusal(cmd, dirs, words, policy, _in_scope, scope, allowed)
        if why:
            return (False, why)
    # Every directory a command runs in that reaches its checkout (#186): a
    # `cd` and a `-C` retarget git identically, and gh too reads the checkout
    # it runs in. Each has to be a checkout whose repository is in scope.
    hint = (" (the gh command may reach the checkout's repository as well as the one it names: "
            "put `-R OWNER/REPO` right after the subcommand)") if gh_unsure else ""
    for d, levels in need.items():
        repo = _git_origin(d) if d is not None else None
        if not repo:
            return (False, f"target github repo undeterminable; blocked by channel policy{hint}")
        if not _in_scope(repo):
            return (False, _out(repo) + hint)
        remotes = []
        if levels - {"origin"}:
            remotes = _git_remotes(d, policy, None if "every" in levels else levels - {"origin"})
        if remotes is None:
            return (False, "a remote of this checkout is not one this policy can read; "
                           f"blocked by channel policy{hint}")
        for repo in remotes:
            if not _in_scope(repo):
                return (False, _out(repo) + " (a remote of the checkout the command runs in)" + hint)
    return (True, "")


def _git_env(policy=None):
    """The environment git runs with in this channel's commands, so a push
    destination is resolved exactly the way execution resolves it (#500
    review): tools.child_env, which layers the policy's passthrough and `env`
    over gitcfg's entries."""
    if policy is None:
        retval = {**os.environ, **gitcfg.env()}
        return retval
    from . import tools  # deferred: tools imports this module
    retval = tools.child_env(policy)
    return retval


def _rewrite(url, rules, push=True):
    """`url` after git's `url.<base>.pushInsteadOf` / `insteadOf` rewriting:
    the longest matching prefix wins, and for a push a pushInsteadOf match
    comes first. `rules` is [(kind, base, prefix)]."""
    for kinds in ((("pushinsteadof",) if push else ()), ("insteadof",)):
        best = None
        for kind, base, prefix in rules:
            if kind in kinds and url.startswith(prefix) and (best is None or len(prefix) > len(best[1])):
                best = (base, prefix)
        if best:
            return best[0] + url[len(best[1]):]
    return url


def _url_rules(cwd, policy=None):
    """[(kind, base, prefix)] from the effective config in `cwd`, or None."""
    try:
        proc = subprocess.run(["git", "-C", cwd, "config", "--get-regexp", r"^url\..*insteadof$"],
                              capture_output=True, text=True, timeout=5, env=_git_env(policy))
    except Exception:
        return None
    if proc.returncode not in (0, 1):
        return None
    rules = []
    for line in proc.stdout.splitlines():
        key, _, prefix = line.partition(" ")
        base, _, kind = key[len("url."):].rpartition(".")
        rules.append((kind.lower(), base, prefix))
    return rules


def _push_refusal(seg, dirs, words, policy, in_scope, scope, allowed):
    """Why a git command that may write to a remote cannot be allowed, or
    None. `seg` is its words, `dirs` the directories it may run in, and
    `words` every word of the whole command.
    Every push destination is resolved the way git will resolve it: a named
    URL after rewriting, and a push that names no URL through every remote's
    push URLs. A config override or a GIT_* variable on the command could
    change either, so a push carrying one is refused; so is one whose
    destination is not a GitHub repository this policy can name."""
    if any(re.match(r"GIT_\w*(?:=|$)", w) for w in words):
        return "git push: a GIT_* variable on a push cannot be checked"
    # The same from the policy itself: a GIT_* name it injects (GIT_DIR,
    # GIT_CONFIG_*, ...) can select the repository or rewrite its remotes.
    injected = sorted(n for n in list((policy.get("env") or {}).keys())
                      + list(policy.get("env_passthrough") or []) if n.startswith("GIT_"))
    if injected:
        return f"git push: this channel's policy sets {injected[0]}, which can change where a push goes"
    opts, sub, args, odd = _git_parts(seg)
    dest, upto = _push_dest(seg)
    # A word that may turn into several words can bring a destination of its
    # own, wherever it stands before the one that is written.
    if (dest is not None and not _fixed(dest)) or any(SPLIT in t for t in args[:upto]):
        return ("git push: its destination is worked out by the shell when the command runs, "
                "so it cannot be checked")
    for d in dirs:
        if d is None:
            return "git push: this policy cannot tell which checkout the push runs in"
        rules = _url_rules(d, policy)
        if rules is None:
            return "git push: could not read this checkout's URL rewrites"
        remotes = _remote_names(d, policy)
        if remotes is None:
            return "git push: could not read this checkout's remotes"
        if dest is None:
            # No destination named: git picks one from config; every
            # remote's push URLs are checked rather than guessing which.
            targets = _git_push_targets(d, policy)
            if targets is None:
                return "git push: a remote's push URL is not a GitHub repo this policy can name"
        elif dest in remotes:
            targets = _git_push_targets(d, policy, only=dest)
            if targets is None:
                return f"git push: remote {dest}'s push URL is not a GitHub repo this policy can name"
        else:
            # A URL, a path or a shorthand: resolved exactly as named,
            # after rewriting; anything that is not a GitHub repo refuses.
            m = _GITHUB_URL.match(_rewrite(dest, rules))
            if not m:
                return f"git push: {dest} does not resolve to a GitHub repository"
            targets = [m.group(1)]
        for r in targets:
            if not in_scope(r):
                return f"repo '{r}' not in this channel's {scope} {allowed}"
    return None


# Variables that choose the account, the profile or the settings aws runs with.
_AWS_IDENTITY = frozenset((
    "AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE",
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_ROLE_ARN",
    "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI"))
_AWS_PROFILE_OPT = re.compile(r"(?<![\w-])--p(?:r(?:o(?:f(?:i(?:l(?:e)?)?)?)?)?)?[=\s]+([^\s;&|)]+)")


def _check_aws(command, policy):
    prof = policy.get("aws_profile")
    if not prof:
        return (True, "")
    # The text first, as before: it also finds a profile named inside a
    # string that is handed to another shell (`sh -c 'aws ... --profile x'`).
    # Every one, not the first: aws takes the last `--profile` it is given.
    # And under every spelling: aws accepts any unambiguous prefix of an
    # option's name, so `--p prod` is `--profile prod` (GHSA-2mg2-67qh-j46g).
    for m in _AWS_PROFILE_OPT.finditer(command):
        named = m.group(1).strip("'\"")
        if named != prof:
            return (False, f"aws --profile override to '{named}' blocked (channel allows '{prof}')")
    if "AWS_PROFILE=" in command or "AWS_DEFAULT_PROFILE=" in command:
        return (False, "inline AWS_PROFILE override blocked")
    # Then the words the shell runs (GHSA-2mg2-67qh-j46g): the text does not
    # show an option whose name is quoted (`"--profile" prod`, `--pro""file`),
    # nor the other variables that choose an account.
    items, unread = _read(command)
    if items is None:
        retval = (True, "")
        if "AWS_" in command or _unread(command, ("aws",), unread, "aws_profile"):
            retval = (False, _unread(command, ("aws",), unread, "aws_profile")
                      or f"this channel's aws_profile cannot be checked on a command that this policy "
                         f"cannot read word for word: {unread}. Write it as plain commands")
        return retval
    cmds = [it for it in items if isinstance(it, list)]
    if any(_hands_over(cmd) for cmd in cmds) and (_mentions(command, "aws") or "AWS_" in command):
        return (False, f"this channel's aws_profile cannot be checked on {_HANDED_OVER} when the "
                       "command names aws. Run the commands themselves")
    for cmd in cmds:
        for i, w in enumerate(cmd):
            name, eq, value = w.partition("=")
            if name in _AWS_IDENTITY:
                # Set, or only named: `unset AWS_PROFILE` and `read
                # AWS_PROFILE` change it as an assignment does.
                return (False, f"a command that sets or names {name} may change the account aws uses; "
                               f"blocked (channel allows the profile '{prof}')")
            if len(name) >= 3 and "--profile".startswith(name):
                named = value if eq else (cmd[i + 1] if i + 1 < len(cmd) else "")
                if named != prof:
                    return (False, f"aws --profile override to '{show_controls(named)}' blocked "
                                   f"(channel allows '{prof}')")
    return (True, "")


# A URL's authority, from any scheme. Stops where the authority does -- at '/',
# '?', '#', whitespace or a quote -- because `curl https://example.com?x=1`
# contacts example.com, and a host of "example.com?x=1" would match nothing and
# card a fetch the channel was given.
_URL_HOST = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.\-]*://([^/\s'\"`?#]+)")

_EGRESS_VERBS = ("curl", "wget")

# Flags that turn a fetch into an upload (#222). #149 wrote down its own premise
# -- "a `curl -X POST` is already mutating and already parks" -- and on
# voitta-yolt 1.6.0 that premise is false in the worst direction: curl's rule
# default was `safe` there, so `curl -d@/etc/passwd https://<allow-listed host>`
# came back `safe`, and `safe` short-circuits to execute() without the grant
# layer ever being consulted. Not "grant vouched for it": grant never saw it.
# 2.0.0 moved the default to `ask`, so the exposure is exactly a deployment
# running a classifier older than that -- which the version floor does not
# prevent, because preflight only warns.
#
# So this stops depending on the classifier having caught them. A request body
# is an upload; "read-only" in #149's sense is about this machine, and the host
# being allow-listed says where bytes may go, not that bytes may go.
_BODY_FLAGS_LONG = (
    "--data", "--data-raw", "--data-binary", "--data-urlencode", "--data-ascii",
    "--json", "--form", "--form-string", "--upload-file", "--request",
    # wget's spellings
    "--post-data", "--post-file", "--body-data", "--body-file", "--method",
)
# ...and the short forms, which is where the care goes. In a short-option
# cluster every character is an option letter, so `-sXPOST` and `-d@f` are the
# same option as `-X POST` and `-d @f` -- that is the bug voitta-yolt#156 fixed
# upstream, and repeating it here would reopen this hole one spelling over.
# Case matters: `-d` is data but `-D` dumps headers, `-F` is form but `-f` is
# fail, `-T` uploads but `-t` does not, `-X` sets the method but `-x` is a proxy.
# Ordinary curl is unaffected -- `-sSfL`, `-fsSL`, `-I`, `-o`, `-v` contain none
# of these four letters.
#
# Per verb, because the same letters mean different things. wget spells every
# body option long (`--post-data`, `--body-file`), and its short flags collide
# head-on: `-d` is debug, `-T` is a timeout, `-F` is --force-html. Carrying
# curl's letters across would card ordinary wget use for nothing.
_BODY_LETTERS = {"curl": frozenset("dFTX"), "wget": frozenset()}

# Options that source further options or URLs from a file, which this layer
# cannot read -- so what the command does is not what the command says.
# Measured: a config file containing `data = "@/tmp/x"` makes curl POST that
# file, and curl itself prints "POST is already inferred" while the argv scan
# sees only `-K`. Same for a destination: an `output` line took effect from a
# file that never appeared in argv.
#
# `-i` is the reason this is per-verb too: wget's reads a URL list, curl's is
# --include and is everywhere. Getting that backwards would card every
# `curl -i` on the box.
_INDIRECT_LONG = ("--config", "--input-file")
_INDIRECT_LETTERS = {"curl": frozenset("K"), "wget": frozenset("i")}


def _long_hit(token, names):
    retval = token in names or any(token.startswith(n + "=") for n in names)
    return retval


def _upload_reason(verb, tokens):
    """Why this fetch is not read-only, or None.

    Refuses on the letter rather than pairing it with its value. Deciding which
    letter in a cluster consumes what is precisely the reasoning that produced
    the upstream matcher bug, and the cost of not doing it is one approval card
    for `curl -X GET`, an unusual spelling of a thing that needs no body."""
    body = _BODY_LETTERS.get(verb, frozenset())
    indirect = _INDIRECT_LETTERS.get(verb, frozenset())
    retval = None
    for t in tokens:
        if _long_hit(t, _BODY_FLAGS_LONG):
            retval = "fetch carries a request body (upload), so it is not read-only"
            break
        if _long_hit(t, _INDIRECT_LONG):
            retval = f"fetch takes options or URLs from a file ({t}), so what it does is not visible here"
            break
        if t.startswith("-") and not t.startswith("--"):
            letters = set(t[1:])
            if letters & body:
                retval = "fetch carries a request body (upload), so it is not read-only"
                break
            if letters & indirect:
                retval = f"fetch takes options or URLs from a file ({t}), so what it does is not visible here"
                break
    return retval

# git talks to a remote over https without any of the above (#149 review). Only
# these subcommands do: `git log --grep https://x` names a URL and contacts
# nothing, and carding it would be a guard inventing work.
_GIT_NET_SUBS = ("clone", "fetch", "pull", "push", "ls-remote", "submodule", "remote")


def _host_of(authority):
    """The host inside a URL authority: userinfo dropped, port dropped, IPv6
    literal kept whole. `https://evil.test@example.com/` contacts example.com,
    which is why userinfo goes before the port split rather than after."""
    hostport = authority.rsplit("@", 1)[-1]
    if hostport.startswith("["):          # [2001:db8::1]:443 -- the colons are the address
        retval = hostport[: hostport.index("]") + 1] if "]" in hostport else hostport
        return retval.lower()
    retval = hostport.split(":", 1)[0].lower()
    return retval


def _git_subcommand(tokens):
    """The subcommand in a `git` invocation, skipping git's own flags and the
    values of the two that take one."""
    retval = None
    i = len(tokens)
    for n, t in enumerate(tokens):
        if os.path.basename(t) == "git":
            i = n + 1
            break
    while i < len(tokens):
        t = tokens[i]
        if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--attr-source",
                 "--shallow-file"):
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        retval = t
        break
    return retval


def check_egress(command, policy):
    """(ok, reason) for the network reach of a read-only command (#149).

    `curl` and `wget` are read-only to YOLT, so they auto-run with no card, to
    any host, and so does `git ls-remote https://<anywhere>`. Everything else that leaves the box -- `nc`, `ssh`, `scp`, a
    `curl -X POST` -- is already mutating and already parks. That left one
    uncarded path off the machine, and the sandbox cannot help: it confines the
    filesystem, not the network. What is left to send is whatever the channel
    may legitimately read, which is its own tree -- a project `.env` or
    `terraform.tfvars` is one `cat` and one `curl` away.

    So a fetch is allowed without a card only when every host it names is in
    the channel's `allow_domains`. Anything else is *mutating*, not blocked: it
    parks for a trusted user, who can say yes. A channel with no
    `allow_domains` cards every fetch, which is the honest default -- the
    alternative is a built-in list that is wrong for somebody.

    The same applies to the git subcommands that contact a remote; the ones
    that do not (`git log --grep https://x`) are left alone.

    A host has to be statically visible in the command, which means a scheme.
    `curl example.com` and `curl "$URL"` park rather than being guessed at:
    this is a textual guard like `exclude`, and it says so instead of pretending
    to parse a shell."""
    tokens = _tokens(command)
    fetches = any(os.path.basename(t) in _EGRESS_VERBS for t in tokens)
    if not fetches and any(os.path.basename(t) == "git" for t in tokens):
        fetches = _git_subcommand(tokens) in _GIT_NET_SUBS
    if not fetches:
        return (True, "")
    # Before the host check, and deliberately not subject to it: an allow-listed
    # host says where bytes may go, not that bytes may go (#222). Scanned from
    # the first fetch verb so a body-shaped flag belonging to an earlier command
    # in a chain -- `grep -d skip x && curl https://ok` -- does not card the
    # fetch. Over-matching past that point is left alone: it costs a card, which
    # is the direction this is allowed to be wrong in.
    _first = next((i for i, t in enumerate(tokens)
                   if os.path.basename(t) in _EGRESS_VERBS), None)
    if _first is not None:
        _why = _upload_reason(os.path.basename(tokens[_first]), tokens[_first + 1:])
        if _why:
            return (False, _why)
    hosts = [_host_of(h) for h in _URL_HOST.findall(command)]
    if not hosts:
        return (False, "fetch: no statically known host (use an explicit https:// URL)")
    for host in hosts:
        if not host_allowed(host, policy):
            return (False, f"fetch to '{host}' is not in this channel's allow_domains")
    return (True, "")


def host_of_url(url):
    """The host inside a URL, or None. Public because the grant layer resolves
    a git remote's configured URL when the command itself names no host
    (#253) -- one parser for "which host is this", not two."""
    m = _URL_HOST.search(url or "")
    if m:
        retval = _host_of(m.group(1))
        return retval
    # scp-style, which git accepts for ssh remotes: user@host:path
    m = re.match(r"^[^/\s]*@([^:/\s]+):", url or "")
    retval = _host_of(m.group(1)) if m else None
    return retval


def host_allowed(host, policy):
    """Is this host in the channel's `allow_domains` (#149)?

    The shell's answer: every route that fetches from a command line asks
    this. `web_fetch` asks `read_allowed`, which falls back to this same list
    and the same matching when a policy sets no `read_domains` (#62, #434)."""
    retval = _matches(host, policy.get("allow_domains"))
    return retval


def read_key(policy):
    """The policy key that decides which hosts `web_fetch` may read (#434):
    `read_domains` when the policy sets it, even to an empty list, else
    `allow_domains`, so a policy that never names it behaves as before."""
    retval = "read_domains" if "read_domains" in (policy or {}) else "allow_domains"
    return retval


def read_allowed(host, policy):
    """May `web_fetch` read this host (#434)? A separate list from the shell's,
    because the two routes are not equally dangerous: `web_fetch` refuses
    inward addresses, connects to the address it checked, follows no redirect
    and sends no body, while a shell `curl` does none of that. Only
    `web_fetch` reads this; every shell route stays on `host_allowed`."""
    retval = _matches(host, (policy or {}).get(read_key(policy)))
    return retval


def _matches(host, patterns):
    allowed = [p.lower() for p in (patterns or [])]
    retval = any(fnmatch.fnmatch((host or "").lower(), pat) for pat in allowed)
    return retval


def _norm_path(p, base):
    p = os.path.expanduser(os.path.expandvars(p))
    if not os.path.isabs(p):
        p = os.path.join(base, p)
    retval = os.path.normpath(p)
    return retval


def _check_exclude(command, policy):
    """Textual guard against a command touching an excluded subtree (#55).

    Not the containment -- that is the sandbox (#116, sandbox.py), which denies
    the same paths in the kernel and so also catches a symlink or a path the
    shell resolves at runtime. This runs first to block the obvious textual
    cases (`cat ~/src/myproject/private/x`, `cd <excluded>`) with a reason the agent can
    read, instead of a bare "Operation not permitted" from the shell."""
    excludes = policy.get("exclude") or []
    if not excludes:
        return (True, "")
    base = cwd_for(policy)
    ex_norm = [_norm_path(p, base) for p in excludes]
    for tok in _tokens(command):
        if "/" not in tok and "~" not in tok:
            continue  # not path-shaped; skip
        cand = _norm_path(tok, base)
        for ex in ex_norm:
            if cand == ex or cand.startswith(ex + os.sep):
                return (False, f"'{tok}' resolves under excluded path {ex}")
    return (True, "")


def _check_self(command, policy):
    """Block a command that names this deployment's own config or policy file
    (#147).

    Writing one is a capability change -- the policy file is `cwd`,
    `allow_read`/`allow_write`, `exclude`, `env` and `env_passthrough` -- and
    the grant layer would run it as an ordinary in-tree write, with no card,
    whenever a channel's cwd is the directory shmobster was started from.

    This is the readable reason, not the defence: it matches tokens, so a
    shell variable, a glob or an `sh -c` hides the path from it. The sandbox
    denies both operations on both files in the kernel (sandbox.py), which is
    what actually holds. This runs first so the agent is told why instead of
    reading "Operation not permitted" off a shell.

    Reads are refused as well as writes, and deliberately: the values are
    `${VAR}` references rather than literals (#73), but a config value is not
    something this agent posts into a channel under any circumstances.
    Changing a channel's policy has a route already -- set_policy, trusted
    users only."""
    if not config.SELF_FILES:
        return (True, "")
    base = cwd_for(policy)
    for tok in _tokens(command):
        if "/" not in tok and "." not in tok:
            continue  # neither path-shaped nor a bare filename
        cand = os.path.realpath(_norm_path(tok, base))
        if cand in config.SELF_FILES:
            return (False, f"'{tok}' is this deployment's own config; use set_policy to change a policy")
    return (True, "")


# Which argument a writing verb actually writes (#174 review). "A spine path
# appears next to a write verb" is not the question: `cp workspace/SOUL.md
# backup.md` reads the spine and writes somewhere else, and `sed -n 1,5p
# workspace/SOUL.md` writes nothing at all. Getting this wrong blocks ordinary
# work in the deployment's own tree, which is a guard nobody keeps.
#
# Verb list mirrors grant.FS_VERBS by hand rather than importing it: grant
# imports this module, so the arrow goes one way. A verb missing here costs a
# readable message, not the denial -- the sandbox is what holds.
def _write_targets(tokens):
    """The paths this command writes, as written. Best effort by design."""
    targets = set()
    for i, tok in enumerate(tokens):
        if tok in (">", ">>") and i + 1 < len(tokens):
            targets.add(tokens[i + 1])
    if not tokens:
        return targets
    verb = os.path.basename(tokens[0])
    args = [t for t in tokens[1:] if not t.startswith("-")]
    if verb in ("cp", "mv", "ln", "install") and len(args) >= 2:
        targets.add(args[-1])           # ... SOURCE DEST
    elif verb in ("tee", "touch"):
        targets.update(args)            # every file argument is written
    elif verb == "chmod":
        targets.update(args[1:])        # the mode is not a path
    elif verb == "sed" and any(t == "-i" or t.startswith("-i") for t in tokens):
        targets.update(args[1:])        # in place only; the script is not a path
    elif verb == "dd":
        targets.update(t.split("=", 1)[1] for t in tokens if t.startswith("of="))
    retval = targets
    return retval


def _check_spine(command, policy):
    """Block a command that writes the agent's own standing prompt (#174).

    `spine.load_system_prompt()` reads these files into the system prompt every
    turn, and when the bundled `./workspace` sits inside a channel's tree the
    grant layer runs `tee workspace/SOUL.md` as an ordinary in-tree write, with
    no card. That is not widening the envelope, it is editing the instructions
    that say how to behave inside it -- including the ones about being honest
    about what has been read (#134). #130 already refuses a channel `skills`
    entry under a writable root for the same reason; this is that hazard with a
    shorter path.

    Writes only, and only where the spine is the *target*. The spine is the
    agent's persona, not a secret, and a channel reads and copies its own tree
    legitimately: `cat workspace/SOUL.md`, `grep terse workspace/SOUL.md >
    /tmp/out` and `cp workspace/SOUL.md backup.md` all pass, because none of
    them writes the spine."""
    paths = spine.files()
    if not paths:
        return (True, "")
    base = cwd_for(policy)
    for tok in _write_targets(_tokens(command)):
        if os.path.realpath(_norm_path(tok, base)) in paths:
            return (False, f"'{tok}' is this agent's own standing prompt; it changes "
                           f"by a human edit or a PR, not from a channel")
    return (True, "")


def check(command, policy):
    for fn in (_check_github, _check_aws, _check_exclude, _check_self, _check_spine):
        ok, reason = fn(command, policy)
        if not ok:
            return (False, reason)
    return (True, "")
