"""Confine a command to the channel's tree with macOS sandbox-exec (#116).

The channel policy's `cwd` used to be only the working directory: nothing
stopped an absolute path elsewhere, a symlink inside the tree pointing out of
it, or a path the shell resolves at runtime -- for reads or for writes. The
textual `exclude` guard in policy.py says so in its own docstring ("NOT a
sandbox"). This is the sandbox.

Every command -- YOLT-safe, granted, or approved -- runs as
`sandbox-exec -p <profile> /bin/sh -c <command>` with a seatbelt profile built
per channel from its policy:

- writes: the channel cwd, its sibling `<cwd>.worktrees/` (the worktree
  convention puts a branch worktree next to the repo, not under it), the temp
  dir, a few devices (`/dev/null` and the like), a few caches under $HOME the
  toolchain insists on, and the policy's own `allow_write`;
- reads: denied under /Users, /Volumes and /dev -- every home, /Users/Shared,
  every mounted drive, every other device -- except the tree, the writable
  caches, the config files git/gh need, those few devices, and the policy's
  own `allow_read`. The system roots
  (/usr, /opt/homebrew, /Library, /System, /private/etc) stay readable: the
  toolchain lives there and is the same for every channel;
- the policy's `exclude` paths are denied last, so they win.

Allowances are per channel, in the policy, never global, and never for a
credential: a file a channel can read, a read-only `cat` posts into Slack
without a card. Secrets reach a channel through the keychain (gh), the
channel's own `env`, or not at all -- git runs over https so ~/.ssh is never
granted (gitcfg.py). Relative entries in `exclude`, `allow_read` and
`allow_write` resolve against the channel cwd, the way policy._norm_path does.

Seatbelt matches on the resolved vnode path, which is what makes symlinks
unable to escape and why every path here goes through realpath first (`/tmp`
is `/private/tmp` to the kernel). Verified on Darwin 25: a write outside the
allowed subpath and a write through a symlink that resolves outside it both
fail with "Operation not permitted".

Fail closed: if sandbox-exec cannot be found the command does not run. The
sandbox answers *where* a command may reach; approval (approvals.py) answers
*may it run at all*; policy.check answers *is it in scope*. Three gates,
each enforced on every command.

Not contained: the network. `git push`, `gh`, `aws`, `curl -X POST` are
external effects, and they stay behind the approval card."""
import os
import shutil
import sys
import tempfile

from . import config, policy, spine

# Under $HOME, readable by default: what git and gh read on every invocation,
# and the toolchain roots. Nothing here holds a secret: gh's token is in the
# keychain (hosts.yml carries only the login), git never touches ~/.ssh
# (gitcfg.py), and ~/.aws is absent because credentials there are file-borne.
_HOME_READ = (
    "~/.gitconfig",
    "~/.gitignore_global",
    "~/.config/gh",
    "~/.nvm",
    "~/.local",
)

# Under $HOME, read+write by default: caches the toolchain fails without
# (npm's _cacache and _logs, node-gyp, pip). Caches, not project data.
_HOME_WRITE = (
    "~/.npm",
    "~/.cache",
    "~/Library/Caches",
)

_SYSTEM_WRITE = (
    "/private/tmp",
)

# Read-denied wholesale; the allows below carve the channel's own paths back
# out. Not $HOME alone: /Users/Shared and every other home are just as far
# outside the tree, and a mounted drive is where the data someone did not
# mean to expose tends to live. And /dev: an attached disk image is a raw device
# there that the user can read, with everything /Volumes hides.
_DENY_READ = (
    "/Users",
    "/Volumes",
    "/dev",
)

# gh keeps its token in the keychain, and then hosts.yml holds only the
# login. Where the keychain is unavailable gh writes the token into this
# file instead -- and a read-only cat of it would post the token into Slack.
# When that is the case the file is denied to every channel: gh is then
# unauthenticated in the sandbox rather than a leak. Fixed by `gh auth login`
# on a host with a working keychain.
_GH_HOSTS = "~/.config/gh/hosts.yml"


def gh_file_backed():
    """True when gh's hosts.yml carries a token."""
    retval = False
    try:
        with open(os.path.expanduser(_GH_HOSTS), "r") as f:
            retval = "oauth_token:" in f.read()
    except OSError:
        retval = False
    return retval


