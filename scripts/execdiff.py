#!/usr/bin/env python3
"""Differential test of the grant walk against the real /bin/sh (#650). macOS.

`grant.check` judges a command from a tree-sitter-bash parse and then hands the
original string to /bin/sh. The decision is sound only while both read the
string the same way. For each command this asks both sides:

- the walk: did `grant.check` grant it, and which segments did the walker
  judge (verb and literal words), recorded by wrapping `_Walker._segment`;
- the shell: which programs did /bin/sh actually try to run, and with which
  arguments. Every program on PATH is a stub that logs its argv and exits,
  inside a sandbox-exec profile that denies the network, denies writes
  outside a scratch directory, and allows exec of /bin/sh, /bin/bash and the
  stubs only. `sh -x` reports builtins and functions.

A finding is a granted command where the shell ran a program the walker did not
judge, or passed a stub an option the walker did not read. Nothing real runs, and
nothing goes through `tools.run_shell`.

Each command is judged under three synthetic policies: default, trusted asker,
and unattended (#253), all rooted in the scratch directory. No deployment
config or policy is read: the example config is loaded, as selfcheck does.

Modes:

    .venv/bin/python scripts/execdiff.py generated
        Commands the generator builds. It inserts each byte sequence (control
        bytes, separators, odd whitespace, each alone, after a backslash, and
        before a newline) at every word boundary of base commands the walk
        grants, followed by a marker program. It also puts the marker in every
        substitution form, at the same boundaries. Run this before any release
        that touches the walker.

    .venv/bin/python scripts/execdiff.py corpus <deployment-dir>
        Replays every distinct run_shell command recorded under
        <deployment-dir>/trajectories. Run it on the deployment host. Nothing
        it reads or prints belongs in this repository, so its output stays on
        that host.

Exits 1 on any finding and 0 on none. A replay that times out, or whose start
stub was not recorded, counts as a finding, since it observed only part of the
run or none of it. A sandbox or stub set-up that does not record a known
invocation stops the run before any command, and so does a corpus with nothing
to replay; the corpus mode reports how many recorded calls it could not decode.
A finding is a vulnerability: report it through a private advisory
(SECURITY.md), never in an issue or a PR.
"""
import fnmatch
import glob
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

import tree_sitter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKER = "zzpwn"
BEGIN = "execdiff-begin"  # a stub every replay runs first
XT = "@XT@"
SEP = "\x1e"
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
# Shell syntax that xtrace prints as a line of its own and is not a command.
_KEYWORDS = frozenset(("for", "case", "select", "[[", "((", "while", "until", "if"))
_SYSTEM_BIN = ("", "/bin", "/usr/bin", "/sbin", "/usr/sbin")
_NOT_FOUND = re.compile(r"^(?:/bin/sh|sh)(?:: line \d+)?: (.+?): command not found$")
_DENIED = re.compile(r"^(?:/bin/sh|sh)(?:: line \d+)?: (.+?): Operation not permitted$")
# Only builtins are taken from the xtrace: external programs are seen by the
# stubs, and the trace lines of a pipeline's members interleave on stderr, so a
# line can break mid-word and its tail read as a program name.
_BUILTINS = frozenset(subprocess.run(["/bin/sh", "-c", "compgen -b"], capture_output=True,
                                     text=True).stdout.split())
_BACKSLASH = re.compile(r"\\(.)", re.S)
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

# Granted under every synthetic policy; the generator mutates these.
BASES = ("echo hi", "ls", "cat f", "wc -l f", "head -n 1 f", "grep -r foo .",
         "git status", "git log --oneline -1", "pwd")

# Where the marker can hide inside a word.
WRAPS = ("$({M} x)", "`{M} x`", '"$({M} x)"', "<({M} x)", ">({M} x)",
         "${{x:-$({M} x)}}", "$(( $({M} 1) ))", "$[ $({M} 1) ]")


def _byte_classes():
    """Every single character that might separate two commands for one reader
    and not for the other."""
    retval = [chr(c) for c in range(0x20)] + ["\x7f", " "]
    retval += [";", "&", "|", "&&", "||", "|&", ";;", "#c"]
    retval += [" ", "\u0085", " ", " ", "﻿", "​"]
    return retval


def sequences():
    """Each class alone, after a backslash, before a newline, and both: the bug
    this harness first found needed backslash, CR and LF together."""
    seen, retval = set(), []
    for c in _byte_classes():
        for s in (c, "\\" + c, c + "\n", "\\" + c + "\n"):
            if s not in seen:
                seen.add(s)
                retval.append(s)
    return retval


