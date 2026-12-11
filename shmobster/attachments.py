"""File attachments -> model content parts (#68); Slack's fetch lives here, the
gateway's in gateway_app (#413).

Slack never puts an attachment in the message text; it arrives as
`event["files"]`, which the loop used to drop on the floor. So a mention like
"can you read this:" with an image under it reached the model as those four
words and nothing else, and the honest answer was "there is nothing attached".

Two things about Slack file URLs are worth knowing before touching this:

- They are not public. The bot token has to ride along as a bearer header, and
  fetching one needs the `files:read` scope. That token is workspace-wide, so
  it goes only to slack.com and its subdomains, and only for as long as the
  redirect chain stays there (#153).
- An unauthorized fetch does NOT fail. Slack answers **200 with the HTML
  sign-in page**, so a naive reader hands the model a login form and calls it a
  PNG. The content-type check below is what turns that into an error.
"""
import base64
import hashlib
import logging
import os
import re
import stat
import urllib.error
import urllib.parse
import urllib.request

from . import config, policy, sandbox, spine

_TIMEOUT = 20
# ponytail: one flat cap for every type; split per-mimetype only if it bites.
_MAX_BYTES = 5 * 1024 * 1024


def _is_slack(url):
    """True for a URL whose host is slack.com or a subdomain of it.

    The bearer is workspace-wide, so the question "may this URL have it" has to
    be asked of the URL rather than assumed from where it came: the download
    link arrives inside a Slack event, and an event is data."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    # https only: a workspace-wide bearer does not travel in the clear, and
    # Slack does not serve these over http anyway.
    retval = parts.scheme == "https" and (host == "slack.com" or host.endswith(".slack.com"))
    return retval


class _SlackOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """urlopen follows redirects by default and copies the request headers into
    the next hop -- including Authorization, to whatever host the redirect
    names (confirmed on this box's Python 3.14: a 302 to another host received
    the bearer). Slack normally controls these URLs, so the likelihood is low
    and the credential is workspace-wide, which is the wrong pair of odds to
    accept for free.

    Redirects within Slack still work, because a CDN hop is how a file download
    actually resolves; a redirect that leaves Slack fails instead of paying the
    token to whoever asked for it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_slack(newurl):
            raise urllib.error.HTTPError(
                newurl, code, "redirect off slack.com; not sending the bot token", headers, fp
            )
        retval = super().redirect_request(req, fp, code, msg, headers, newurl)
        return retval


_OPENER = urllib.request.build_opener(_SlackOnlyRedirect)


def _fetch(url):
    """Download one Slack-hosted file as bytes, or raise."""
    if not _is_slack(url):
        raise ValueError(f"not a slack.com url: {urllib.parse.urlsplit(url).hostname!r}")
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {config.SLACK_BOT_TOKEN}"}
    )
    with _OPENER.open(req, timeout=_TIMEOUT) as resp:
        ctype = (resp.headers.get("content-type") or "").lower()
        blob = resp.read(_MAX_BYTES + 1)
    if ctype.startswith("text/html"):
        # Slack serves the sign-in page with a 200, so this is the only signal
        # that the token was not accepted (usually: files:read not granted).
        raise ValueError("got Slack's sign-in page instead of the file (files:read granted?)")
    if len(blob) > _MAX_BYTES:
        raise ValueError(f"larger than the {_MAX_BYTES} byte cap")
    retval = blob
    return retval


# What the model is told about an attached image (#437). A bare image part left
# the model to guess, and it guessed from its own earlier "I cannot read
# images" in the thread. The wording says the image was SENT, not that the
# model can see it: some routes accept the image and silently drop it (README,
# "image dropped; confidently names a colour anyway"), and telling such a route
# it can see pixels it never got would push it to invent them. The text-only
# rung (codex_llm) is known to drop them, so it swaps each SENT wording for its
# NOT SHOWN twin.
IMAGE_SENT = " -- sent to you as an image, below]"
# The NOT SHOWN pair says why (#547). "The model answering now is
# text-only" left the cause open, and asked to explain, the agent invented one:
# that only a notice had arrived and the file had not, which was filed as a
# delivery bug. The file had arrived and been saved; a fallback that cannot read
# images was answering because the image-reading model was out of the chain.
IMAGE_NOT_SHOWN = (" -- NOT shown to you on this answer: the model that reads images is "
                   "unavailable right now, so a text-only fallback is answering. The file "
                   "itself did arrive; this is not a missing or "
                   "failed attachment. Do not describe or guess at it]")