def _real(path, base=None):
    """realpath of a policy path: ~ and $VARS expanded, a relative entry
    taken against `base` (the channel cwd), never the process cwd."""
    p = os.path.expanduser(os.path.expandvars(path))
    if base is not None and not os.path.isabs(p):
        p = os.path.join(base, p)
    retval = os.path.realpath(p)
    return retval


def _quote(path):
    # Seatbelt string literals: backslash and double quote are the escapes.
    retval = '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return retval


def _under(path, root):
    retval = path == root or path.startswith(root + os.sep)
    return retval


def _ancestors(path, stop):
    """Every directory from `path`'s parent up to and including `stop`.
    Traversal into an allowed subpath needs metadata on each parent, and the
    deny roots are otherwise fully denied."""
    retval = []
    cur = os.path.dirname(path)
    while _under(cur, stop) and cur != os.sep:
        retval.append(cur)
        if cur == stop:
            break
        cur = os.path.dirname(cur)
    return retval


def _git_root(path):
    """The nearest directory at or above `path` holding a `.git`, or None."""
    cur = os.path.realpath(path)
    retval = None
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            retval = cur
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return retval


def self_roots():
    """What this agent runs from, as realpaths: its own checkout, its venv, its
    state, log and trajectory files, and the voitta-yolt checkout it asks for a
    verdict. No channel may write any of them, whatever its tree covers.

    A channel's tree is the operator's choice, and a wide one -- a parent of
    several repos -- can contain the deployment itself. The grant layer vouches
    for an in-tree write on the verb, so without this a `sed -i` on the
    classifier is granted as an in-tree write and changes the verdict on the
    very next command (it is spawned per call), and a `tee` into this package
    or its venv runs unconfined at the next restart. SELF_FILES and the spine
    cover single files; this covers the code that reads them."""
    from . import state, trajectory  # deferred: both are leaves, kept off import order
    pkg = os.path.dirname(os.path.realpath(__file__))
    out = [_git_root(pkg) or pkg]
    if sys.prefix != sys.base_prefix:
        out.append(os.path.realpath(sys.prefix))
    out.append(os.path.realpath(state._PATH))
    out.append(os.path.realpath(trajectory._DIR))
    if config.LOG_PATH:
        out.append(os.path.dirname(_real(config.LOG_PATH)))
    if config.YOLT_CLASSIFIER:
        classifier = _real(config.YOLT_CLASSIFIER)
        # Its checkout when it has one; otherwise only its own directory, never
        # a parent guessed from the layout -- a stub in $TMPDIR would take the
        # whole temp dir with it.
        out.append(_git_root(os.path.dirname(classifier)) or os.path.dirname(classifier))
    retval = list(dict.fromkeys(out))
    return retval


def _has_terminal():
    """True when this process has a controlling terminal: it runs in the
    foreground, and `/dev/tty` is the terminal of whoever started it."""
    try:
        os.close(os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY))
        retval = True
    except OSError:
        retval = False
    return retval


def _devices():
    """The profile's lines on /dev, after the channel's own allows.

    First the devices Apple's base profile (system.sb) opens to every sandboxed
    process, and the names in /dev, which ttyname(3) reads. Then the terminals:
    they belong to the operator's user, so a command could write into one, or
    read what is typed there. They stay denied when an `allow_read` or
    `allow_write` covers all of /dev. A command may still make a terminal of its
    own (`script`, `expect`): opening ptmx gives a process an extension for the
    new one, and `/dev/tty` is that one, unless this process has a terminal
    itself."""
    retval = [
        '(allow file-read* (regex #"^/dev(/(stdin|stdout|stderr|random|urandom|autofs_nowait))?$"))',
        '(allow file-read* file-write* (regex #"^/dev/(null|zero|dtracehelper|fd(/.*)?)$"))',
        '(deny file-read* file-write* (regex #"^/dev/(tty[^.]|pty|console)"))',
        '(allow file-read* file-write* (literal "/dev/ptmx")'
        ' (require-all (regex #"^/dev/ttys[0-9]+$") (extension "com.apple.sandbox.pty")))',
        f'({"deny" if _has_terminal() else "allow"} file-read* file-write* (literal "/dev/tty"))',
    ]
    return retval


