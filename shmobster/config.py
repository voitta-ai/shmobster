"""Single JSON config (no .env). Path from SHMOBSTER_CONFIG, default
./shmobster-config.json. See examples/shmobster-config-example.json and README.

Holds everything per-deployment: Slack tokens, agent identity, and the ordered
waterfall. Gitignored, and chmod 600 -- but a literal secret in it is a defect, not a
thing to protect with mode bits: #73 requires ${VAR} references here too,
and secret_warnings() says so at startup (#231).

Secrets should be referenced from the environment rather than pasted in:
any string value may contain ${VAR} and is expanded from the process
environment at load time (e.g. "api_key": "${GEMINI_API_KEY}"). A referenced
variable that is unset fails startup loudly (never sends an empty key).

macOS note: launchd does NOT read ~/.bash_profile. A launchd-run shmobster only
sees ${VAR} if the variable is in the launchctl environment (`deploy/service.sh
secrets` gives it there) or the plist's EnvironmentVariables."""
import json
import os
import re
import tempfile
import threading
from typing import Any

_PATH = os.getenv("SHMOBSTER_CONFIG", "shmobster-config.json")

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _interpolate(obj: Any) -> Any:
    """Recursively expand ${VAR} references in string values from os.environ.
    Fail loudly (not open) on an unset variable, so a missing secret stops
    startup instead of silently degrading to an empty credential."""
    if isinstance(obj, dict):
        retval = {k: _interpolate(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        retval = [_interpolate(v) for v in obj]
    elif isinstance(obj, str):
        missing = []

        def _sub(m):
            name = m.group(1)
            val = os.environ.get(name)
            if not val:  # unset OR empty -> fail loud; never send an empty credential
                missing.append(name)
                replacement = m.group(0)
            else:
                replacement = val
            return replacement

        expanded = _ENV_REF.sub(_sub, obj)
        if missing:
            raise SystemExit(
                "config references unset or empty environment variable(s): "
                + ", ".join(sorted(set(missing)))
                + "\nExport them in this shell. A launchd service does not read ~/.bash_profile, "
                "so for it run deploy/service.sh secrets to give launchd the ones it lacks."
            )
        retval = expanded
    else:
        retval = obj
    return retval


# A value this repo says must never be a literal (#73, #231). Matched on the KEY
# rather than on the value's shape, because a key named `bot_token` is a
# credential whatever is in it, and because guessing from the value means
# maintaining a list of every vendor's prefix.
_SECRET_KEY = re.compile(r"(token|api[_-]?key|secret|password|passwd|credential)", re.I)


def _literal_secrets(raw, path=""):
    """Config keys that name a credential and hold something other than a
    ${VAR} reference. Returns paths only -- never values, not even truncated.

    Must run on the RAW config, before _interpolate. Afterwards a `${VAR}`
    reference has already become the value it referenced, so a correctly
    configured deployment and a badly configured one look identical. That is
    the whole reason this could not be a check on the loaded config."""
    retval = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            retval += _literal_secrets(v, f"{path}/{k}")
    elif isinstance(raw, list):
        for i, v in enumerate(raw):
            retval += _literal_secrets(v, f"{path}[{i}]")
    elif isinstance(raw, str) and raw and _SECRET_KEY.search(path.rsplit("/", 1)[-1]):
        if not _ENV_REF.fullmatch(raw.strip()):
            retval.append(path)
    return retval


def waterfall_warnings():
    """Startup warnings about a waterfall the failure path cannot reason about.

    Two rungs are allowed to share a `model` -- the same model on two accounts,
    for rate limits that throttle independently, is a normal reason to add a
    fallback. What is not workable is *identifying* which of them failed:
    `llm._vendor_for` has only the model string to go on, so a shared one is
    ambiguous and nothing gets parked (#289). That is the safe answer, but it
    is silently degraded behaviour -- the dead rung is re-dialled every turn --
    and until something fails there is nothing to see. Say it at boot instead.

    Names models, never keys: two rungs differing only in `api_key` is exactly
    the shape this is about, and the key is the part that must not be logged."""
    retval = []
    seen = {}
    for vendor in WATERFALL:
        model = vendor.get("model", "")
        if model:
            seen.setdefault(model, []).append(vendor.get("name") or "(unnamed)")
    dupes = {m: names for m, names in seen.items() if len(names) > 1}
    for model, names in sorted(dupes.items()):
        retval.append(
            f"waterfall rungs {', '.join(names)} all use model {model!r}, so a "
            "failure cannot be attributed to one of them and none will be parked "
            "-- give them distinct models"
        )
    return retval


def secret_warnings():
    """Startup warnings about credentials at rest in the config file.

    CLAUDE.md has said since #73 that config values are `${VAR}` references,
    "including in a running deployment's own shmobster-config.json, not just
    the example". It was a sentence, and a sentence is a test nobody wrote:
    two full-machine credential sweeps ran past a deployment holding both
    Slack tokens as literals without either noticing.

    Warn by default, fatal under SHMOBSTER_REQUIRE_ENV_SECRETS=1 -- the same
    shape #204 gave the sensitive-term gate, and for the same reason. Failing
    startup outright would brick a running box on upgrade over a condition that
    predates the upgrade, and the agent being down does not remove the token
    from the file. What it does remove is the operator's chance to read the
    warning.

    Never names a value. The point is a file that should not hold secrets, so
    quoting one into a log would be the same mistake one layer along."""
    retval = []
    offenders = _literal_secrets(_RAW)
    if offenders:
        retval.append(
            "config holds literal credentials where #73 requires ${VAR} references: "
            + ", ".join(offenders)
            + " -- move the values into the environment (launchctl setenv / the "
              "plist's EnvironmentVariables on macOS) and replace each with ${VAR}"
        )
    try:
        mode = os.stat(_PATH).st_mode & 0o777
    except OSError:
        mode = None
    if mode is not None and mode & 0o077:
        retval.append(f"{_PATH} is mode {mode:04o}; it is readable beyond its owner. chmod 600 it")
    return retval


def _load() -> Any:
    global _RAW
    if not os.path.exists(_PATH):
        raise SystemExit(
            f"config not found: {_PATH}\n"
            "copy examples/shmobster-config-example.json to shmobster-config.json "
            "and fill in the values."
        )
    with open(_PATH, "r") as f:
        raw = json.load(f)
    _RAW = raw
    retval = _interpolate(raw)
    return retval


_RAW: Any = {}
_cfg = _load()
_slack = _cfg.get("slack", {})
_agent = _cfg.get("agent", {})

SLACK_BOT_TOKEN = _slack.get("bot_token", "")
SLACK_APP_TOKEN = _slack.get("app_token", "")
# An @here/@channel in a channel is a turn only when this is on (#260). Off by
# default: the manifest subscribes `message.groups` so that an edit or deletion
# of a summit question can follow (#781 c2), and that alone must not change
# which channel messages the agent answers.
SLACK_BROADCAST_TURNS = _slack.get("broadcast_turns") is True
# channels: list of {name, id}. name is for humans; id is what Slack matches.
_channels = _slack.get("channels", [])
CHANNELS = {c["id"] for c in _channels}
CHANNEL_NAMES = {c["id"]: c.get("name", c["id"]) for c in _channels}

# voitta-gateway (#336): Signal, through the gateway, as a second ingest beside
# Slack. No `url`, no second ingest. Which groups this agent is in is the
# gateway's to say (GET /v1/conversations); what it may do in one is a policy
# keyed `<medium>:<label>` in channel_policies, which also holds `link`, `mirror`
# and `summit` (policy.linked, gateway_app.mirror_*, summits).
_gateway = _cfg.get("gateway") or {}
GATEWAY_URL = _gateway.get("url", "")
GATEWAY_TOKEN = _gateway.get("token", "")
GATEWAY_CONSUMER = _gateway.get("consumer", "shmobster")  # this agent's consumer name there
# The shared account's profile name, if known: one string for every medium, or
# {medium: name} when each medium's account has its own (#566: the Matrix
# account is not called what the Signal one is).
GATEWAY_ACCOUNT_NAME = _gateway.get("account_name", "")
if not isinstance(GATEWAY_ACCOUNT_NAME, (str, dict)) or (
        isinstance(GATEWAY_ACCOUNT_NAME, dict)
        and not all(isinstance(k, str) and isinstance(v, str) for k, v in GATEWAY_ACCOUNT_NAME.items())):
    raise SystemExit("config: gateway.account_name must be a string, or an object of medium -> name")


def account_name(medium):
    """The gateway account's profile name on `medium`, or "" when not known."""
    retval = (GATEWAY_ACCOUNT_NAME.get(medium, "") if isinstance(GATEWAY_ACCOUNT_NAME, dict)
              else GATEWAY_ACCOUNT_NAME)
    return retval

# The image API for draw_panel (#486): {"api_key": "${OPENAI_API_KEY}", "api_base": ...}.
# Held by this process only; a channel opts in with its policy's `images` key.
IMAGES = _cfg.get("images") or {}

# The mascot (#642): avatar and dance overrides; see mascot.py.
MASCOT = _cfg.get("mascot") or {}

# The daily dollar cap (#496): what one model call reserves against a channel's
# `max_usd_per_day` before it is made. The cap itself is per channel policy.
SPEND = _cfg.get("spend") or {}
if _gateway.get("conversations") and GATEWAY_URL:
    # Ignoring it would quietly drop each group's link (its policy) and mirror.
    # With no url the key never did anything (the shipped example carried one).
    raise SystemExit(
        "config: gateway.conversations is gone; the gateway lists the groups. Move each "
        "entry's link/mirror into channel_policies under \"signal:<label>\" (see docs/signal.md)")

AGENT_LABEL = _agent.get("label", "")  # empty -> auto-derive from Slack (#8)
BOT_USER_ID = ""  # resolved at startup (auth.test) so the agent recognizes itself
WORKSPACE = _agent.get("workspace", "./workspace")

# Skills (#74): directories holding skillz-format `<name>/SKILL.md` files. Order
# is precedence -- the first path that defines a name wins, so a private catalog
# listed first shadows the public one. Empty (the default) means no skills, and
# the standing prompt pays nothing for the feature.
SKILL_PATHS = _cfg.get("skills", {}).get("paths", [])

# Ordered list of {name, model, api_key, [api_base], [timeout_sec]} -- first is
# primary. waterfall_timeout_sec is the per-request ceiling every rung gets
# unless its row overrides it (#125): without one, a rung that accepts the
# connection and never answers holds the turn for litellm's own 600s default
# and the fallback chain never gets its chance -- NVIDIA NIM did exactly that
# in 2026-07. Per-row override because the rungs are not alike: nemotron-super
# answers a tool call in about a second, the ultra-class rungs take 10-13s.
WATERFALL = _cfg.get("waterfall", [])
WATERFALL_TIMEOUT = _cfg.get("waterfall_timeout_sec", 45)
# How many earlier messages' images a turn attaches again (#568); 0 for none.
IMAGE_LOOKBACK = _cfg.get("image_lookback", 10)
if type(IMAGE_LOOKBACK) is not int or IMAGE_LOOKBACK < 0:
    raise SystemExit("config image_lookback must be a non-negative integer")

# Exec (Iter 1): shell commands are gated by voitta-yolt. yolt_classifier is the
# path to voitta-yolt's grammar_classifier.py. Read-only commands auto-run;
# mutating ones park for a trusted user's approval (#48, see approvals.py).
_exec = _cfg.get("exec", {})
YOLT_CLASSIFIER = _exec.get("yolt_classifier", "")
EXEC_CWD = _exec.get("cwd", ".")
EXEC_TIMEOUT = _exec.get("timeout_sec", 30)

# Learning (#129): where a proposed skill goes. `repo` is the owner/repo the
# propose_skill PR is opened against (the operator's private skills catalog);
# unset means the feature is off and the flag_skill tool is not offered.
# `base` is that repo's default branch; `path` is where the file lands, with
# {channel} (the channel's configured name, slugged) and {name} filled in.
_learning = _cfg.get("learning", {})
LEARNING_REPO = _learning.get("repo", "")
LEARNING_BASE = _learning.get("base", "master")
LEARNING_PATH = _learning.get("path", "channels/{channel}/skills/{name}/SKILL.md")
# Where an every-channel skill lands (#210). Optional: the default needs no
# action, and it is deliberately a sibling of `channels/` rather than inside it,
# because a skill that is not about any channel does not belong under a
# directory named for them.
LEARNING_SHARED_PATH = _learning.get("shared_path", "shared/skills/{name}/SKILL.md")

# Per-channel policy (Iter #4): channel_id -> {cwd, aws_profile, github_repos}.
# Unlisted channels fall back to default_policy. This is the capability envelope
# keyed by channel (where/what), distinct from who (multi-user, later).
#
# Policies live in their own gitignored file (SHMOBSTER_POLICIES, default
# ./shmobster-policies.json), copied from
# examples/shmobster-policies-example.json. For back-compat, inline
# channel_policies/default_policy in the main config are used when no policy file
# is present.
#
# They were once described here as "machine-specific but NOT secret". That
# stopped being true when per-channel `env` arrived: that key exists precisely
# to inject credentials into a channel's commands. So the policy file gets the
# same ${VAR} expansion as the main config (#104) -- otherwise it would be the
# one place in the deployment where a secret has to be pasted in literally.
_POLICIES_PATH = os.getenv("SHMOBSTER_POLICIES", "shmobster-policies.json")
# Reentrant: set_channel_policy holds it across its read-modify-write and then
# calls reload_policies, which takes it too. Bolt serves set_policy on worker
# threads, so two trusted updates can otherwise read the same file, and the
# second write silently drops the first -- on the file that defines what each
# channel is allowed to do.
_WRITE_LOCK = threading.RLock()


def _check_user_env(raw):
    """Refuse a `user_env` (#338) that is not {user: {NAME: "${VAR}"}}.

    On the RAW policies, for the reason _literal_secrets is: after
    interpolation a reference and a pasted token look the same. Enforced
    rather than warned, unlike `env`, because the key is new -- no running
    deployment can be holding a literal here to be bricked by it. Raises
    SystemExit like an unset ${VAR}: boot stops, and reload_policies turns it
    into a refused reload. Names paths, never values."""
    pols = dict(raw.get("channel_policies") or {})
    pols["(default_policy)"] = raw.get("default_policy") or {}
    bad = []
    for channel, pol in pols.items():
        per_user = (pol or {}).get("user_env")
        if per_user is None:
            continue
        if not isinstance(per_user, dict):
            bad.append(f"{channel}/user_env")
            continue
        for user, entry in per_user.items():
            if not isinstance(entry, dict):
                bad.append(f"{channel}/user_env/{user}")
                continue
            for name, value in entry.items():
                if not (isinstance(value, str) and _ENV_REF.fullmatch(value.strip())):
                    bad.append(f"{channel}/user_env/{user}/{name}")
    if bad:
        raise SystemExit(
            "user_env values must be ${VAR} references, one per name, under a user "
            "id or \"*\": " + ", ".join(bad))


def _load_policies(cfg=None):
    """Load the policy source. `cfg` is the main config to fall back to when no
    policy file exists -- passed explicitly rather than read from the global,
    because reload_policies() has a freshly loaded one and the global is still
    the old one at that point. Reading the global there left a set_policy write
    to the inline (back-compat) location reporting success while the agent kept
    running on the previous capability envelope."""
    retval, _ = _load_policies_raw(cfg)
    return retval


def _load_policies_raw(cfg=None):
    """(policies, the same as written): the second is before ${VAR} expansion,
    for what may be compared or kept without holding a secret (#583)."""
    if os.path.exists(_POLICIES_PATH):
        with open(_POLICIES_PATH, "r") as f:
            raw = json.load(f)
        _check_user_env(raw)
        retval = (_interpolate(raw), raw)
        return retval
    _check_user_env(_RAW)
    src = _cfg if cfg is None else cfg
    pols = {
        "channel_policies": src.get("channel_policies", {}),
        "default_policy": src.get("default_policy", {}),
    }
    raw = {
        "channel_policies": (_RAW or {}).get("channel_policies", {}),
        "default_policy": (_RAW or {}).get("default_policy", {}),
    }
    retval = (pols, raw)
    return retval


_policies, RAW_POLICIES = _load_policies_raw()
CHANNEL_POLICIES = _policies.get("channel_policies", {})
DEFAULT_POLICY = _policies.get("default_policy", {})


# This deployment's own files (#147). A channel whose `cwd` is the directory
# shmobster runs from has them inside its tree, where the grant layer runs an
# in-tree write with no card -- so `tee`/`sed -i`/`cp` onto the policy file
# would let the agent widen its own envelope (`cwd`, `allow_*`, `env`,
# `env_passthrough`) without a human in the path. Resolved once, here, because
# both the textual guard (policy.py) and the sandbox profile (sandbox.py) need
# the same answer. Relative paths resolve against the process cwd, which is
# where they were loaded from.
SELF_FILES = tuple(dict.fromkeys(
    (os.path.realpath(_PATH), os.path.realpath(_POLICIES_PATH))
))

# Logging (#155). Empty path keeps the old behavior: log to stderr and let the
# supervisor redirect it, which is fine in a terminal and unbounded under
# launchd -- the live deployment's error log reached 185 MB of mostly reconnect
# noise, world-readable, with nothing to rotate it. With a path set, the agent
# owns its own file: 0600, in a 0700 directory, rotated by size.
_logging = _cfg.get("logging", {})
LOG_PATH = _logging.get("path", "")
LOG_MAX_BYTES = _logging.get("max_bytes", 10 * 1024 * 1024)
LOG_BACKUPS = _logging.get("backups", 5)

# How long a turn's trajectory is kept (#155). trajectory.thread() already only
# reads 14 days back, so anything older was storage nobody queries -- holding
# the request text, the tool calls and the answer of every turn since install.
TRAJECTORY_DAYS = _learning.get("trajectory_days", 14)

# Trusted users (Slack user IDs) who may change my restrictions via chat (#36).
TRUSTED_USERS = set(_cfg.get("trusted_users", []))

# Users trusted in one conversation only (#519): {channel id: [user id, ...]}.
# File-only like trusted_users, and kept out of the channel policies on
# purpose -- set_policy writes those, and trust granted from chat is the
# escalation the file-only rule exists to prevent. A channel-trusted user may
# approve and deny that conversation's cards and use its trust-gated tools;
# the deployment-wide powers (set_policy, skills, operator voice and notices)
# stay with TRUSTED_USERS.
CHANNEL_TRUSTED_USERS = {c: set(us) for c, us in _cfg.get("channel_trusted_users", {}).items()}

# Open conversations the operator has chosen to serve anyway (#524): Slack
# channel ids and gateway ids (`signal:<label>`). Absent means none -- a public
# or Slack Connect channel, or an open Signal group, is refused, and so is one
# whose privacy cannot be read. Per conversation, so opening a new channel never
# rides on an old decision; file-only like trusted_users and deliberately not a
# policy key, so neither set_policy nor the agent can add one.
ALLOW_OPEN_CHANNELS = frozenset(_cfg.get("allow_open_channels", []))

# The daily look for a newer release (#584, releases.py). `admin` is one user
# id, as trusted_users lists them: the only person told, instead of everyone in
# trusted_users. It grants nothing.
RELEASE_CHECK = _cfg.get("release_check", True)
RELEASE_REPO = _cfg.get("release_repo", "voitta-ai/shmobster")
ADMIN = _cfg.get("admin", "")
if not isinstance(RELEASE_CHECK, bool):
    raise SystemExit("config: release_check must be true or false")
if not isinstance(RELEASE_REPO, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", RELEASE_REPO):
    raise SystemExit("config: release_repo must be <owner>/<name>")
if not isinstance(ADMIN, str):
    raise SystemExit("config: admin must be one user id, a string")
# The person whose machine this is (#608): their ids, one per medium they use.
# Granting a Claude session and approving an MCP card act on this host outside
# shmobster's sandbox, so with an owner set only they may. File-only, like
# trusted_users: nothing a channel can say changes it.
_owner = _cfg.get("owner", "")
OWNER = ({_owner} if _owner else set()) if isinstance(_owner, str) else set(_owner) if isinstance(_owner, list) else None
if OWNER is None or not all(isinstance(u, str) and u for u in OWNER):
    raise SystemExit("config: owner must be a user id, or a list of one person's ids, written as in trusted_users")
# The owner is always trusted deployment-wide: listing them twice is not
# required, and leaving them out of trusted_users does not stop startup.
TRUSTED_USERS |= OWNER

# Starting a Claude Code session from a handoff (#602): host-level, so it lives
# here and not in a channel policy. `launcher` is the argv to run, with {name},
# {cwd}, {prompt} and their shell-quoted forms {name_q}, {cwd_q}, {prompt_q};
# `handoff_roots` are the directories a handoff file must be under. With no
# roots, no session can be started.
_cs = _cfg.get("claude_sessions") or {}
if not isinstance(_cs, dict):
    raise SystemExit("config: claude_sessions must be an object")
SESSION_LAUNCHER = _cs.get("launcher") or [
    "/Applications/cmux.app/Contents/Resources/bin/cmux", "new-workspace", "--name", "{name}",
    "--cwd", "{cwd}", "--command", "claude -n {name_q} {prompt_q}"]
SESSION_HANDOFF_ROOTS = _cs.get("handoff_roots") or []
if not (isinstance(SESSION_LAUNCHER, list) and SESSION_LAUNCHER
        and all(isinstance(a, str) for a in SESSION_LAUNCHER)):
    raise SystemExit("config: claude_sessions.launcher must be a non-empty list of strings")
if not (isinstance(SESSION_HANDOFF_ROOTS, list) and all(isinstance(r, str) and os.path.isabs(r)
                                                         for r in SESSION_HANDOFF_ROOTS)):
    raise SystemExit("config: claude_sessions.handoff_roots must be a list of absolute paths")


def trusted_in(channel):
    """Everyone trusted in `channel`: the deployment-wide list plus that
    conversation's own. No channel means the global list only (fail closed)."""
    retval = (TRUSTED_USERS | CHANNEL_TRUSTED_USERS.get(channel, set())) if channel else set(TRUSTED_USERS)
    return retval


def is_trusted(user_id, channel):
    """Whether `user_id` is trusted in `channel`, globally or there only."""
    retval = bool(user_id) and user_id in trusted_in(channel)
    return retval


def reload_policies():
    """Re-read the policy source into the module globals so a set_channel_policy
    write takes effect without a restart.

    Interpolation failures are converted here (#104). At boot an unset ${VAR}
    should stop startup, and _interpolate raises SystemExit to do it -- but this
    path is reachable from chat, on a Bolt worker thread, where SystemExit is a
    BaseException the ingest's `except Exception` would not catch. So a bad edit
    refuses the reload and leaves the policies that were already loaded, instead
    of half-killing a running agent."""
    global CHANNEL_POLICIES, DEFAULT_POLICY, _cfg, _policies
    with _WRITE_LOCK:
        _reload_locked()


def _reload_locked():
    global CHANNEL_POLICIES, DEFAULT_POLICY, _cfg, _policies, RAW_POLICIES
    try:
        cfg = _load()
        pols, raw = _load_policies_raw(cfg)
    except SystemExit as exc:
        raise RuntimeError(f"policy reload refused, keeping the loaded policies: {exc}") from None
    _cfg = cfg
    _policies = pols
    RAW_POLICIES = raw
    CHANNEL_POLICIES = _policies.get("channel_policies", {})
    DEFAULT_POLICY = _policies.get("default_policy", {})


def set_channel_policy(channel_id, updates):
    """Merge `updates` (non-None values) into a channel's policy and persist to
    the active policy source (the separate file if present, else the main
    config), then reload. Returns the new policy. Never touches trusted_users."""
    with _WRITE_LOCK:
        retval = _set_channel_policy_locked(channel_id, updates)
    return retval


def _set_channel_policy_locked(channel_id, updates):
    path = _POLICIES_PATH if os.path.exists(_POLICIES_PATH) else _PATH
    with open(path, "r") as f:
        data = json.load(f)
    cps = data.setdefault("channel_policies", {})
    pol = dict(cps.get(channel_id, {}))
    pol.update({k: v for k, v in updates.items() if v is not None})
    cps[channel_id] = pol
    # Check it loads BEFORE it is persisted. Since #104 the file may hold ${VAR}
    # references, so a write followed by a rejected reload leaves disk ahead of
    # memory: the agent goes on enforcing the old envelope and the next boot
    # dies on a file this agent wrote. Nothing here should be able to produce an
    # unbootable deployment from a chat message.
    try:
        _interpolate(data)
    except SystemExit as exc:
        raise RuntimeError(f"refusing to write a policy that would not load: {exc}") from None
    # Written via a temp file in the same directory and renamed, so a crash
    # mid-write cannot truncate the live policy file. os.replace is atomic.
    #
    # The temp file is created with the original's mode rather than the process
    # umask: this file holds per-channel `env` credentials and is meant to be
    # chmod 600, and a rename carries the temp file's permissions with it -- so
    # a plain open() here would quietly widen a secret-bearing file to whatever
    # the umask allows, on the first set_policy after this shipped.
    # mkstemp, not a fixed "<path>.tmp": two writers sharing one temp name
    # clobber each other's half-written file. It creates 0600, so the
    # credentials are never briefly world-readable on the way to the mode the
    # original had.
    mode = os.stat(path).st_mode & 0o777
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".policy-")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    reload_policies()
    return pol


# Tool-call loop bounds (configurable). Hard stop at MAX_TOOL_STEPS; once the
# loop has used >= WARN_TOOL_STEPS, the reply carries a "nearing the limit" note.
MAX_TOOL_STEPS = _cfg.get("max_tool_steps", 50)
WARN_TOOL_STEPS = _cfg.get("warn_tool_steps", 40)


def _positive_int(name, v):
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise SystemExit(f"config {name} must be a positive integer (got {v!r})")


_positive_int("logging.max_bytes", LOG_MAX_BYTES)
_positive_int("learning.trajectory_days", TRAJECTORY_DAYS)
if isinstance(LOG_BACKUPS, bool) or not isinstance(LOG_BACKUPS, int) or LOG_BACKUPS < 0:
    raise SystemExit(f"config logging.backups must be a non-negative integer (got {LOG_BACKUPS!r})")
_positive_int("max_tool_steps", MAX_TOOL_STEPS)
_positive_int("warn_tool_steps", WARN_TOOL_STEPS)


def _positive_usd(name, v):
    if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
        raise SystemExit(f"config {name} must be a positive number of dollars (got {v!r})")


_positive_usd("spend.model_call_reserve_usd", SPEND.get("model_call_reserve_usd"))
for _model, _rates in (IMAGES.get("prices") or {}).items():
    if not isinstance(_rates, dict):
        raise SystemExit(f"config images.prices.{_model} must be an object")
    _positive_usd(f"images.prices.{_model}.worst_case_usd", _rates.get("worst_case_usd"))
if WARN_TOOL_STEPS >= MAX_TOOL_STEPS:
    raise SystemExit(
        f"config warn_tool_steps ({WARN_TOOL_STEPS}) must be < "
        f"max_tool_steps ({MAX_TOOL_STEPS})"
    )

# Budget parking (#80): seconds to skip a vendor that reported no budget, when
# the vendor does not say when it will be back. LiteLLM cools only 429/401/408/404,
# so a 400 usage cap or a 402 no-credits is re-dialled every turn unless we park
# it ourselves. 0 disables parking (every turn pays the dead vendor again).
BUDGET_PARK_SEC = _cfg.get("budget_park_sec", 3600)
if isinstance(BUDGET_PARK_SEC, bool) or not isinstance(BUDGET_PARK_SEC, int) or BUDGET_PARK_SEC < 0:
    raise SystemExit(
        f"config budget_park_sec must be a non-negative integer (got {BUDGET_PARK_SEC!r})"
    )

# How old an approval request may be, in seconds since it was first asked, for a
# restart to ask it again on a fresh card (#589). An older one gets a line that
# says it was lost; 0 gives every one the line.
APPROVAL_REISSUE_MAX_AGE_SEC = _cfg.get("approval_reissue_max_age_sec", 86400)
if (isinstance(APPROVAL_REISSUE_MAX_AGE_SEC, bool) or not isinstance(APPROVAL_REISSUE_MAX_AGE_SEC, int)
        or APPROVAL_REISSUE_MAX_AGE_SEC < 0):
    raise SystemExit("config approval_reissue_max_age_sec must be a non-negative integer "
                     f"(got {APPROVAL_REISSUE_MAX_AGE_SEC!r})")

# Liveness watchdog (#66): seconds without a working Socket Mode connection
# before we exit nonzero so the supervisor restarts us. 0 disables it.
#
# The floor is 90s, not "a bit more than a reconnect": the SDK tears a session
# down at ping_interval * 4 (40s under slack_bolt's ping_interval of 10) and
# then needs another cycle to re-establish and pong, and the watchdog wants a
# session to survive 60s before calling it stable. Anything below that turns
# hiccups the SDK heals by itself into a restart loop. Time without a network
# does not count towards it (#676).
WATCHDOG_TIMEOUT_SEC = _cfg.get("watchdog_timeout_sec", 120)
if isinstance(WATCHDOG_TIMEOUT_SEC, bool) or not isinstance(WATCHDOG_TIMEOUT_SEC, int) or WATCHDOG_TIMEOUT_SEC < 0:
    raise SystemExit(
        "config watchdog_timeout_sec must be a non-negative integer "
        f"(got {WATCHDOG_TIMEOUT_SEC!r})"
    )
if 0 < WATCHDOG_TIMEOUT_SEC < 90:
    raise SystemExit(
        f"config watchdog_timeout_sec ({WATCHDOG_TIMEOUT_SEC}) is too low and would "
        "restart on hiccups the SDK recovers from; use 0 to disable or at least 90"
    )

# Liveness heartbeat (#66 follow-up): a thread stamps this file every few
# seconds, and the external health-check (deploy/health-check.sh) restarts the
# service when it goes stale -- catching a whole-interpreter freeze the
# in-process watchdog, being a Python thread itself, cannot. Empty uses a temp
# default; the check must read the same path.
HEARTBEAT_PATH = _agent.get("heartbeat_path", "")