IMAGES_SENT = ("## Attached images\nThe images attached to this message were sent to "
               "you as image input. If you can see them, describe what you see. If "
               "you cannot, say so plainly and do not guess at their content. An "
               "earlier answer in this conversation saying you could not read images "
               "was written before image attachments reached the model; it is no "
               "evidence either way, so judge from what you were given now.")
IMAGES_NOT_SHOWN = ("## Attached images\nThe images attached to this message arrived, but "
                    "they were NOT shown to "
                    "you: the model that reads images is unavailable right now, and a "
                    "text-only fallback is answering this one. Say exactly that -- you "
                    "cannot see them on this answer because the image-reading model is "
                    "unavailable, and they can be asked about again later. Do not "
                    "describe or guess at their content, and do not say they failed to "
                    "arrive or that only a notice came: neither is true.")

# How the thread history names a file an earlier message carried (#456). History
# is text, so the file is not sent again. The old label, "attachments I could not
# read", read as the agent's own admission, and the agent disowned images it had
# described correctly on the turn they arrived. The mark says only what is true:
# the file came with that message and is not attached to this turn. EARLIER_FILES
# follows the thread, as IMAGES_SENT does, so it is the last word on the subject;
# gateway_app._history adds it only when a message really carried a file, never
# because someone typed the mark.
EARLIER_FILE = "[a file was sent with this message; it is not attached to this turn: "
EARLIER_FILES = ("## Files sent earlier in this conversation\nA message above marked \"a "
                 "file was sent with this message\" carried that file. It is not attached "
                 "again now; that is all the mark means, and it says nothing about whether "
                 "you can read files like it. If a reply of yours above describes the "
                 "file, that is your reading of it from when it arrived, not an "
                 "invention: do not disown it. If no reply of yours describes it, you have "
                 "not seen it (it may not have been addressed to you, or could not be read "
                 "then); say so, and ask for it to be sent again if it matters.")

# Images that recent earlier messages carried, attached again (#568). History is
# text, so without this an image sent two messages before the question was out
# of reach: the model saw only "a file was sent with this message". The label
# on each says who sent it and how far back, so it is never read as part of the
# message being answered; this note follows the thread, like EARLIER_FILES, and
# overrides that mark for these images.
EARLIER_IMAGE = "[earlier image: {name}, {label}" + IMAGE_SENT
EARLIER_IMAGES = ("## Images from earlier messages\nImages sent in the last few messages "
                  "of this conversation are attached again below, each labelled with who "
                  "sent it and how many messages back. For these, the history's mark "
                  "\"it is not attached to this turn\" no longer holds. They are not part "
                  "of the message you are answering: use them when it asks about them or "
                  "about something they show.")
EARLIER_IMAGES_NOT_SHOWN = ("## Images from earlier messages\nImages sent in the last few "
                            "messages arrived and were saved, but are NOT shown to you on this "
                            "answer: the model that reads images is unavailable right now. "
                            "Mention this only if the message you are answering asks about "
                            "them; do not describe or guess at them.")
# Request size, not quality: every vendor caps the whole request, and these ride
# on every turn while they stay recent.
_EARLIER_MAX_BYTES = 8 * 1024 * 1024


def earlier_parts(entries, source=None):
    """Content parts for images earlier messages carried (#568), newest first
    in `entries` as (file, label). Images only, and not saved: this is a look
    at them, not a new arrival (one that addressed nobody was never saved).
    Best-effort: one that cannot be fetched or
    read, or that would pass `_EARLIER_MAX_BYTES`, is left out, since the
    history already says it was sent."""
    source = source or slack_source
    parts, used = [], 0
    for f, label in entries or ():
        got = source(f)
        if isinstance(got, str):
            continue
        name, mime, _sub, fetch = got
        if not mime.startswith("image/"):
            continue
        try:
            blob = fetch()
        except (urllib.error.URLError, ValueError, OSError) as exc:
            logging.info("could not fetch earlier image %s: %s", name, exc)
            continue
        sniffed = _sniff(blob)
        if sniffed is None or len(blob) > _MAX_BYTES or used + len(blob) > _EARLIER_MAX_BYTES:
            continue
        used += len(blob)
        parts.append({"type": "text", "text": EARLIER_IMAGE.format(name=name, label=label)})
        parts.append(_part(name, sniffed, blob))
    return parts


# Files earlier mentions in the thread carried, saved for this turn (#580).
_EARLIER_SAVE_MAX = 10


