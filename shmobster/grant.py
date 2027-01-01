"""Grant layer (#117): run in-tree writes and self-authored commits without a card.

YOLT answers "does this mutate anything?" and every yes used to park for a
human -- including `cp x app/index.html && git add ... && git commit ...`
inside the channel's own worktree, the work the channel exists for. That
relief cannot come from YOLT: it is being narrowed to deny-only
(voitta-yolt#98) and its reasons are about Claude Code as host. shmobster is
an executor with its own approval flow and no classifier in front of it
(voitta-yolt#114, tier 2), so the grant lives here, next to the only party
that knows the channel's tree.

A YOLT-unsafe command is granted when EVERY segment is one of:

- YOLT-safe on its own (`cd`, `diff`, `git status`, `git log`, ...);
- a filesystem verb (cp, mv, mkdir, touch, tee, ln, chmod, sed) -- granted
  on the verb, not the operands, so the boundary is exactly the sandbox's
  write roots (#116): the tree, its worktrees sibling, the temp dir and the
  toolchain caches. A write to /tmp runs without a card; a write anywhere
  else fails in the kernel. Without the sandbox this module must not grant;
- a local git write: `git add`, `git mv`, `git stash`, `git checkout -b`,
  `git switch -c`, and `git commit` when the tracked directory is a linked
  worktree on a non-default branch whose commits are all the user's own
  (gitstate.py, #82's predicates);
- one of the above with an output redirect (`cat > f <<EOF` is how an agent
  writes a file), as long as the target is not a device other than
  /dev/null, /dev/stdout, /dev/stderr.

Everything else parks as before. This is an allowlist, so the tree-local
destructive verbs are excluded by construction: rm, git reset, git clean,
git checkout -- <path>, git restore, git push, git branch -D, gh, aws, sudo,
env, bash -c, python. Committed work is reflog-recoverable; uncommitted work
was the operator's call, and the operator made it (#117): card.

The command is walked as a bash AST (tree-sitter, already a dependency via
YOLT), not tokenized: quoting, heredocs and continuation lines come out
right, and a node kind this module does not model -- subshell, variable
assignment, if/while, function -- is refused rather than guessed at. A plain
`for` loop and a `--`-guarded command substitution are modelled, as reads only
(#373). A literal `cd` moves the tracked directory in
source order, starting from the channel cwd; a `cd` that cannot be resolved
statically (`cd "$DIR"`, `cd -`) makes every later `git commit` ungrantable
rather than judged against the wrong tree. `git -C <path>` retargets one
segment the same way."""
import json
import os

import tree_sitter
import tree_sitter_bash

import re
import shlex
import urllib.parse

from . import gitstate, policy as policy_mod, sandbox, trajectory, yolt_gate

_LANG = tree_sitter.Language(tree_sitter_bash.language())

# Does the command itself name a URL? When it does, the ordinary egress check
# reads it; when it does not, an unattended git subcommand that contacts a
# remote resolves that remote's configured URL instead (#253).
_URL_IN_TEXT = re.compile(r"[a-zA-Z][a-zA-Z0-9+.\-]*://")
# `git config` that only reads, as an allowlist: a lookup or listing, with the
# scope and display options. A value, --unset, --add, --edit and the rest all
# write, and every option outside this set is refused rather than judged.
_GIT_CONFIG_SCOPE = frozenset((
    "--global", "--local", "--system", "--worktree", "--show-origin",
    "--show-scope", "--name-only", "--null", "-z", "--includes", "--no-includes",
    "--bool", "--int", "--path",
))
_GIT_CONFIG_GETS = frozenset(("--get", "--get-all", "--get-regexp"))


def _git_config_refusal(rest):
    """Why this `git config` is not a read, or None."""
    if None in rest:
        return "git config: an argument is not a literal"
    words = list(rest)
    mode = None
    if words[:1] in (["get"], ["list"]):  # git 2.46+ subcommand form
        mode = words.pop(0)
    positionals = []
    for w in words:
        if w in _GIT_CONFIG_GETS or w in ("--list", "-l"):
            mode = mode or w
        elif w in _GIT_CONFIG_SCOPE or w.startswith("--type="):
            continue
        elif w.startswith("-"):
            return f"git config: option {w}"
        else:
            positionals.append(w)
    if mode in ("list", "--list", "-l"):
        ok = not positionals
    elif mode is not None:
        ok = 1 <= len(positionals) <= 2
    else:
        ok = len(positionals) == 1
    retval = None if ok else "git config: only a lookup or a listing is a read"
    return retval
_GIT_NET_RISKY = frozenset((
    "--repo", "--upload-pack", "--receive-pack", "--exec", "--config",
    "--template", "--reference", "--separate-git-dir",
))
_GIT_NET_SUBS_LOCAL = frozenset(("clone", "fetch", "pull", "push", "ls-remote", "submodule"))
# `git fetch` forms that do more than read (#526): delete local tags, let a
# fetch move the checked-out branch, write upstream config, or reach remotes
# other than the one named. Short forms: -P, -u, -m.
_FETCH_CARDED_LONG = frozenset((
    "--prune-tags", "--update-head-ok", "--set-upstream", "--all", "--multiple",
))
_FETCH_CARDED_LETTERS = frozenset("Pum")
_FETCH_GRANT = "git fetch: remote "

# Filesystem writes the sandbox confines to the tree.
FS_VERBS = frozenset(("cp", "mv", "mkdir", "touch", "tee", "ln", "chmod", "sed"))

# What a granted command can affect, decided where each verb is judged (#651),
# so the sandbox can hold it to that: a READ runs with no network and no write
# in the channel's tree, a WRITE with no network, and NETWORK as before. A
# command takes the widest class among its segments, and one segment granted
# without a class leaves the whole command unclassified (None), which also
# runs as before. Never derived from the reason text.
READ, WRITE, NETWORK = "read", "write", "network"
_EFFECT_RANK = {READ: 0, WRITE: 1, NETWORK: 2}

# Verbs an unattended channel runs without a card (#253), because their blast
# radius is the scope the operator already drew: `git` and `gh` are held to the
# channel's `github_repos` by `_check_github`, and the file verbs to its tree by
# the sandbox. `rm` is here and `cp` is in FS_VERBS for the same reason -- in an
# unattended channel the distinction between them stopped being interesting.
#
# What is NOT here matters more. Interpreters (`sh`, `bash`, `python3`, `node`,
# `perl`, `ruby`) stay carded although they cannot escape the tree, because the
# sandbox confines the filesystem and not the network: `python3 -c` with a
# socket is an uncarded fetch to anywhere, which would make `allow_domains`
# decorative. `curl` and `wget` keep their own rule for the same reason, and
# `sudo` is refused before this point.
#
# `apply_patch` is the agent's own editor -- an Update/Add/Delete-File patch read
# from a heredoc -- and it only ever writes files, the same blast radius as
# `patch` and `tee` beside it, confined to the tree by the sandbox. It was the
# one verb a redesign turn in an unattended channel could not use without a card
# per edit, so the agent fell back to `python3 -c`/heredocs that park for a worse
# reason. It stays OUT of FS_VERBS (attended channels) on purpose: a patch can
# delete a file and FS_VERBS deliberately excludes `rm`; unattended already runs
# `rm`, so there the distinction stopped mattering.
UNATTENDED_VERBS = frozenset((
    "rm", "rmdir", "cp", "mv", "mkdir", "touch", "tee", "ln",
    "chmod", "chown", "sed", "truncate", "install", "patch", "apply_patch",
))

# `git` and `gh` are NOT in the set above, and the reason is the whole safety
# of this mode. Granting them on the verb would skip the parsing that refuses
# `git -c alias.x='!curl https://anywhere'`, which git runs through a shell --
# an uncarded command with no repo and no host in it for either allowlist to
# see (Codex adversarial review, #253). So unattended changes the VERDICT those
# two handlers reach, never the parsing they do, and it reaches it only for a
# subcommand git or gh actually defines: an unknown word is an alias, and an
# alias is somebody else's command.
_UNATTENDED_GIT_SUBS = frozenset((
    "add", "am", "apply", "archive", "bisect", "branch", "cat-file",
    "cherry-pick", "clean", "commit", "describe", "diff", "fetch",
    "for-each-ref", "format-patch", "gc", "init", "log", "ls-files",
    "ls-remote", "ls-tree", "merge", "mv", "notes", "prune", "pull", "push",
    "rebase", "reflog", "remote", "reset", "restore", "revert", "rev-parse",
    "rm", "shortlog", "show", "stash", "status", "switch", "tag", "worktree",
    "blame", "checkout", "clone", "submodule",
))
# `config` is absent on purpose: `git config alias.x '!cmd'` writes the alias
# the paragraph above is about, and `core.fsmonitor` runs a command on the next
# ordinary read.

# gh's nouns, minus the ones that run code this layer cannot see: `extension`
# (runs a third-party binary), `alias` (same shape as git's), `codespace` (ssh
# into a remote machine), and `auth` (changes or prints the credential; `auth
# status` is already granted on its own terms).
# gh nouns whose writes `github_write_free` lets through without a card (#505):
# issues, pull requests, and API calls; policy checks the repo either way.
# gh nouns github_write_free never vouches for: they change gh's own
# credential, configuration or installed extensions, or reach machines rather
# than repositories. Everything else is a repository write, and where it may
# go is policy's call (github_write) -- what it may do there is the
# repository's (branch protection, rulesets), not shmobster's (#507).
# Built-in gh nouns only (#507 review): an alias or an extension can run
# anything under an innocent name, so a noun not listed here keeps its card.
FREE_GH_NOUNS = frozenset(("pr", "issue", "label", "release", "api", "repo", "run",
                            "workflow", "secret", "variable", "ruleset", "cache"))
# Actions under those nouns whose second repository policy does not bind:
# an issue transfer's destination, a fork landing in the operator's account.
_NOT_FREE_GH_ACTIONS = frozenset((("issue", "transfer"), ("repo", "fork")))
_UNATTENDED_GH_NOUNS = frozenset((
    "pr", "issue", "repo", "run", "workflow", "release", "label", "api",
    "browse", "cache", "gist", "project", "org", "ruleset", "search",
    "secret", "variable", "status",
))

# Reads that stay reads whatever flags they are given (#177). voitta-yolt 2.0.x
# delegates every ordinary read to a host classifier this agent does not have,
# answering `unknown`, so without this list `cat README.md` parks for an approval
# card. The list is consulted only on the verb; `unsafe` and `deny` never reach
# here, so it can promote and never override.
#
# It is deliberately NOT parity with voitta-yolt 1.6.0, whose `safe` set this
# replaces. Measured against 1.6.0: `git branch -D x`, `git remote add`,
# `git config user.email x@y` and `gh api repos/o/r` were all `safe` there, and
# all four mutate. Reproducing that set would re-import the holes #148 closed.
#
# The bar for entry is that no flag turns the command into a write. That is why
# `sort` (-o), `uniq` (output positional), `date` (-s; flag-checked below), `hostname` (sets it),
# `find` (-delete, -exec), `rg` (runs a preprocessor), `file` (-C writes a
# compiled magic file; flag-checked below) and `xargs` (runs its
# argument) are absent, and why
# `awk` is absent despite reading: its program can call system() (it is checked
# against an allowlist in FLAG_CHECKED_READS instead), and `tree` is
# absent because -o writes its output to a file. `sed` is in FS_VERBS already,
# as the writer -i makes it.
READ_VERBS = frozenset((
    "cat", "ls", "head", "tail", "wc", "stat", "basename", "dirname",
    "realpath", "du", "df", "which", "diff", "grep", "egrep", "fgrep",
    "jq", "id", "whoami", "uname", "printenv", "ps",
    # Field selection and sorted-file comparison: no option of either names
    # an output file, so the verb is the whole question.
    "cut", "comm",
    # Print-only builtins and a pause. `printf` is absent: its numeric
    # conversions are not a plain print.
    "echo", "pwd", "true", "sleep",
))

# Reads that stay reads unless a named flag turns them into something else
# (#219). READ_VERBS above is consulted on the verb alone, so its bar is that no
# flag can make the command write -- which is why `find` and `sort` are absent
# from it, and why a directory listing needed a human approval card.
#
# The bar can move for these because this layer is not verb-only any more: it
# parses argv and already refuses on flags for `git -c`, `gh api` and the `aws`
# value-flags. A flag-checked tier is the mechanism that is already here.
#
# On the shape of the risk, stated rather than glossed. This is a deny list, so
# a writing flag nobody enumerated would pass. That is survivable for the ones
# that write a FILE, because the sandbox confines the write to the channel's
# tree, which is the same risk already accepted for every verb in FS_VERBS --
# `tee out.txt` is granted today. It would NOT be survivable for a flag that
# RUNS something, because execution escapes the read/write framing entirely, so
# those are the entries to be sure of: find's four are the complete set in both
# BSD and GNU find.
_FIND_WRITES = frozenset((
    # run a command this layer cannot see
    "-exec", "-execdir", "-ok", "-okdir",
    # remove what it matched
    "-delete",
    # write the match list to a named file. GNU only -- BSD find answers
    # "-fprint: unknown primary or operator" -- and listed anyway, because
    # which find is on the box is not a security property. voitta-yolt's own
    # find rule omits these deliberately (its safe_write_targets would treat
    # the path as ordinary), so its `find: rules punt` cannot be promoted in
    # their place; see #219.
    "-fprint", "-fprint0", "-fprintf", "-fls",
))

FLAG_CHECKED_READS = frozenset(("find", "sort", "awk", "rg", "date", "file", "uniq"))


def _file_refusal(texts):
    """`file -C` compiles the magic files it is given into `<name>.mgc` beside
    them -- a write, so `file` cannot be judged on its verb alone (#373
    review). getopt_long takes any unambiguous prefix, so `--comp` is
    `--compile` too, and a cluster such as `-Cm` carries it.

    Every word is scanned, `--` or not: in `file -m -- -C` the `--` is the
    value of `-m` and `-C` is still an option, and telling the two apart means
    knowing every flag that takes a value. Scanning all of argv only parks a
    file literally named like the flag."""
    for t in texts:
        if t.startswith("--"):
            name = t.split("=", 1)[0]
            if len(name) > 2 and "--compile".startswith(name):
                return f"file: {name} writes a compiled magic file"
        elif t.startswith("-") and "C" in t[1:]:
            return f"file: {t} writes a compiled magic file"
    return None


def _find_refusal(texts):
    hit = next((t for t in texts if t in _FIND_WRITES), None)
    retval = f"find: flag {hit}" if hit else None
    return retval


# The ripgrep options that run a named program. `--pretty` shares a prefix and
# prints.
_RG_RUNS = frozenset(("--pre", "--hostname-bin"))


def _rg_refusal(texts):
    hit = next((t for t in texts if t.split("=")[0] in _RG_RUNS), None)
    # -z / --search-zip runs decompressors found on PATH. A short cluster is
    # refused whenever it holds a z, attached values included.
    zipped = next((t for t in texts if t == "--search-zip"
                   or t.startswith("-") and not t.startswith("--") and "z" in t), None)
    retval = (f"rg: flag {hit.split('=')[0]}" if hit
              else f"rg: {zipped} searches compressed files" if zipped else None)
    return retval


# `sort` as an allowlist. Its writers and program runners differ between
# implementations, and long options can be abbreviated, so a deny list has to
# know every spelling of every one. These are the ordering and field options;
# anything else cards.
_SORT_FLAGS = frozenset("bcCdfghiMmnRrsuV")
_SORT_VALUE_FLAGS = frozenset("kt")
_SORT_LONG = frozenset((
    "--check", "--dictionary-order", "--field-separator", "--general-numeric-sort",
    "--human-numeric-sort", "--ignore-case", "--ignore-leading-blanks",
    "--ignore-nonprinting", "--key", "--merge", "--month-sort", "--numeric-sort",
    "--random-sort", "--reverse", "--stable", "--unique", "--version-sort",
))
_SORT_LONG_VALUE = frozenset(("--key", "--field-separator"))


def _sort_refusal(texts):
    """`sort` with only ordering and field options, and any files."""
    i = 0
    while i < len(texts):
        t = texts[i]
        i += 1
        if t.startswith("--"):
            if t.split("=")[0] not in _SORT_LONG:
                return f"sort: option {t.split('=')[0]}"
            if t in _SORT_LONG_VALUE:
                i += 1
        elif t.startswith("-") and len(t) > 1:
            for k, ch in enumerate(t[1:], 1):
                if ch in _SORT_VALUE_FLAGS:
                    if k == len(t) - 1:
                        i += 1  # its value is the next word
                    break
                if ch not in _SORT_FLAGS:
                    return f"sort: option -{ch}"
    return None


# awk is a language, so it is checked against an allowlist of what its program
# may contain rather than a list of the builtins that run or write things: a
# function it may call, and characters outside strings and regexes that cannot
# open a pipe (`|`), a file (`>`), an extension (`@load`, `@include`) or a
# continuation (`\`). Every builtin name of BWK awk and gawk outside that
# allowlist is refused wherever it appears, called or not: awk applies a bare
# builtin to `$0`. Options: the field separator and a variable, nothing that
# loads a program from a file.
_AWK_CALLS = frozenset((
    "length", "substr", "index", "split", "sub", "gsub", "match", "sprintf",
    "tolower", "toupper", "int", "sqrt", "exp", "log", "sin", "cos", "atan2",
    "rand", "srand", "printf", "print",
))
# The builtin and keyword names of BWK awk and gawk that are not allowed: they
# run a command, open a file or connection, or flush and close one. A closed
# set per implementation, unlike user variable names.
_AWK_REFUSED_NAMES = frozenset((
    "system", "getline", "close", "fflush", "function", "func",
    "and", "asort", "asorti", "bindtextdomain", "compl", "dcgettext",
    "dcngettext", "gensub", "isarray", "lshift", "mktime", "or", "patsplit",
    "rshift", "strftime", "strtonum", "systime", "typeof", "xor",
    # Not builtins that do I/O themselves, but assigning to them chooses the
    # files awk opens after BEGIN: `ARGV[ARGC++]="/inet/tcp/0/host/80"` builds
    # a gawk socket at run time, out of reach of the operand check.
    "ARGV", "ARGC",
))
_AWK_CHARS = frozenset("{}();,$+-*/%^!=<~?:[]&|. \t\n\r_0123456789")


def _awk_program_refusal(prog):
    """Why this awk program is not one of the read-only ones, or None."""
    i, n = 0, len(prog)
    prev = ""
    while i < n:
        c = prog[i]
        if c == '"':
            j = i + 1
            while j < n and prog[j] != '"':
                j += 2 if prog[j] == "\\" else 1
            if j >= n:
                return "awk: unterminated string"
            i, prev = j + 1, "x"
            continue
        if c == "/" and prev not in ("x", ")", "]"):
            # A regex literal: here `/` cannot be division, so it opens one.
            j = i + 1
            while j < n and prog[j] != "/":
                j += 2 if prog[j] == "\\" else 1
            if j >= n:
                return "awk: unterminated regex"
            i, prev = j + 1, "x"
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (prog[j].isalnum() or prog[j] == "_"):
                j += 1
            word = prog[i:j]
            k = j
            while k < n and prog[k] in " \t":
                k += 1
            if word in _AWK_REFUSED_NAMES:
                return f"awk: {word}"
            if k < n and prog[k] == "(" and word not in _AWK_CALLS and word not in ("if", "while", "for"):
                return f"awk: calls {word}()"
            if word in ("print", "printf"):
                prev = "print"
            else:
                prev = "x"
            i = j
            continue
        if c in "+-" and prog[i:i + 2] in ("++", "--"):
            # Postfix after an operand keeps it an operand, so a `/` next is
            # division; prefix leaves an operator before the operand to come.
            i += 2
            prev = "x" if prev == "x" else "op"
            continue
        if c == "|":
            if prog[i:i + 2] != "||":
                return "awk: pipe"
            i += 2
            prev = "op"
            continue
        if c not in _AWK_CHARS:
            return f"awk: {c!r} outside a string or regex"
        if c not in " \t\n\r":
            prev = "x" if c.isdigit() or c in ")]$" else ("op" if c != "." else prev)
        i += 1
    return None


def _awk_program_index(texts):
    """Where the program is in `awk [-F sep] [-v var=val] 'program' ...`, or
    why there is none: an option outside those two refuses."""
    i = 0
    while i < len(texts) and texts[i].startswith("-") and texts[i] != "-":
        t = texts[i]
        if t in ("-F", "-v"):
            i += 2
        elif t.startswith("-F") and len(t) > 2:
            i += 1
        else:
            return f"awk: option {t}"
    retval = i if i < len(texts) else "awk: no program"
    return retval


def _awk_refusal(texts):
    """`awk [-F sep] [-v var=val] 'program' [file | var=val ...]` whose program
    passes `_awk_program_refusal`; anything else is refused."""
    at = _awk_program_index(texts)
    retval = at if isinstance(at, str) else _awk_program_refusal(texts[at])
    return retval


# `date` prints a time unless it is asked to set one, and what counts as asking
# differs by implementation. BSD getopt stops at the first non-option and BSD
# then treats a following word as the time to set, where GNU permutes; a `+`
# word is the format only in BSD's first position; and without `-j`, BSD's `-f`
# exists only to parse a time to set. So this reads the strictest common shape:
# allowlisted options first, nothing dash-shaped after them, and then either
# `-j` among those options (parse, never set) or at most one `+format`. The
# conversions an agent reaches for -- `date -u -r 1770068151`, `date -d @1770068151`,
# `date -j -f %s 1770068151 +%F` -- used to card.
_DATE_FLAGS = frozenset("uRjn")
_DATE_VALUE_FLAGS = frozenset("rdvfz")
_DATE_LONG = frozenset((
    "--utc", "--universal", "--rfc-email", "--rfc-2822", "--iso-8601",
    "--rfc-3339", "--debug", "--help", "--version", "--date", "--reference",
    "--file",
))
_DATE_LONG_VALUE = frozenset(("--date", "--reference", "--file"))


def _date_refusal(texts):
    """`date` whose words read the same to BSD and GNU, and print on both."""
    no_set = False
    parses_input = False
    i = 0
    while i < len(texts) and texts[i].startswith("-") and len(texts[i]) > 1:
        t = texts[i]
        i += 1
        if t.startswith("--"):
            if t.split("=")[0] not in _DATE_LONG:
                return f"date: option {t}"
            if t in _DATE_LONG_VALUE:
                i += 1
            continue
        for k, ch in enumerate(t[1:], 1):
            if ch == "j":
                no_set = True
            if ch in _DATE_FLAGS:
                continue
            if ch == "I":
                break  # -I[FMT]: the rest of the word is its argument
            if ch in _DATE_VALUE_FLAGS:
                parses_input = parses_input or ch == "f"
                if k == len(t) - 1:
                    i += 1  # its value is the next word
                break
            return f"date: option -{ch}"
    rest = texts[i:]
    if any(t.startswith("-") and len(t) > 1 for t in rest):
        return "date: an option after a positional reads differently on BSD and GNU"
    if no_set:
        return None
    if parses_input:
        return "date: -f without -j sets the clock"
    setting = rest[1:] if rest[:1] and rest[0].startswith("+") else rest
    if setting:
        return f"date: {setting[0]} would set the clock"
    return None


# `uniq [options] [input [output]]`: a second operand is a file it writes. The
# options take values only as `-f N`, `-s N`, `-w N` (or attached / `--x=N`).
_UNIQ_VALUE_FLAGS = frozenset(("-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"))