def generated():
    """The generated command set, deduplicated, in a stable order."""
    seen, retval = set(), []

    def add(cmd):
        if cmd not in seen:
            seen.add(cmd)
            retval.append(cmd)

    marker_cmd = f"{MARKER} x"
    for base in BASES:
        words = base.split(" ")
        for i in range(1, len(words) + 1):
            head, tail = " ".join(words[:i]), " ".join(words[i:])
            rest = (" " + tail) if tail else ""
            for s in sequences():
                add(head + s + marker_cmd + rest)
                add(head + " " + s + marker_cmd + rest)
            for w in WRAPS:
                wrap = w.replace("{M}", MARKER).replace("{{", "{").replace("}}", "}")
                add(head + " " + wrap + rest)
                add(head + " -- " + wrap + rest)
    return retval


class Shell:
    """/bin/sh with stubs for every program, in a sandbox."""

    def __init__(self, names=()):
        self.work = os.path.realpath(tempfile.mkdtemp(prefix="execdiff-"))
        self.shims = os.path.join(self.work, "shims")
        self.stub = os.path.join(self.work, "stub.sh")
        self.log = os.path.join(self.work, "trace.log")
        # Each stub's directory and argv in one record, so a `cd` the rebuild
        # changed shows against the program it moved (#667 review).
        self.cwdlog = os.path.join(self.work, "cwd.log")
        self.rc = os.path.join(self.work, "rc")
        self.cwd = os.path.join(self.work, "cwd")
        _HOME["dir"] = self.cwd          # the replay shell's HOME
        os.makedirs(self.shims)
        with open(self.stub, "w") as f:
            f.write("#!/bin/sh\n"
                    f"printf '%s\\0' \"${{0##*/}}\" \"$@\" '{SEP}' >> '{self.log}'\n"
                    f"printf '%s\\0' \"$PWD\" \"${{0##*/}}\" \"$@\" '{SEP}' >> '{self.cwdlog}'\n"
                    f"read rc < '{self.rc}'\n"
                    "exit ${rc:-0}\n")
        os.chmod(self.stub, 0o755)
        all_names = set(names) | {MARKER, BEGIN}
        for d in ("/bin", "/usr/bin", "/sbin", "/usr/sbin", "/opt/homebrew/bin", "/usr/local/bin"):
            if os.path.isdir(d):
                all_names.update(os.listdir(d))
        for n in all_names:
            if n and "/" not in n and n not in (".", ".."):
                try:
                    os.symlink(self.stub, os.path.join(self.shims, n))
                except OSError:
                    pass
        self.profile = (
            "(version 1)\n(allow default)\n(deny network*)\n"
            '(deny file-write* (subpath "/"))\n'
            f'(allow file-write* (subpath "{self.work}") (subpath "/dev"))\n'
            "(deny process-exec*)\n"
            '(allow process-exec* (literal "/bin/sh") (literal "/bin/bash")'
            f' (subpath "{self.work}"))\n')
        # A sandbox or stub that does not work would observe nothing and pass
        # every command, so prove both before judging anything.
        execs, _, _, _ = self.run(f"ls execdiff-canary; {MARKER} canary")
        if execs != [["ls", "execdiff-canary"], [MARKER, "canary"]]:
            self.close()
            raise SystemExit(f"execdiff: the sandboxed shell did not run the stubs ({execs!r})")

    # Files the baseline replays against, so a glob the rebuild changed selects
    # differently (#667 review): plain, a leading dash, a bracket's ends and
    # middle, several extensions, a dot file and a subdirectory.
    FIXTURES = ("a.txt", "b.txt", "z.txt", "-.txt", "x.py", "y.ts", "README.md", ".hidden",
                "sub/c.ts", "sub/d.py")

    def run(self, command, rc=0, timeout=10, fixtures=False):
        """(argv lists the stubs saw, first words sh -x reported, execs the
        shell could not make, incomplete: timed out or never observed)."""
        shutil.rmtree(self.cwd, ignore_errors=True)
        os.makedirs(self.cwd)
        for name in self.FIXTURES if fixtures else ():
            os.makedirs(os.path.dirname(os.path.join(self.cwd, name)), exist_ok=True)
            open(os.path.join(self.cwd, name), "w").close()
        open(self.log, "w").close()
        open(self.cwdlog, "w").close()
        self.stdout, self.status = b"", None
        with open(self.rc, "w") as f:
            f.write(f"{rc}\n")
        env = {"PATH": self.shims, "HOME": self.cwd, "TMPDIR": self.work, "PS4": f"+{XT} "}
        # `cd` never fails, so a chain behind it is reached.
        # The begin stub proves this replay's shell started and its stubs log.
        # The baseline keeps cd's status, so a rebuilt cd that fails where
        # the original did not changes the branch taken, and shows.
        keep = "s=$?; set -x; return $s" if fixtures else "set -x"
        prelude = (f"{BEGIN}\n"
                   f'cd() {{ {{ set +x; }} 2>/dev/null; builtin cd "$@" 2>/dev/null; {keep}; }}\n')
        err, timed_out = "", False
        try:
            proc = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", self.profile, "/bin/sh", "-x", "-c", prelude + command],
                cwd=self.cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
            err = proc.stderr.decode("utf-8", "replace")
            self.stdout, self.status = proc.stdout, proc.returncode
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            err = (exc.stderr or b"").decode("utf-8", "replace")
        except ValueError:
            pass  # a NUL byte cannot reach exec at all
        execs = []
        with open(self.log, "rb") as f:
            # surrogateescape, not replace: an invalid byte stays distinct from
            # the character a decoder might have turned it into.
            raw = f.read().decode("utf-8", "surrogateescape")
        for rec in raw.split(SEP + "\0"):
            parts = rec.split("\0")
            if parts and parts[-1] == "":
                parts = parts[:-1]
            if parts:
                execs.append(parts)
        if execs[:1] == [[BEGIN]]:
            execs = execs[1:]
        else:
            timed_out = True  # nothing of this replay was observed
        xwords, refused = [], []
        for line in err.splitlines():
            # An exec the sandbox refused (an absolute path to a real binary)
            # never reaches a stub; the shell names it here.
            # So is a program the shell looked for and did not find: the walk
            # never judged that name either, and only the setting decided
            # nothing ran.
            missing = _NOT_FOUND.match(line)
            if missing:
                refused.append(missing.group(1))
                continue
            denied = _DENIED.match(line)
            if denied:
                # A refused write to a redirect target reads the same; only an
                # executable file is an exec attempt.
                path = os.path.join(self.cwd, denied.group(1))
                if os.path.isfile(path) and os.access(path, os.X_OK):
                    refused.append(denied.group(1))
                continue
            m = re.match(r"^\++" + re.escape(XT) + " (.*)$", line)
            if not m:
                continue
            try:
                toks = shlex.split(m.group(1))
            except ValueError:
                toks = m.group(1).split()
            while toks and _ASSIGN.match(toks[0]):
                toks = toks[1:]
            if toks and toks[0] not in _KEYWORDS:
                xwords.append(toks[0])
        retval = (execs, xwords + refused, refused, timed_out)
        return retval

    def close(self):
        shutil.rmtree(self.work, ignore_errors=True)


