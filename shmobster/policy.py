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


# gh issue/pr options that take a value, so their value is not the selector.
_GH_ITEM_VALUE_FLAGS = frozenset((
    "-R", "--repo", "-b", "--body", "-F", "--body-file", "-t", "--title", "-c", "--comment",
    "-l", "--label", "-a", "--assignee", "-m", "--milestone", "-B", "--base", "-H", "--head",
    "-r", "--reviewer", "-p", "--project", "-T", "--template", "--add-label", "--remove-label",
    "--add-assignee", "--remove-assignee", "--add-reviewer", "--remove-reviewer",
    "--add-project", "--remove-project", "-s", "--state", "-L", "--limit", "-q", "--jq",
    "--json", "-S", "--search", "--reason", "-A", "--author"))


def _gh_item_selector(tokens):
    """The issue or PR operand of `gh issue|pr <action> <selector>`, or None."""
    start = next((k for k, t in enumerate(tokens) if os.path.basename(t) == "gh"), None)
    if start is None:
        return None
    words, i = [], start + 1
    while i < len(tokens):
        t = tokens[i]
        if t in _GH_ITEM_VALUE_FLAGS:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        words.append(t)
        if len(words) == 3:
            break
        i += 1
    retval = words[2] if len(words) == 3 and words[0] in ("issue", "pr") else None
    return retval


def _gh_repos(tokens):
    """(repos, unresolvable) for a `gh` command.

    **Every** target named, not the first one found. A command can name two --
    `gh api repos/other/secret/issues -R mine/repo` -- and returning either one
    alone lets the other through: whichever is checked, the command still
    reaches the one that was not. So they are all collected and the caller
    requires all of them to be in scope.

    `unresolvable` is True when a target is named in a way this cannot read: a
    path with a `..` segment in it, where the repo the text shows is not
    necessarily the repo the request reaches."""
    repos = []
    unresolvable = False
    for i, t in enumerate(tokens):
        # `GH_REPO=o/r gh issue list` -- an environment prefix retargets the
        # whole command, and shlex hands it to us as an ordinary token.
        if t.startswith("GH_REPO="):
            repos.append(t.split("=", 1)[1])
        elif t in ("-R", "--repo") and i + 1 < len(tokens):
            repos.append(tokens[i + 1])
        elif t.startswith("--repo="):
            repos.append(t.split("=", 1)[1])
        elif t.startswith("-R") and len(t) > 2:
            repos.append(t[2:])
    # `gh api repos/o/r/...` reaches any repo the token reaches, which is the
    # whole of this issue: read or write, and never through -R. Not gated on
    # the literal `api` token -- a user-defined `gh alias` expands to it inside
    # gh, so the word need never appear here. We are already inside a `gh`
    # command, so a token spelling `repos/OWNER/REPO` is an API path rather
    # than a coincidence.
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
    # An issue or PR given as its URL names its repo (#505 review) -- in the
    # selector position only (the first operand after `issue|pr <action>`,
    # past option values), never a URL quoted in a body or comment.
    sel = _gh_item_selector(tokens)
    m = _GH_ITEM_URL.match(sel or "")
    if m:
        repos.append(m.group(1))
    if not repos:
        # positional owner/repo, e.g. `gh repo view owner/repo` -- only for
        # `gh repo`, whose operand it is. Anywhere else an owner/repo-shaped
        # word is a title, a body or a path, not a target (#505 review).
        start = next((k for k, t in enumerate(tokens) if os.path.basename(t) == "gh"), None)
        nouns = [t for t in tokens[(start or 0) + 1:] if not t.startswith("-")][:1]
        if nouns == ["repo"]:
            for t in tokens[1:]:
                if re.match(r"^[\w.-]+/[\w.-]+$", t):
                    repos.append(t)
                    break
    return (repos, unresolvable)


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
    if start is None:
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
    "ls-remote", "ls-tree", "merge", "merge-base", "mv", "name-rev", "notes", "pull",
    "range-diff", "read-tree", "rebase", "reflog", "remote", "reset", "restore", "rev-list",
    "rev-parse", "revert", "rm", "shortlog", "show", "show-branch", "show-ref", "sparse-checkout",
    "stash", "status", "switch", "symbolic-ref", "tag", "update-index", "update-ref", "var",
    "verify-commit", "verify-tag", "version", "whatchanged", "worktree", "write-tree",
))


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
        if t in _GH_VALUE_FLAGS:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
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