def _uniq_refusal(texts):
    """`uniq` reading its input, never naming an output file."""
    operands = []
    i, ended = 0, False
    while i < len(texts):
        t = texts[i]
        i += 1
        if not ended and t == "--":
            ended = True
        elif not ended and t in _UNIQ_VALUE_FLAGS:
            i += 1  # its value is the next word
        elif not ended and t.startswith("-") and len(t) > 1:
            continue
        else:
            # A glob or a brace list is one word here and several to uniq,
            # whose second is then the file it overwrites.
            if any(ch in t for ch in "*?[{"):
                return "uniq: an operand that expands could name the file it writes"
            operands.append(t)
    retval = "uniq: a second operand is the file it writes" if len(operands) > 1 else None
    return retval


_FLAG_REFUSAL = {"find": _find_refusal, "sort": _sort_refusal, "awk": _awk_refusal,
                 "rg": _rg_refusal, "date": _date_refusal, "file": _file_refusal,
                 "uniq": _uniq_refusal}

# An interpreter asked only for its version runs no code: `python3 --version`.
# Each interpreter's own spelling of the version flag: `node -v` is version,
# `python -v` is verbose, so the flags are per interpreter.
_VERSION_ONLY = {
    "python": ("--version", "-V"),
    "python3": ("--version", "-V"),
    "node": ("--version", "-v"),
}


# A formula name, or `user/tap/name`. A name with any other `/` or a `:` is a
# path or a URL to Homebrew's Formulary, which evaluates the .rb it points at
# or downloads it once the forbid-packages-from-paths default is lifted
# (HOMEBREW_DEVELOPER, a brew.env file), so those are not names here; nor is a
# bottle file name, which the bottle loader opens the same way.
_BREW_NAME_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9@+._-]*")


def _brew_name(word):
    """True for a formula name that can only be looked up, never loaded from
    a path or a URL."""
    parts = (word or "").split("/")
    retval = (len(parts) in (1, 3)
              and all(_BREW_NAME_PART.fullmatch(p) for p in parts)
              and ".." not in word and not word.endswith((".rb", ".tar.gz"))
              # A bottle file: its loader evaluates the formula inside it.
              and ".bottle." not in word)
    return retval


def _brew_versions(args, src):
    """`brew list --versions [formula ...]` (#374). It prints installed
    versions; a name that is not installed can make brew fetch its formula
    API index from Homebrew's own host, and nothing else. An allowlist of one
    shape: every other subcommand or option, and a name outside
    `_brew_name`, is not this."""
    words = [_literal_word(a, src) for a in args]
    retval = (words[:2] == ["list", "--versions"]
              and all(_brew_name(w) for w in words[2:]))
    return retval


# `tar` asked to list one archive: `-t`, `-f`, and nothing that runs a program
# or picks a different archive. Letters only from this set, so
# `--use-compress-program`, `--to-command` and `--checkpoint-action` never
# appear; `z`/`j`/`J` name a fixed decompressor.
_TAR_LIST = re.compile(r"-?t[vzjJ]*f")
_UNZIP_OPTS = frozenset(("-l", "-p", "-q"))


def _archive_read(verb, args, src):
    """The mode of an `unzip -l`/`unzip -p` or a `tar -tf` that only lists or
    prints an archive, else None (#617). Extracting writes, so `-d`, `-o`,
    `-x` and every other option keep the command on the ordinary path.

    An allowlist of one shape each, like `_brew_versions`: tar has options
    that run programs, so a deny list would be a guess. Every word must be a
    literal. tar's archive also may not hold a `:`, which GNU tar reads as
    `host:path` and fetches over rsh."""
    words = [_literal_word(a, src) if _static(a) else None for a in args]
    if not words or None in words:
        return None
    retval = None
    if verb == "unzip":
        opts = [w for w in words if w.startswith("-")]
        modes = set(opts) & {"-l", "-p"}
        if (all(w in _UNZIP_OPTS for w in opts) and len(modes) == 1
                and len(opts) < len(words)):
            retval = modes.pop()
    elif verb == "tar":
        if (_TAR_LIST.fullmatch(words[0]) and len(words) >= 2
                and ":" not in words[1] and not words[1].startswith("-")
                and not any(w.startswith("-") for w in words[2:])):
            retval = "-tf"
    return retval


# Fetch verbs this layer can vouch for when the host is already allow-listed
# (#239). Only `curl`, which writes to stdout unless told otherwise; see
# `Walker.fetch` for why `wget` is not here.
EGRESS_READS = frozenset(("curl",))

# curl's ways of putting the response in a file instead of on stdout. `-J`
# takes the name from a header the server controls, which is why it is refused
# alongside the two that name the file locally.
_FETCH_WRITE_LONG = frozenset((
    "--output", "--remote-name", "--remote-name-all", "--remote-header-name",
    "--output-dir", "--create-dirs",
))
_FETCH_WRITE_LETTERS = frozenset("oOJ")


def _quoted_non_flag(raw):
    """True when this argument cannot be an option, although it expands.

    Two properties together, and neither alone is enough. The quotes mean the
    expansion produces ONE argument rather than splitting on whitespace, so
    `"$OPTS"` with OPTS=`-d@/etc/passwd` is a single word rather than a flag
    and its value -- and that single word IS an option, which is why the
    second property matters: the first character must be a literal that cannot
    begin one. `"X-Api-Key: $TOKEN"` starts with `X`; `"$OPTS"` starts with the
    expansion and is refused; `"-H"` starts with a dash and is refused."""
    if len(raw) < 3 or raw[0] not in "\"'" or raw[-1] != raw[0]:
        return False
    first = raw[1]
    retval = first.isalnum() or first in "/._:@%+"
    return retval


def _fetch_write_flag(texts):
    """The flag making this fetch write a file, or None.

    Clusters count: `-sO url` saves to a file as surely as `-O url`, and this
    is the same reasoning `_sort_refusal` spells out -- a single-dash cluster
    is a set of option letters, not a word.

    The three devices are not files, the same exception the redirect rule makes
    (`_DEV_OK`): `curl -o /dev/null -w '%{http_code}'` asks for a status code
    and keeps the body, which is the cheapest read there is and was costing a
    card. The destination is only trusted when it is the next word, attached
    (`-o/dev/null`) or after `=`; a cluster like `-sO` names no destination at
    all, so it stays refused."""
    retval = None
    for i, t in enumerate(texts):
        head = t.split("=", 1)[0]
        if head in _FETCH_WRITE_LONG or (t.startswith("-") and not t.startswith("--")
                                         and set(t[1:]) & _FETCH_WRITE_LETTERS):
            if _writes_device_only(t, texts[i + 1:], head):
                continue
            retval = head if head in _FETCH_WRITE_LONG else t
            break
    return retval


def _fetch_names_its_file(texts):
    """True when every flag that makes this fetch write a file is `-o FILE` or
    `--output FILE`, so the command names the file itself."""
    retval = True
    for t in texts:
        head = t.split("=", 1)[0]
        if head in _FETCH_WRITE_LONG:
            retval = retval and head == "--output"
        elif t.startswith("-") and not t.startswith("--"):
            letters = set(t[1:]) & _FETCH_WRITE_LETTERS
            retval = retval and letters <= {"o"}
    return retval


def _writes_device_only(token, after, head):
    """True when this output flag's destination is /dev/null or a standard
    stream, so nothing is written to a file after all.

    Only `-o` / `--output` name a destination this can read. `-O` takes the
    name from the URL and `-J` from a response header, so a token carrying
    either is never exempt however it is spelled.

    The short form is read the way curl reads it: in a cluster, `o` consumes
    the rest of the token if there is any (`-so/dev/null`, `-o/dev/null`) and
    otherwise the next word (`-so /dev/null`)."""
    if head == "--output" or token.startswith("--output="):
        dest = token.split("=", 1)[1] if "=" in token else (after[0] if after else None)
    elif token.startswith("-") and not token.startswith("--"):
        cluster = token[1:]
        if set(cluster) & set("OJ") or "o" not in cluster:
            return False
        tail = cluster.split("o", 1)[1]
        dest = tail if tail else (after[0] if after else None)
    else:
        return False
    retval = dest in _DEV_OK
    return retval


def _git_branch_refusal(rest):
    """Why this `git branch` is not a listing, or None when it is (#236).

    `rest` is the words after the subcommand, with None for any that is not a
    literal -- a branch name this layer cannot read is a branch name it cannot
    vouch for."""
    retval = None
    for t in rest:
        if t is None:
            retval = "git branch: an argument is not literal"
            break
        if not t.startswith("-"):
            # Every non-flag word is read as a branch name, including one that
            # is really the value of a preceding flag: `git branch --sort
            # committerdate` parks and `--sort=committerdate` does not. That
            # costs one spelling and closes the hole underneath it -- git's
            # optional-value flags (`--color`, `--column`, `--abbrev`, each
            # documented `[=<value>]`) do NOT consume the next word, so a
            # parser that skipped it would read `git branch --color newtopic`
            # as a listing when git reads it as a branch creation (Codex
            # adversarial review, #242).
            retval = f"git branch: {t!r} is a branch name, not a flag"
            break
        head = t.split("=", 1)[0]
        if head not in _GIT_BRANCH_READ_FLAGS:
            retval = f"git branch: flag {head}"
            break
    return retval


# git subcommands that cannot mutate the repository whatever follows them.
# `remote`, `config`, `tag`, `checkout` and `switch` are absent because a flag
# flips each into a write (add, a value, -d, --). `grep` is absent because
# `git grep -O<cmd>` opens matches in a pager of its choosing, which runs that
# command even when stdout is a pipe -- measured, not assumed. `branch` is
# handled below instead, by flags: it belongs here in spirit and not in this
# set, because `git branch -D x` deletes.
GIT_READ = frozenset((
    "status", "log", "show", "diff", "rev-parse", "ls-files", "blame",
    "describe", "shortlog", "cat-file", "ls-tree",
    # Ancestry questions, all of them read-only whatever follows (#264).
    # `merge-base` has no writing form: --is-ancestor, --fork-point, --octopus,
    # --independent and -a only change what it answers. Its absence cost a card
    # for `git merge-base --is-ancestor A B`, and took every other segment of
    # the command with it. `rev-list` is the same question counted (`--count
    # A..B`); it takes revision options only, and the diff family's `--output`
    # is refused for every subcommand below anyway.
    "merge-base", "for-each-ref", "rev-list",
    # Searching tracked content. Read-only except for two flags, refused by
    # _git_grep_refusal below.
    "grep",
    # Which commits of one branch are not yet upstream: a listing, like log.
    "cherry",
))

# `git grep -O[<pager>]` / `--open-files-in-pager[=<pager>]` hands the matching
# file names to a program of the caller's choosing, and `--textconv` runs the
# textconv drivers configured for those files. Measured on git 2.49 with stdin
# and stdout not a terminal: `-O<cmd>`, `-iO<cmd>`, `--open=<cmd>` and the full
# spelling all ran the program. git's option parser accepts any unambiguous
# prefix of a long option and short flags clustered behind one dash, so both
# are matched here, not just the exact token. A refusal on something git would
# have read differently costs a card, which is the direction this may be wrong in.
# `--ext-grep` is a no-op in current git, but documented as running grep(1).
_GIT_GREP_RUNS_LONG = ("--open-files-in-pager", "--textconv", "--ext-grep")
# Exact long options that share a prefix with the above and do not run anything.
_GIT_GREP_EXACT_SAFE = frozenset(("--text", "--or"))
# Short flags whose value follows, attached or as the next word.
_GIT_GREP_VALUE_LETTERS = frozenset("efABCm")


def _git_grep_refusal(rest):
    """Why this `git grep` may run a program, or None. `rest` is the literal
    words after the subcommand, up to and past `--`."""
    retval = None
    skip = False
    for w in rest:
        if skip:
            skip = False
            continue
        if w == _END_OF_OPTIONS:
            break
        if w.startswith("--"):
            name = w.split("=", 1)[0]
            if (name not in _GIT_GREP_EXACT_SAFE and len(name) > 2
                    and any(o.startswith(name) for o in _GIT_GREP_RUNS_LONG)):
                retval = f"git grep {name}: runs a program"
                break
        elif w.startswith("-") and len(w) > 1:
            for i, ch in enumerate(w[1:], start=1):
                if ch == "O":
                    retval = "git grep -O: runs a program"
                    break
                if ch in _GIT_GREP_VALUE_LETTERS:
                    skip = i == len(w) - 1
                    break
            if retval:
                break
    return retval

# `git branch`'s listing form, as an allowlist rather than a list of the ways
# it writes (#236). The deny-list shape used for `find` and `sort` is wrong
# here: those write a file the sandbox still confines, while the ways `branch`
# writes -- delete, rename, copy, retarget an upstream -- destroy repository
# state the sandbox has no opinion about, so an unlisted flag must park rather
# than pass. A positional argument is a write too: `git branch <name>` creates,
# and `git branch --list <pattern>` cannot be told apart from it here, so the
# pattern form parks and the plain listing does not.
_GIT_BRANCH_READ_FLAGS = frozenset((
    "-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "-l", "--list",
    "-q", "--quiet", "-i", "--ignore-case", "--show-current", "--color",
    "--no-color", "--column", "--no-column", "--sort", "--format",
    "--contains", "--no-contains", "--merged", "--no-merged", "--points-at",
    "--abbrev", "--no-abbrev",
))

# `gh auth status` reports which account is logged in; every other `gh auth`
# subcommand changes the credential, and `--show-token` prints it (#236).
#
# The flag is matched on its name, not on the whole token: gh's flags are
# cobra booleans, so `--show-token=true` is the same request as `--show-token`
# and an exact-token check let it through (Codex adversarial review, #242).
# Any single-dash cluster containing `t` goes with it -- `gh auth status` has
# no other short flag worth the distinction.
_GH_AUTH_READ = "status"
_GH_AUTH_REFUSED_LONG = frozenset(("--show-token",))
_GH_AUTH_REFUSED_LETTERS = frozenset("t")


def _second_namespace(words, texts):
    """Why a card-free gh write reaches past the one repository policy checks,
    or None (#507 review): an API call that forks, transfers or generates a
    repository into another namespace, or a secret, variable or ruleset of an
    organization or user rather than the repository."""
    if words[0] == "api":
        endpoint = policy_mod._gh_api_endpoint(["gh"] + [t if t is not None else "\x00" for t in texts]) or ""
        # The path the server routes on (GHSA-2mg2-67qh-j46g): a query or a
        # fragment after it changes nothing, and `%74ransfer` is `transfer`.
        path = re.split(r"[?#]", urllib.parse.unquote(endpoint), maxsplit=1)[0]
        if re.search(r"/(?:forks|transfer|generate)/*$", path, re.IGNORECASE):
            return "gh api: this endpoint creates or moves a repository elsewhere"
    if words[0] in ("secret", "variable", "ruleset"):
        for t in texts:
            if t is None:
                return f"gh {words[0]}: an argument is not a literal"
            # `-o` or `-u` anywhere in a word of short options: `-po ORG`.
            if t.startswith(("--org", "--user")) or (len(t) > 1 and t[0] == "-" and t[1] != "-"
                                                     and set(t[1:]) & set("ou")):
                return f"gh {words[0]}: an organization or user {words[0]} reaches past the repository"
    return None


# The one host an uncarded gh command may name. `github_repos` and
# `github_write` describe its namespace and no other (#253), and gh sends an
# enterprise token to whatever other host a command names.
_GH_HOST = "github.com"
_GH_OTHER_HOST = "gh: another host is outside this channel's scope"
_GH_BARE_URL = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*://|git@)\S*$")
# Nouns whose first operand policy reads when it is a URL: an issue or a pull
# request by its URL, a repository by its.
_GH_URL_OPERAND_NOUNS = frozenset(("pr", "issue", "repo"))
# Nouns under which gh reads a repository, or a host, from a URL among the
# words: an item's URL, a repository's, an endpoint's.
_GH_URL_NOUNS = frozenset(("pr", "issue", "repo", "api", "label"))


def _gh_repo_host(value):
    """The host a gh repository argument names: "" for a bare OWNER/REPO, and
    None when this cannot read the argument as a repository."""
    retval = None
    if _GH_BARE_URL.match(value):
        try:
            host = (value[4:].split(":", 1)[0].split("/", 1)[0] if value.startswith("git@")
                    else urllib.parse.urlsplit(value).hostname)
        except ValueError:
            host = None
        retval = host.lower() if host else None
    else:
        parts = value.split("/")
        if len(parts) in (2, 3) and all(re.fullmatch(r"[\w.-]+", part) for part in parts):
            retval = "" if len(parts) == 2 else parts[0].lower()
    return retval


def _gh_repo_operands(texts, plain, slot, strict):
    """Why a `gh repo` command names a repository that policy does not read,
    or None. Policy reads the first operand after the action, past the options
    it knows to take a value. A read is held to the host and, for `view` and
    `list`, to one operand: with two, one may be the value of an option
    neither layer knows, and policy would read the wrong one. A command that
    may write is held to one operand right after the action, written
    `OWNER/REPO`: a bare name is a repository of the token's owner, and a
    second operand is a second repository."""
    retval = None
    action = plain[1][1] if len(plain) > 1 else None
    flags = policy_mod._gh_repo_flags(action)
    operands = [(i, t) for i, t in plain[2:] if texts[i - 1] not in flags]
    if "--" in texts:
        # `gh repo clone o/r -- --config=...` hands the rest to `git clone`,
        # where a setting can run a program or send the clone elsewhere
        # (GHSA-2mg2-67qh-j46g).
        retval = "gh repo: what follows `--` goes to git, and this does not read it"
    if action in policy_mod._GH_REPO_BY_FLAG:
        # A new name, a path, a key: not a repository, and policy reads none.
        operands = []
    for i, t in operands:
        host = _gh_repo_host(t) if "/" in t else ""
        if retval:
            break
        if "/" not in t:
            if strict:
                retval = "gh repo: a bare name is not a repository the scope check reads"
        elif host is None:
            retval = "gh repo: an argument that this cannot read as a repository"
        elif host not in ("", _GH_HOST):
            retval = _GH_OTHER_HOST
        elif strict and i != slot:
            retval = "gh repo: a repository that is not the first operand"
    if not retval and len(operands) > 1 and action in ("view", "list"):
        # One of them may be the value of an option this does not know, and
        # then policy reads the wrong one.
        retval = "gh repo: more than the one operand the scope check reads"
    if strict and not retval:
        if slot < 0 or len(operands) > 1:
            retval = "gh repo: more than the one operand the scope check reads"
        elif any(t.split("=", 1)[0] in ("--source", "--template")
                 or (t.startswith("-") and not t.startswith("--") and len(t) > 2) for t in texts):
            retval = "gh repo: an option that may name a second repository"
    return retval


def _gh_unread_target(texts, strict):
    """Why policy cannot have read every repository and host this gh command
    names, or None (GHSA-2mg2-67qh-j46g). policy._check_github reads a
    repository from `-R`/`--repo`, from the first operand of `gh repo
    <action>`, and from an issue or pull request URL among the operands of
    `gh issue|pr <action>`. Which word is an operand and which an option's
    value depends on tables of gh's options, and gh takes a host with a
    repository. So a command keeps its card unless it names both where no
    table is needed: a URL only right after the action. `strict` is a command
    that may write."""
    retval = None
    plain, repo_values, pending = [], [], None
    for i, t in enumerate(texts):
        if retval:
            break
        if t is None:
            retval = "gh: an argument is not a literal"
        elif pending:
            if pending != "--hostname":
                repo_values.append(t)
            pending = None
        elif t in GH_VALUE_FLAGS:
            pending = t
        elif t.startswith("--repo="):
            repo_values.append(t.split("=", 1)[1])
        elif t.split("=", 1)[0] == "--branch-repo":
            retval = "gh --branch-repo: a second repository, which the scope check does not read"
        elif t.startswith("--") or not t.startswith("-"):
            if not t.startswith("-"):
                plain.append((i, t))
        elif t[1:2] == "R":
            repo_values.append(t[2:].lstrip("="))
        elif "R" in t[2:]:
            retval = "gh: -R bundled with other short flags, where the scope check does not read it"
    noun = plain[0][1] if plain else ""
    slot = plain[1][0] + 1 if len(plain) > 1 and plain[1][0] == plain[0][0] + 1 else -1
    for value in repo_values:
        host = _gh_repo_host(value)
        if retval:
            break
        if host is None:
            retval = "gh -R: not a repository this can read"
        elif host not in ("", _GH_HOST):
            retval = _GH_OTHER_HOST
    for i, t in plain[1:]:
        if retval:
            break
        if not _GH_BARE_URL.match(t):
            continue
        if noun not in _GH_URL_NOUNS and texts[i - 1].startswith("-"):
            # Under the other nouns gh reads no repository from a URL (gh
            # 2.107 sends one given for a run or a release as a name, in the
            # path of the request). Right after an option it is that option's
            # value, as in `gh release create v1 --notes https://example.com/x`.
            # Anywhere else it keeps the card, in case a later gh reads it.
            continue
        host = _gh_repo_host(t)
        if noun == "repo" and texts[i - 1] in policy_mod._gh_repo_flags(plain[1][1]):
            continue
        if noun == "api":
            # policy reads an endpoint given as a URL only on api.github.com.
            retval = None if host == "api." + _GH_HOST else _GH_OTHER_HOST
        elif host not in (_GH_HOST, "gist." + _GH_HOST):
            retval = _GH_OTHER_HOST
        elif noun in FREE_GH_NOUNS and (i != slot or noun not in _GH_URL_OPERAND_NOUNS):
            # A read too: gh follows a pull request's or an issue's URL to its
            # repository from any place among the options.
            retval = "gh: a URL where the scope check does not read one"
    if not retval and noun == "repo":
        retval = _gh_repo_operands(texts, plain, slot, strict)
    return retval


def _gh_auth_refusal(texts):
    """Why this `gh auth status` is not a read, or None."""
    retval = None
    for t in texts:
        if t is None:
            retval = "gh auth status: an argument is not literal"
            break
        if t.split("=", 1)[0] in _GH_AUTH_REFUSED_LONG:
            retval = "gh auth status --show-token: prints the credential"
            break
        if t.startswith("-") and not t.startswith("--") and set(t[1:]) & _GH_AUTH_REFUSED_LETTERS:
            retval = "gh auth status -t: prints the credential"
            break
    return retval

# `gh <noun> <action>` pairs that only read. `api` is deliberately absent: it
# takes -X POST, and it reaches any repo the token reaches, which is the open
# scope question in #150.
GH_READ_NOUNS = frozenset(("pr", "issue", "repo", "run", "workflow", "release", "label"))
GH_READ_ACTIONS = frozenset(("list", "view", "status", "diff", "checks"))

# `aws <service> <operation>` where the operation only reads. Everything else,
# `cp`/`mv`/`rm`/`sync` included, falls through and parks.
AWS_READ_PREFIXES = ("list-", "get-", "describe-")

# ...except these, which are read-prefixed and still write a local file. The
# AWS CLI spells that destination as a bare trailing positional -- its own help
# for s3api get-object: "outfile (string) Filename where the content will be
# saved. Note that the outfile parameter is specified without an option name
# such as --outfile." Having no option name is exactly what makes it
# unfilterable by flag, so the operations are named instead.
#
# This is a deny set, not a proof: the sandbox is what bounds an operation not
# listed here, confining the write to the channel's tree the same as any
# FS_VERBS write. What the list buys is that the grant layer stops calling such
# a command "read-only" while it writes.
AWS_WRITES_OUTFILE = frozenset(("get-object", "get-object-torrent", "get-media"))