def _saved_size(cwd, sub, name):
    """The size of <cwd>/.attachments/<sub>/<name> if it is already a regular
    file there, else None. No symlink is followed, as in _save: the channel
    can write its own cwd."""
    fds = []
    try:
        fds.append(os.open(cwd, os.O_RDONLY | os.O_DIRECTORY))
        for d in (SAVE_DIR, sub):
            fds.append(os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fds[-1]))
        st = os.stat(name, dir_fd=fds[-1], follow_symlinks=False)
        retval = st.st_size if stat.S_ISREG(st.st_mode) else None
    except OSError:
        retval = None
    finally:
        for fd in fds:
            os.close(fd)
    return retval


def earlier_saved(entries, save_under, no_save=None, source=None):
    """Text parts giving the saved path of each file in `entries` (newest first,
    as (file, label)): files that earlier mentions of the agent in this thread
    carried (#580). Without this a file that arrived while its type was refused,
    or on a mention whose turn failed, could only be reached by uploading it
    again: a new mention carries no file, and the agent cannot download one.

    Saved, never shown: the same type and size caps and the same save as
    to_parts, but no content part (images have their own lookback, #568). A
    file already saved is not fetched again. Best-effort: one that cannot be
    fetched or saved is left out, since the history already says it was sent."""
    source = source or slack_source
    if no_save or not save_under:
        return []
    parts = []
    for f, label in list(entries or ())[:_EARLIER_SAVE_MAX]:
        got = source(f)
        if isinstance(got, str):
            continue
        name, mime, sub, fetch = got
        if not (mime.startswith(("image/", "text/")) or _saved_only(mime)):
            continue
        safe = _safe_name(name)
        rel = os.path.join(SAVE_DIR, sub, safe)
        size = _saved_size(save_under, sub, safe)
        if size is None:
            try:
                blob = fetch()
                if len(blob) > _MAX_BYTES:
                    continue
                rel = _save(save_under, sub, safe, blob)
            except (urllib.error.URLError, ValueError, OSError) as exc:
                logging.info("could not save earlier file %s: %s", name, exc)
                continue
            size = len(blob)
        parts.append({"type": "text", "text": (
            f"[earlier file {name} ({mime or 'unknown type'}), {label}: saved "
            f"byte-identical at {rel}, relative to the working directory ({size} "
            f"bytes). It is not attached to the message you are answering and is not "
            f"shown to you. Work from that path when the message asks about it; copy "
            f"it before editing.]")})
    return parts


def _sniff(blob):
    """The image type the bytes say, or None for none the model vendors take.
    The declared type is whatever the sender's client or the ingest labelled
    it, and a vendor that reads the bytes refuses a mismatch with a 400 that
    fails the whole turn -- a JPEG screenshot labelled image/png did."""
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        retval = "image/png"
    elif blob.startswith(b"\xff\xd8\xff"):
        retval = "image/jpeg"
    elif blob[:6] in (b"GIF87a", b"GIF89a"):
        retval = "image/gif"
    elif blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        retval = "image/webp"
    else:
        retval = None
    return retval


def _part(name, mime, blob):
    """One downloaded file as an OpenAI-style content part. LiteLLM translates
    `image_url` into each vendor's own image block, so a data: URI is the one
    shape that works across the waterfall."""
    if mime.startswith("image/"):
        b64 = base64.b64encode(blob).decode()
        retval = {
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{b64}"},
        }
    else:
        body = blob.decode("utf-8", "replace")
        retval = {"type": "text", "text": f"[attached file: {name}]\n{body}"}
    return retval


# Under the channel cwd (#372). The directory ignores itself (a `*` .gitignore
# inside it), so a `git add -A` in a checkout never commits a client's file,
# and the repo's own .gitignore is never touched.
SAVE_DIR = ".attachments"
_ID_OK = re.compile(r"^[A-Za-z0-9]{1,64}$")
_NAME_BAD = re.compile(r"[^A-Za-z0-9._ -]")
_NAME_MAX = 200


def _safe_name(name):
    """The Slack filename as one plain path component. The name is data from
    the event, so `../x`, `a/b` and a leading dot all come out as an ordinary
    file inside the attachment's own directory. A long name keeps its
    extension, so `cp`ing the file somewhere still yields a `.csv`."""
    base = _NAME_BAD.sub("_", name).lstrip(". ").rstrip(". ")
    if len(base) > _NAME_MAX:
        stem, ext = os.path.splitext(base)
        ext = ext if len(ext) <= 16 else ""
        base = stem[:_NAME_MAX - len(ext)].rstrip(". ") + ext
    retval = base or "file"
    return retval


def _dir_id(f, url):
    """The per-file directory: Slack's file id, or a hash of the url when the
    event carries no usable id."""
    fid = str(f.get("id") or "")
    retval = fid if _ID_OK.match(fid) else "u" + hashlib.sha256(url.encode()).hexdigest()[:16]
    return retval