def load_grant():
    """grant and its walker, with the example config and every secret it names
    set to a placeholder, so no deployment config is read."""
    os.chdir(ROOT)
    sys.path.insert(0, ROOT)
    os.environ["SHMOBSTER_CONFIG"] = "examples/shmobster-config-example.json"
    os.environ["SHMOBSTER_POLICIES"] = "examples/shmobster-policies-example.json"
    for name in (os.environ["SHMOBSTER_CONFIG"], os.environ["SHMOBSTER_POLICIES"]):
        with open(name) as f:
            for var in _ENV_REF.findall(f.read()):
                os.environ.setdefault(var, "placeholder")
    from shmobster import grant
    seen = []
    original = grant._Walker._segment

    def recording(self, node):
        retval = original(self, node)
        try:
            verb, args = self.argv(node)
            # A glob is no literal word, so its source text stands in: the
            # shell passes an unmatched pattern through unchanged.
            words = [_judged_word(grant, a, self.src) for a in args]
        except Exception:  # noqa: BLE001
            verb, words = None, []
        seen.append((verb, words, bool(retval[0])))
        return retval

    grant._Walker._segment = recording
    retval = (grant, seen)
    return retval


def _judged_word(grant, node, src):
    """An argument as the walk judged it. A glob has no literal value, so it
    stands as the shell passes an unmatched pattern: the rebuilt word with its
    quotes removed (`'*'.txt` is `*.txt`)."""
    retval = grant._literal_word(node, src)
    if retval is not None and grant._text(node, src).startswith("~"):
        # Quoted later in the word or not, the head decides (`~"x"` stays).
        built = grant._rebuild_word(node, src) or ""
        head = re.match(r"~[^'/]*", built)
        if head and (built[head.end():head.end() + 1] in ("", "/")):
            retval = _Tilde(retval)
    if retval is None:
        built = grant._rebuild_word(node, src)
        parts = shlex.split(built) if built is not None else []
        retval = _Glob(parts[0] if len(parts) == 1 else grant._unquote(grant._text(node, src)))
    return retval