# ...and these, which read nothing on this machine and hand back credentials.
# They do not mutate, so calling them "not a read" needs the #149 argument
# rather than the mutation one: a fetch is read-only here while being an effect
# out there, and these are read-only here while putting secret material into a
# channel. The redactor is not a second line for this -- `tools.py` says it
# where it matters: "a bare token has no shape the redactor can catch" -- so a
# secret this layer auto-runs is a secret in the transcript, which no later
# denial undoes.
#
# Stricter than voitta-yolt 1.6.0 on purpose. Measured there: get-secret-value,
# get-login-password, get-session-token and get-parameter --with-decryption all
# classified `safe`, which on this side meant auto-run with no card. Inheriting
# that was defensible while the classifier owned the read-only list. Asserting
# it here is not.
AWS_RETURNS_SECRET = frozenset((
    "get-login-password", "get-authorization-token", "get-secret-value",
    "get-parameter", "get-parameters", "get-parameters-by-path",
    "get-session-token", "get-federation-token", "get-role-credentials",
))

# Global flags that take a separate value. Without these the value is read as
# the subcommand -- `gh --repo o/r pr list` looks like `gh o/r r...`, which then
# matches nothing and parks. That is the safe direction but it parks a real
# read, so the common ones are named. An unknown flag still misparses and still
# parks, which is why this list only ever adds working commands.
GH_VALUE_FLAGS = frozenset(("-R", "--repo", "--hostname"))


def _api_endpoint_glob(word):
    """True for a `gh api` endpoint whose unquoted `?` cannot change which
    repo it names (#617). `repos/o/r/contents/p?ref=sha` is how an agent
    writes a ref query, and sh leaves it as written unless a file in the
    working directory happens to match it.

    A match is possible, and a channel can plant one, so the word is held to
    shapes where every expansion names the same repo: `repos/OWNER/REPO/` is
    literal and comes before the first glob character, and the glob sits in
    the last path segment, which must not start with a dot. That last rule is
    the traversal: macOS /bin/sh is bash 3.2, where `.?` matches `..`, and
    `repos/o/r/.?/.?/x/y` would reach x/y. `*`, `[` and `{` (sh expands
    `a{b,c}`) are refused outright rather than reasoned about: the ref query
    needs only `?`."""
    first = _GLOB_CHARS.search(word or "")
    if first is None or any(c in word for c in "*[{\\"):
        return False
    head, tail = word[:first.start()], word[first.start():]
    m = policy_mod._GH_API_PATH.match(head)
    retval = (m is not None and m.group(0).endswith("/") and "/" not in tail
              and not (head.rsplit("/", 1)[1] + tail).startswith("."))
    return retval

# `npm` subcommands that only read, and read only locally: `ls` walks the
# node_modules tree, no network, no scripts. `view`/`outdated` are absent on
# purpose -- they reach whatever registry a `.npmrc` in the channel tree names,
# with its auth token, and nothing here vets that host against allow_domains.
# install/ci/run/exec/publish run scripts or change the tree; `npx` is another
# verb and parks.
NPM_READS = frozenset(("ls", "list"))

# `vercel` is a per-channel grant scoped to Vercel projects (#327), modelled on
# `aws_profile`: the channel policy names what it may reach, and a command that
# reaches anything else is not granted. The policy key, set in the policy file
# only (never through set_policy, like `unattended`):
#
#     "vercel": {"team": "<slug>", "org_id": "team_...",
#                "projects": {"<name>": "prj_..."}, "writes": false}
#
# The scope is the Vercel project, not the git repo: one repo can deploy to
# several projects and a project can deploy with no repo at all.
#
# Grouped by what the command reaches. Account reads name no target. Team reads
# need the team resolved. Project commands need every piece of target evidence
# present to be in scope, and at least one present.
VERCEL_ACCOUNT_READS = frozenset((("whoami",), ("teams", "ls"), ("teams", "list")))
VERCEL_TEAM_READS = frozenset((
    ("project", "ls"), ("project", "list"), ("projects", "ls"), ("projects", "list"),
    ("domains", "ls"), ("domains", "list"), ("alias", "ls"), ("alias", "list"),
))
VERCEL_PROJECT_READS = frozenset((
    ("ls",), ("list",), ("inspect",), ("logs",), ("env", "ls"), ("env", "list"),
))
# Granted only when the policy also says `"writes": true`. Deliberately absent,
# so they park even in a granted channel: `env pull` writes the project's
# secrets into the tree, `link` rewrites .vercel/project.json -- the file this
# check reads -- and `alias set`/`rm` move a domain, which no project ID pins.
VERCEL_PROJECT_WRITES = frozenset((
    ("deploy",), ("promote",), ("rollback",),
    ("env", "add"), ("env", "rm"), ("env", "remove"),
))
# Subcommands whose first positional after the subcommand is a deployment (URL
# or name) and so a target. `ls` takes a project name there instead.
_VERCEL_DEPLOYMENT_ARG = frozenset(("inspect", "logs", "promote", "rollback"))
# The credential is skipped unread: naming it does not change the target, and
# it is usually `"$VERCEL_TOKEN"`, an expansion. Nothing else may be dynamic.
_VERCEL_TOKEN_FLAGS = frozenset(("--token", "-t"))
# These ARE the target, so their value is read and checked.
_VERCEL_TEAM_FLAGS = frozenset(("--scope", "-S", "--team", "-T"))
# Value flags that only shape output or timing.
_VERCEL_VALUE_FLAGS = frozenset(("--output", "-o", "--timeout", "--limit", "-n",
                                 "--environment", "--since", "--until"))
_VERCEL_FLAGS = frozenset(("--prod", "--yes", "-y", "--debug", "-d", "--no-color",
                           "--json", "--force", "-f", "--wait", "--follow",
                           "--version", "-v"))
# Any other flag parks: `--cwd`, `--local-config`/`-A` and `--global-config`/`-Q`
# move where the link is read from, `--name` renames the project a deploy goes
# to, and an unknown value flag would have its value read as a target.
AWS_VALUE_FLAGS = frozenset((
    "--profile", "--region", "--endpoint-url", "--output", "--query",
    "--ca-bundle", "--cli-read-timeout", "--cli-connect-timeout", "--color",
))
# Global aws options that take no value. Before the operation, an option that
# is neither one of these nor in AWS_VALUE_FLAGS may be one that takes the
# next word: aws accepts any unambiguous prefix of an option's name, so
# `--quer` is `--query` and the spellings cannot be listed (`aws s3 --quer ls
# rm s3://b/k` removes).
AWS_LONE_FLAGS = frozenset((
    "--debug", "--no-verify-ssl", "--no-paginate", "--no-sign-request",
    "--no-cli-pager", "--no-cli-auto-prompt",
))

# Local git writes that need no repository state.
GIT_LOCAL = frozenset(("add", "mv", "stash"))

# git global options that leave alone where git takes its repository, its
# configuration and its helper programs from. An allowlist: every other global
# option is refused, because several of the ones that are not here choose
# exactly that, and an unlisted one is not one this layer has read.
_GIT_GLOBAL_OK = frozenset((
    "--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs",
    "--no-replace-objects", "--no-advice",
))

# Structural nodes to descend through; their operator tokens are skipped.
_CONTAINERS = frozenset(("program", "list", "pipeline"))
_SKIP = frozenset(("&&", "||", ";", "|", "&", "\n", ";;", "comment"))

_DEV_OK = frozenset(("/dev/null", "/dev/stdout", "/dev/stderr"))
_TEXT_SCOPED = frozenset(("git", "gh", "aws", "npm"))
_SYSTEM_BIN = frozenset(("", "/bin", "/usr/bin", "/sbin", "/usr/sbin",
                         "/usr/local/bin", "/opt/homebrew/bin"))

# `<` is the only redirect operator that does not write. Anything else, and
# anything unrecognized, counts as a write -- the fail-closed direction.
_READ_REDIRECT = frozenset(("<",))

# ...with one exception, and it is an exception about descriptors rather than
# about files (#213). `2>&1` opens nothing: it points one descriptor at
# another, and `2>&-` closes one. Neither names a path, so neither can write.
# Counting them as writes made `jq . big.json 2>&1 | head` park for an approval
# card -- a local read of a local file, refused for a reason unrelated to what
# it does.
_DUP_OPS = frozenset((">&", "<&"))
_CLOSE_OPS = frozenset((">&-", "<&-"))


def _fd_dup(node):
    """True when a file_redirect only moves or closes a descriptor.

    The distinction is bash's and it is genuinely ambiguous in the text:
    `>&word` duplicates a descriptor when `word` is a number, and redirects
    both streams into a *file* named `word` when it is not. So `>&2` writes
    nothing and `>&out.txt` writes a file, spelled with the same operator.

    We do not re-implement that rule -- tree-sitter has already applied it, and
    types the two destinations `number` and `word`. Reading the node type is
    therefore asking the parser what bash decided, rather than asking a regex
    what the string looks like. Anything that is neither (`$X`, unparsed, a
    destination we do not recognize) falls through to the write path, which is
    the fail-closed direction and where `&>file` stays too."""
    types = [c.type for c in node.children]
    if any(t in _CLOSE_OPS for t in types):
        retval = True
    else:
        retval = (any(t in _DUP_OPS for t in types)
                  and bool(node.children)
                  and node.children[-1].type == "number")
    return retval


def _stdout_write(node):
    """True for a `>` or `>>` file redirect of standard output."""
    ops = [c.type for c in node.children]
    fds = [c for c in node.children if c.type == "file_descriptor"]
    retval = (any(op in (">", ">>") for op in ops)
              and all(c.text in (b"1",) for c in fds))
    return retval


def _reads_only(node):
    retval = any(c.type in _READ_REDIRECT for c in node.children)
    return retval


def _text(node, src):
    retval = src[node.start_byte:node.end_byte].decode("utf-8", "replace")
    return retval


def _static(node):
    """True when the node contains no expansion or substitution."""
    if node.type in ("simple_expansion", "expansion", "command_substitution",
                     "process_substitution", "arithmetic_expansion"):
        return False
    retval = all(_static(c) for c in node.children)
    return retval


# The parts of `${...}` that only name a variable. Anything else in it is an
# operator, and several of them evaluate the value as code rather than read it.
_PLAIN_EXPANSION = frozenset(("${", "}", "variable_name", "special_variable_name"))

# Operators that read a value and evaluate nothing (#412): pattern removal,
# pattern replacement and a default for an unset or empty name. None of them
# assigns, fails the shell, indirects or does arithmetic; offsets, lengths,
# subscripts, `!`, `@` transforms, `=`, `:=`, `?` and `:?` are not here.
_INERT_OPERATORS = frozenset(("#", "##", "%", "%%", "/", "//", "/#", "/%", "-", ":-"))
# The node types tree-sitter gives the operands of those operators. `regex` is
# a leaf whose text tree-sitter does not parse (`${a#$(id)}` is one regex
# node), so the operand is judged from its bytes as well (_INERT_OPERAND).
_INERT_OPERAND_NODES = frozenset(("regex", "word", "/", "concatenation",
                                  "simple_expansion", "$", "variable_name"))
# An operand's bytes, from the operator to the closing brace: literal text and
# globs, with `$` only as a bare `$name`. No backquote, backslash, quote,
# brace or parenthesis, so nothing in it can substitute (`$(`, `${`, and
# `<(`/`>(`, which bash runs inside a pattern or a default too), do arithmetic
# (`$[`), hide one of those behind an escape or a quote, or end the expansion
# somewhere other than where tree-sitter ends it. An extglob such as `@(a|b)`
# parks with them.
_INERT_OPERAND = re.compile(rb"(?:[^$`\\'\"{}()]|\$[A-Za-z_][A-Za-z0-9_]*)*")


def _inert_expansion(node):
    """True for `${name}` or `${name OP operand}` with OP in _INERT_OPERATORS
    and an operand that is itself inert. The operand stays an expansion, so the
    word is no more static than `$name` is: a default such as `${d:-~/x}` is
    never read as a path, and every check that refuses `$name` refuses it."""
    kids = node.children
    if all(c.type in _PLAIN_EXPANSION for c in kids):
        return True
    retval = (len(kids) >= 3 and kids[0].type == "${" and kids[-1].type == "}"
              and kids[1].type in ("variable_name", "special_variable_name")
              and kids[2].type in _INERT_OPERATORS
              and all(_inert_operand_node(c) for c in kids[3:-1]))
    if retval:
        base = node.start_byte
        operand = node.text[kids[2].end_byte - base:kids[-1].start_byte - base]
        retval = _INERT_OPERAND.fullmatch(operand) is not None
    return retval


def _inert_operand_node(node):
    retval = (node.type in _INERT_OPERAND_NODES
              and all(_inert_operand_node(c) for c in node.children))
    return retval


def _evaluates(node):
    """True when expanding the node can run code although no substitution is
    written (#373 review). Arithmetic evaluates a variable's VALUE as an
    expression, and an array subscript in it runs a substitution: with a file
    named `a[$(touch P)]`, `for x in a*; do echo $((x)); done` runs `touch P`,
    and so does `echo 'a[$(touch P)]'; echo $((_))` with no loop at all. The
    same goes for `$[x]`, an offset or length (`${z:x}`), indirection
    (`${!x}`) and `${x@P}`. So `${...}` is accepted only as a bare name or
    with an operator that evaluates nothing (_inert_expansion) -- an
    allowlist -- and arithmetic never."""
    if node.type == "arithmetic_expansion":
        return True
    if node.type == "expansion" and not _inert_expansion(node):
        return True
    retval = any(_evaluates(c) for c in node.children)
    return retval


def _no_substitution(node):
    """True when nothing under the node runs a command. `$VAR` is fine --
    it expands, it does not execute. Arithmetic and parameter operators that
    evaluate a value are not (`_evaluates`)."""
    if node.type in ("command_substitution", "process_substitution"):
        return False
    if _evaluates(node):
        return False
    retval = all(_no_substitution(c) for c in node.children)
    return retval


# An unquoted word with these is a pathname pattern: bash expands it against
# the filesystem, so the directory it names is not the text this layer reads
# (#500 review). A `cd` or `-C` to one goes nowhere statically known.
_GLOB_CHARS = re.compile(r"[*?\[]")


def _plain_word(node, src):
    """(text, quoted) for one argument bash reads exactly as written: a bare
    word with no escapes, or a whole quoted string with nothing expanded or
    escaped inside it. None for anything else, such as a word mixing quoted
    and unquoted parts, whose meaning this layer does not reproduce."""
    raw = _text(node, src)
    if not _static(node) or "\\" in raw:
        return None
    if node.type == "word":
        retval = (raw, False)
    elif node.type in ("raw_string", "string") and len(raw) >= 2 and raw[0] == raw[-1]:
        retval = (raw[1:-1], True)
    else:
        retval = None
    return retval


def _unquote(text):
    retval = text
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        retval = text[1:-1]
    return retval


def _literal_word(node, src):
    """The word bash ends up with, when that takes no shell rules beyond quote
    removal to work out, else None. A check has to read what the command gets
    rather than what the source looks like, so quoted pieces are joined, a
    double-quoted string's escapes are decoded (_dq_unescape), and an unquoted
    word with a glob, a brace or an escape is not read at all. The escaped
    parentheses and `!` of a `find` expression are the one exception."""
    text = _text(node, src)
    retval = None
    if node.type == "raw_string":
        retval = text[1:-1]
    elif node.type in ("word", "number"):
        if text in ("\\(", "\\)", "\\!"):
            retval = text[1:]
        elif not any(ch in text for ch in "\\{*?["):
            retval = text
    elif (node.type == "string"
          and all(c.type in ('"', "string_content") for c in node.children)):
        retval = _dq_unescape(text[1:-1])
    elif node.type == "ansi_c_string" and text.startswith("$'") and text.endswith("'"):
        retval = _ansi_c_unescape(text[2:-1])
    elif node.type == "concatenation" and _contiguous(node):
        parts = [_literal_word(c, src) for c in node.children]
        retval = "".join(parts) if all(p is not None for p in parts) else None
    return retval


_ANSI_C_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n",
                  "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}
_ANSI_C_NUMERIC = (("x", "0123456789abcdefABCDEF", 2, 16), ("u", "0123456789abcdefABCDEF", 4, 16),
                   ("U", "0123456789abcdefABCDEF", 8, 16))


def _ansi_c_unescape(body):
    """The word bash makes of `$'...'` (#546), or None when it takes a rule
    this does not model. Models wrote issue and PR bodies this way, and
    reading it as "not a literal" sent every such `gh issue create` to a card
    in channels that let GitHub writes through. Nothing in it expands, so it
    is as static as a single-quoted string once its escapes are decoded.
    Refused: `\\c` (a control character built from the next one) and any
    escape that yields NUL, where bash ends the word early."""
    out, i = [], 0
    while i < len(body):
        ch = body[i]
        if ch != "\\" or i + 1 >= len(body):
            out.append(ch)
            i += 1
            continue
        nxt = body[i + 1]
        if nxt in _ANSI_C_SIMPLE:
            out.append(_ANSI_C_SIMPLE[nxt])
            i += 2
            continue
        if nxt == "c":
            return None
        if nxt in "01234567":
            j = i + 1
            while j < len(body) and j < i + 4 and body[j] in "01234567":
                j += 1
            code = int(body[i + 1:j], 8) & 0xFF
        else:
            spec = next((sp for sp in _ANSI_C_NUMERIC if sp[0] == nxt), None)
            if spec is None:
                out.append(ch + nxt)        # bash keeps an unknown escape as written
                i += 2
                continue
            j = i + 2
            while j < len(body) and j < i + 2 + spec[2] and body[j] in spec[1]:
                j += 1
            if j == i + 2:
                out.append(ch + nxt)        # `\\x` with no digits stays as written
                i += 2
                continue
            code = int(body[i + 2:j], spec[3])
        if code == 0 or code > 0x10FFFF:
            return None
        out.append(chr(code))
        i = j
    retval = "".join(out)
    return retval