def _open_dir(name, dir_fd):
    """Open (creating if needed) one directory under dir_fd without following
    a symlink. The channel can write its own cwd, so `.attachments` could be a
    link it planted; this process is not sandboxed, and following one would
    write wherever it pointed."""
    try:
        os.mkdir(name, 0o700, dir_fd=dir_fd)
    except FileExistsError:
        pass
    retval = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    return retval


def _save(cwd, sub, name, blob):
    """Write blob to <cwd>/.attachments/<sub>/<name>, byte-identical, and
    return the absolute path. A repeat save of the same file id rewrites the
    file atomically, so the path always holds Slack's bytes; an edit belongs
    on a copy."""
    fds = []
    try:
        fds.append(os.open(cwd, os.O_RDONLY | os.O_DIRECTORY))
        fds.append(_open_dir(SAVE_DIR, fds[-1]))
        try:
            gi = os.open(".gitignore", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=fds[-1])
            with os.fdopen(gi, "w") as fh:
                fh.write("*\n")
        except FileExistsError:
            pass
        fds.append(_open_dir(sub, fds[-1]))
        # A random suffix, retried on a clash: two turns saving the same file id
        # at once, or a temp left by a killed process, must not block a save.
        for _ in range(8):
            tmp = f".{name}.{os.urandom(6).hex()}.tmp"
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=fds[-1])
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError("no free temp file name")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(blob)
            os.replace(tmp, name, src_dir_fd=fds[-1], dst_dir_fd=fds[-1])
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=fds[-1])
            except OSError:
                pass
            raise
    finally:
        for fd in fds:
            os.close(fd)
    retval = os.path.join(SAVE_DIR, sub, name)
    return retval


def save_root(channel):
    """(cwd, None) where this conversation's attachments may be saved, or
    (None, reason) when they may not.

    Only a conversation whose policy (directly, or through its `link`) sets a
    `cwd` of its own gets one: every other DM and channel shares
    default_policy's or exec.cwd's,
    so one person's file would be readable from another's turn. And never
    inside this deployment's own code, runtime files or standing prompt --
    `exec.cwd` defaults to ".", which is the live checkout -- by the same
    lists the sandbox write-denies (#147, #174, self_roots)."""
    shared = (None, "this conversation has no working directory of its own, so it may "
                    "be shared with others")
    try:
        # Its own `cwd`, not just an entry: a routing-only entry (mirror, link to
        # one), an empty one or one without `cwd` resolves to the shared default.
        resolved = policy.resolve(channel)
        cwd = policy.cwd_for(resolved)
        real = os.path.realpath(cwd)
        common = {os.path.realpath(policy.cwd_for(config.DEFAULT_POLICY)),
                  os.path.realpath(os.path.expanduser(os.path.expandvars(config.EXEC_CWD)))}
    except Exception:  # noqa: BLE001 -- fail closed: no save, said as a note
        logging.exception("attachments: could not resolve this conversation's working directory")
        return shared
    if not resolved.get("cwd") or real in common:
        return shared
    try:
        # Inside a self root (the checkout, venv, runtime files), or AT the
        # directory holding a config, policy or spine file. Only "at" for the
        # latter: a config file can sit in $HOME, and "under $HOME" would refuse
        # every channel on the host.
        inside = (any(sandbox._under(real, os.path.realpath(r)) for r in sandbox.self_roots())
                  or real in {os.path.dirname(os.path.realpath(p))
                              for p in tuple(config.SELF_FILES) + tuple(spine.files())})
    except Exception:  # noqa: BLE001 -- fail closed: no save, said as a note
        logging.exception("attachments: could not work out shmobster's own roots")
        inside = True
    if inside:
        retval = (None, "this channel's working directory is inside shmobster's own files")
        return retval
    retval = (cwd, None)
    return retval


# Types saved to disk but never shown to the model: documents and media people
# send to be committed or converted (an .xlsx to add to a repo). An allowlist,
# not "anything": an executable, an archive or an unlabelled octet-stream has no
# business landing in a checkout because someone attached it.
_SAVED_PREFIXES = ("video/", "audio/", "application/vnd.openxmlformats-officedocument.",
                   "application/vnd.ms-", "application/vnd.oasis.opendocument.")
_SAVED_TYPES = frozenset((
    "application/pdf", "application/msword", "application/rtf",
    "application/json", "application/xml", "application/yaml", "application/x-yaml",
    "application/csv"))