def roots(pol):
    """(write_paths, read_paths, deny_roots) for a channel policy, all
    realpaths. read_paths excludes what is already in write_paths."""
    cwd = _real(policy.cwd_for(pol))
    writes = [cwd, cwd + ".worktrees", _real(tempfile.gettempdir())]
    writes += [_real(p) for p in _SYSTEM_WRITE]
    writes += [_real(p) for p in _HOME_WRITE]
    writes += [_real(p, cwd) for p in (pol.get("allow_write") or [])]
    reads = [_real(p) for p in _HOME_READ]
    reads += [_real(p, cwd) for p in (pol.get("allow_read") or [])]
    writes = list(dict.fromkeys(writes))
    reads = [p for p in dict.fromkeys(reads) if p not in writes]
    deny = [_real(p) for p in _DENY_READ]
    retval = (writes, reads, deny)
    return retval


def profile(pol):
    """The seatbelt profile for one channel policy. Later rules win."""
    writes, reads, deny = roots(pol)
    cwd = _real(policy.cwd_for(pol))
    excludes = [_real(p, cwd) for p in (pol.get("exclude") or [])]
    # Credentials per user (#338) are only per user if nothing on the host
    # answers for the operator instead. Without GH_TOKEN, gh -- and git, whose
    # helper is gh (gitcfg.py) -- falls back to the operator's login, read from
    # the keychain through securityd; dropping a name from `env` does not stop
    # that, and the command can unset any variable that tried to. So a channel
    # with `user_env` loses the keychain itself, and gh's hosts file with it.
    # Measured on Darwin 25: `security find-generic-password` goes from found
    # to "not found" (44); gh with GH_TOKEN, curl, git and python over https
    # are unaffected (trust evaluation is trustd, not securityd).
    # The keychain files are under /Users, already denied, but an `allow_read`
    # could reopen them; the exclude deny is last and wins.
    per_user = bool(pol.get("per_user_env") or pol.get("user_env"))
    if gh_file_backed() or per_user:
        excludes.append(_real(_GH_HOSTS))
    if per_user:
        excludes.append(_real("~/Library/Keychains"))
    meta = set()
    for p in writes + reads:
        for root in deny:
            if _under(p, root):
                meta.update(_ancestors(p, root))
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        "(allow file-write* " + " ".join(f"(subpath {_quote(p)})" for p in writes) + ")",
        "(deny file-read* " + " ".join(f"(subpath {_quote(p)})" for p in deny) + ")",
    ]
    if meta:
        lines.append(
            "(allow file-read-metadata "
            + " ".join(f"(literal {_quote(p)})" for p in sorted(meta))
            + ")"
        )
    lines.append(
        "(allow file-read* "
        + " ".join(f"(subpath {_quote(p)})" for p in writes + reads)
        + ")"
    )
    lines += _devices()
    # After the write allow, so it wins: this deployment's own config and
    # policy files are neither readable nor writable from a channel, whatever
    # its cwd (#147). Before the `exclude` deny rather than after it only so
    # that the channel's own exclusions stay the profile's last word; two
    # denies do not compete.
    #
    # `file-write*` is the whole write surface, not just open-for-write:
    # verified on Darwin 25 that `mv`, `cp`, `sed -i` (which renames its temp
    # over the target), `rm`, `ln -sf`, a hardlink-then-rename, and the same
    # through `sh -c` or a shell variable all fail with "Operation not
    # permitted" and leave the file byte-identical. That is what makes the
    # textual guard in policy.py a courtesy message rather than the defence.
    #
    # The read deny costs a "Operation not permitted" line from `ls -l` and
    # `git status` on these two files and nothing else -- measured -- and buys
    # the read half the same independence from text matching.
    # Literals, not subpaths: they are files, realpath'd once at load, and an
    # absent path (no policy file yet, inline back-compat) still resolves, so
    # planting one later is denied too.
    if config.SELF_FILES:
        lines.append(
            "(deny file-read* file-write* "
            + " ".join(f"(literal {_quote(p)})" for p in config.SELF_FILES)
            + ")"
        )
    # The agent's own standing prompt (#174): write-denied, read left alone.
    # It is re-read into the system prompt every turn, so an in-tree write to it
    # is the shortest path there is to changing how the agent behaves; it is
    # also not a secret, and a channel greps its own tree.
    _spine = spine.files()
    if _spine:
        lines.append(
            "(deny file-write* "
            + " ".join(f"(literal {_quote(p)})" for p in _spine)
            + ")"
        )
    # The deployment's own code, venv, runtime files and classifier: read left
    # alone, writes denied (see self_roots). A channel whose tree IS the live
    # checkout keeps git working -- `git worktree add` and a commit in a
    # worktree write the main `.git/` -- so that gitdir is carved back, but
    # only where the channel could already write it; an allow here must not
    # widen anyone. The hooks/config deny below still wins inside it.
    _self = self_roots()
    lines.append(
        "(deny file-write* " + " ".join(f"(subpath {_quote(p)})" for p in _self) + ")"
    )
    _gitdirs = [os.path.join(p, ".git") for p in _self
                if os.path.isdir(os.path.join(p, ".git"))
                and any(_under(os.path.join(p, ".git"), w) for w in writes)]
    if _gitdirs:
        lines.append(
            "(allow file-write* " + " ".join(f"(subpath {_quote(p)})" for p in _gitdirs) + ")"
        )
    # git's own directory is not data, it is code git will run (#184). The
    # grant layer vouches for an in-tree write on the verb alone, and `.git/`
    # is in the tree, so `tee .git/hooks/pre-commit` + `chmod +x` + `git commit`
    # -- three commands the layer already grants -- executed arbitrary code with
    # no card. Writing `.git/config` reaches the same place without a commit:
    # `diff.external` runs on the next `git diff --ext-diff`, which is a read.
    # #183 refused that command spelled as `git -c diff.external=CMD`; refusing
    # the flag while leaving the file writable would close the door and leave
    # the window.
    #
    # Regexes rather than literals because the tree has more than one gitdir:
    # the channel's repo, every worktree under `<cwd>.worktrees`, each
    # `config.worktree` beside them, and `.git/modules/<name>/` for a submodule,
    # whose hooks and config are a second copy of exactly this hazard one level
    # down -- hence `(.+/)?` rather than an anchored `hooks/`.
    #
    # The regexes above match paths, and a rename moves a directory without
    # writing any path beneath it: `mv d .git` with `d/config` and `d/hooks/`
    # already inside installs both, and so does `mv d .git/hooks`. So the
    # entries that decide WHICH repository, config and hooks git loads are
    # frozen too -- created, overwritten, deleted or renamed, never from inside
    # the sandbox: every `.git` (a checkout's directory, a worktree's pointer
    # file), a `hooks` directory under one, a linked worktree's admin
    # directory and its `commondir` and `gitdir` files, a submodule's
    # gitdir, and the `worktrees` and `modules` directories holding them --
    # renaming a prebuilt container over either swaps every entry inside. The grant layer validates a worktree's pointer before a command
    # runs (#344); this is what keeps it the pointer git reads when the
    # command does, including after an earlier write in the same command.
    #
    # The cost: `git init`, `git clone`, `git worktree add/remove/prune` and
    # `git submodule add` fail in a channel, approved or not. An operator runs
    # those. (clone already failed here: it writes `.git/config`.)
    #
    # Deliberately NOT all of `.git/`: `git add` and `git commit` are granted
    # and have to write `index`, `objects` and `refs`. Denying those would
    # break the grant layer's own local-write tier rather than the hazard.
    lines.append(
        "(deny file-write* "
        + " ".join((
            r'(regex #"/\.git/(.+/)?hooks/")',
            r'(regex #"/\.git/(.+/)?config$")',
            r'(regex #"/config\.worktree$")',
            r'(regex #"/\.git$")',
            r'(regex #"/\.git/(modules/.+/)?hooks$")',
            r'(regex #"/\.git/(modules/.+/)?worktrees/[^/]+$")',
            r'(regex #"/\.git/(modules/.+/)?worktrees/[^/]+/(commondir|gitdir)$")',
            # A repository's own `commondir` redirects git to another common
            # directory, and that one's config (#500 review).
            r'(regex #"/\.git/(modules/.+/)?commondir$")',
            r'(regex #"/\.git/(modules/.+/)?modules/[^/]+$")',
            r'(regex #"/\.git/(modules/.+/)?(worktrees|modules)$")',
        ))
        + ")"
    )
    # The state file's interprocess lock (#440): neither readable nor writable.
    # flock needs only an open descriptor, and a read-only one will do, so a
    # write deny alone would still let a command hold the lock -- and every
    # state write fails closed while it does. Verified on Darwin 25: with this
    # literal denied, opening it with "r" or "a" and flocking, `ln` (hard) to
    # it, opening it through a symlink, and `mv` of it all fail with
    # "Operation not permitted". Both spellings: the path as state.py opens it
    # (its directory resolved) and its realpath, which differ only when the
    # lock is itself a symlink. After every allow above, so none re-opens it.
    from . import state  # deferred: a leaf, kept off import order
    _lock = os.path.abspath(state.lock_path())
    _locks = dict.fromkeys((
        os.path.join(os.path.realpath(os.path.dirname(_lock)), os.path.basename(_lock)),
        os.path.realpath(_lock),
    ))
    lines.append(
        "(deny file-read* file-write* "
        + " ".join(f"(literal {_quote(p)})" for p in _locks)
        + ")"
    )
    # Claude Code sessions' messaging sockets, and the one shmobster binds for
    # their replies (#542), in every channel whatever its policy. Channel
    # commands run as the operator's own user, which is all either socket
    # checks: without this, `run_shell` could message a session no grant
    # covers, or forge a session's reply. Verified on Darwin 25: a connect
    # under this rule fails with "Operation not permitted".
    from . import peers  # deferred, like state above
    _socks = dict.fromkeys(_real(d) for d in peers.CLAUDE_SOCK_DIRS + (peers.SOCK_DIR,))
    lines.append(
        "(deny network-outbound "
        + " ".join(f"(remote unix-socket (subpath {_quote(p)}))" for p in _socks)
        + ")"
    )
    # A writable root is granted as `(subpath ROOT)`, which matches ROOT itself,
    # so a command could rename or delete the root directory and recreate its
    # path as a symlink: the NEXT command's profile realpath's that path and
    # bakes the symlink's target in as the allowed subpath, reaching outside the
    # channel tree, past the deny on /Users and /Volumes. After every write
    # allow, so it wins: deny unlink of each writable root literal. The root's
    # own directory entry cannot be removed or renamed, so it cannot be swapped,
    # while every write to its contents stays allowed (the subpath allow), and
    # `mkdir <cwd>.worktrees` (a create, not an unlink) and `git worktree
    # add`/`remove` (they touch children) are unaffected. A read-only root needs
    # no rule: it is not writable, so it cannot be unlinked to begin with.
    lines.append(
        "(deny file-write-unlink "
        + " ".join(f"(literal {_quote(p)})" for p in writes)
        + ")"
    )
    if per_user:
        lines.append('(deny mach-lookup (global-name "com.apple.SecurityServer") '
                     '(global-name "com.apple.securityd.xpc"))')
    if excludes:
        lines.append(
            "(deny file-read* file-write* "
            + " ".join(f"(subpath {_quote(p)})" for p in excludes)
            + ")"
        )
    retval = "\n".join(lines) + "\n"
    return retval