def _dq_unescape(body):
    """The word a double-quoted string with no expansion in it becomes. Inside
    double quotes a backslash escapes only `$`, a backquote, `"`, `\\` and a
    newline (which it removes with itself); before anything else it stays, so
    `"\\n"` is the two characters backslash and n, which is what curl's `-w`
    and printf want. That is fixed by the shell, not by the command, so the
    result is the word the command gets."""
    out, i = [], 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in '$`"\\':
                out.append(nxt)
            elif nxt != "\n":
                out.append(ch + nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    retval = "".join(out)
    return retval


def _contiguous(node):
    """True when the parts of a word touch: nothing, not even a line
    continuation, sits between them."""
    kids = node.children
    retval = all(a.end_byte == b.start_byte for a, b in zip(kids, kids[1:]))
    return retval


def _glob_text(node, src):
    """A word as written, globs and all, when quote removal is the only other
    rule it needs; else None."""
    text = _text(node, src)
    retval = None
    if node.type in ("word", "number"):
        retval = text if "\\" not in text else None
    elif node.type == "concatenation" and _contiguous(node):
        parts = [_glob_text(c, src) for c in node.children]
        retval = "".join(parts) if all(p is not None for p in parts) else None
    else:
        retval = _literal_word(node, src)
    return retval


def _arg_word(node, src):
    """An argument as the command gets it, for checks that compare it with
    option names; None when that cannot be read. A glob is kept as written
    when it starts with a literal character other than a dash: every word it
    can expand to starts with that character, so none of them is an option."""
    retval = _literal_word(node, src)
    if retval is None:
        text = _glob_text(node, src)
        if text and text[0] not in "-*?[{":
            retval = text
    return retval


# The word after which an argument is never an option (#373). Only `--`:
# `--end-of-options` ends option parsing in git's parse-options, but `git
# shortlog --end-of-options $(echo --output=x)` still hands the words after it
# to the revision parser as options, and writes x (#373 review). getopt does
# not know it at all.
_END_OF_OPTIONS = "--"

# ...and only when nothing before it takes it as a value: in `git log --grep --
# $(...)` or `grep -e -- $(...)` the `--` is the pattern, and the
# substitution's words are options again (`--output=F` writes F). So the word
# just before the marker must be one that cannot take a separate value: a word
# without a dash, an option with its value attached (`--format=x`), or one of
# these flags that take none. An allowlist, so an unlisted flag before `--`
# parks -- `wc -l -- $(...)` included.
_NO_VALUE_FLAGS = frozenset((
    "--oneline", "--stat", "--name-only", "--name-status", "-p", "--patch",
    "--all", "--cached", "--porcelain", "-z",
))

# Grants that are reads, by the reason this module gives them. A loop body and
# a substitution must be made of these and nothing else (#373): a read run ten
# times is still a read, and a write is not, whoever vouched for it once.
_READ_LISTINGS = frozenset(("git branch: listing", "git remote: listing",
                            "git worktree list: listing", "git config: read"))

# A loop variable is assigned in the running shell, so its name picks what it
# overwrites. `for PATH in /tmp/x; do ls; done` runs whatever `ls` is in
# /tmp/x, and `IFS` re-splits every later word. Those and the proxy and GIT_*
# variables a read follows are upper case or carry an underscore, so the names
# accepted are the short lower-case ones people write: `f`, `file`, `d`, `i`.
_LOOP_VAR = re.compile(r"[a-z][a-z0-9]*")


def _frees_marker(prev):
    """True when a `--` right after the word `prev` ends the options rather
    than being prev's value. None, a word this layer could not read, is not."""
    retval = prev is not None and (not prev.startswith("-") or "=" in prev
                                   or prev in _NO_VALUE_FLAGS)
    return retval


def _read_grant(verb, reason):
    """True when a granted segment was granted as a read. `vercel` is left out
    even for its reads: its grant reads a link file that another segment could
    rewrite, which `check` judges across the whole command (#327)."""
    retval = verb != "vercel" and (reason.endswith(": read-only") or reason in _READ_LISTINGS)
    return retval


def _bare_substitution(node):
    """The command_substitution an argument is, quoted or not, else None. Only
    this shape: a substitution glued to other text is a word this layer would
    have to assemble before it could say where it starts."""
    retval = None
    if node.type == "command_substitution":
        retval = node
    elif node.type == "string":
        inner = [c for c in node.children if c.type != '"']
        if len(inner) == 1 and inner[0].type == "command_substitution":
            retval = inner[0]
    return retval


def _is_device(target, tracked=None):
    """True for a path under /dev, however it is spelled, including relative to
    the tracked directory."""
    t = os.path.normpath(_resolve(target, tracked) or target)
    t = "/" + t.lstrip("/") if t.startswith("/") else t
    retval = t == "/dev" or t.startswith("/dev/")
    return retval


# A heredoc is granted only in the shapes where bash and tree-sitter provably
# agree on where it ends and what its text does: a plain delimiter or a wholly
# quoted one, and a closing line that is the delimiter and nothing else. In an
# unquoted body, anything the parser does not model is refused from the raw
# bytes, because a node that is not in the tree cannot be walked.
_HEREDOC_OPEN = frozenset(("<<", "<<-", "heredoc_start", "heredoc_body", "heredoc_end"))
_HEREDOC_DELIM = re.compile(r"""[A-Za-z0-9_]+|'[A-Za-z0-9_.-]+'|"[A-Za-z0-9_.-]+\"""")
# `$[` is arithmetic in its old spelling, code for the same reason `$((` is
# (`_evaluates`); `$((` is caught by `$(`.
_HEREDOC_UNSAFE = (b"`", b"$(", b"$[", b"\\\n")


def _heredoc_refusal(c, src):
    """Why this heredoc's extent or body cannot be trusted, or None."""
    kinds = {k.type: k for k in c.children}
    start = kinds.get("heredoc_start")
    end = kinds.get("heredoc_end")
    if start is None or end is None:
        return "heredoc without an opening or closing delimiter"
    raw = _text(start, src)
    if not _HEREDOC_DELIM.fullmatch(raw):
        return "heredoc delimiter is not plain or wholly quoted"
    delim = _unquote(raw).encode()
    clean = (lambda ln: ln.lstrip(b"\t")) if "<<-" in kinds else (lambda ln: ln)
    last = src.rfind(b"\n", 0, end.start_byte) + 1
    if clean(src[last:end.end_byte]) != delim or src[end.end_byte:end.end_byte + 1] not in (b"", b"\n"):
        return "heredoc closing line is not its delimiter"
    body = src[src.find(b"\n", start.end_byte) + 1:last]
    if any(clean(ln) == delim for ln in body.split(b"\n")):
        return "heredoc delimiter appears inside its body"
    if raw == _unquote(raw) and any(tok in body for tok in _HEREDOC_UNSAFE):
        return "command substitution in a heredoc or herestring"
    return None


def _resolve(target, tracked, quoted=False):
    """A literal path against the tracked directory, or None. A quoted word
    keeps its `~`: the shell does not expand it there, so neither may this."""
    retval = None
    if tracked is not None and target not in ("-",):
        if not quoted and target[:1] == "~" and target[1:2] in ("+", "-") + tuple("0123456789"):
            # `~+`, `~-` and `~N` are the shell's directories, not a home.
            return retval
        t = target if quoted else os.path.expanduser(target)
        retval = t if os.path.isabs(t) else os.path.join(tracked, t)
    return retval


# Rebuilding the command from the walk (#650 step 3). The shell runs what is
# rebuilt here, not the text the walk was handed, so a word the shell would
# read differently from the walk cannot reach it: each word is emitted as the
# value the walk decoded, quoted for the shell. Where a word cannot be put that
# way, or the command has a shape the rebuild does not cover, it parks.
#
# An unquoted glob has to stay unquoted to expand, so a bare word is emitted as
# written only when every character in it means the same to both: no quote,
# escape, `$`, brace, tilde or anything that ends a word. A leading `~` is a
# tilde expansion, emitted as written under the same rule.
_REBUILD_GLOB = re.compile(r"[A-Za-z0-9_./*?\[\]@%+=:,^!-]+")
_REBUILD_TILDE = re.compile(r"~[A-Za-z0-9_./@%+=:,-]*")
_REBUILD_SEPARATORS = frozenset(("&&", "||", ";", "|", "\n"))
_NULL_OPS = frozenset((">", ">>", "<", "&>", "&>>"))
_BLANKS = re.compile(rb"[ \t\n]*")


def _single_quoted(text):
    """`text` in single quotes, always: in a glob or after a tilde a fragment
    that was quoted must stay quoted, or a `-` in a bracket becomes a range
    and `~x` an expansion (#667 review). shlex.quote leaves safe text bare."""
    retval = "'" + text.replace("'", "'\"'\"'") + "'"
    return retval


def _rebuild_word(node, src):
    """One argument as the shell must get it, or None."""
    text = _text(node, src)
    if node.type == "ansi_c_string" or any(c.type == "ansi_c_string" for c in node.children):
        # `$'\xe9'` is one byte to the shell and a character to the decoder;
        # written back out it would be two bytes (#667 review). Parks.
        return None
    value = _literal_word(node, src)
    retval = None
    if value is not None and text.startswith("~"):
        # A tilde expands only unquoted and only at the start of a word, so
        # that part is kept as written and the rest quoted (#667 review).
        head = node if node.type == "word" else (node.children[0] if node.children else None)
        if head is None or head.type != "word" or not _REBUILD_TILDE.fullmatch(_text(head, src)):
            return None
        tail = [_literal_word(c, src) for c in node.children[1:]] if head is not node else []
        # Always quoted, even where shlex.quote would not: `~"x"` is no
        # tilde expansion, and `~x` would be one.
        retval = _text(head, src) + "".join(_single_quoted(t) for t in tail)
    elif value is not None:
        retval = shlex.quote(value)
    elif node.type == "word":
        retval = text if _REBUILD_GLOB.fullmatch(text) and not text.startswith("~") else None
    elif node.type == "concatenation" and _contiguous(node):
        # A glob with a quoted part: each part keeps its own quoting, so
        # `'*'.txt` stays a literal star and `*.txt` a pattern.
        parts = []
        for n, c in enumerate(node.children):
            if c.type == "word":
                t = _text(c, src)
                ok = _REBUILD_GLOB.fullmatch(t) and not (n == 0 and t.startswith("~"))
                parts.append(t if ok else None)
            elif c.type in ("raw_string", "string"):
                v = _literal_word(c, src)
                parts.append(_single_quoted(v) if v is not None else None)
            else:
                parts.append(None)
        retval = "".join(parts) if all(p is not None for p in parts) else None
    return retval


def _rebuild_redirect(node, src):
    """A descriptor duplication or close, or a redirection to /dev/null, built
    from its parsed parts; None for anything else."""
    kids = list(node.children)
    fd = ""
    if kids and kids[0].type == "file_descriptor":
        fd = _text(kids.pop(0), src)
        if not fd.isdigit():
            return None
    retval = None
    if len(kids) == 1 and kids[0].type in _CLOSE_OPS:
        retval = fd + kids[0].type
    elif len(kids) == 2:
        op, dest = kids
        if op.type in _DUP_OPS and dest.type == "number" and _text(dest, src).isdigit():
            retval = f"{fd}{op.type}{_text(dest, src)}"
        elif op.type in _NULL_OPS and _literal_word(dest, src) == "/dev/null":
            retval = f"{fd}{op.type}/dev/null"
    return retval


def _rebuild_command(node, src):
    """(text, None) for a simple command, or (None, why)."""
    words, redirects = [], []
    for c in node.children:
        if c.type == "command_name":
            name = c.children[0] if len(c.children) == 1 else None
            w = _rebuild_word(name, src) if name is not None and _literal_word(name, src) else None
            if w is None:
                return (None, "a command name it cannot rebuild exactly")
            words.append(w)
        elif c.type == "file_redirect":
            rd = _rebuild_redirect(c, src)
            if rd is None:
                return (None, "a redirection to or from a file")
            redirects.append(rd)
        elif c.type in ("heredoc_redirect", "herestring_redirect", "heredoc_body"):
            return (None, "a heredoc or herestring")
        elif c.type == "variable_assignment":
            return (None, "a variable assignment")
        else:
            w = _rebuild_word(c, src)
            if w is None:
                return (None, "a word with a substitution, a variable, an escape "
                              "or quoting it cannot rebuild exactly")
            words.append(w)
    retval = (" ".join(words + redirects), None)
    return retval


def _stitch(node, src, built):
    """(text, None) for the whole command rebuilt from the walk's records of
    the commands it granted, or (None, why) for the first shape not covered."""
    t = node.type
    if t == "command":
        retval = built.get((node.start_byte, node.end_byte), (None, "a command the walk did not record"))
    elif t == "redirected_statement":
        # Redirects tree-sitter hangs on a whole list bind to its last command
        # in bash; kept after the body in the same order, they still do.
        text, why = _stitch(node.children[0], src, built)
        if text is None:
            return (None, why)
        parts = [text]
        for c in node.children[1:]:
            if c.type != "file_redirect":
                return (None, "a heredoc or herestring")
            rd = _rebuild_redirect(c, src)
            if rd is None:
                return (None, "a redirection to or from a file")
            parts.append(rd)
        retval = (" ".join(parts), None)
    elif t in _CONTAINERS:
        out, sep, prev = [], None, None
        for c in node.children:
            if prev is not None and not _BLANKS.fullmatch(src[prev.end_byte:c.start_byte]):
                return (None, "a line continuation between commands")
            prev = c
            if c.type == "comment":
                continue
            if c.type in _REBUILD_SEPARATORS:
                sep = ";" if c.type == "\n" else c.type
                continue
            if c.type in ("&", "|&"):
                return (None, f"`{c.type}`")
            text, why = _stitch(c, src, built)
            if text is None:
                return (None, why)
            if out:
                out.append(sep or ";")    # statements on separate lines
            out.append(text)
            sep = None
        retval = (" ".join(out), None) if out else (None, "an empty command")
    else:
        retval = (None, {"subshell": "a subshell", "compound_statement": "a { } group",
                         "for_statement": "a loop", "while_statement": "a loop",
                         "if_statement": "an if", "case_statement": "a case",
                         "test_command": "a test", "negated_command": "a `!`",
                         "function_definition": "a function"}.get(t, f"a {t}"))
    return retval


class _Walker:
    def __init__(self, src, start_dir, policy=None, channel=None, thread_ts=None):
        self.src = src
        self.start_dir = start_dir
        # Directory tracking for git: every directory bash could be in at
        # this point of the command, None for one this layer cannot name.
        # While every separator so far is `&&` there is exactly one; past
        # `;`, `||` or a newline an earlier `cd` may have failed, so a later
        # one can start from any of them and they accumulate.
        self.dirs = [start_dir]
        self.and_chain = True
        self.in_pipeline = False
        # in_pipeline as it stood outside the pipeline being walked (#620).
        self.outside_pipeline = False
        self.policy = policy or {}
        # File-only channel opt-in (#253), read once per walk. Not settable
        # through `set_policy`, so a channel cannot talk itself into it.
        self.unattended = bool(self.policy.get("unattended"))
        # Identity of the turn, so a commit grant can read this thread's
        # own record (#238). Absent for a direct call, which then cannot
        # satisfy a check_command -- the safe direction.
        self.channel = channel
        self.thread_ts = thread_ts
        # Probes run git on a repository the channel can write, so they run
        # confined (#421).
        self.probe = gitstate.GitProbe(gitstate.sandboxed(self.policy))
        self.reasons = []
        # Raised while walking the body of a redirect that writes to a real
        # file, so a read verb under it is not granted as a read (#177).
        self.writes_file = False
        # Set when a vercel segment is granted, and when any other segment is
        # granted for something other than a read (#327); `check` refuses both.
        self.vercel_seen = False
        self.other_effect = False
        # The effect class (#651): the current segment's, set by the rule that
        # grants it, and the command's so far. `unclassified` once any granted
        # segment had none.
        self.seg_effect = None
        self.effect = READ
        self.unclassified = False
        # What each granted command rebuilds to (#650 step 3), by byte span.
        self.built = {}
        # Raised while walking a single command whose stdin is a heredoc.
        self.heredoc_stdin = False
        # Raised inside a loop body, a substitution, and the command that takes
        # one (#373): only a read is granted there.
        self.reads_only = False
        # Arguments of the current segment that are `--`-guarded
        # substitutions, by byte span; `git` steps over them.
        self._opaque = frozenset()

    def read_scope(self, fn, *args):
        """fn(*args) with only read rules in force (#373).

        An unattended channel grants `git`, `rm` and the rest on their verb
        (#253), so the unattended branches are switched off here rather than
        their reasons filtered afterwards: a loop or a substitution in an
        unattended channel gets the same answer it gets in an attended one,
        from the same read rules."""
        saved = (self.reads_only, self.unattended, getattr(self, "_seg_text", ""))
        self.reads_only, self.unattended = True, False
        try:
            retval = fn(*args)
        finally:
            self.reads_only, self.unattended, self._seg_text = saved
        return retval

    def loop(self, node):
        """A plain `for x in <words>; do <reads>; done` (#373).

        Each part is allowlisted rather than the known-bad ones refused: the
        keyword is `for` (tree-sitter parses `select` into the same node), the
        list is words this layer can read without running anything, and the
        body is walked like any command with only the read rules in force.
        A C-style loop and `while` are other node types and still park."""
        kids = node.children
        if not kids or kids[0].type != "for":
            return (False, f"{kids[0].type if kids else 'loop'} loop is not grantable")
        var = node.child_by_field_name("variable")
        if var is None or not _LOOP_VAR.fullmatch(_text(var, self.src)):
            return (False, "for: only a short lower-case loop variable is grantable")
        if not any(c.type == "in" for c in kids):
            # Without `in` it iterates "$@", which this layer cannot see.
            return (False, "for: a loop without `in` is not grantable")
        body = None
        for c in kids[1:]:
            if c.type in ("variable_name", "in", ";", "\n"):
                continue
            if c.type == "do_group":
                body = c
            elif node.field_name_for_child(list(kids).index(c)) == "value":
                raw = _text(c, self.src)
                # A quoted `$(` or backtick is inert in the list, but the
                # guardrail is the text: nothing that looks like it runs.
                if (not _static(c) or _glob_text(c, self.src) is None
                        or "$(" in raw or "`" in raw):
                    return (False, "for: the list is not literals or globs")
            else:
                return (False, f"for: {c.type} is not grantable")
        if body is None:
            return (False, "for: no body")
        retval = (True, "")
        for c in body.children:
            if c.type in ("do", "done"):
                continue
            retval = self.read_scope(self.walk, c)
            if not retval[0]:
                break
        return retval

    def substitutions(self, verb, args):
        """None when every command substitution in args can be granted, else
        why not (#373).

        A substitution's output becomes argv, and a word in it that starts
        with a dash becomes an option -- for `git grep`, the one that runs a
        pager. So the rule is about where the words land, not what produced
        them: after a `--` that is no option's value, and only for a command that
        reads past that point as names and nothing else. READ_VERBS qualify by
        their own bar (no argument makes them write). `git` qualifies through
        its read rules, which still judge every word before the `--`. The
        flag-checked verbs do not: `find`, `awk` and `date` read their
        positionals as an expression, a program and a clock setting, so a
        `--` does not make the output inert there. The inner command is walked
        with only the read rules in force. Nothing here asks the classifier."""
        guarded = False
        opaque = []
        prev = ""
        for a in args:
            if _no_substitution(a):
                # git asks again after its subcommand, where its own `--` is.
                word = _literal_word(a, self.src) if _static(a) else None
                guarded = guarded or (word == _END_OF_OPTIONS and _frees_marker(prev))
                prev = word
                continue
            if verb not in READ_VERBS and verb != "git":
                return "only a read verb or git takes one"
            if not guarded:
                return "no `--` before it that ends the options, so its output could be an option"
            inner = _bare_substitution(a)
            if inner is None:
                return "not a whole argument"
            # Its output is captured into argv, so a redirect on the command
            # taking it is not where the inner command writes.
            saved = (self.writes_file, self.heredoc_stdin)
            self.writes_file = self.heredoc_stdin = False
            try:
                for c in inner.children:
                    if c.type in ("$(", ")", "`"):
                        continue
                    ok, why = self.read_scope(self.walk, c)
                    if not ok:
                        return f"inside it, {why}"
            finally:
                self.writes_file, self.heredoc_stdin = saved
            opaque.append((a.start_byte, a.end_byte))
        self._opaque = frozenset(opaque)
        return None

    @property
    def tracked(self):
        """The one directory the shell is in, or None when it could be more
        than one or cannot be named."""
        retval = self.dirs[0] if len(self.dirs) == 1 else None
        return retval

    def _move(self, targets):
        """Record where a directory change lands, from each possible base."""
        if self.and_chain:
            self.dirs = list(dict.fromkeys(targets))
        else:
            self.dirs = list(dict.fromkeys(self.dirs + targets))

    def _walk_children(self, node_type, children):
        """walk() over a container's children: separators move the directory
        bookkeeping, `&` runs its job in a subshell, first refusal wins."""
        retval = (True, "")
        for n, c in enumerate(children):
            if c.type in _SKIP:
                # Past `;`, `||`, `&` or a newline a later segment can run
                # although an earlier `cd` failed or ran in the background,
                # so git may be in any directory the command has named.
                if c.type not in ("&&", "|", "comment"):
                    self.and_chain = False
                continue
            saved = self.in_pipeline
            saved_outside = self.outside_pipeline
            self.outside_pipeline = saved
            self.in_pipeline = saved or node_type == "pipeline"
            # Whatever precedes `&` runs in a subshell of its own: a `cd`
            # in it moves the rest of that job, and nothing after it.
            nxt = children[n + 1] if n + 1 < len(children) else None
            dirs = list(self.dirs) if nxt is not None and nxt.type == "&" else None
            retval = self.walk(c)
            if dirs is not None:
                self.dirs = dirs
            self.in_pipeline = saved
            self.outside_pipeline = saved_outside
            if not retval[0]:
                break
        return retval

    def walk(self, node):
        """(ok, reason) for the subtree. First refusal wins."""
        retval = (True, "")
        if node.type in _CONTAINERS:
            retval = self._walk_children(node.type, node.children)
        elif node.type == "command":
            retval = self.segment(node)
        elif node.type == "redirected_statement":
            retval = self.redirected(node)
        elif node.type == "for_statement":
            retval = self.loop(node)
        elif node.type in _SKIP:
            retval = (True, "")
        else:
            retval = (False, f"{node.type} is not grantable")
        return retval

    def redirect_write(self, c):
        """One file_redirect judged: (refusal, writes_a_file).

        `refusal` is a reason string when the redirect cannot be judged at all,
        and None otherwise -- in which case the second value says whether it
        puts bytes in a file.

        Shared by both callers on purpose. A redirect can sit on either side of
        its command, and bash writes the file either way, so the two parse
        shapes have to reach the same verdict or the rule is decoration (#213).
        """
        # Words after the target belong to the command, whatever node the
        # parser hangs them on, and nothing here reads them as arguments.
        dests = c.children_by_field_name("destination")
        if len(dests) > 1 or (dests and any(k.type in _CLOSE_OPS for k in c.children)):
            return ("words after a redirect target are not grantable", None)
        # No path, nothing to judge: not a device, not in the tree, not a
        # write. Checked before the destination is read at all, because for
        # `2>&1` the "destination" is the number 1.
        if _fd_dup(c):
            return (None, False)
        dest = c.children[-1] if c.children else None
        if dest is None or not _static(dest):
            return ("redirect target is not a literal", None)
        target = _literal_word(dest, self.src)
        if target is None:
            return ("redirect target is not a plain literal", None)
        # `~+` and `~-` expand to directories `cd` chose, so only the home form
        # can be read from here.
        if target.startswith("~") and target != "~" and not target.startswith("~/"):
            return ("redirect target is not a plain literal", None)
        if self.tracked is None and not os.path.isabs(os.path.expanduser(target)):
            return ("redirect target is relative to a directory this cannot read", None)
        if _is_device(target, self.tracked) and target not in _DEV_OK:
            return (f"redirect to device {target}", None)
        # A read verb stops being a read when its output lands in a file
        # (#177). YOLT cannot tell us this -- `cat x`, `cat x > out.txt` and
        # `cat x > /usr/local/bin/foo` are one `unknown` to it, differing only
        # in a reason string nobody parses -- so the redirect is seen here or
        # not at all.
        retval = (None, not _reads_only(c) and target not in _DEV_OK)
        return retval

    def stdin_redirect(self, c):
        """One heredoc or herestring judged: (refusal, writes_a_file, trailing).

        Their text is expanded by bash exactly as an argument is, so it answers
        to the same rule as an argument. What follows a heredoc's opening word
        on its line hangs under this node: a redirect answers to
        `redirect_write`, and the rest of a pipeline or list is returned for
        the caller to walk after the command it follows, in source order."""
        trailing = []
        if not _no_substitution(c):
            return ("command substitution in a heredoc or herestring", None, trailing)
        writes = False
        if c.type == "heredoc_redirect":
            refusal = _heredoc_refusal(c, self.src)
            if refusal is not None:
                return (refusal, None, trailing)
            for part in c.children:
                if part.type == "file_redirect":
                    refusal, redirect_writes = self.redirect_write(part)
                    if refusal is not None:
                        return (refusal, None, trailing)
                    writes = writes or redirect_writes
                elif part.type in ("command", "pipeline", "list", "redirected_statement"):
                    trailing.append(part)
                elif part.type not in _HEREDOC_OPEN and part.type not in ("|", "&&", "||"):
                    return (f"{part.type} after a heredoc is not grantable", None, trailing)
        return (None, writes, trailing)

    def redirected(self, node):
        """A command, pipeline or list with redirects. The body is judged as
        usual; the redirect is an in-tree write the sandbox confines, unless
        it names a device other than the three harmless ones."""
        body = None
        writes = False
        trailing = []
        redirects = []
        # tree-sitter-bash hangs the redirects of `cd d && cat > f <<EOF` on
        # the whole list; bash binds them to the last command alone. So the
        # list's earlier commands are walked first, unredirected -- which also
        # moves the directory a relative redirect target resolves against --
        # and only the last one is judged as the redirect's body.
        listed = next((c for c in node.children if c.type == "list"), None)
        last = None
        if listed is not None and listed.children and listed.children[-1].type in ("command", "pipeline"):
            last = listed.children[-1]
            # The same misparse puts `cd d && git log 2>&1 | head` in a
            # pipeline as `(cd d && git log) 2>&1 | head`, but bash runs
            # `cd d && (git log 2>&1 | head)`: when this is a pipeline's first
            # stage, the list's head runs in the shell outside the pipeline,
            # so its `cd` moves the directory git is judged in (#620). Judged
            # as a pipeline stage instead, the `cd` moved nothing and git was
            # pinned to the channel's checkout, not where it runs.
            parent = node.parent
            first_stage = (parent is not None and parent.type == "pipeline"
                           and parent.named_children and parent.named_children[0].id == node.id)
            saved = self.in_pipeline
            if first_stage:
                self.in_pipeline = self.outside_pipeline
            try:
                head = self._walk_children("list", listed.children[:-1])
            finally:
                self.in_pipeline = saved
            if not head[0]:
                return head
        for c in node.children:
            if c is listed and last is not None:
                body = last
            elif c.type in ("command", "pipeline", "list", "for_statement"):
                body = c
            elif c.type == "file_redirect":
                refusal, redirect_writes = self.redirect_write(c)
                if refusal is not None:
                    return (False, refusal)
                writes = writes or redirect_writes
                redirects.append(c)
            elif c.type in ("heredoc_redirect", "herestring_redirect"):
                refusal, redirect_writes, more = self.stdin_redirect(c)
                if refusal is not None:
                    return (False, refusal)
                writes = writes or redirect_writes
                trailing.extend(more)
            else:
                return (False, f"{c.type} under a redirect is not grantable")
        if body is None:
            return (False, "redirect without a command")
        if writes and (self.reads_only or body.type == "for_statement"):
            # A loop or a substitution is granted as a read (#373); a file it
            # writes would make it something else. `2>/dev/null`, `2>&1` and
            # `<` write nothing and stay.
            return (False, "a redirect to a file in a loop or a substitution")
        before = len(self.reasons)
        saved = self.writes_file
        saved_heredoc = self.heredoc_stdin
        # `cat > f <<EOF` is how an agent writes a file. The heredoc was judged
        # above, so a lone `cat` reading it is the same write `tee f` is.
        # Only when the heredoc is the sole stdin and stdout is what lands in
        # the file: bash takes the last stdin redirect, so a `<` beside it
        # would make this a file copy (#177), and a stderr redirect writes
        # nothing of cat's output.
        # A redirect written after the heredoc's opening word hangs under the
        # heredoc node, so its children count too.
        kids = list(node.children) + list(body.children)
        kids += [k for c in node.children if c.type == "heredoc_redirect" for k in c.children]
        self.heredoc_stdin = (
            body.type == "command"
            and sum(c.type == "heredoc_redirect" for c in kids) == 1
            and not any(c.type == "herestring_redirect" or c.type == "file_redirect" and _reads_only(c)
                        for c in kids)
            and any(c.type == "file_redirect" and _stdout_write(c) for c in kids))
        self.writes_file = self.writes_file or writes
        if writes:
            # A redirect writes before a later segment runs, which is the same
            # hazard the result path marks for `cp`/`mv` (#328 r2):
            # `printf x > .vercel/project.json && vercel deploy` must park.
            self.other_effect = True
        retval = self.walk(body)
        self.writes_file = saved
        self.heredoc_stdin = saved_heredoc
        if retval[0]:
            # A redirect after a list opens its file once the list's `cd`s
            # have run, so the directory is judged again where it now stands.
            for c in redirects:
                refusal, _ = self.redirect_write(c)
                if refusal is not None:
                    return (False, refusal)
        if retval[0] and len(self.reasons) > before:
            self.reasons[-1] += " > redirect"
        for part in trailing:
            if not retval[0]:
                break
            retval = self.walk(part)
        return retval

    def argv(self, node):
        """(verb, args) with verb the basename of a literal command name, or
        (None, []) when the command name is not literal or has a prefix."""
        verb = None
        args = []
        for c in node.children:
            if c.type == "command_name":
                if not _static(c):
                    return (None, [])
                # A path outside the system's own directories is some other
                # program that shares a name with a verb, so it keeps its path
                # and matches nothing here.
                verb = _unquote(_text(c, self.src))
                if os.path.dirname(verb) in _SYSTEM_BIN:
                    verb = os.path.basename(verb)
            elif c.type == "variable_assignment":
                return (None, [])
            elif c.type == "heredoc_body":
                continue
            elif c.type in ("file_redirect", "heredoc_redirect", "herestring_redirect"):
                continue
            else:
                args.append(c)
        retval = (verb, args)
        return retval

    def segment(self, node):
        """A redirect may sit before its command as well as after it.

        `>out.txt cat f` is `cat f > out.txt` with the words in the other
        order, and bash writes the file for both. Only the trailing form parses
        as a `redirected_statement`; the leading one is a `file_redirect` child
        of the command node, which `redirected()` never sees and `argv()`
        skips outright -- so `cat f > out.txt` parked while `>out.txt cat f`
        was granted as "cat: read-only", and the difference was word order
        (#213). Found reviewing the descriptor-dup change above; it predates
        it."""
        saved = (self.writes_file, self.reads_only, self.unattended)
        try:
            retval = self._segment(node)
        finally:
            self.writes_file, self.reads_only, self.unattended = saved
        return retval

    def _segment(self, node):
        text = _text(node, self.src)
        # Kept for the handlers that have to ask about reach: an unattended
        # `git push` is granted on its subcommand and still has to name a host
        # this channel was given (#253).
        self._seg_text = text
        self._opaque = frozenset()
        for c in node.children:
            if c.type == "file_redirect":
                refusal, writes = self.redirect_write(c)
                if refusal is not None:
                    return (False, refusal)
                if writes and self.reads_only:
                    return (False, "a redirect to a file in a loop or a substitution")
                self.writes_file = self.writes_file or writes
                if writes:
                    self.other_effect = True
            elif c.type in ("heredoc_redirect", "herestring_redirect"):
                refusal, writes, more = self.stdin_redirect(c)
                if refusal is not None:
                    return (False, refusal)
                if more:
                    return (False, "a statement after a heredoc here is not grantable")
                self.writes_file = self.writes_file or writes
            elif c.type == "heredoc_body" and not _no_substitution(c):
                return (False, "command substitution in a heredoc or herestring")
        # Two parser words with only line continuations between them are one
        # word to bash, and every check below would read it as two.
        for a, b in zip(node.children, node.children[1:]):
            gap = self.src[a.end_byte:b.start_byte]
            if gap and not gap.replace(b"\\\n", b""):
                return (False, "a line continuation joins two words")
        verb, args = self.argv(node)
        if verb is None:
            return (False, "command with a prefix or a non-literal name")
        # Nothing granted here may carry an argument that runs something:
        # `cp $(rm -rf x) b`, `cd $(curl ... | sh)`. The allowlisted verbs
        # and `cd` are judged on the verb alone, and YOLT only sees the
        # segments that fall through to it, so the check is unconditional --
        # except for a read run inside a read, behind `--` (#373), and then
        # the command taking it is held to the read rules as well.
        if any(_evaluates(a) for a in args):
            return (False, f"{verb}: arithmetic or a parameter operator in arguments evaluates code")
        if not all(_no_substitution(a) for a in args):
            why = self.substitutions(verb, args)
            if why is not None:
                return (False, f"{verb}: command substitution in arguments: {why}")
            self.reads_only, self.unattended = True, False
        if verb == "cd" and self.reads_only:
            # A loop body runs once per word; one tracked directory cannot
            # follow that, and a substitution's `cd` moves nothing outside it.
            return (False, "cd in a loop or a substitution is not grantable")
        # Scope checks for these (`_check_github`, `_check_aws`) read
        # the command's text, so an option has to be spelled the way the
        # command receives it, or the check and the command see two commands.
        # Its value may be quoted as usual.
        if verb in _TEXT_SCOPED:
            for a in args:
                word = _literal_word(a, self.src)
                name = (word or "").split("=")[0]
                if name.startswith("-") and not _text(a, self.src).startswith(name):
                    return (False, f"{verb}: option {name} is quoted or escaped")
        self.seg_effect = None
        if verb == "cd":
            self.seg_effect = READ
            retval = self.cd(args)
        elif self.unattended and verb in UNATTENDED_VERBS:
            # The channel's scope is its boundary (#253). Inside its own repos
            # and its own tree, a card was protecting nobody from anything the
            # operator had not already allowed: the point of the channel is to
            # be an aide there. So `rm -rf build`, `git push --force` and
            # `gh pr merge` run -- `git` and `gh` still answer to
            # `_check_github` for WHICH repo, the file verbs to the sandbox for
            # which tree.
            #
            # Egress is still asked, because reach is the one thing the scope
            # does not describe: `git push` to a remote outside `allow_domains`
            # leaves the blast radius the operator drew, and leaving it is what
            # a card is still for.
            allowed, why = policy_mod.check_egress(text, self.policy)
            self.seg_effect = WRITE           # every verb in the set is a file verb
            retval = (True, f"{verb}: unattended channel") if allowed else (False, why)
        elif verb in FS_VERBS:
            self.seg_effect = WRITE
            retval = (True, f"{verb}: in-tree write")
        elif verb == "cat" and self.writes_file and self.heredoc_stdin and not args:
            self.seg_effect = WRITE
            retval = (True, "cat: heredoc into an in-tree file")
        elif verb == "git":
            retval = self.git(args)           # sets the class per subcommand
        elif verb == "gh":
            self.seg_effect = NETWORK         # `gh --version` narrows it
            retval = self.gh(args)
        elif verb == "aws":
            self.seg_effect = NETWORK
            retval = self.aws(args)
        elif verb == "npm":
            self.seg_effect = READ            # `npm ls` reads node_modules
            retval = self.npm(args)
        elif verb == "vercel":
            self.seg_effect = NETWORK
            retval = self.vercel(args)
        elif verb in EGRESS_READS and not self.writes_file:
            self.seg_effect = NETWORK
            retval = self.fetch(verb, text, args)
        elif verb in READ_VERBS and not self.writes_file:
            self.seg_effect = READ
            retval = (True, f"{verb}: read-only")
        elif (verb in _VERSION_ONLY and not self.writes_file and len(args) == 1
              and _text(args[0], self.src) in _VERSION_ONLY[verb]):
            self.seg_effect = READ
            retval = (True, f"{verb} --version: read-only")
        elif (verb == "node" and not self.writes_file and len(args) == 2
              and _text(args[0], self.src) in ("--check", "-c")
              and (_literal_word(args[1], self.src) or "-")[0] != "-"):
            # Parses the one file and exits; no other option, so nothing is
            # preloaded and nothing runs.
            self.seg_effect = READ
            retval = (True, "node --check: read-only")
        elif verb == "brew" and not self.writes_file and _brew_versions(args, self.src):
            self.seg_effect = READ
            retval = (True, "brew list --versions: read-only")
        elif (verb in ("unzip", "tar") and not self.writes_file
              and (mode := _archive_read(verb, args, self.src))):
            self.seg_effect = READ
            retval = (True, f"{verb} {mode}: read-only")
        elif verb in FLAG_CHECKED_READS and not self.writes_file:
            self.seg_effect = READ
            retval = self.flag_checked(verb, args)
        elif self.unattended and verb in READ_VERBS:
            # A read whose output lands in a file is a file write (#177), and an
            # unattended channel already writes its tree without a card: `tee`,
            # `cp` and `apply_patch` are in UNATTENDED_VERBS, confined by the
            # same sandbox. Carding `cat > f` or `jq ... > f` there covered
            # nothing `tee` does not already do, and taught the agent to retry
            # the same write in other shapes, one card each. The redirect target
            # was already held to a literal, non-device path by redirect_write.
            self.seg_effect = WRITE
            retval = (True, f"{verb}: unattended channel, output to a file")
        elif self.unattended and verb in FLAG_CHECKED_READS:
            self.seg_effect = WRITE
            retval = self.flag_checked(verb, args)
        else:
            retval = None
        # Why the read rule did not apply, kept for the refusal below (#213).
        # A read verb whose output lands in a file still goes to the classifier
        # -- it may know the command -- but when that also refuses, the card
        # used to read `no rule: jq`. Those are the classifier's words about
        # its own ruleset, and `jq` is in READ_VERBS right here; the human who
        # went to check the verb list found the verb already in it and learned
        # nothing about the redirect that actually caused the card.
        shadowed = (f"{verb} reads, but this segment redirects output to a file"
                    if retval is None and (verb in READ_VERBS or verb in FLAG_CHECKED_READS)
                    else None)
        if retval is None:
            # The directory this segment would run in, never the agent
            # process's (#182): 2.0.x's deny predicates read it, and a
            # `cd` to a target we could not resolve falls back to the
            # channel's root rather than to wherever this process sits.
            decision, reason = yolt_gate.classify(
                text, cwd=self.tracked or self.start_dir,
            )
            # Asked for the reason a card shows. This layer vouches by its own
            # rules, so a segment none of them covers parks.
            if retval is None:
                # Only an objection is the classifier's to state. `safe`, and an
                # `unknown` that only describes its own ruleset (`no objection:
                # builtin: printf`, `no rule: x`), read on a card as a reason to
                # wait that is none (#799). An `unknown` that names what it read
                # (`aws s3 rm: unclassified`, `bash -c -> gh pr: no rule`) stays:
                # it shows the approver which subcommand the words come to, and
                # that is not always the one they seem to name. Any other
                # verdict objects, one that no version has given yet included,
                # so its reason stays.
                own = decision == "safe" or (
                    decision == "unknown" and (not reason or reason.startswith(("no objection", "no rule:"))))
                retval = (False, shadowed or (f"no grant rule: {verb}" if own else reason))
        if retval[0] and self.reads_only and not _read_grant(verb, retval[1]):
            # Checked on the grant this layer gave, never on a classifier
            # verdict, which cannot reach here as a grant anyway (#373).
            retval = (False, f"{retval[1]}: not a read, so not in a loop or a substitution")
        if retval[0]:
            self.reasons.append(retval[1])
            self.built[(node.start_byte, node.end_byte)] = _rebuild_command(node, self.src)
            effect = self.seg_effect
            if effect is not None and self.writes_file:
                # A redirect to a real file, leading or trailing, whatever the verb.
                effect = max(effect, WRITE, key=_EFFECT_RANK.get)
            if effect is None:
                self.unclassified = True
            else:
                self.effect = max(self.effect, effect, key=_EFFECT_RANK.get)
            # A vercel grant reads .vercel/project.json now; a write elsewhere
            # in the same command runs before vercel does and can rewrite it
            # in between (#327). Reads and `cd` cannot, and neither can a
            # granted fetch (#526): it adds objects and remote-tracking refs,
            # never the config or hooks a later git would load.
            if (verb not in ("vercel", "cd") and not retval[1].endswith(("read-only", "listing"))
                    and not retval[1].startswith(_FETCH_GRANT)):
                self.other_effect = True
        return retval

    def flag_checked(self, verb, args):
        """A read verb granted unless one of its own writing flags is present.

        Every argument must be a literal. `find . $F` with F=-delete is a
        deletion the deny list cannot see, and `_no_substitution` upstream does
        not catch it -- that rejects things that RUN a command, and `$F` merely
        expands. So an argument this layer cannot read is a refusal, not a
        guess: the verb goes back to punting, which is where it was before
        (#219)."""
        if not all(_static(a) for a in args):
            retval = (False, f"{verb}: an argument is not a literal, so its flags cannot be read")
            return retval
        # The deny lists compare words, so they have to be the words the
        # command gets, not their spelling in the source. `date` counts its
        # positionals, so a glob that could become several words is refused.
        reader = _literal_word if verb == "date" else _arg_word
        texts = [reader(a, self.src) for a in args]
        if any(t is None for t in texts):
            retval = (False, f"{verb}: an argument takes shell rules to read")
            return retval
        at = _awk_program_index(texts) if verb == "awk" else None
        if isinstance(at, int):
            why = self.awk_words(args, texts, at)
            if why:
                retval = (False, why)
                return retval
        why = _FLAG_REFUSAL[verb](texts)
        retval = (False, why) if why else (True, f"{verb}: read-only")
        return retval

    def awk_words(self, args, texts, at):
        """Why awk's words are not ones whose program this layer can read, or
        None. `at` is where the program is.

        The options are data -- a separator, a variable -- so they are read
        with the same quote removal as every other flag-checked word:
        `-F'","'` is the word `-F","` (#374). Not a glob, though: one that
        became two words would move the program onto a file name.

        The program is code, and its text must be exactly the word awk gets.
        Inside single quotes the shell changes nothing; a double-quoted or
        concatenated word, or a bare word, it can. The operands after it keep
        the rule every awk word had before #374: a plain word or a
        single-quoted string. And none of them may name gawk's network files:
        gawk opens `/inet/tcp/0/host/port` (and `/inet4`, `/inet6`, `/p/inet`)
        as a socket, a connection `allow_domains` never sees."""
        retval = None
        if any(_literal_word(a, self.src) is None for a in args[:at]):
            retval = "awk: an option takes shell rules to read"
        elif args[at].type != "raw_string":
            retval = "awk: the program is not a single-quoted string"
        elif not all(a.type == "raw_string"
                     or a.type in ("word", "number") and "\\" not in _text(a, self.src)
                     for a in args[at + 1:]):
            retval = "awk: an operand is not a plain word or single-quoted string"
        elif any(t.startswith(("/inet", "/p/inet")) for t in texts[at + 1:]):
            retval = "awk: an operand names a gawk network file"
        return retval

    def fetch(self, verb, text, args):
        """A `curl` to a host the channel has already allow-listed (#239).

        The credential half of a channel and the network half never met: a
        policy could hold `api.example.com` in `allow_domains` and the token to
        use it in `env`, and every `curl` still parked, because this layer had
        no rule for fetch verbs and voitta-yolt 2.0.x delegates them here. The
        tool that does honour `allow_domains` -- `web_fetch` -- sends no
        headers, so the authenticated read had no uncarded path at all.

        Nothing about what may be reached moves: `check_egress` is the same
        function, with the same answers, and it already refuses a host that is
        not statically visible, a host outside the list, and the upload-shaped
        flags #222 added. What moves is that meeting those conditions is now a
        grant rather than a fall-through to a classifier that will punt.

        `wget` is deliberately not here. It writes the response to a file by
        default, so the no-output-flag rule below would have to be inverted for
        it, and an inverted default is how this kind of guard gets a hole."""
        texts = []
        for a in args:
            raw = _text(a, self.src)
            word = _literal_word(a, self.src) if _static(a) else None
            if word is not None:
                texts.append(word)
            elif _static(a):
                retval = (False, f"{verb}: an argument takes shell rules to read")
                return retval
            elif _quoted_non_flag(raw):
                # The case this grant exists for: `-H "X-Api-Key: $TOKEN"`,
                # where the credential comes from the channel's `env` and never
                # appears in argv. Inside quotes an expansion cannot split into
                # further arguments, and a literal first character that is not
                # a dash cannot become an option -- so this word is a value,
                # whatever it expands to, and there is no flag here to read.
                continue
            else:
                retval = (False, f"{verb}: an argument is not a literal, so its flags cannot be read")
                return retval
        # Reach first, shape second. Both refuse, but `curl -sXPOST` carries an
        # option letter inside its attached value ("POST" holds an O), and the
        # cluster scan below cannot tell that from `-sO`. Asking check_egress
        # first means such a command is refused for carrying a request body,
        # which is what it does, rather than for a file it does not write.
        allowed, why = policy_mod.check_egress(text, self.policy)
        if not allowed:
            retval = (False, why)
            return retval
        hit = _fetch_write_flag(texts)
        if hit and self.unattended and _fetch_names_its_file(texts):
            # An unattended channel already writes its tree without a card
            # (#253), and the sandbox confines this write the same way. Only
            # `-o FILE`: a name taken from the URL or a response header is
            # still the server choosing it.
            retval = (True, f"{verb}: fetch to a host in allow_domains, -o to a named file")
            return retval
        if hit:
            # A fetch that also writes a file is two powers in one command, and
            # the file is the response body -- content from off the box landing
            # in the channel's tree under a name the command chose. That can
            # have its own card; reading to stdout is what this grants.
            retval = (False, f"{verb}: {hit} writes the response to a file")
            return retval
        retval = (True, f"{verb}: fetch to a host in allow_domains")
        return retval

    def cd(self, args):
        """Move the tracked directory, or make it unknown wherever bash could
        land somewhere this layer does not model."""
        if self.in_pipeline:
            # A pipeline's `cd` runs in its own subshell and moves nothing.
            return (True, "cd")
        env = self._env_names()
        word = _plain_word(args[0], self.src) if len(args) == 1 else None
        if not args:
            targets = [None if "HOME" in env else os.path.expanduser("~")]
        elif word is None:
            targets = [None]
        else:
            target, quoted = word
            if (target.startswith("-") or "CDPATH" in env and not os.path.isabs(target)
                    or not quoted and _GLOB_CHARS.search(target)
                    or "HOME" in env and not quoted and target.startswith("~")):
                targets = [None]
            else:
                targets = [_logical(_resolve(target, d, quoted)) for d in self.dirs]
        self._move(targets)
        retval = (True, "cd")
        return retval

    def _env_names(self):
        """Names of the variables this channel's commands run with."""
        retval = set(self.policy.get("env") or ()) | set(self.policy.get("env_passthrough") or ())
        return retval

    def checked(self, why):
        """Narrow a commit grant by the channel's declared check (#238).

        Reads a witness; runs nothing. A channel with no `check_command` gets
        the three blast-radius predicates it always had.

        The command string goes in the grounds on purpose. The operator defines
        what "checked" means for a channel and this layer cannot judge the
        string -- `check_command: "true"` tightens nothing. Policing the value
        would be dishonest about which of us knows the project; printing it is
        not, so the log reads `check passed since last write: true` and a human
        can see the conjunct is vacuous."""
        cmd = (self.policy or {}).get("check_command")
        if not cmd:
            retval = (True, why)
            return retval
        if not (self.channel and self.thread_ts):
            retval = (False, f"{why}, but a check_command needs a thread to read")
            return retval
        ok, detail = trajectory.check_witness(
            trajectory.thread(self.channel, self.thread_ts), cmd)
        retval = (True, f"{why}, {detail}") if ok else (False, f"{why}, but {detail}")
        return retval

    def git(self, args):
        dirs = list(self.dirs)
        self._git_globbed = False
        sub = None
        rest = []
        config_override = False
        i = 0
        # Global options come before the subcommand: `-C <dir>` retargets,
        # `-c key=val` takes a value, anything else dashed is skipped. After
        # the subcommand every word is its own (`switch -c` is a branch, not
        # a config).
        # Set once the subcommand's own options have ended (#373).
        ended = False
        while i < len(args):
            a = args[i]
            if (a.start_byte, a.end_byte) in self._opaque:
                # A substitution `substitutions` accepted (#373). It must
                # follow the subcommand's own `--`: before the subcommand, git
                # takes `--` as the end of ITS options, and the words after it
                # would reach the subcommand as options.
                if not ended:
                    return (False, "git: command substitution not after the subcommand's own `--`")
                i += 1
                continue
            t = _literal_word(a, self.src) if _static(a) else None
            if sub is not None:
                # A pathspec may glob; the word is still never an option.
                globbed = t is None and _static(a) and _arg_word(a, self.src) is not None
                ended = ended or (t == _END_OF_OPTIONS
                                  and _frees_marker(rest[-1] if rest else sub))
                rest.append(_arg_word(a, self.src) if globbed else t)
                self._git_globbed = self._git_globbed or globbed
                i += 1
                continue
            # Before the subcommand a word is read as bash reads it, so a
            # quoted `-C` is still `-C`.
            word = _plain_word(a, self.src)
            if word is None:
                return (False, "git subcommand is not literal")
            t = word[0]
            if t == "-C" and i + 1 >= len(args):
                return (False, "git -C: no directory follows it")
            if t == "-C":
                word = _plain_word(args[i + 1], self.src)
                if (word is None or "HOME" in self._env_names() and not word[1] and word[0].startswith("~")
                        or not word[1] and _GLOB_CHARS.search(word[0])):
                    dirs = [None]
                else:
                    dirs = [_resolve(word[0], d, word[1]) for d in dirs]
                i += 2
                continue
            # `git -c <key>=<value>` runs arbitrary commands through several
            # config keys, and the subcommand still looks like a read. Measured
            # against real git, each of these executed with stdout a pipe:
            #     -c diff.external=CMD  git log -p --ext-diff
            #     -c diff.external=CMD  git diff --ext-diff
            #     -c core.fsmonitor=CMD git status
            # The pager route does not fire (git pages only to a terminal), but
            # these do, so no git command carrying an override is granted here.
            if t == "-c" or t.startswith("-c") or t.startswith("--config-env"):
                config_override = True
                i += 2 if t == "-c" else 1
                continue
            if t.startswith("-"):
                if t not in _GIT_GLOBAL_OK:
                    return (False, f"git {t.split('=', 1)[0]}: not a global option this layer reads")
                i += 1
                continue
            sub = t
            i += 1
        # `--output=F` / `-O F` make a read write a file; git's diff family
        # accepts them after the subcommand.
        writes_flag = any(
            r == "-O" or r == "--output" or r.startswith(("-O", "--output="))
            for r in rest if r
        )
        # Before anything below runs git to ask about the repository: those
        # probes run outside the sandbox and load the configuration of
        # whatever repository `directory` turns out to hold.
        pin = next((r for r in (_git_pin_refusal(d, self.start_dir, self.policy) for d in dirs) if r), None)
        # A repository-selecting variable in the channel's environment
        # (GIT_DIR, GIT_WORK_TREE, GIT_CONFIG_*) outranks the directory.
        git_env = sorted(n for n in self._env_names() if n.startswith("GIT_"))
        # The probes below need the one directory git runs in. Reached with
        # a None in `dirs` only when `pin` already refuses.
        real = {os.path.realpath(d) for d in dirs if d is not None}
        directory = dirs[0] if len(real) == 1 and None not in dirs else None
        if git_env:
            retval = (False, f"git: the channel's environment sets {git_env[0]}")
        elif pin:
            retval = (False, pin)
        elif config_override:
            retval = (False, "git -c: a config override can run an arbitrary command")
        elif self.other_effect and not self.unattended and sub not in ("add", "commit"):
            # An earlier segment's write lands before this git loads the
            # repository, and can change what it loads. `add` and `commit`
            # are exempt: writing files and then committing them is the work.
            retval = (False, f"git {sub}: after a write in the same command")
        elif self.unattended and sub in _UNATTENDED_GIT_SUBS:
            # Reached only past the `-c` / `--config-env` refusal above, and
            # only for a subcommand git defines -- an unknown word here is an
            # alias, which runs whatever somebody put in a config file.
            # `push`, `fetch`, `clone` and friends still have to name a host
            # this channel was given: the scope says which repo, allow_domains
            # says which internet.
            retval = self._unattended_git(sub, rest, directory)
        elif sub in GIT_LOCAL:
            # `stash` stays unclassified (#651 review): restoring one runs the
            # smudge filters, which may download, like a checkout.
            self.seg_effect = WRITE if sub != "stash" else None
            retval = (True, f"git {sub}: local")
        # Lowercase only: -B / -C reset an existing branch to HEAD, which is
        # a rewrite, not a creation.
        # Both left unclassified (#651 review): from another start point they
        # update the worktree, and a smudge filter such as Git LFS may download.
        elif sub == "checkout" and "-b" in rest:
            retval = (True, "git checkout -b: new branch")
        elif sub == "switch" and "-c" in rest:
            retval = (True, "git switch -c: new branch")
        elif sub == "commit":
            # Left unclassified (#651 review): a commit may sign through an
            # agent's socket or run hooks that reach out, and no socket is
            # what WRITE means. Unknown runs with today's profile.
            if directory is None:
                retval = (False, "git commit: directory not statically known")
            else:
                ok, why = self.probe.commit_allowed(directory)
                if ok:
                    # A CONJUNCT, and it cannot be traded against the three
                    # above (#238). Those measure blast radius -- is this
                    # branch work, is it yours, is it reflog-recoverable. This
                    # one asks whether the thing being committed passes a check
                    # the operator named. They are orthogonal, so passing a
                    # check must never buy a commit on the default branch, and
                    # a channel with no check_command is exactly as gated as
                    # before.
                    ok, why = self.checked(why)
                retval = (ok, f"git commit: {why}")
        elif sub == "branch" and not self.writes_file and not writes_flag:
            why = _git_branch_refusal(rest)
            self.seg_effect = READ
            retval = (False, why) if why else (True, "git branch: listing")
        elif sub == "remote" and not self.writes_file and not writes_flag:
            # `git remote` and `git remote -v` list what is configured, from
            # the local config and nothing else. Every other form is a write
            # (`add`, `remove`, `rename`, `set-url`, `prune`) or a fetch
            # (`show`, `update`), and `remote` is in policy's network list, so
            # granting those here would also step around the egress check --
            # which `policy.check` does not repeat for a granted command.
            if all(t in ("-v", "--verbose") for t in rest):
                self.seg_effect = READ
                retval = (True, "git remote: listing")
            else:
                retval = (False, "git remote: only the bare listing is read-only")
        elif sub == "config" and not self.writes_file:
            # Read strictly: a lookup and a set differ only in how many words
            # follow, so a word that could expand into two cannot be judged.
            strict = [_literal_word(a, self.src) if _static(a) else None
                      for a in args[len(args) - len(rest):]]
            why = _git_config_refusal(strict)
            self.seg_effect = READ
            retval = (False, why) if why else (True, "git config: read")
        elif sub == "worktree" and not self.writes_file and not writes_flag:
            # `git worktree list` reads the same administrative file `git
            # worktree add` writes, and `add`, `remove`, `move`, `prune`,
            # `repair` and `lock` all write it or the filesystem. Named rather
            # than flag-checked, because the subcommand is the whole question.
            if rest[:1] == ["list"] and all(t in ("--porcelain", "-v", "--verbose", "-z")
                                            for t in rest[1:]):
                self.seg_effect = READ
                retval = (True, "git worktree list: listing")
            else:
                retval = (False, "git worktree: only `list` is read-only")
        elif sub in GIT_READ and not self.writes_file and not writes_flag:
            # A word this cannot read could be the output flag.
            why = (f"git {sub}: an argument is not a literal" if None in rest
                   else _git_grep_refusal(rest) if sub == "grep" else None)
            self.seg_effect = READ
            retval = (False, why) if why else (True, f"git {sub}: read-only")
        elif sub == "push" and self._github_write_free():
            self.seg_effect = NETWORK
            retval = self._free_push(rest, directory)
        elif sub == "fetch" and not self.writes_file and not writes_flag:
            self.seg_effect = NETWORK
            retval = self._fetch(rest, directory)
        elif sub is None:                 # `git -C <dir>` alone: nothing to vouch for
            retval = (False, "git: no subcommand")
        else:
            retval = (False, f"git {sub}: not a local write")
        return retval


    def _fetch(self, rest, directory):
        """(ok, reason) for `git fetch` in an attended channel (#526).

        A fetch from a remote the repository already names is a read: it adds
        objects and remote-tracking refs inside `.git`, and changes no branch,
        tag or file anyone works in. It used to card in every channel but an
        unattended one, while a `github_write_free` channel pushed without
        one -- writing to GitHub was free and reading from it was not.

        So it is granted when it stays a read and goes where the channel may
        go: one configured remote, its URL after `insteadOf` rewriting (where
        git will actually connect), on a host in `allow_domains`. A form that
        does more than read is carded: a refspec with a destination (it moves
        a local branch), `--prune-tags` (deletes local tags),
        `--update-head-ok`, `--set-upstream` (writes config), `--all` /
        `--multiple` (other remotes), submodule recursion (their remotes are
        not read here), and the options that pick a program or destination
        themselves."""
        if None in rest or self._git_globbed:
            return (False, "git fetch: an argument is not a literal")
        if _URL_IN_TEXT.search(getattr(self, "_seg_text", "")):
            return (False, "git fetch: a URL rather than a configured remote")
        positional = []
        for r in rest:
            head = r.split("=", 1)[0]
            if head in _GIT_NET_RISKY:
                return (False, f"git fetch: option {head}")
            if head in _FETCH_CARDED_LONG or (head.startswith("--recurse-submodules")
                                              and r != "--recurse-submodules=no"):
                return (False, f"git fetch: {head} does more than read")
            if r.startswith("-") and not r.startswith("--") and set(r[1:]) & _FETCH_CARDED_LETTERS:
                return (False, f"git fetch: {r} does more than read")
            if not r.startswith("-"):
                positional.append(r)
        if any(":" in p for p in positional[1:]):
            return (False, "git fetch: a refspec with a destination moves a local ref")
        if directory is None:
            return (False, "git fetch: directory not statically known")
        top = sandbox._git_root(directory)
        if (top and os.path.exists(os.path.join(top, ".gitmodules"))
                and "--no-recurse-submodules" not in rest and "--recurse-submodules=no" not in rest):
            return (False, "git fetch: the repository has submodules, whose remotes are not read here")
        name = positional[0] if positional else "origin"
        url = self.probe.remote_url(directory, name)
        if not url:
            return (False, f"git fetch: remote {name!r} does not resolve to a URL here")
        rules = policy_mod._url_rules(directory, self.policy)
        if rules is None:
            return (False, "git fetch: cannot read this repository's URL rewriting")
        url = policy_mod._rewrite(url, rules, push=False)
        host = policy_mod.host_of_url(url)
        if not host:
            return (False, f"git fetch: remote {name!r} has no host this layer can read")
        if not policy_mod.host_allowed(host, self.policy):
            return (False, f"fetch to '{host}' is not in this channel's allow_domains")
        retval = (True, f"{_FETCH_GRANT}{name} on {host}")
        return retval

    def _unattended_git(self, sub, rest, directory):
        """(ok, reason) for a git subcommand in an unattended channel (#253).

        Reach is the only question left: `github_repos` has already said which
        repo, the sandbox which tree. A URL in the command is read the way
        every other fetch is. A command with no URL -- `git push`, `git push
        origin master` -- is the usual case and names its destination in the
        repo's config instead, so that is where the host comes from. A remote
        that cannot be resolved is a refusal, not a pass: unknown is not
        allowed."""
        text = getattr(self, "_seg_text", "")
        if _URL_IN_TEXT.search(text):
            allowed, why = policy_mod.check_egress(text, self.policy)
            retval = (True, f"git {sub}: unattended channel") if allowed else (False, why)
            return retval
        if sub not in _GIT_NET_SUBS_LOCAL:
            retval = (True, f"git {sub}: unattended channel")
            return retval
        if None in rest or self._git_globbed:
            return (False, f"git {sub}: an argument is not a literal")
        # Options that pick the destination themselves, or name a program to
        # run for the transport. The remote read below would be the wrong one.
        risky = next((r for r in rest if r.split("=")[0] in _GIT_NET_RISKY
                      or (sub == "clone" and r in ("-u", "-c"))), None)
        if risky:
            return (False, f"git {sub}: option {risky.split('=')[0]}")
        name = next((r for r in rest if not r.startswith("-")), "origin")
        if directory is None:
            return (False, f"git {sub}: directory not statically known")
        url = self.probe.remote_url(directory, name)
        if not url:
            retval = (False, f"git {sub}: remote {name!r} does not resolve to a URL here")
            return retval
        host = policy_mod.host_of_url(url)
        if not host:
            retval = (False, f"git {sub}: remote {name!r} has no host this layer can read")
            return retval
        if not policy_mod.host_allowed(host, self.policy):
            retval = (False, f"fetch to '{host}' is not in this channel's allow_domains")
            return retval
        retval = (True, f"git {sub}: unattended channel, remote {name} on {host}")
        return retval

    def _words(self, args, value_flags=frozenset(), head=0, lone=frozenset(), eq=True):
        """Non-flag words, or None if any argument is not a literal. A verb
        whose subcommand this agent cannot read statically is not one it can
        vouch for, so it falls through to YOLT and parks.

        `head` is how many leading words name the subcommand. An option that
        stands before the last of them may take the next word as its value,
        and then the subcommand read here is not the one that runs: `npm
        --loglevel ls install x` installs (GHSA-2mg2-67qh-j46g). So before
        those words only an option in `value_flags` (with its value), one in
        `lone` (which takes none) or a `--name=value` may stand. Any other
        gives None. `eq` False is a program for which `--name=value` does not
        do either: npm reads `--json=install` as `--json` and the word
        `install`."""
        retval = []
        skip = False
        for a in args:
            t = _literal_word(a, self.src) if _static(a) else None
            if t is None:
                return None
            if skip:
                skip = False
                continue
            if t in value_flags:
                skip = True
                continue
            if not t.startswith("-"):
                retval.append(t)
            elif len(retval) < head and t not in lone and not (eq and t.startswith("--") and "=" in t):
                return None
        return retval

    def _gh_api_words(self, args):
        """`_words` for a `gh api` whose endpoint carries a glob
        `_api_endpoint_glob` accepts, else None (#617). Only that word may be
        unreadable as a literal; any other keeps the command parked."""
        retval = []
        skip = False
        for a in args:
            t = _literal_word(a, self.src) if _static(a) else None
            if t is None:
                if retval != ["api"] or skip or not _static(a):
                    return None
                t = _glob_text(a, self.src)
                if not _api_endpoint_glob(t):
                    return None
            if skip:
                skip = False
                continue
            if t in GH_VALUE_FLAGS:
                skip = True
                continue
            if not t.startswith("-"):
                retval.append(t)
        return retval

    def _gh_texts(self, args):
        """Each argument as gh gets it, or None for one that the shell works
        out: the word after quote removal (GHSA-2mg2-67qh-j46g), or a pattern
        as it is written. The checks read these. The text with only its outer
        quotes taken off is not the word: `repos/o/r/tran"s"fer` is `transfer`."""
        retval = []
        for a in args:
            t = None
            if _static(a):
                t = _literal_word(a, self.src)
                t = _glob_text(a, self.src) if t is None else t
            retval.append(t)
        return retval

    def gh(self, args):
        """`gh <noun> <action>` when both only read. None otherwise, which falls
        through to YOLT -- and at 2.0.x that means the command parks."""
        words = self._words(args, GH_VALUE_FLAGS)
        if words is None and self.unattended:
            # Unattended only: elsewhere `gh api` is a GitHub write at most
            # (github_write_free), and its scoping is not this issue's.
            words = self._gh_api_words(args)
        retval = None
        # Whether the command may write: the unattended and github_write_free
        # grants below. The reads are held to less (_gh_unread_target).
        strict = False
        # Output to a file is a write. An unattended channel already writes
        # its tree without a card, so there the redirect changes nothing (as
        # for `cat > f`, #617): `redirect_write` has held the target to a
        # literal path and the sandbox holds the write to the tree. Anywhere
        # else it parks, as before.
        if words is None or (self.writes_file and not self.unattended):
            return retval
        if (not self.writes_file and len(args) == 1
                and _literal_word(args[0], self.src) == "--version"):
            # Prints gh's version and exits; no subcommand, so nothing else
            # runs (#617).
            self.seg_effect = READ
            retval = (True, "gh --version: read-only")
        elif (not self.writes_file and len(words) >= 2 and words[0] in GH_READ_NOUNS
              and words[1] in GH_READ_ACTIONS):
            retval = (True, f"gh {words[0]} {words[1]}: read-only")
        elif self.writes_file and not (words and words[0] in _UNATTENDED_GH_NOUNS):
            # The rules below never took a redirect; they still do not.
            return retval
        elif self.unattended and words and words[0] in _UNATTENDED_GH_NOUNS:
            texts = self._gh_texts(args)
            why = _second_namespace(words, texts)
            if any(t and t.split("=", 1)[0] == "--hostname" for t in texts):
                # A different GitHub host is a different set of repos, and
                # `github_repos` describes one host's namespace (#253).
                retval = (False, "gh --hostname: another host is outside this channel's scope")
            elif why:
                # Unattended too (GHSA-2mg2-67qh-j46g): the scope lists name
                # repositories, and this reaches an owner past them.
                retval = (False, why)
            else:
                strict = True
                retval = (True, f"gh {words[0]}: unattended channel")
        elif (words and words[0] in FREE_GH_NOUNS and self._github_write_free()
              and tuple(words[:2]) not in _NOT_FREE_GH_ACTIONS):
            # `github_write_free`: GitHub writes inside `github_write` need no
            # card. execute() still checks every target against that list;
            # what is safe to do in a repository is the repository's rules.
            texts = self._gh_texts(args)
            why = _second_namespace(words, texts)
            if any(t and t.split("=", 1)[0] == "--hostname" for t in texts):
                retval = (False, "gh --hostname: another host is outside this channel's scope")
            elif why:
                retval = (False, why)
            else:
                strict = True
                retval = (True, f"gh {words[0]}: a GitHub write; github_write decides where")
        elif len(words) >= 2 and words[0] == "auth" and words[1] == _GH_AUTH_READ:
            # Which account is logged in is a read; every other `gh auth`
            # subcommand changes the credential (#236). `--show-token` prints
            # it, and `_words` drops dashed tokens, so the flags are read from
            # the arguments themselves rather than from `words`.
            texts = self._gh_texts(args)
            why = _gh_auth_refusal(texts)
            retval = (False, why) if why else (True, "gh auth status: read-only")
        if retval and retval[0]:
            # Granted so far. It keeps its card all the same when it names a
            # repository or a host in a way policy does not read.
            texts = self._gh_texts(args)
            if policy_mod._gh_head(["gh"] + [t or "" for t in texts]) is None:
                # `gh pr --body view merge 5` reads as `pr view` and runs `pr merge`.
                why = "gh: an option before the subcommand, which gh may read with the next word as its value"
            else:
                why = _gh_unread_target(texts, strict)
            if why:
                retval = (False, why)
        return retval

    def _github_write_free(self):
        """Whether this channel's GitHub writes need no card (#505):
        `github_write_free` is "all", or "trusted" and the person asking is a
        trusted user. Never without an explicit `github_write` list, which is
        what execution checks the target against."""
        mode = self.policy.get("github_write_free")
        if not self.policy.get("github_write"):
            return False
        retval = mode == "all" or (mode == "trusted" and bool(self.policy.get("_asker_trusted")))
        return retval

    def _free_push(self, rest, directory):
        """(ok, reason) for `git push` under github_write_free (#507). Where
        it may go is policy's: execute() resolves every destination and
        checks it against github_write. What it may do there -- the default
        branch, force, delete, tags -- is the repository's own rules, not a
        card. The one thing policy cannot see is a recursive submodule push,
        which keeps its card when it is asked for."""
        if None in rest or self._git_globbed:
            return (False, "git push: an argument is not a literal")
        if directory is None:
            return (False, "git push: directory not statically known")
        # A recursive push writes to submodule remotes policy never sees. It
        # happens only when asked for -- the flag, push.recurseSubmodules
        # on-demand/only, or submodule.recurse -- so only then is a card
        # needed (#507 review); a plain push of a repo with submodules is free.
        flag = next((r.split("=", 1)[1] for r in rest if r.startswith("--recurse-submodules=")), None)
        if "--recurse-submodules" in rest or (flag or "").lower() in ("on-demand", "only"):
            return (False, "git push: pushing submodules too needs a card")
        rec = (self.probe._runner(directory, ["config", "--get", "push.recurseSubmodules"]) or "").strip().lower()
        sub = (self.probe._runner(directory, ["config", "--bool", "--get", "submodule.recurse"]) or "").strip().lower()
        if rec in ("on-demand", "only") or (sub == "true" and flag is None):
            return (False, "git push: this repository is set to push its submodules too, which needs a card")
        retval = (True, "git push: a GitHub write; github_write decides where")
        return retval

    def npm(self, args):
        """`npm <cmd>` when NPM_READS names it. None otherwise, which parks."""
        words = self._words(args, head=1, eq=False)
        retval = None
        if words and not self.writes_file and words[0] in NPM_READS:
            retval = (True, f"npm {words[0]}: read-only")
        return retval

    def vercel(self, args):
        """A vercel command inside this channel's `vercel` scope (#327), or None,
        which parks. Never names the token in a reason."""
        scope = self.policy.get("vercel")
        if not isinstance(scope, dict) or self.writes_file or self.tracked is None:
            return None
        # A host variable passed through is one this check never sees, and
        # VERCEL_ORG_ID / VERCEL_PROJECT_ID / VERCEL_TOKEN all retarget vercel.
        if any(str(n).upper().startswith("VERCEL_")
               for n in (self.policy.get("env_passthrough") or [])):
            return None
        parsed = self._vercel_argv(args)
        if parsed is None:
            return None
        words, teams, version, token = parsed
        if not words and version:
            return (True, "vercel --version: read-only")
        # Without a channel token the CLI falls back to the global login in
        # HOME -- the operator's own account, which no channel was given.
        if not _vercel_token_ok(token, self.policy):
            return None
        if not words:
            # A bare `vercel` deploys the current directory.
            words = ["deploy"]
        key2, key1 = tuple(words[:2]), (words[0],)
        if key2 in VERCEL_ACCOUNT_READS:
            return (True, f"vercel {' '.join(key2)}: read-only")
        org_id = scope.get("org_id")
        team = scope.get("team")
        if any(t.lower() != str(team or "").lower() for t in teams):
            return None
        if key2 in VERCEL_TEAM_READS:
            kind, rest = "team", words[2:]
        elif key2 in VERCEL_PROJECT_READS or key1 in VERCEL_PROJECT_READS:
            kind = "project"
            rest = words[2:] if key2 in VERCEL_PROJECT_READS else words[1:]
        elif key2 in VERCEL_PROJECT_WRITES or key1 in VERCEL_PROJECT_WRITES:
            if scope.get("writes") is not True:
                return None
            kind = "write"
            rest = words[2:] if key2 in VERCEL_PROJECT_WRITES else words[1:]
        else:
            return None
        projects = scope.get("projects") or {}
        names = {str(n).lower() for n in projects}
        ids = {str(i) for i in projects.values()}
        directory = self.tracked
        if words[0] == "deploy" and rest:
            # `vercel deploy <path>` reads that directory's link.
            if len(rest) != 1:
                return None
            directory = _resolve(rest[0], self.tracked)
            rest = []
        if words[0] == "deploy" and not _within(directory, self.start_dir):
            # A deploy uploads the directory. Outside the channel tree that is
            # a way to ship any readable file to a project this channel owns.
            return None
        env = self.policy.get("env") or {}
        link = _vercel_link(directory)
        if link is False:
            return None
        orgs = [o for o in (env.get("VERCEL_ORG_ID"), link and link[0]) if o]
        if any(o != org_id for o in orgs):
            return None
        team_known = bool(teams or orgs)
        if kind == "team":
            if rest or not team_known:
                return None
            # The team path read the link too (orgs above), so a write in the
            # same command must park it like any other vercel grant (#328 r2).
            self.vercel_seen = True
            return (True, f"vercel {' '.join(key2)}: read-only, team {team}")
        evidence = [p for p in (env.get("VERCEL_PROJECT_ID"), link and link[1]) if p]
        if any(p not in ids for p in evidence):
            return None
        if words[0] == "env":
            # `env add NAME [environment]`: variable names, not targets.
            rest = []
        if len(rest) > 1:
            return None
        # A deployment URL carries its team; a bare project name does not, and
        # the same name can exist in a team the token also reaches.
        url_named = False
        if rest:
            target = rest[0]
            if words[0] in _VERCEL_DEPLOYMENT_ARG:
                if _vercel_deployment_project(target, names, team) is None:
                    return None
                url_named = True
            elif words[0] in ("ls", "list") and target.lower() in names:
                if not team_known:
                    return None
            else:
                return None
        if not evidence and not rest:
            return None
        if not team_known and not url_named:
            return None
        self.vercel_seen = True
        what = "read-only" if kind == "project" else "granted write"
        return (True, f"vercel {' '.join(words[:2] if words[0] == 'env' else words[:1])}: "
                      f"{what}, in this channel's vercel scope")

    def _vercel_argv(self, args):
        """(words, team values, saw --version, token argument text or None)
        for a vercel argv, or None when any part of it cannot be read. Only the
        token's value may be dynamic; it is returned for `_vercel_token_ok` and
        never put in a reason."""
        words, teams, version, token = [], [], False, None
        pending = None
        for a in args:
            static = _static(a)
            raw = _text(a, self.src)
            if pending == "token":
                token = raw
                pending = None
                continue
            if not static:
                name = raw.split("=", 1)[0]
                if name in _VERCEL_TOKEN_FLAGS and "=" in raw:
                    token = raw.split("=", 1)[1]
                    continue
                return None
            t = _unquote(raw)
            if pending == "team":
                teams.append(t)
                pending = None
                continue
            if pending == "value":
                pending = None
                continue
            if t.startswith("-"):
                name, eq, value = t.partition("=")
                if name in _VERCEL_TOKEN_FLAGS:
                    if eq:
                        token = value
                    else:
                        pending = "token"
                elif name in _VERCEL_TEAM_FLAGS:
                    if eq:
                        teams.append(value)
                    else:
                        pending = "team"
                elif name in _VERCEL_VALUE_FLAGS:
                    pending = None if eq else "value"
                elif name in _VERCEL_FLAGS and not eq:
                    version = version or name in ("--version", "-v")
                else:
                    return None
            else:
                words.append(t)
        if pending is not None:
            return None
        retval = (words, teams, version, token)
        return retval

    def aws(self, args):
        """`aws <service> <operation>` when the operation only reads. The scope
        of what it may reach is policy's question, not this one: `_check_aws`
        runs on every granted command the same as on an auto-run one."""
        words = self._words(args, AWS_VALUE_FLAGS, head=2, lone=AWS_LONE_FLAGS)
        retval = None
        # Another endpoint is another service: the request, signed with this
        # channel's credentials, goes to whatever host is named
        # (GHSA-2mg2-67qh-j46g). aws takes any unambiguous prefix of the
        # option's name, from `--e` on, with `=` or without.
        named = [(_literal_word(a, self.src) or "").split("=", 1)[0] for a in args]
        if any(len(n) >= 3 and "--endpoint-url".startswith(n) for n in named):
            return retval
        if words is not None and len(words) >= 2 and not self.writes_file:
            op = words[1]
            if op in AWS_WRITES_OUTFILE or op in AWS_RETURNS_SECRET:
                return None
            if op == "ls" or op.startswith(AWS_READ_PREFIXES):
                retval = (True, f"aws {words[0]} {op}: read-only")
        return retval


def _vercel_link(directory):
    """(orgId, projectId) from `<directory>/.vercel/project.json`, None when
    there is no link, or False when there is one this cannot read -- including
    a monorepo `repo.json`, which links several projects at once (#327).

    The file is in the channel tree, which the agent may write, so it is never
    the policy. It is evidence of where vercel will go, and that is checked
    against the policy like any other target."""
    if directory is None:
        return False
    base = os.path.join(directory, ".vercel")
    if os.path.exists(os.path.join(base, "repo.json")):
        return False
    path = os.path.join(base, "project.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r") as f:
            data = json.load(f)
        retval = (str(data["orgId"]), str(data["projectId"]))
    except (OSError, ValueError, KeyError, TypeError):
        retval = False
    return retval


_VERCEL_HASHED = re.compile(r"^(.+)-[a-z0-9]{9}$")
_VERCEL_TOKEN_VAR = re.compile(r"^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$")


def vercel_prompt_block(policy):
    """How to call vercel in a channel with a `vercel` grant, for the system
    prompt. The grant's two hard requirements are invisible to the model
    otherwise: a command without `--token "$VERCEL_TOKEN"` parks, and one
    without `--scope` runs against the account's default team, which a
    team-scoped token is refused for -- and `VERCEL_ORG_ID` does not change
    that for `project ls` or `ls <project>`, only for the linked commands."""
    scope = policy.get("vercel")
    if not isinstance(scope, dict) or not scope.get("team"):
        return ""
    if not (policy.get("env") or {}).get("VERCEL_TOKEN"):
        return ""
    team = scope["team"]
    projects = ", ".join(f"`{p}`" for p in (scope.get("projects") or {}))
    retval = (
        "## Vercel in this channel\n"
        f"Run every vercel command as `vercel <command> --scope {team} "
        "--token \"$VERCEL_TOKEN\"`. Without `--token` it parks for approval; "
        "without `--scope` the CLI targets another team and fails with "
        f"\"Not authorized\". Projects this channel may reach: {projects}."
    )
    return retval


def _vercel_token_ok(token, policy):
    """A token this channel was given: one variable the channel's own `env`
    sets. Absent, empty, or any other expansion parks, because the CLI would
    then use the global login (#328). A literal parks too: it would sit in the
    command text, which the trajectory records and a Vercel token's shape may
    not be one the redactor knows (#328 r2)."""
    if token is None:
        return False
    value = _unquote(token.strip())
    m = _VERCEL_TOKEN_VAR.match(value)
    retval = bool(m) and bool((policy.get("env") or {}).get(m.group(1)))
    return retval


def _git_pin_refusal(directory, start_dir, policy=None):
    """Why git may not be granted in `directory`, or None.

    A git read is only as safe as the repository configuration it loads, and
    that configuration can name commands git runs (hooks, `core.fsmonitor`,
    `diff.external`, filters). The sandbox freezes every `.git` entry -- a
    `.git` cannot be created, renamed or rewritten from inside it, nor its
    config or hooks -- so a `.git` *directory* the channel can reach was made
    by the operator or by shmobster (`clone_repo`), never by the agent (#497).
    So git is granted in any checkout inside what the channel's sandbox lets
    it read or write, outside `exclude` and the deployment's own roots: its
    checkout, a repo under a read root, a `clone_repo` clone, and the
    worktrees under `<checkout>.worktrees`. A linked worktree's `.git` file
    keeps the pointer checks below (#344): its target is not frozen the same
    way."""
    if directory is None:
        return "git: directory not statically known"
    d = os.path.realpath(directory)
    root = os.path.realpath(start_dir)
    # Built the way sandbox.roots builds the writable sibling.
    worktrees = os.path.realpath(root + ".worktrees")
    dot = os.path.join(d, ".git")
    # A `.git` symlink hands the repository to wherever it points.
    if os.path.islink(dot):
        return "git: the repository's .git is a symlink"
    if d == root and os.path.isdir(dot):
        return _commondir_refusal(dot)
    # A checkout that is itself a linked worktree has nothing trusted to hold
    # its pointer to: a gitdir of the right shape can be built anywhere the
    # sandbox writes, by renaming a directory into place (#344 review).
    if d == root and os.path.isfile(dot):
        return "git: the checkout's .git is a file, with no repository to check it against"
    if d.startswith(worktrees + os.sep) and os.path.isfile(dot):
        main = os.path.join(root, ".git")
        if os.path.islink(main) or not os.path.isdir(main):
            return "git: the checkout's .git is not a directory"
        retval = _pointer_refusal(dot, os.path.realpath(main))
        return retval
    retval = _visible_checkout_refusal(d, policy)
    return retval


def _commondir_refusal(gitdir):
    """A `commondir` file in a repository's own gitdir sends git to another
    directory's config; the sandbox freezes it now, but one written before
    that, or by anyone else, is not something to load (#500 review)."""
    retval = ("git: the repository's .git has a commondir redirect"
              if os.path.lexists(os.path.join(gitdir, "commondir")) else None)
    return retval


def _visible_checkout_refusal(d, policy):
    """Why git may not run in `d`, a directory other than the channel's own
    checkout and worktrees, or None (#497). The repository git would load is
    the nearest `.git` at or above `d`; it must be a real directory, and it
    must lie inside the channel's sandbox roots, not under `exclude` or the
    deployment itself -- the grant layer's probes would otherwise ask git
    about a repository the channel's commands cannot see."""
    if policy is None:
        return "git: not the channel's checkout or one of its worktrees"
    top = sandbox._git_root(d)
    if top is None:
        return "git: not inside a repository"
    cwd = os.path.realpath(policy_mod.cwd_for(policy))
    hidden = [sandbox._real(p, cwd) for p in (policy.get("exclude") or [])] + sandbox.self_roots()
    if any(sandbox._under(top, h) or sandbox._under(d, h) for h in hidden):
        return "git: the repository is excluded from this channel"
    dot = os.path.join(top, ".git")
    if os.path.islink(dot):
        return "git: the repository's .git is a symlink"
    if not os.path.isdir(dot):
        return "git: the repository's .git is a file outside the channel's worktrees"
    why = _commondir_refusal(dot)
    if why:
        return why
    writes, reads, _ = sandbox.roots(policy)
    if not any(sandbox._under(top, r) for r in writes + reads):
        return "git: the repository is outside what this channel can read"
    retval = None
    return retval


def _pointer_refusal(dot, main):
    """Why a linked worktree's `.git` file may not be trusted, or None.

    The file names the gitdir git loads, and both it and the gitdir's
    `commondir` are writable from inside the sandbox: a forged pair can aim
    git at a bare repository in the temp dir whose `config` sets
    `core.fsmonitor`, and the probes run git outside the sandbox (#344
    review). So the pointer has to have the shape `git worktree add` gives it:
    a gitdir directly under `<C>/worktrees/`, whose `commondir` resolves back
    to `<C>`, where `<C>` is `main`, the channel's own checkout's `.git`."""
    gitdir = _read_pointer(dot, "gitdir: ")
    if gitdir is None:
        return "git: the worktree's .git is not a single gitdir line"
    gitdir = os.path.realpath(os.path.join(os.path.dirname(dot), gitdir))
    admin = os.path.dirname(gitdir)
    common = os.path.dirname(admin)
    if (os.path.basename(admin) != "worktrees" or os.path.basename(common) != ".git"
            or common != main or not os.path.isdir(gitdir)):
        return "git: the worktree's .git does not point into a repository's .git/worktrees"
    pointed = _read_pointer(os.path.join(gitdir, "commondir"), "")
    if pointed is None or os.path.realpath(os.path.join(gitdir, pointed)) != common:
        return "git: the worktree's commondir is not the repository it belongs to"
    retval = None
    return retval


def _read_pointer(path, prefix):
    """The one line of a small git pointer file after `prefix`, or None."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read(4097)
    except (OSError, UnicodeDecodeError):
        return None
    lines = text.splitlines()
    if len(text) > 4096 or len(lines) != 1 or not lines[0].startswith(prefix):
        return None
    retval = lines[0][len(prefix):] or None
    return retval


def _logical(joined):
    """The directory `cd` lands in for an absolute path, or None.

    bash's `cd` drops `a/..` as text; realpath goes through a symlink at `a`
    first. Where the two disagree, the directory bash lands in is not the one
    this layer would judge."""
    retval = os.path.normpath(joined) if joined is not None else None
    if retval is not None and os.path.realpath(retval) != os.path.realpath(joined):
        retval = None
    return retval


def _within(path, root):
    """True when `path` resolves inside `root`."""
    if path is None or root is None:
        return False
    p, r = os.path.realpath(path), os.path.realpath(root)
    retval = p == r or p.startswith(r + os.sep)
    return retval


def _vercel_deployment_project(target, names, team):
    """The allowed project a deployment URL belongs to, or None.

    Only Vercel's generated `<project>-<hash>-<team>.vercel.app` is read. A
    custom domain, a `dpl_` ID or a branch URL names no project unambiguously
    in its text, so it is unresolvable and parks."""
    host = target.split("://", 1)[-1].split("/", 1)[0].lower()
    suffix = ".vercel.app"
    if not team or not host.endswith(suffix):
        return None
    label = host[:-len(suffix)]
    tail = "-" + str(team).lower()
    if not label.endswith(tail):
        return None
    label = label[:-len(tail)]
    # Exactly `<name>-<9-char hash>`. A prefix match let `site` claim
    # `site-evil-<hash>`, a different project's deployment. The
    # `<name>-git-<branch>` form is not accepted: `site-git-x` is equally a
    # project named `site-git` deploying branch `x`, and nothing in the text
    # tells them apart.
    m = _VERCEL_HASHED.match(label)
    if m and m.group(1) in names:
        return m.group(1)
    return None


# What stands, in the words `read` gives, for a part that the shell works out
# when the command runs: inside double quotes, where the word stays one word,
# and outside them, where it may become several words, or none.
COMPUTED = policy_mod.COMPUTED
SPLIT = policy_mod.SPLIT
_READ_MARKS_RUN = re.compile("[" + COMPUTED + SPLIT + "]+")
# What may stand between two parts of a command that `read` has accounted for.
_READ_GAP = re.compile(rb"(?:[ \t\n]|\\\n)*")
# A brace expansion: one unquoted word that the shell turns into several.
_BRACE_EXPANSION = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
# An unquoted word that starts with a tilde the shell expands to a home.
_READ_TILDE = re.compile(r"~[A-Za-z0-9_.-]*(?:/.*)?", re.DOTALL)
_READ_SUBSTITUTIONS = frozenset(("command_substitution", "process_substitution"))
# The lone dash that the parser leaves out of the tree before a here-document.
_READ_DASH = re.compile(rb"[ \t]+-[ \t]*")
# Statements that hold statements. Their keywords and separators say nothing
# about which commands run, so `read` skips them.
_READ_COMPOUND = frozenset((
    "program", "list", "pipeline", "compound_statement", "do_group", "if_statement", "elif_clause",
    "else_clause", "while_statement", "for_statement", "c_style_for_statement", "case_statement",
    "case_item", "function_definition", "negated_command", "test_command"))
_READ_STATEMENTS = _READ_COMPOUND | frozenset((
    "command", "redirected_statement", "subshell", "variable_assignment", "variable_assignments",
    "declaration_command", "unset_command"))
# What stands where a word may: a word, an expansion, or an expression of
# `[[ ]]` and `(( ))`, which can hold a substitution.
_READ_WORDS = frozenset((
    "word", "number", "string", "raw_string", "ansi_c_string", "concatenation", "simple_expansion",
    "expansion", "command_substitution", "process_substitution", "arithmetic_expansion",
    "extglob_pattern", "variable_name", "special_variable_name", "unary_expression",
    "binary_expression", "ternary_expression", "parenthesized_expression", "postfix_expression",
    "regex", "array", "subscript", "brace_expression", "test_operator"))
# The parts of a word that the shell works out when the command runs.
_READ_WORKED = frozenset(("simple_expansion", "expansion", "command_substitution",
                          "process_substitution", "arithmetic_expansion"))
# Leaves that the parser keeps as text. A substitution written in one is in
# no node, so `read` takes no command that has one there.
_READ_OPAQUE = frozenset(("regex", "extglob_pattern"))
# The children of a command that are words of it, or hold one.
_READ_TOUCH = _READ_WORDS | frozenset(("command_name", "variable_assignment"))
# `\u` and `\U` in `$'...'`: bash 3.2, which is /bin/sh on macOS, leaves them
# as written, and a later bash makes a character of them.
_READ_UNICODE = re.compile(r"\\[uU]")
_READ_HIDDEN = re.compile(r"\$\(|`|[<>]\(|\$\[")
# `${NAME:=value}` and `${NAME=value}`, which give NAME a value.
_READ_SETS = re.compile(r"\$\{(!?)([A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]]*\])?:?=")
# What `read` puts before the commands of a statement that may run them any
# number of times, or none ("*"), and of a function, which runs them later
# ("@"). ")" ends each.
_READ_MARKS = {"if_statement": "*", "case_statement": "*", "while_statement": "*", "for_statement": "*",
               "c_style_for_statement": "*", "function_definition": "@"}
# Text that the parser keeps whole and that bash 3.2 reads on its way to the
# `)` that ends a `$(`.
_READ_SCANNED = frozenset(("comment", "heredoc_body", "regex", "extglob_pattern"))
_READ_PLAIN = re.compile(r"[^()'\"`\\$]*")
# Words that begin or end a compound statement. The parser reads `! if a; then
# b; fi` as commands named `if`, `then` and `fi`, where the shell runs `b`.
_READ_RESERVED = frozenset(("if", "then", "else", "elif", "fi", "do", "done", "case", "esac", "for",
                            "while", "until", "select", "function", "in", "{", "}", "!", "[[", "]]"))
# An unquoted word with a blank in it that no backslash precedes. The parser
# gives `] ]` and `} }` as one such word; to the shell they are two.
_READ_BLANK = re.compile(r"(?:[^\\ \t\n]|\\.)*[ \t\n]", re.DOTALL)
# A double quote that no backslash escapes, and a `${` likewise.
_READ_INNER_QUOTE = re.compile(r'(?:[^\\"]|\\.)*"', re.DOTALL)
_READ_EXPANSION_OPEN = re.compile(r"(?<!\\)\$\{")


def _scan_neutral(text):
    """True when bash 3.2 passes over `text` on its way to the `)` of a `$(`
    and is then where it was. /bin/sh on macOS finds that `)` by pairing
    quotes and parentheses, and takes the text of a here-document, and of a
    comment that no blank precedes, for more of the same. So every quote in
    `text` has to close in it, its parentheses have to pair, and nothing in it
    may open a `$(`, a `${` or a `$'`. A `#` after a blank may or may not
    begin a comment there, so the rest of its line has to be plain."""
    depth, i, n = 0, 0, len(text)
    retval = True
    while retval and i < n:
        ch = text[i]
        if ch == "\\":
            retval = i + 1 < n
            i += 2
        elif ch == "$":
            retval = text[i + 1:i + 2] not in ("(", "{", "[", "'", '"')
            i += 1
        elif ch in "'\"`":
            j = text.find(ch, i + 1)
            retval = j > i and (ch == "'" or not re.search(r"[\\$`]", text[i + 1:j]))
            i = j + 1
        elif ch == "#" and (i == 0 or text[i - 1] in " \t\n"):
            j = text.find("\n", i)
            j = n if j < 0 else j
            retval = bool(_READ_PLAIN.fullmatch(text, i, j))
            i = j
        else:
            depth += (ch == "(") - (ch == ")")
            retval = depth >= 0
            i += 1
    retval = retval and depth == 0
    return retval


def _bash3_braces(text):
    """Whether bash 3 may find a brace list in the word `text`, where the
    parser shows quoted text. It looks for one with a scan of its own, which
    this follows: a quote ends at the next one like it, wherever a
    substitution began in between, and a backslash hides one character.

    True at the first `{` that this scan meets outside quotes, when a `,` or
    a `..` follows somewhere; and at a `$(` it meets there, past which bash
    reads in a way this does not follow. Called for a word that has a double
    quote inside a double-quoted part: in any other, the scan and the parser
    agree."""
    retval = False
    quoted, i = "", 0
    while i < len(text):
        c = text[i]
        if (c == "\\" or text.startswith("${", i)) and quoted != "'":
            i += 2
            continue
        if quoted:
            quoted = "" if c == quoted else quoted
        elif c in "\"'`":
            quoted = c
        elif c == "{" or text.startswith("$(", i):
            tail = _READ_EXPANSION_OPEN.sub("", text[i:])
            retval = "{" in tail and ("," in tail or ".." in tail)
            break
        i += 1
    return retval


def _splits(root, src):
    """Why /bin/sh would split `src` into other commands than the parser
    does, or None. These are the places where the two are known to differ,
    each one measured against bash 3.2.57, which is /bin/sh on macOS:

    - a `$'...'` with a quote inside it. The parser takes a quote after a
      backslash for part of the string, whatever stands before the backslash.
      bash pairs the backslashes, so `$'\\\\'` ends at its second quote, and a
      shell without `$'...'` ends every one at its first;
    - an unquoted word that holds a blank: the parser reads `] ]` as one
      word, and the shell as two;
    - a command whose name is a word that begins or ends a compound
      statement, which the parser did not read as one;
    - a backquoted substitution with a backslash or a backquote inside it:
      bash removes backslashes before it parses what is inside, and ends the
      substitution at the first backquote, quoted or not;
    - inside a `$(...)`, text that bash scans for the closing `)` and the
      parser does not (see _scan_neutral), and a `case`, whose patterns end
      in a `)` that bash takes for the closing one;
    - a word with a double quote inside a double-quoted part and a brace
      list after it, as `"$(echo "{a,b}")"` has. bash 3 looks for brace lists
      before it knows where a substitution ends, and takes the inner quote
      for the closing one (see _bash3_braces). So it makes two words of that
      one, `"$(echo "a")"` and `"$(echo "b")"`, and what stands in one half
      of the list is in only one of them.

    What the parser then shows as a string, a comment or the text of a
    here-document is, to the shell, commands that no reading of the tree
    finds."""
    retval = None
    stack = [(root, False, False)]
    while stack and retval is None:
        node, inside, braced = stack.pop()
        text = _text(node, src)
        if node.type == "ansi_c_string" and text.find("'", 2) != len(text) - 1:
            retval = "a $'...' with a quote inside it"
        elif node.type in ("word", "number") and not node.children and not braced and _READ_BLANK.match(text):
            # Not in `${x:-a b}`: what stands there is one word to the shell too.
            retval = "a `]` or a `}` that stands alone"
        elif node.type == "command_name" and text in _READ_RESERVED:
            retval = "`%s` where a command's name stands" % text
        elif node.type == "command_substitution" and text.startswith("`") and (
                "`" in text[1:-1] or "\\" in text):
            retval = "a backslash or a backquote between backquotes (write $( ) there)"
        elif node.type in ("string", "translated_string") and _READ_INNER_QUOTE.match(
                text[text.index('"') + 1:-1]):
            word = node
            while word.parent is not None and word.parent.type == "concatenation":
                word = word.parent
            if _bash3_braces(_text(word, src)):
                retval = ("a `{` after a double quote inside double quotes (bash 3 takes it for a "
                          "list: write the inner part in single quotes)")
        elif inside and node.type == "case_statement":
            retval = "a `case` inside $( )"
        elif inside and node.type in _READ_SCANNED and not _scan_neutral(text):
            retval = ("a here-document inside $( ) whose text holds a quote or a parenthesis without "
                      "its pair, a backquote, a backslash or a `$(` (put the text in a file)"
                      if node.type == "heredoc_body" else
                      "a comment or a pattern inside $( ) that holds a quote, a parenthesis or a `$`")
        inside = inside or (node.type in _READ_SUBSTITUTIONS and not text.startswith("`"))
        braced = braced or node.type == "expansion"
        stack.extend((c, inside, braced) for c in node.children)
    return retval


def _and_spine(node):
    """How many `&&` join the commands of `node`, counted from its left end
    on: 2 for `a && b && c`, 1 for `a || b && c`."""
    retval = 0
    while node.type == "list" and any(k.type == "&&" for k in node.children):
        retval += 1
        node = node.children[0]
    return retval


def _unquoted_part(text):
    """(word, pattern) for an unquoted part of a word with no expansion in it:
    the text, with each backslash giving the character after it (nothing, with
    a newline), and whether a `*`, `?` or `[` stands in it unescaped."""
    out, i, pattern = [], 0, False
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            out.append("" if text[i + 1] == "\n" else text[i + 1])
            i += 2
        else:
            pattern = pattern or text[i] in "*?["
            out.append(text[i])
            i += 1
    retval = ("".join(out), pattern)
    return retval


def _exact_word(node, src):
    """The word the shell passes on for `node`, when removing quotes and
    backslashes is all it takes to work out; else None. A word with an
    expansion, a substitution or a brace list is None: its value is not in
    the text.

    A pattern (`*`, `?`, `[`) is kept as written, which is what the command
    gets where no file matches it. Not in a word that starts with a dash or
    with the pattern: only there can a file's name turn it into an option.

    A leading `~` in the result is one the shell expands, and policy expands
    it too. A tilde the shell leaves alone, because it is quoted or escaped,
    is given as `./~`: the same file, under a name that nothing expands."""
    retval = None
    kids = node.children if node.type == "concatenation" else [node]
    if not _static(node) or not kids or (node.type == "concatenation" and not _contiguous(node)):
        return retval
    parts = []          # (the part as the shell reads it, pattern in it, its text if unquoted)
    for c in kids:
        text = _text(c, src)
        if c.type in ("word", "number"):
            parts.append(_unquoted_part(text) + (text,))
        elif c.type == "raw_string":
            parts.append((text[1:-1], False, None))
        elif c.type == "string" and all(k.type in ('"', "string_content") for k in c.children):
            parts.append((_dq_unescape(text[1:-1]), False, None))
        elif (c.type == "ansi_c_string" and text.startswith("$'") and text.endswith("'")
              and not _READ_UNICODE.search(text)):
            parts.append((_ansi_c_unescape(text[2:-1]), False, None))
        else:
            return retval
    if any(p[0] is None for p in parts):
        return retval
    word = "".join(p[0] for p in parts)
    head = parts[0][2] or ""           # empty when the word starts quoted
    # In a word of several parts a brace may pair with one in another part.
    # No brace list is without a comma or a `..`: `{owner}` and `{}` stay as
    # they are written.
    loose = "".join(p[2] or "" for p in parts)
    braces = any(p[2] and (_BRACE_EXPANSION.search(p[2]) if len(parts) == 1
                           else "{" in p[2] and ("," in loose or ".." in loose)) for p in parts)
    pattern = any(p[1] for p in parts)
    if braces or (pattern and (word[:1] == "-" or head[:1] in ("*", "?", "[", "{"))):
        return retval
    if word[:1] == "~":
        # The shell expands a tilde only when all of its prefix, up to the
        # first slash, is unquoted: `~/"a b"` yes, `~"x"/y` and `\~/x` no.
        home = head[:1] == "~" and (_READ_TILDE.fullmatch(head) if len(parts) == 1
                                    else re.match(r"~[A-Za-z0-9_.-]*/", head))
        if head[:1] == "~" and len(parts) == 1 and not home:
            return retval              # `~+`, `~-`, `~2`: the shell's own directories
        if not home:
            word = "./" + word
    retval = word
    return retval


def _marks(word):
    """`word` with each run of marks as one: SPLIT where one of them is."""
    retval = _READ_MARKS_RUN.sub(lambda m: SPLIT if SPLIT in m.group() else COMPUTED, word)
    return retval


def _marked_word(node, src):
    """A word that `_exact_word` does not give, as far as it is written: its
    text with a mark in place of each part the shell works out, so that a
    check still reads `repos/o/r/pulls/` before a `$n`. The mark is COMPUTED
    for a part inside double quotes and SPLIT for one outside them. SPLIT
    alone where the written parts are not what the command gets either:
    beside a brace list, a tilde or a pattern that a file's name can turn into
    an option, and in a shape this does not know."""
    kids = node.children if node.type == "concatenation" else [node]
    if node.type == "concatenation" and not _contiguous(node):
        kids = []
    parts = []
    # No brace list is without a comma or a `..` (see _exact_word).
    loose = "".join(_text(c, src) for c in kids if c.type in ("word", "number"))
    bracey = "{" in loose and ("," in loose or ".." in loose)
    for c in kids:
        text = _text(c, src)
        part = None
        if c.type in ("word", "number"):
            part, pattern = _unquoted_part(text)
            lead = not parts and (text[:1] in ("~", "*", "?", "[") or (pattern and part[:1] == "-"))
            if lead or bracey or (pattern and "".join(parts)[:1] == "-"):
                part = None
        elif c.type == "raw_string":
            part = text[1:-1]
        elif c.type == "string" and text[:1] == '"':
            # What stands between the expansions of a string is its text. The
            # parser gives no node to a blank there, so it is read from the bytes.
            part, at = "", c.start_byte + 1
            for k in [k for k in c.children if k.type in _READ_WORKED] + [None]:
                end = c.end_byte - 1 if k is None else k.start_byte
                part += _dq_unescape(src[at:end].decode("utf-8", "replace")) + ("" if k is None else COMPUTED)
                at = end if k is None else k.end_byte
        elif c.type == "ansi_c_string" and not _READ_UNICODE.search(text):
            part = _ansi_c_unescape(text[2:-1])
        elif c.type in _READ_WORKED or c.type == "$":
            part = SPLIT
        if part is None:
            parts = []
            break
        parts.append(part)
    retval = _marks("".join(parts)) or SPLIT
    return retval


def _ends_in_dollar(node):
    """True when the parser ended `node` at a `$` that is no word's end to
    the shell. It reads `$a/$b/c` as a word `$a/$` and a word `b/c` after it;
    to the shell they are one word, and the `$` begins a variable."""
    while node.children and node.type in ("concatenation", "variable_assignment", "command_name"):
        node = node.children[-1]
    retval = node.type == "$"
    return retval


def _read_put(words, word, node, before):
    """Append `word`, the word of `node`, to `words`; or join it to the last
    one, where `before`, the node of that one, is a word the parser cut short
    (see _ends_in_dollar). The name of the variable is then left out: it is
    part of what the shell works out."""
    if (words and before is not None and not isinstance(before, str) and not isinstance(node, str)
            and before.end_byte == node.start_byte and _ends_in_dollar(before)):
        rest = word
        if word[:1] not in (COMPUTED, SPLIT):
            rest = re.sub(r"^(?:[A-Za-z_][A-Za-z0-9_]*|.)", "", word, flags=re.DOTALL)
        words[-1] = _marks(words[-1] + rest)
    else:
        words.append(word)


def _read_gap(gap):
    """True when `gap`, the bytes between two parts of a command, separates
    them the way the parse says. The shell removes a backslash with the
    newline after it before it splits words, so a gap of nothing else joins
    the words on its two sides into one."""
    retval = bool(_READ_GAP.fullmatch(gap)) and not (gap and not gap.replace(b"\\\n", b""))
    return retval


def _read_gaps(node, src):
    """True when nothing but blanks stands between the children of `node`, and
    a blank between each two words. A word that the parser left out of the
    tree would be a word this reading never saw, and two words that touch are
    one word to the shell: the parser ends a word before a backslash that
    follows a quote (`"x"\\a` is `xa`)."""
    at = node.start_byte
    retval = True
    before = None
    for c in node.children:
        retval = retval and _read_gap(src[at:c.start_byte])
        if (at == c.start_byte and before is not None and before.type in _READ_TOUCH
                and c.type in _READ_TOUCH and not _ends_in_dollar(before)):
            retval = False
        at = c.end_byte
        before = c
    retval = retval and _read_gap(src[at:node.end_byte])
    return retval


def _read_sets(node, src, out):
    """Append `NAME=` with COMPUTED after it to `out` where `node` is a
    `${NAME:=value}` or a `${NAME=value}`: it gives the variable a value as
    an assignment does, and no word of the command shows that. False for
    `${!NAME:=value}`, where the variable it sets is not written."""
    sets = _READ_SETS.match(_text(node, src)) if node.type == "expansion" else None
    if sets and not sets.group(1):
        out.append([sets.group(2) + "=" + COMPUTED])
    retval = not (sets and sets.group(1))
    return retval


def _read_word(node, src, out):
    """One word for `read`: its text, with a mark for what the shell works
    out (see _marked_word). The commands of each
    substitution in it are appended to `out` first, because they run first;
    and so is `NAME=` with COMPUTED after it for each `${NAME:=value}`, which
    gives a variable a value as an assignment does, and from then on.
    None when one of those commands is a shape `read` does not take, or when
    the word holds a part that the parser keeps as text without parsing it."""
    retval = _exact_word(node, src)
    if retval is None:
        retval = _marked_word(node, src)
        stack = [node]
        while stack:
            n = stack.pop(0)
            if n.type in _READ_OPAQUE and _READ_HIDDEN.search(_text(n, src)):
                return None
            if not _read_sets(n, src, out):
                return None
            if n.type not in _READ_SUBSTITUTIONS:
                stack[0:0] = n.children
                continue
            out.append("(")
            if not _read_statements(n, src, out):
                return None
            out.append(")")
    return retval


def _read_assignment(node, src, out):
    """`NAME=value` for a variable assignment, or None."""
    name = node.child_by_field_name("name")
    value = node.child_by_field_name("value")
    rest = [c.type for c in node.children if c.id not in (name.id if name else 0, value.id if value else 0)]
    word = None
    if name is not None and name.type == "variable_name" and rest == ["="] and _read_gaps(node, src):
        word = "" if value is None else _read_word(value, src, out)
    # The shell splits no word it assigns: the value is one word.
    retval = None if word is None else _text(name, src) + "=" + word.replace(SPLIT, COMPUTED)
    return retval


def _read_command(node, src, out):
    """Append the words of one simple command to `out`: its variable
    assignments as `NAME=value`, its name and its arguments. False for a part
    this does not take, such as `$"..."`."""
    words = []
    before = None
    for c in node.children:
        word = None
        if c.type == "command_name":
            word = _read_word(c.children[0], src, out) if len(c.children) == 1 else None
        elif c.type == "variable_assignment":
            word = _read_assignment(c, src, out)
        elif c.type == "herestring_redirect":
            # What a herestring holds is the command's input, not an argument.
            if not _read_input(c, src, out):
                return False
            before = None
            continue
        elif c.type in _READ_WORDS:
            word = _read_word(c, src, out)
        if word is None:
            return False
        _read_put(words, word, c, before)
        before = c
    out.append(words)
    retval = _read_gaps(node, src)
    return retval


def _read_input(node, src, out):
    """A herestring: one word, read for the commands it substitutes."""
    kids = [k for k in node.children if k.is_named]
    retval = len(kids) == 1 and _read_gaps(node, src) and _read_word(kids[0], src, out) is not None
    return retval


def _read_redirect(node, src, out, hung, tail):
    """One redirect of a statement. The file it names is no argument; what the
    parser hangs on the redirect after that is one, and goes to `hung`. What
    follows a here-document's opening word on its line hangs under it too:
    the statements among that go to `tail`."""
    retval = _read_gaps(node, src)
    if node.type == "herestring_redirect":
        retval = _read_input(node, src, out)
    elif node.type == "file_redirect":
        dests = node.children_by_field_name("destination")
        own = 1
        while own < len(dests) and dests[own - 1].end_byte == dests[own].start_byte and _ends_in_dollar(dests[own - 1]):
            own += 1                  # the rest of the file's name (see _ends_in_dollar)
        retval = retval and all(_read_word(d, src, out) is not None for d in dests[:own])
        hung += dests[own:]
    elif node.type == "heredoc_redirect":
        # Only where bash and the parser provably agree on where it ends, and
        # nothing in its text runs: the rule the walk grants one by.
        retval = retval and _heredoc_refusal(node, src) is None
        for c in node.children if retval else ():
            if c.type == "heredoc_body":
                # The shell expands the text, and where the command is a
                # builtin or a group, what that sets stays set.
                inner = [c]
                while inner and retval:
                    n = inner.pop()
                    retval = _read_sets(n, src, out)
                    inner.extend(n.children)
            elif c.type in _READ_WORDS:
                hung.append(c)
            elif c.type == "file_redirect":
                retval = retval and _read_redirect(c, src, out, hung, tail)
            elif c.type in _READ_STATEMENTS:
                tail.append(c)
            elif c.is_named and c.type not in _HEREDOC_OPEN:
                retval = False
    else:
        retval = False
    return retval


def _read_redirected(node, src, out):
    """A statement with redirects. An argument that the parser hangs on a
    redirect belongs to the last command before it, which is where bash binds
    a redirect that the parser puts on a whole list."""
    body = node.child_by_field_name("body")
    if body is None or body.type not in _READ_STATEMENTS:
        return False
    hung, tail = [], []
    at = node.start_byte
    for c in node.children:
        gap = src[at:c.start_byte]
        at = c.end_byte
        if c.type == "heredoc_redirect" and _READ_DASH.fullmatch(gap):
            # The parser leaves a lone `-` before `<<` out of the tree.
            hung.append("-")
        elif not _read_gap(gap):
            return False
        if c.id != body.id and not _read_redirect(c, src, out, hung, tail):
            return False
    rest = []
    retval = _read_gap(src[at:node.end_byte]) and _read_node(body, src, rest)
    last = next((it for it in reversed(rest) if isinstance(it, list)), None)
    if retval and hung:
        retval = last is not None and body.type in ("command", "list", "pipeline")
    before = None
    for h in hung if retval else ():
        word = h if isinstance(h, str) else _read_word(h, src, out)
        if word is None:
            return False
        _read_put(last, word, h, before)
        before = h
    if retval and tail and tail[0].type == "pipeline" and tail[0].children[0].type in ("|", "|&"):
        # `cat <<EOF | grep x`: the statement is the first part of a pipeline,
        # and of a list only its last command is (see _read_statements).
        cut = 0
        if body.type == "list":
            cut = max([k for k, it in enumerate(rest) if isinstance(it, list)] or [0])
        rest = rest[:cut] + ["("] + rest[cut:] + [")"]
    out.extend(rest)
    for t in tail if retval else ():
        retval = retval and _read_node(t, src, out)
    return retval


def _read_statements(node, src, out):
    """The statements under `node`, in the order they are written. A keyword
    or a separator is skipped; a word that is no statement (the list of a
    `for`, a pattern of a `case`, what `[[ ]]` tests) is read for the commands
    it substitutes."""
    retval = _read_gaps(node, src)
    kids = node.children
    for n, c in enumerate(kids):
        if not retval:
            break
        if not c.is_named or c.type == "comment":
            continue
        part = []
        if c.type in _READ_WORDS:
            retval = _read_word(c, src, part) is not None
        else:
            retval = _read_node(c, src, part)
        if node.type == "list" and n and kids[n - 1].type in ("&&", "||"):
            # What stands after `&&` or `||` may not run. In `a && b && c` the
            # third runs only where the second did, so it goes inside the part
            # that the second opened.
            spine = _and_spine(kids[0]) if kids[n - 1].type == "&&" else 0
            retval = retval and out[len(out) - spine:] == [")"] * spine
            del out[len(out) - spine:]
            part = ["?"] + part + [")"] * (spine + 1)
        # A part of a pipeline and a background job run in a shell of their own.
        if node.type != "pipeline" and not (n + 1 < len(kids) and kids[n + 1].type == "&"):
            out.extend(part)
            continue
        cut = 0
        body = c.child_by_field_name("body") if c.type == "redirected_statement" else None
        if retval and node.type == "pipeline" and n == 0 and body is not None and body.type == "list":
            # The parser reads `cd d && git log 2>&1 | head` as `(cd d &&
            # git log) 2>&1 | head`. bash runs `cd d` first, in this
            # shell, and pipes only `git log 2>&1`.
            cut = max([k for k, it in enumerate(part) if isinstance(it, list)] or [0])
        out.extend(part[:cut] + ["("] + part[cut:] + [")"])
    return retval


def _read_node(node, src, out):
    """Append the commands under `node` to `out`, in the order they are
    written. False for a shape `read` does not take."""
    t = node.type
    retval = False
    if t == "command":
        retval = _read_command(node, src, out)
    elif t == "redirected_statement":
        retval = _read_redirected(node, src, out)
    elif t == "subshell":
        out.append("(")
        retval = _read_statements(node, src, out)
        out.append(")")
    elif t in _READ_COMPOUND:
        mark = [_READ_MARKS[t]] if t in _READ_MARKS else []
        out.extend(mark)
        name = node.child_by_field_name("variable") if t == "for_statement" else None
        if name is not None:
            # A loop gives its variable a value as an assignment does.
            out.append([_text(name, src) + "=" + COMPUTED])
        retval = _read_statements(node, src, out)
        out.extend([")"] if mark else [])
    elif t == "variable_assignment":
        word = _read_assignment(node, src, out)
        retval = word is not None
        out.append([word])
    elif t in ("variable_assignments", "declaration_command", "unset_command"):
        words = []
        before = None
        retval = _read_gaps(node, src)
        for c in node.children if retval else ():
            if c.type == "variable_assignment":
                word = _read_assignment(c, src, out)
            elif not c.is_named or c.type == "variable_name":
                word = _text(c, src)          # `export`, `unset`; a bare name
            else:
                word = _read_word(c, src, out) if c.type in _READ_WORDS else None
            if word is None:
                retval = False
                break
            _read_put(words, word, c, before)
            before = c
        out.append(words)
    return retval


def read(command):
    """(items, why): the commands in `command` as the shell runs them, for
    policy's scope checks (GHSA-2mg2-67qh-j46g). `items` is None for a command
    this cannot read, and `why` then says what stands in the way.

    `items` is a list, in the order the commands are written. An item is the
    words of one command (its variable assignments first, as `NAME=value`), or
    a mark. "(" stands before commands that run in a shell of their own: a
    subshell, a substitution, a part of a pipeline, a background job. "?"
    stands before what follows `&&` or `||`, which may not run; "*" before the
    commands of an `if`, a `case` or a loop, which may run any number of
    times; "@" before those of a function, which run where it is called. ")"
    ends each. In a word, COMPUTED stands for a part that the shell works out
    inside double quotes, and SPLIT for one outside them, which may turn the
    word into several, or into none. The variable of a `for` is given as
    `NAME=` with COMPUTED after it, and so is one that `${NAME:=value}` sets.

    Policy used to split the text itself, with a lexer that is not the
    shell's. A quoted `;` ended the command there, and the `-R` after it was
    never read; a `#` inside a word began a comment; the text of a
    here-document was read as commands. This reads the words from the same
    parse the walk judges, so a command is checked on the words the shell
    passes on.

    Every command that runs with no card is rebuilt from the walk into simple
    commands joined by `;`, `&&`, `||` and `|`, which this takes, and
    tools.judge parks one that does not read back. What this does not read is
    text the parser cannot parse, text that /bin/sh splits into other commands
    than the parser does (see _splits), a here-document the walk would not
    grant, and a part of the tree this does not know. No reading of such a
    command is the shell's, so policy refuses it wherever a scope applies to
    it.

    This reads words, not what they do: the commands a loop or a function
    holds are given where they are written."""
    items = None
    why = "it holds a control character or an unusual space"
    odd = (policy_mod.CONTROL.search(command) or "\\\t" in command
           or any(c.isspace() and c not in " \t\n" for c in command))
    if not odd:
        src = command.encode("utf-8")
        root = tree_sitter.Parser(_LANG).parse(src).root_node
        out = []
        why = _splits(root, src)
        if why is None and root.has_error:
            why = "it does not parse as a shell command"
        elif why is None:
            why = "it has a construct this cannot read"
            if (_READ_GAP.fullmatch(src[:root.start_byte]) and _READ_GAP.fullmatch(src[root.end_byte:])
                    and _read_node(root, src, out) and [] not in out):
                items, why = out, None
    retval = (items, why)
    return retval


def check(command, policy, channel=None, thread_ts=None):
    """(granted, reason). `reason` lists every segment's grounds when granted,
    or the first refusal when not."""
    retval = judge(command, policy, channel, thread_ts)[:2]
    return retval


def judge(command, policy, channel=None, thread_ts=None):
    """(granted, reason, effect, rebuilt, unbuilt): `check`, the effect class
    of a granted command (READ, WRITE or NETWORK, or None when it is refused or
    any of its segments was granted without one, #651), and the command rebuilt
    from the walk for the shell to run (#650 step 3), or None with the shape
    that kept it from being rebuilt."""
    # The parser and bash must split the text into the same commands, and a
    # control character is where they part. tree-sitter-bash reads a backslash
    # before CR LF as a line continuation; bash reads the backslash as escaping
    # the CR, ends the command at the LF, and runs the next line as a second
    # command this check never judged. Nothing a channel runs needs one, so it
    # is refused outright rather than modelled.
    bad = policy_mod.CONTROL.search(command)
    if bad:
        return _refused(f"the command contains control character {bad.group()!r}, "
                       "which the shell and this check may read differently")
    # The same split at a TAB, which CONTROL lets through: tree-sitter-bash
    # breaks a word at a backslash-escaped TAB, and bash keeps the escaped TAB
    # inside the word. `echo\<TAB>/../x` is judged as `echo` with an argument
    # and run as the program path `echo<TAB>/../x`.
    if "\\\t" in command:
        return _refused("the command has a backslash before a TAB, "
                       "which the shell and this check read differently")
    # bash splits words on ASCII blanks only; tree-sitter-bash also ends an
    # option word at a Unicode space (U+00A0, U+2028, U+2029), so the walk
    # would judge arguments the program never receives. All of them are
    # refused, not just the three seen.
    odd = next((c for c in command if c.isspace() and c not in " \t\n"), None)
    if odd is not None:
        return _refused(f"the command contains the space character U+{ord(odd):04X}, "
                       "which the shell and this check read differently")
    src = command.encode("utf-8")
    tree = tree_sitter.Parser(_LANG).parse(src)
    if tree.root_node.has_error:
        return _refused("command does not parse")
    walker = _Walker(src, policy_mod.cwd_for(policy), policy, channel, thread_ts)
    ok, why = walker.walk(tree.root_node)
    if ok and not walker.reasons:
        ok, why = (False, "empty command")
    if ok and walker.vercel_seen and walker.other_effect:
        ok, why = (False, "vercel in the same command as a write: the link it was "
                          "checked against could change before it runs")
    effect = None if walker.unclassified else walker.effect
    if not ok:
        return _refused(why)
    rebuilt, unbuilt = _stitch(tree.root_node, src, walker.built)
    if rebuilt is not None:
        # A decoded word can hold what the source did not (`$'\x00'`), and the
        # rebuilt text is held to the same byte rules as the original.
        why_not = _byte_refusal(rebuilt)
        if why_not:
            rebuilt, unbuilt = None, f"a word that decodes to {why_not}"
    retval = (True, "; ".join(walker.reasons), effect, rebuilt, unbuilt)
    return retval


def _refused(why):
    retval = (False, why, None, None, None)
    return retval


# git commands the sandbox can never run in a channel (#522): each creates,
# deletes or rewrites one of the entries sandbox.profile freezes (#500) --
# `.git`, `.git/worktrees/<name>` and its `commondir`/`gitdir`,
# `.git/modules/<name>`. Approving one only spends a human's time on a command
# that fails in the kernel, so none of them parks a card. This follows the
# profile: a subcommand goes here only when the sandbox refuses it for good.
_OPERATOR_GIT = {
    "init": None,
    "clone": None,
    "worktree": frozenset(("add", "remove", "move", "prune", "repair")),
    "submodule": frozenset(("add",)),
}
# git's global options that take the next word as their value.
_GIT_GLOBAL_VALUE = frozenset(("-C", "-c", "--git-dir", "--work-tree", "--namespace",
                               "--exec-path", "--config-env", "--super-prefix"))


def _git_words(node, src):
    """The literal words of a `git` command node, program first; None when it
    is not git or its program or a word before the subcommand is not literal."""
    name = node.child_by_field_name("name")
    prog = _plain_word(name.children[0], src) if name is not None and name.children else None
    if prog is None or os.path.basename(prog[0]) != "git":
        return None
    words = list(node.children_by_field_name("argument"))
    # Words after a redirect are the command's too: `git worktree 2>&1 add x`
    # and `git worktree <<'EOF' add x` run `worktree add x`, and the parser
    # hangs `add x` on the redirect -- as a file redirect's later destinations,
    # as a here-document's arguments. Read in source order.
    redirects = [c for c in node.children if c.type.endswith("_redirect")]
    parent = node.parent
    if parent is not None and parent.type == "redirected_statement" and parent.child_by_field_name("body") == node:
        redirects += parent.children_by_field_name("redirect")
    for r in redirects:
        words += r.children_by_field_name("destination")[1:] + r.children_by_field_name("argument")
    retval = [_literal_word(a, src) for a in sorted(words, key=lambda n: n.start_byte)]
    return retval


def operator_only(command):
    """Why `command` is one an operator runs on the host (#522), or None. Every
    `git` command in it is read, wherever it sits -- after `&&`, in a pipeline,
    in a substitution -- so the answer does not depend on how far the grant
    walk got. A word this cannot read is passed over: such a command is judged
    and parked as before, and the sandbox still refuses it."""
    try:
        src = command.encode("utf-8")
        root = tree_sitter.Parser(_LANG).parse(src).root_node
    except Exception:  # noqa: BLE001 -- the grant walk refuses what does not parse
        return None
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        words = _git_words(node, src) if node.type == "command" else None
        if not words:
            continue
        i = 0
        while i < len(words) and words[i] is not None and words[i].startswith("-"):
            i += 2 if words[i] in _GIT_GLOBAL_VALUE else 1
        if any(w in ("-h", "--help") for w in words[:i]):
            continue                      # `git --help init` shows a manual
        sub = words[i] if i < len(words) else None
        if sub not in _OPERATOR_GIT:
            continue
        if any(w in ("-h", "--help") for w in words[i + 1:]):
            continue                      # prints help and writes nothing
        verbs = _OPERATOR_GIT[sub]
        verb = next((w for w in words[i + 1:] if w is None or not w.startswith("-")), None)
        if verbs is None or verb in verbs:
            named = f"git {sub}" if verbs is None else f"git {sub} {verb}"
            retval = f"`{named}` writes repository entries that the sandbox keeps frozen in a channel"
            return retval
    return None


def _byte_refusal(text):
    """What in `text` the three byte rules of `judge` refuse, or None."""
    bad = policy_mod.CONTROL.search(text)
    odd = next((c for c in text if c.isspace() and c not in " \t\n"), None)
    retval = (f"control character {bad.group()!r}" if bad
              else "a backslash before a TAB" if "\\\t" in text
              else f"the space character U+{ord(odd):04X}" if odd is not None
              else None)
    return retval