def _saved_only(mime):
    """Whether `mime` (lowercase, parameters allowed) is a type to save but not show."""
    base = mime.split(";")[0].strip()
    retval = base in _SAVED_TYPES or base.startswith(_SAVED_PREFIXES)
    return retval


def _unsaved(name, why):
    """The model's line for a file it can read but has no saved copy of. Its
    own wording, not the could-not-read list: the content did arrive."""
    retval = {"type": "text", "text": (
        f"[attached file {name} was NOT saved to disk: {why}. There is no copy "
        f"to work from; do not retype it.]")}
    return retval


def slack_source(f):
    """What to_parts needs to know about one Slack file: (name, mime, the
    per-file directory, a zero-argument fetch), or a str saying why it cannot
    be fetched. The fetch is Slack-only (_fetch)."""
    name = f.get("name") or "file"
    url = f.get("url_private_download") or f.get("url_private")
    if not url:
        retval = f"{name}: no download url in the event"
        return retval
    retval = (name, (f.get("mimetype") or "").lower(), _dir_id(f, url), lambda: _fetch(url))
    return retval


def to_parts(files, save_under=None, no_save=None, source=slack_source):
    """Turn one message's `files` into (content_parts, notes).

    `notes` is every attachment we could not read and why -- surfaced to the
    user rather than swallowed, because silence here is exactly the bug that
    made #68 look like the model ignoring the question.

    With `save_under` (the channel cwd), each file that passed the caps is
    also written to disk byte-identical and the model is told its path (#372):
    a model that only sees the text has no way to put the bytes in a file but
    to retype them, which silently dropped rows. A save that fails, or
    `no_save` (the reason this conversation gets none, from save_root), is said
    to the model per file, never dropped (#68).

    `source` turns one entry of `files` into its name, type, directory and
    fetch (slack_source's contract). It is the only transport-specific part:
    the type and size caps, the content part and the save are the same for
    every ingest (#413).
    """
    parts = []
    notes = []
    for f in files or []:
        got = source(f)
        if isinstance(got, str):
            notes.append(got)
            continue
        name, mime, sub, fetch = got
        shown = mime.startswith("image/") or mime.startswith("text/")
        if not shown and not _saved_only(mime):
            notes.append(f"{name}: unsupported type {mime or 'unknown'}")
            continue
        if not shown and (no_save or not save_under):
            # Not shown, and no place to save it: nothing to fetch it for.
            notes.append(f"{name} ({mime}) is only saved, never shown, and it could "
                         f"not be saved: {no_save or 'no working directory'}")
            continue
        try:
            blob = fetch()
        except (urllib.error.URLError, ValueError, OSError) as exc:
            logging.warning("could not fetch attachment %s: %s", name, exc)
            notes.append(f"{name}: {exc}")
            continue
        if len(blob) > _MAX_BYTES:
            notes.append(f"{name}: larger than the {_MAX_BYTES} byte cap")
            continue
        if mime.startswith("image/"):
            # The bytes decide the type, not the label. One the vendors cannot
            # read is not shown, but is still saved below for the shell.
            sniffed = _sniff(blob)
            if sniffed is not None and sniffed != mime:
                logging.info("attachment %s is labelled %s but is %s", name, mime, sniffed)
            if sniffed is None:
                notes.append(f"{name}: labelled {mime}, but not an image format I can view")
            else:
                parts.append({"type": "text", "text": f"[attached image: {name}{IMAGE_SENT}"})
                parts.append(_part(name, sniffed, blob))
        elif shown:
            parts.append(_part(name, mime, blob))
        else:
            # A type the model cannot read (a spreadsheet, a PDF): saved only,
            # so the agent can commit or convert it without seeing its bytes.
            parts.append({"type": "text", "text": (
                f"[attached file {name} ({mime or 'unknown type'}) is not shown to you: "
                f"its contents are neither text nor an image. It did arrive; the next "
                f"line says where it is saved. Do not guess at what it holds.]")})
        if no_save:
            parts.append(_unsaved(name, no_save))
        elif save_under:
            try:
                path = _save(save_under, sub, _safe_name(name), blob)
            except OSError as exc:
                logging.warning("could not save attachment %s: %s", name, exc)
                parts.append(_unsaved(name, exc.strerror or str(exc)))
                continue
            parts.append({"type": "text", "text": (
                f"[attached file {name} is saved byte-identical at {path}, relative "
                f"to the working directory ({len(blob)} bytes, sha256 "
                f"{hashlib.sha256(blob).hexdigest()}). Work from that path; copy it "
                f"before editing.]")})
    retval = (parts, notes)
    return retval