def _push_operand(seg):
    """The destination a `git push` segment names -- `--repo=<r>` or the first
    operand after `push` -- or None when it names none (#500 review)."""
    start = next((k for k, t in enumerate(seg) if os.path.basename(t) == "git"), None)
    if start is None:
        return None
    try:
        i = seg.index("push", start) + 1
    except ValueError:
        try:
            i = seg.index("send-pack", start) + 1
        except ValueError:
            return None
    while i < len(seg):
        t = seg[i]
        if t.startswith("--repo="):
            return t.split("=", 1)[1]
        if t == "--repo" and i + 1 < len(seg):
            return seg[i + 1]
        if t == "--":
            return seg[i + 1] if i + 1 < len(seg) else None
        if t in _PUSH_VALUE_OPTS:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        return t
    return None


def _git_writes(seg):
    """Whether a `git` segment may change a remote repository: `push` and
    `send-pack`, and any subcommand not known to be local or a fetch."""
    start = next((k for k, t in enumerate(seg) if os.path.basename(t) == "git"), None)
    if start is None:
        return True
    i = start + 1
    while i < len(seg):
        t = seg[i]
        if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"):
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        return t not in _GIT_NOT_REMOTE_WRITES
    return False


_SEGMENT_BREAK = frozenset(("&&", "||", ";", "|", "&"))


def _git_dirs(tokens, base):
    """Every directory a git/gh command in this line would actually run in.

    Not every directory the line *visits*: `pushd vendor && popd && git push`
    runs git at home, and recording `vendor` as a target refuses work that
    never touched it. So the line is walked as segments, the shell's directory
    is tracked across them, and a directory is recorded only where a git or gh
    command sits.

    Four spellings retarget such a command and all of them were reachable past
    an earlier version of this check (#150, #186): `cd`/`pushd` move the shell,
    while `-C`, `--git-dir`/`--work-tree` and their `GIT_DIR=`/`GIT_WORK_TREE=`
    environment forms retarget one command without moving anything. git chains
    its own `-C` options -- `git -C a -C b` is `a/b` -- and only where the
    chain ends is a target."""
    def _resolve(d, at):
        d = os.path.expanduser(d)
        p = os.path.normpath(d if os.path.isabs(d) else os.path.join(at, d))
        # A gitdir names its worktree's parent; `git -C` wants the worktree.
        if os.path.basename(p) == ".git":
            p = os.path.dirname(p)
        return p

    segments = [[]]
    for raw in tokens:
        if raw in _SEGMENT_BREAK:
            segments.append([])
            continue
        segments[-1].append(raw)

    out = []
    cur = base
    last = None
    stack = []
    subshell = []
    for raw_seg in segments:
        if not raw_seg:
            continue
        # A subshell runs in its own directory and gives it back: after
        # `(cd vendor && ls)` the parent shell has not moved. Counting the
        # parentheses is what keeps `(cd x; ls); git push` and
        # `(cd x && ls) && git push` answering the same -- they used to differ,
        # which is worse than either answer alone.
        opens = len(raw_seg[0]) - len(raw_seg[0].lstrip("("))
        closes = len(raw_seg[-1]) - len(raw_seg[-1].rstrip(")"))
        for _ in range(opens):
            subshell.append(cur)
        seg = [t.lstrip("({;&|").rstrip(")") for t in raw_seg]
        verb = seg[0]
        def _close():
            for _ in range(closes):
                if subshell:
                    return subshell.pop()
            return None

        if verb == "popd":
            if stack:
                cur = stack.pop()
            _back = _close()
            if _back is not None:
                cur = _back
            continue
        if verb in ("cd", "pushd"):
            if verb == "pushd":
                stack.append(cur)
            prev = cur
            # `cd` with no argument, or `cd ~`, is home -- the same rule the
            # grant layer's own cd tracking uses. `cd -` is the last place the
            # shell was.
            if len(seg) == 1 or seg[1] == "~":
                cur = os.path.expanduser("~")
            elif seg[1] == "-":
                cur = last if last is not None else cur
            else:
                cur = _resolve(seg[1], cur)
            last = prev
            _back = _close()
            if _back is not None:
                cur = _back
            continue
        target = None
        i = 0
        while i < len(seg):
            t = seg[i]
            if t == "-C" and i + 1 < len(seg):
                target = _resolve(seg[i + 1], target or cur)
                i += 2
                continue
            if t.startswith("-C") and len(t) > 2:
                target = _resolve(t[2:], target or cur)
            for flag in ("--git-dir", "--work-tree"):
                if t == flag and i + 1 < len(seg):
                    target = _resolve(seg[i + 1], cur)
                elif t.startswith(flag + "="):
                    target = _resolve(t.split("=", 1)[1], cur)
            for var in ("GIT_DIR=", "GIT_WORK_TREE="):
                if t.startswith(var):
                    target = _resolve(t.split("=", 1)[1], cur)
            i += 1
        if any(os.path.basename(t) in ("git", "gh") for t in seg):
            out.append(target or cur)
        _back = _close()
        if _back is not None:
            cur = _back
    return out


