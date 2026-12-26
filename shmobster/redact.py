"""Redact credentials before output leaves this process (#72).

Same bug class that bit voitta-yolt (#84, #91): anything that returns command
output verbatim hoards every credential that rides through it. shmobster hands
`run_shell` output straight to a Slack channel, and `cat`, `env` and `printenv`
are read-only -- they clear the YOLT gate and run with no approval.

**One source of truth.** The shape detection is voitta-yolt's `secret_redact`
(v1.0.0+), imported from the same tree as the classifier this instance already
uses, rather than a second pattern list that drifts from it. Its markers name
the shape (`[REDACTED:github-token]`), so a redacted record stays diagnosable.

On top of that, one thing YOLT cannot know: **the secrets this process holds**.
Every Slack token, waterfall api_key, the gateway token, the image API key and
every per-channel policy `env` value is redacted by value, as it is and as JSON
text holds it, so a credential in a format nobody anticipated is still caught
when it is one of ours.

**Fails loudly, never open.** If `secret_redact` cannot be imported, `scrub()`
raises rather than returning text unredacted -- an unredacted channel post is
worse than a failed tool call. `require()` surfaces that at boot instead of on
the first credential.

Redaction happens at collection (the tool result), not only at render, so every
downstream copy -- model context, vendor-side logs, the Slack message -- inherits
it."""
import functools
import importlib.util
import logging
import os
import re

from . import config

_MARK = "[REDACTED:shmobster-config]"
_MIN_VALUE_LEN = 8

# A run of backslashes in JSON text, however many times that text was put into
# other JSON: each time, one becomes two, or \u005c. A run is read only from its
# first backslash: from each one in it, the search would take quadratic time.
_BACKSLASHES = r"\\(?<!\\\\)(?<!\\u005[cC]\\)(?:\\|u005[cC])*"
_SHORT_ESCAPES = {"\b": "|b", "\f": "|f", "\n": "|n", "\r": "|r", "\t": "|t"}

# How far past its limit clip() reads.
_CLIP_MARGIN = 65536

_REDACTOR = None


def _load():
    """Import voitta-yolt's secret_redact from the configured classifier's dir.

    shmobster already points at that tree for the exec gate (exec.yolt_classifier),
    so this needs no second config knob and cannot drift to a different checkout."""
    global _REDACTOR
    if _REDACTOR is not None:
        return _REDACTOR
    classifier = config.YOLT_CLASSIFIER
    if not classifier:
        raise RuntimeError(
            "redaction unavailable: exec.yolt_classifier is not configured, so "
            "voitta-yolt's secret_redact cannot be located"
        )
    path = os.path.join(os.path.dirname(classifier), "secret_redact.py")
    if not os.path.exists(path):
        raise RuntimeError(
            f"redaction unavailable: {path} not found -- voitta-yolt must be "
            "v1.0.0 or newer (secret_redact landed in #84)"
        )
    spec = importlib.util.spec_from_file_location("yolt_secret_redact", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "redact"):
        raise RuntimeError(f"redaction unavailable: {path} has no redact()")
    _REDACTOR = module
    return _REDACTOR


def require():
    """Fail at boot, not at the first credential, if redaction is unavailable."""
    retval = _load() is not None
    return retval


def known_values():
    """Secrets this process holds, longest first -- so a value containing a
    shorter one is masked whole instead of leaving a tail behind."""
    values = [config.SLACK_BOT_TOKEN, config.SLACK_APP_TOKEN, config.GATEWAY_TOKEN,
              config.IMAGES.get("api_key")]
    for vendor in config.WATERFALL:
        values.append(vendor.get("api_key") or "")
    for policy in list(config.CHANNEL_POLICIES.values()) + [config.DEFAULT_POLICY]:
        for value in (policy.get("env") or {}).values():
            values.append(value)
        # Every user's credentials (#338), not only the asker's: a command
        # run for one user can still print a token someone else's turn holds.
        for entry in (policy.get("user_env") or {}).values():
            values.extend((entry or {}).values())
        # MCP servers carry their credentials in per-server request headers
        # (#299), a second place a secret lives besides `env` -- scrub those too.
        for server in (policy.get("mcp") or {}).values():
            for name, value in (server.get("headers") or {}).items():
                values.append(value)
                # "Bearer <token>": a server's error may quote the token alone.
                if name.lower() == "authorization" and isinstance(value, str):
                    values.append(value.partition(" ")[2].strip())
    values = {v for v in values if isinstance(v, str) and len(v) >= _MIN_VALUE_LEN}
    retval = sorted(values, key=len, reverse=True)
    return retval