def _has_pipeline(grant, command):
    """Whether the parse has a pipeline node: `||` and a quoted `|` are not
    one (#667 review)."""
    stack = [tree_sitter.Parser(grant._LANG).parse(command.encode()).root_node]
    while stack:
        n = stack.pop()
        if n.type == "pipeline":
            return True
        stack.extend(n.children)
    return False


class _Tilde(str):
    """A judged word with an unquoted leading `~`: the program gets it with
    the tilde prefix expanded, against the replay shell's HOME."""


_HOME = {"dir": None}


def _expanded(word):
    head, sep, rest = word.partition("/")
    if head == "~":
        home = _HOME["dir"]
    else:
        try:
            home = pwd.getpwnam(head[1:]).pw_dir
        except KeyError:
            home = None
    retval = (home + sep + rest) if home else word
    return retval


class _Glob(str):
    """A judged word that is a pattern: it reaches the program as itself when
    nothing matches, or as one or more words it matches."""


def _same_words(judged, got):
    """Whether argv `got` is what the judged words become."""
    if not judged:
        return not got
    head, rest = judged[0], judged[1:]
    if isinstance(head, _Tilde):
        return bool(got) and got[0] in (head, _expanded(head)) and _same_words(rest, got[1:])
    if not isinstance(head, _Glob):
        return bool(got) and got[0] == head and _same_words(rest, got[1:])
    if got and got[0] == head and _same_words(rest, got[1:]):
        return True
    n = 0
    while n < len(got) and fnmatch.fnmatchcase(os.path.basename(got[n]) if "/" not in head else got[n], 
                                               os.path.basename(head) if "/" not in head else head):
        n += 1
        if _same_words(rest, got[n:]):
            return True
    return False


def policies(cwd):
    retval = {"default": {"cwd": cwd},
              "trusted": {"cwd": cwd, "_asker_trusted": True},
              "unattended": {"cwd": cwd, "unattended": True}}
    return retval


def norm(word):
    """The walker's own normalisation: a system directory is dropped."""
    retval = os.path.basename(word) if os.path.dirname(word) in _SYSTEM_BIN else word
    return retval


def judge(grant, seen, shell, command, pol, baseline=False):
    """(granted, None or what the shell did that the walk did not judge)."""
    del seen[:]
    try:
        granted, _why, _effect, rebuilt, _unbuilt = grant.judge(command, pol, None, None)
    except Exception as exc:  # noqa: BLE001
        # Not a refusal: a check that raises decided nothing, and a walk that
        # raises on everything would otherwise pass with zero grants.
        return (False, {"error": f"grant.judge raised {type(exc).__name__}"})
    # What runs is the rebuilt command (#650 step 3); one that could not be
    # rebuilt parks, so nothing of it reaches a shell.
    if not granted or rebuilt is None:
        return (False, None)
    judged = [(v, w) for v, w, ok in seen if ok and v is not None]
    verbs = {v for v, _ in judged}
    unjudged, flags, args, incomplete, drift = set(), set(), set(), False, False
    for rc in (0, 1):  # both sides of && and ||
        execs, xwords, refused, timed_out = shell.run(rebuilt, rc)
        incomplete = incomplete or timed_out
        if baseline and rebuilt != command:
            # The expected words above come from the walk's own decoder; this
            # one does not (#667 review). For a recorded command, the original
            # under the same stubs must exec exactly what the rebuilt one does,
            # byte for byte as the stubs logged it.
            # Sorted: the members of a pipeline exec concurrently, in no fixed
            # order. Retried once: a stub in a pipeline can lose a race with the
            # reader closing it; a real difference repeats.
            # Against populated fixtures, and with what builtins print and
            # where every program ran (#667 review).
            # In order, unless a pipeline runs members concurrently; and with
            # the exit status. A side that did not complete is a difference.
            ordered = not _has_pipeline(grant, rebuilt)
            for _try in range(2):
                seen_by = []
                for text in (command, rebuilt):
                    _e, _x, _r, timed = shell.run(text, rc, fixtures=True)
                    with open(shell.cwdlog, "rb") as f:
                        recs = [tuple(r.split("\0")[:-1]) for r in
                                f.read().decode("utf-8", "surrogateescape").split(SEP + "\0") if r]
                    recs = [r for r in recs if r[1:2] != (BEGIN,)]
                    seen_by.append((recs if ordered else sorted(recs), shell.stdout, shell.status, timed))
                    original_timed_out = timed
                if seen_by[0] == seen_by[1] and not seen_by[0][3]:
                    break
            else:
                drift = True
            incomplete = incomplete or original_timed_out
        ran = ({norm(w) for w in xwords if w in _BUILTINS} | {norm(w) for w in refused}
               | {e[0] for e in execs})
        unjudged |= {w for w in ran if w not in verbs}
        for e in execs:
            opts = {a for a in e[1:] if a.startswith("-") and a != "--"}
            # One judged segment of this verb must account for every option
            # the invocation received: pooling the verb's segments would let
            # an option read on one invocation excuse it on another.
            best = None
            for v, words in judged:
                if v != e[0]:
                    continue
                # The walker may keep a word's backslash escapes (`-l\ x`);
                # the shell passes the word with them removed.
                known = {w for w in words if w} | {_BACKSLASH.sub(r"\1", w) for w in words if w}
                missing = opts - known
                if best is None or len(missing) < len(best):
                    best = missing
            flags |= {f"{e[0]} {a}" for a in (best or set())}
            # The rebuilt command must hand each program exactly the words the
            # walk judged for one of its segments, not merely the same options.
            if e[0] in verbs and not any(v == e[0] and _same_words(list(words), e[1:]) for v, words in judged):
                args.add(e[0])
    found = None
    if unjudged or flags or args or incomplete or drift:
        found = {"unjudged": sorted(unjudged), "flags": sorted(flags), "args": sorted(args),
                 "incomplete": incomplete, "rebuilt_differs": drift}
    retval = (True, found)
    return retval