def wrap(command, pol, network=True, writes=True):
    """argv that runs `command` confined to the channel's tree. Raises
    RuntimeError when the sandbox is unavailable -- the caller must not fall
    back to running unconfined. `network=False` also denies every socket, for
    a caller that runs nothing that should reach anywhere (gitstate's probes,
    a command granted as local, #651). `writes=False` also denies writes in the
    channel's own roots, for a command granted as a read; the temp directory
    and /dev/null stay writable, since bash backs a heredoc with a temp file and
    a read may send its errors to /dev/null. The caller gives the command no
    stdin: an open descriptor is past the profile, and in a foreground run it is
    the operator's terminal.

    `(deny network*)` covers Unix sockets as well: measured on Darwin 25, an
    ssh-agent and the DNS resolver are both refused, so a host name does not
    resolve ("Could not resolve host"), and a socket left open to a local daemon
    cannot be used to reach anywhere else."""
    exe = shutil.which("sandbox-exec")
    if not exe:
        raise RuntimeError(
            f"sandbox-exec not found on {sys.platform}; refusing to run unconfined (#116)"
        )
    prof = profile(pol) + ("" if network else "(deny network*)\n")
    if not writes:
        # Last, so it also wins over the live checkout's `.git` carve-back.
        cwd = _real(policy.cwd_for(pol))
        own = [cwd, cwd + ".worktrees"] + [_real(p, cwd) for p in (pol.get("allow_write") or [])]
        prof += "(deny file-write* " + " ".join(f"(subpath {_quote(p)})" for p in dict.fromkeys(own)) + ")\n"
    retval = [exe, "-p", prof, "/bin/sh", "-c", command]
    return retval