def _spellings(value):
    """A pattern for `value` as it is and as JSON text holds it. JSON writers
    differ: `/` is `\\/` from PHP and from macOS's plutil, `&` is `\\u0026` from
    Go, and any character may be a \\uXXXX. Where that text is itself a string in
    other JSON, its backslashes are escaped again, so a run counts as one."""
    parts = []
    for slashes, char in re.findall(rf"((?:{_BACKSLASHES})?)([^\\]?)", value):
        if char:
            plain = re.escape(char)
            units = re.findall("....", char.encode("utf-16-be", "surrogatepass").hex())
            coded = _BACKSLASHES.join(f"u(?i:{unit})" for unit in units)
            escaped = f"{_BACKSLASHES}(?:{plain}|{coded}{_SHORT_ESCAPES.get(char, '')})"
            parts.append(escaped if slashes else f"(?:{plain}|{escaped})")
        elif slashes:
            parts.append(_BACKSLASHES)
    retval = "".join(parts)
    return retval


@functools.lru_cache(maxsize=1)
def _known(values):
    """The pattern for all of `values`. Cached: every log line is scrubbed."""
    retval = re.compile("|".join(map(_spellings, values)) or "(?!)")
    return retval


def in_bytes(blob):
    """Whether a file's bytes hold one of the known values, however spelled."""
    values = known_values()
    pattern = _known(tuple(values)).pattern.encode("utf-8", "surrogateescape")
    retval = (any(v.encode("utf-8", "surrogateescape") in blob for v in values)
              or re.search(pattern, blob) is not None)
    return retval


def scrub(text):
    """Return `text` with credentials replaced. Non-strings pass through, so a
    caller can wrap a tool result without type-checking it first."""
    if not isinstance(text, str) or not text:
        retval = text
        return retval
    out = text
    values = known_values()
    if "\\" in out:      # a value that JSON spells differently has one
        out = _known(tuple(values)).sub(_MARK, out)
    for value in values:
        if value in out:
            out = out.replace(value, _MARK)
    retval = _load().redact(out)
    return retval


def clip(text, limit):
    """(the first `limit` characters of `text`, scrubbed, whether any were left
    out). Scrubbed before the cut: half a credential matches nothing, so a cut
    through one would let that half out. Only the start of a long text is read,
    which is such a cut too, so a shorter start is read as well: what both give
    is not from the end of either."""
    head = text[:limit + _CLIP_MARGIN]
    out = scrub(head)
    cut = len(head) < len(text)
    if cut:
        out = os.path.commonprefix([out, scrub(head[:-_CLIP_MARGIN // 2])])
    retval = out[:limit], cut or len(out) > limit
    return retval


class _RedactingFormatter(logging.Formatter):
    """Scrub a log record after it is fully rendered.

    A `logging.Filter` on `record.msg` is not enough: the traceback from
    `logger.exception(...)` is appended by the *formatter*, from `exc_info`, so a
    credential inside an exception message or its frames bypasses any filter that
    only sees the format string. Formatting is the last point where the whole
    line exists as one string, so that is where the scrub belongs."""

    def __init__(self, inner):
        super().__init__()
        self._inner = inner

    def format(self, record):
        retval = scrub(self._inner.format(record))
        return retval


def install_logging():
    """Wrap every root handler's formatter so nothing reaches a log file
    unscrubbed -- including third-party loggers (#72).

    Call after logging is configured. Idempotent: a handler already wrapped is
    left alone, so a second call cannot double-wrap."""
    root = logging.getLogger()
    wrapped = 0
    for handler in root.handlers:
        if isinstance(handler.formatter, _RedactingFormatter):
            continue
        handler.setFormatter(_RedactingFormatter(handler.formatter or logging.Formatter()))
        wrapped += 1
    retval = wrapped
    return retval