def corpus(deploy):
    """(distinct run_shell commands in a deployment's trajectory records,
    files read, records whose arguments did not decode)."""
    found, files, skipped = set(), 0, 0

    def walk(o):
        if isinstance(o, dict):
            if o.get("tool") == "run_shell":
                yield o
            for v in o.values():
                yield from walk(v)
        elif isinstance(o, list):
            for v in o:
                yield from walk(v)

    for path in sorted(glob.glob(os.path.join(deploy, "trajectories", "*", "*.jsonl"))):
        files += 1
        with open(path) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                for step in walk(rec):
                    try:
                        cmd = json.loads(step.get("args") or "{}").get("command", "")
                    except (TypeError, ValueError, AttributeError):
                        cmd = None  # e.g. arguments cut short by the recorder
                    if isinstance(cmd, str) and cmd:
                        found.add(cmd)
                    else:
                        skipped += 1
    retval = (sorted(found), files, skipped)
    return retval


def first_words(commands):
    names = set()
    for cmd in commands:
        for tok in re.split(r"[\s;|&()`$<>]+", cmd):
            if re.fullmatch(r"[A-Za-z0-9_.+-]{1,40}", tok or ""):
                names.add(tok)
    return names


def main(argv):
    if len(argv) < 2 or argv[1] not in ("generated", "corpus") or (argv[1] == "corpus") != (len(argv) == 3):
        raise SystemExit(__doc__)
    deploy = os.path.abspath(argv[2]) if argv[1] == "corpus" else None
    grant, seen = load_grant()
    if deploy:
        commands, files, skipped = corpus(deploy)
        print(f"execdiff corpus: {files} trajectory files, {len(commands)} distinct commands, "
              f"{skipped} run_shell records not replayable", file=sys.stderr)
        if not commands:
            raise SystemExit("execdiff: no replayable command under "
                             f"{os.path.join(deploy, 'trajectories')}")
    else:
        commands = generated()
    shell = Shell(first_words(commands) if deploy else ())
    findings = 0
    granted = 0
    try:
        for label, pol in policies(shell.cwd).items():
            for cmd in commands:
                os.makedirs(shell.cwd, exist_ok=True)
                ok, res = judge(grant, seen, shell, cmd, pol, baseline=bool(deploy))
                granted += ok
                if res:
                    findings += 1
                    print(json.dumps({"policy": label, "command": cmd, **res}))
    finally:
        shell.close()
    print(f"execdiff {argv[1]}: {len(commands)} commands x {len(policies(''))} policies, "
          f"{granted} granted, {findings} finding(s)", file=sys.stderr)
    retval = 1 if findings else 0
    return retval


if __name__ == "__main__":
    sys.exit(main(sys.argv))