# A GitHub repo named as a URL, in the three forms git accepts for it.
_GITHUB_URL = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?$"
)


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


# What ends a command for the segment scan: the list and pipe separators, a
# newline, and the edges of a subshell, a `$( )` or a backquote, so that
# `echo ok;gh ...` and `echo $(gh ...)` each give gh a segment of its own.
_SEG_PUNCT = ";&|\n()`"


def _shell_tokens(command):
    """shlex tokens with the separators split out even where they touch a word
    (`ok;git`, `x&&cd d`), each run as its own token, a newline read as `;`.
    `_git_dirs` walks segments by those tokens, and `shlex.split` leaves them
    glued, which hid a `-C` or `cd` from it. None if the text will not lex."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";&|\n")
        lex.whitespace = " \t\r"
        lex.whitespace_split = True
        raw = list(lex)
    except ValueError:
        return None
    retval = []
    for t in raw:
        if t and set(t) <= set(";&|\n"):
            t = t if t in _SEGMENT_BREAK else ";"
        retval.append(t)
    return retval


# git subcommands that change files in the working tree, or what is staged
# there (#540). Not a gate: a card that carries one of these says so in plain
# words, whatever the model wrote about the command.
_TREE_CHANGING_GIT = frozenset({
    "checkout", "switch", "restore", "reset", "clean", "stash", "merge", "rebase",
    "pull", "cherry-pick", "revert", "am", "apply", "rm", "mv",
})
_STASH_READS = frozenset({"list", "show"})
_GIT_OPTS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})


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
    when the command cannot be split into segments. Kept apart, because each
    segment's positional repo is its own target (#425 review): concatenated,
    `gh repo view a/b; gh repo view c/d` read as naming only `a/b`.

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
    # Reads are scoped by `github_repos`; writes by `github_write` when the
    # policy sets it, else by `github_repos` as before (#497). A command that
    # writes is checked whole against the write scope: every target it names,
    # read or write, has to be in it.
    is_write = _github_write(command, tokens)
    if is_write and "github_write" in policy:
        allowed = policy.get("github_write") or []
        if not allowed:
            return (False, "this channel may not write to GitHub (github_write is empty)")
    else:
        allowed = policy.get("github_repos") or []
    scope = "github_write" if (is_write and "github_write" in policy) else "github_repos"
    if not allowed:
        return (True, "")
    # By basename: `/usr/bin/git push` and `./gh api ...` are the same commands
    # as `git` and `gh`, and an exact token match answered "no git here" to
    # both, skipping the whitelist entirely. Pre-dates #150 and #186; found by
    # the third adversarial pass on #195.
    is_gh = _invokes(tokens, "gh") or _mentions(command, "gh")
    is_git = _invokes(tokens, "git") or _mentions(command, "git")
    if not (is_gh or is_git):
        return (True, "")
    # A git command that names a GitHub URL outright (`git ls-remote
    # git@github.com:o/r`, `git push https://github.com/o/r`) targets that
    # repo, not the checkout's origin -- and since #122 every channel's git
    # carries the operator's credential over https, so the named repo is what
    # the whitelist has to be checked against.
    def _in_scope(repo):
        # GitHub owner and repo names are case-insensitive, so `mine/*` has to
        # admit `MINE/Repo`; the comparison was case-sensitive and refused it.
        r = repo.lower()
        return any(fnmatch.fnmatch(r, pat.lower()) for pat in allowed)

    named = [m.group(1) for m in (_GITHUB_URL.match(t) for t in tokens) if m] if is_git else []
    for repo in named:
        if not _in_scope(repo):
            return (False, f"repo '{repo}' not in this channel's {scope} {allowed}")
    # A git segment that names no GitHub URL reaches its checkout's origin.
    # Decided per segment (#425 review): an allowed URL in one segment says
    # nothing about `git status` in the next.
    git_segments = _gh_segment_tokens(command, "git") if is_git else []
    if git_segments is None:
        git_segments = [tokens]
    git_bare = any(not any(_GITHUB_URL.match(t) for t in seg) for seg in git_segments)
    gh_segments = _gh_segment_tokens(command) if is_gh else None
    if is_gh and gh_segments is None:
        gh_segments = [tokens]
    gh_repos, gh_unresolvable, gh_tokens = [], False, []
    # A gh segment naming no repo reaches the checkout's origin, which then
    # has to be in scope too, whatever the other segments name.
    gh_bare = False
    gh_api_bare = False
    if is_gh:
        # `export GH_REPO=o/r; gh pr list` may retarget gh from another
        # segment, so such a value is one more target to check -- never the
        # segment's own: `echo GH_REPO=o/r; gh issue list` sets nothing, and
        # counting it would excuse that bare gh from the origin check below.
        exported = [t.split("=", 1)[1] for t in tokens if t.startswith("GH_REPO=")]
        gh_repos += exported
        for seg in gh_segments:
            seg_repos, seg_bad = _gh_repos(seg)
            gh_repos += seg_repos
            gh_unresolvable = gh_unresolvable or seg_bad
            gh_bare = gh_bare or not seg_repos
            # Per segment, like the targets: an allowed repo named elsewhere
            # says nothing about where this segment's `gh api` goes.
            # An api request's repo is its path: `repos/o/r/...`, or the
            # `repos/{owner}/{repo}/...` placeholder gh fills from -R /
            # GH_REPO. A -R or GH_REPO beside any other path -- `graphql`,
            # whose target is a node id in the body -- binds nothing, so it
            # is no evidence of where the request goes (#500 review).
            endpoint = _gh_api_endpoint(seg)
            api_bound = endpoint is not None and (bool(_GH_API_PATH.match(endpoint)) or (
                bool(seg_repos) and endpoint.lstrip("/").startswith("repos/{owner}/{repo}")))
            gh_api_bare = gh_api_bare or ("api" in seg and not api_bound)
            gh_tokens += seg
    if gh_unresolvable:
        return (False, "gh names a repo path this policy cannot resolve; blocked by channel policy")
    # `gh api` that names no repo -- `gh api graphql`, `gh api user` -- is
    # refused rather than waved through when a whitelist exists. The target may
    # be inside a GraphQL document or absent entirely, and "I could not tell"
    # has to mean no while `github_repos` is set, or the one command that
    # reaches every repo is the one command that is never checked.
    if is_gh and gh_api_bare:
        return (False, "gh api names no repo this policy can resolve; blocked by channel policy")
    # Every named target, not the first: a command naming two reaches both.
    for repo in gh_repos:
        if not _in_scope(repo):
            return (False, f"repo '{repo}' not in this channel's {scope} {allowed}")
    # A push is checked against where it actually goes (#500 review), before
    # anything below can return early on an explicit URL.
    push_segs = [seg for seg in (git_segments or []) if _git_writes(seg)] if is_git else []
    if push_segs:
        why = _push_refusal(command, tokens, push_segs, policy, _in_scope, scope, allowed)
        if why:
            return (False, why)
    # Every explicit target is checked above; none of them excuses a segment
    # that named nothing (#425 review). Only when no git or gh segment is
    # bare is the command done.
    if not (git_bare or (is_gh and gh_bare)):
        return (True, "")
    # Every directory the command names, not just the channel's cwd: a `cd`
    # and a `-C` retarget git identically (#186), and gh too reads the
    # checkout it runs in. Each one's origin has to be in scope, because the
    # command reaches all of them.
    _base = cwd_for(policy)
    _dirs = _git_dirs(_shell_tokens(command) or tokens, _base)
    for _d in _dirs:
        _r = _git_origin(_d)
        if _r and not _in_scope(_r):
            return (False, f"repo '{_r}' not in this channel's {scope} {allowed}")
    repo = _git_origin(_dirs[-1] if _dirs else _base)
    if not repo:
        return (False, "target github repo undeterminable; blocked by channel policy")
    if _in_scope(repo):
        return (True, "")
    return (False, f"repo '{repo}' not in this channel's {scope} {allowed}")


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


def _push_refusal(command, tokens, push_segs, policy, in_scope, scope, allowed):
    """Why a command that may write to a remote cannot be allowed, or None.
    Every push destination is resolved the way git will resolve it: a named
    URL after rewriting, and a push that names no URL through every remote's
    push URLs. A config override or a GIT_* variable on the command could
    change either, so a push carrying one is refused; so is one whose
    destination is not a GitHub repository this policy can name."""
    for seg in push_segs:
        if any(t == "--config-env" or t.startswith(("--config-env=", "-c")) for t in seg):
            return "git push: a config override on a push cannot be checked"
        if any(re.match(r"^GIT_\w*=", t) for t in seg):
            return "git push: a GIT_* variable on a push cannot be checked"
    if any(re.match(r"^(?:export\s+)?GIT_\w*=", t) for t in tokens):
        return "git push: a GIT_* variable on a push cannot be checked"
    # The same from the policy itself: a GIT_* name it injects (GIT_DIR,
    # GIT_CONFIG_*, ...) can select the repository or rewrite its remotes.
    injected = sorted(n for n in list((policy.get("env") or {}).keys())
                      + list(policy.get("env_passthrough") or []) if n.startswith("GIT_"))
    if injected:
        return f"git push: this channel's policy sets {injected[0]}, which can change where a push goes"
    base = cwd_for(policy)
    dirs = _git_dirs(_shell_tokens(command) or tokens, base) or [base]
    for d in dirs:
        rules = _url_rules(d, policy)
        if rules is None:
            return "git push: could not read this checkout's URL rewrites"
        remotes = _remote_names(d, policy)
        if remotes is None:
            return "git push: could not read this checkout's remotes"
        for seg in push_segs:
            dest = _push_operand(seg)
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


def _github_write(command, tokens):
    """Whether any git or gh segment of `command` may change GitHub."""
    gh = _gh_segment_tokens(command, "gh") if (_invokes(tokens, "gh") or _mentions(command, "gh")) else []
    git = _gh_segment_tokens(command, "git") if (_invokes(tokens, "git") or _mentions(command, "git")) else []
    # Unparseable segments: assume a write, so the stricter scope applies.
    if gh is None or git is None:
        return True
    retval = any(_gh_writes(seg) for seg in gh) or any(_git_writes(seg) for seg in git)
    return retval


def _check_aws(command, policy):
    prof = policy.get("aws_profile")
    if not prof:
        return (True, "")
    m = re.search(r"--profile[=\s]+(\S+)", command)
    if m and m.group(1) != prof:
        return (False, f"aws --profile override to '{m.group(1)}' blocked (channel allows '{prof}')")
    if "AWS_PROFILE=" in command:
        return (False, "inline AWS_PROFILE override blocked")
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
        if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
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
