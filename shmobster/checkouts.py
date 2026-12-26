"""Where each repository is checked out, for the system prompt (#637).

Without this the agent guessed `repos/<owner>/<name>` and parked a card for a
directory that was not there. The block is a best-effort hint: it reveals
nothing the channel's own commands cannot read, and it grants nothing -- the
gate still decides every command.

git answers, not shmobster. One sandboxed shell per turn, confined like a
granted read (sandbox.wrap with no network and no writes), walks the
candidates -- the working directory, its direct children and
repos/<owner>/<name> -- and asks git for each one's top level and origin URL.
The globs expand inside the sandbox, so an `exclude`d path is refused there
and nothing about it reaches the prompt. Nothing here touches a candidate from
outside the sandbox.

A candidate is listed only when its name is plain name characters, it holds a
real `.git` directory (the gate refuses one whose `.git` is a file), git's top
level is exactly that directory (which also drops symlinked ones), its origin
is a github.com URL, and that repository is in the channel's `github_repos`.
Host-level redirects (an ssh HostName, http.curloptResolve and the like) are
out of scope: the hint names the URL git reports, not where its bytes go.

Any failure -- no sandbox, no git, a timeout, an exit other than 0 -- omits
the whole block, never a partial one. The block goes in the per-turn part of
the system prompt, not the cached part (#606): a clone changes it."""
import fnmatch
import logging
import os
import re
import signal
import subprocess

from . import policy as policy_mod, sandbox

log = logging.getLogger(__name__)

# Candidates asked about, and seconds for the whole scan. The glob order is
# sorted, so a capped scan stops at the same place every turn.
_MAX_CANDIDATES = 40
_SCAN_SECONDS = 5

# Constant text: nothing from the policy or the tree is spliced into it. The
# fields are NUL-separated, so a URL holding a newline cannot forge a record.
# Names outside the plain set are skipped before git sees them. No runnable
# git fails the scan, rather than reading as "none found".
_SCRIPT = r"""
git --version >/dev/null 2>&1 || exit 1
n=0
for d in . ./*/ ./repos/*/*/; do
  d=${d%/}
  d=${d#./}
  case $d in *[!A-Za-z0-9_./-]*|-*) continue ;; esac
  # A real .git directory, as the gate requires: it refuses a checkout whose
  # .git is a file (a submodule, a linked worktree) outside the channel's own.
  { [ -d "$d/.git" ] && [ ! -L "$d/.git" ]; } || continue
  n=$((n+1))
  if [ "$n" -gt __MAX__ ]; then printf '%s\0' '@limit'; break; fi
  top=$(git -C "$d" --no-pager rev-parse --show-toplevel 2>/dev/null) || continue
  url=$(git -C "$d" --no-pager remote get-url origin 2>/dev/null) || continue
  printf '%s\0%s\0%s\0' "$d" "$top" "$url"
done
""".replace("__MAX__", str(_MAX_CANDIDATES))

_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", re.ASCII)
_ORIGIN = re.compile(
    r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?",
    re.ASCII)


def _scan(policy):
    """stdout of the sandboxed scan, or None on any failure."""
    cwd = policy_mod.cwd_for(policy)
    try:
        argv = sandbox.wrap(_SCRIPT, policy, network=False, writes=False)
    except RuntimeError:
        return None
    # The floor environment, as gitstate's probes use: no channel credential,
    # and nothing a scan needs beyond PATH and HOME.
    from . import tools  # tools imports grant, which imports gitstate
    env = {k: v for k, v in os.environ.items()
           if k in tools._BASE_ENV_NAMES or k.startswith(tools._BASE_ENV_PREFIXES)}
    retval = None
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=_SCAN_SECONDS)
        if proc.returncode == 0:
            retval = out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        # The whole group: a hung git is a child of the shell.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.communicate()
        log.info("checkouts: scan timed out after %ss", _SCAN_SECONDS)
    return retval


def _plain(path):
    """Every component of a relative path is a plain name."""
    retval = path == "." or all(_NAME.fullmatch(p) for p in path.split("/"))
    return retval


def checkouts(policy):
    """([(owner/name, path relative to the channel's cwd)], capped), sorted;
    None when the scan failed."""
    out = _scan(policy)
    if out is None:
        return None
    root = os.path.realpath(policy_mod.cwd_for(policy))
    allowed = [p.lower() for p in (policy.get("github_repos") or [])]
    fields = out.split("\0")
    capped = "@limit" in fields
    fields = [f for f in fields if f != "@limit"]
    found = set()
    for i in range(0, len(fields) - 2, 3):
        path, top, url = fields[i], fields[i + 1], fields[i + 2]
        if not _plain(path):
            continue
        if top != (root if path == "." else root + "/" + path):
            continue
        m = _ORIGIN.fullmatch(url)
        if not m or m.group(1) in (".", "..") or m.group(2) in (".", ".."):
            continue
        repo = f"{m.group(1)}/{m.group(2)}"
        if allowed and not any(fnmatch.fnmatch(repo.lower(), pat) for pat in allowed):
            continue
        found.add((repo, path))
    retval = (sorted(found), capped)
    return retval


def prompt_block(policy):
    """The system-prompt block naming the checkouts found, or "" when the scan
    failed or there is nothing to say."""
    result = checkouts(policy)
    if result is None:
        return ""
    found, capped = result
    if not found and not policy.get("github_repos"):
        return ""
    can_clone = not (policy.get("per_user_env") or policy.get("user_env"))
    lines = ["## Repositories checked out here",
             f"Found under the working directory, {policy_mod.cwd_for(policy)}, with paths "
             "relative to it. Use these rather than guessing a path. The scan covers the "
             "working directory, its direct children and repos/<owner>/<name> only, so a "
             "repository missing here may still be somewhere else: look (ls) before you "
             "assume a path, or read it with gh" + (
                 ", or clone it with clone_repo, which puts it at repos/<owner>/<name>."
                 if can_clone else ".")]
    lines += [f"- {repo}: {path}" for repo, path in found] or ["- none found"]
    if capped:
        lines.append(f"- (the scan stopped after {_MAX_CANDIDATES} checkouts; there may be more)")
    retval = "\n".join(lines)
    return retval
