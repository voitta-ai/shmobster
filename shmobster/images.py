"""Drawing panels and assembling lettered strips for a gateway conversation (#486).

`run_shell` cannot do this. One image-model call takes minutes and commands are
killed at `exec.timeout_sec`; every `python3` parks for a card by design; and
the API key would have to sit in the channel's `env`, where any command reads
it. So both steps are tools that run in this process, like `send_image`
(#450): the key stays here, the files stay in the conversation's own tree, and
the result goes out through `send_image`, which re-checks it on the way.

Who and how much is the channel policy's `images` key and `trusted_users`:

    "images": {"model": "gpt-image-2", "quality": "high", "max_per_day": 20}

No key, no tools. Only a trusted user's request draws, because every call
costs money, and the day's count is reserved before any request leaves, so a
cap is never overshot by a batch.

Lettering is drawn here, not by the model: model lettering drifts, and a
caption is a string the agent already has exactly.
"""
import base64
import datetime
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import admin_tools, attachments, config, cost, redact, sandbox, spend, spine, state

_API = (config.IMAGES.get("api_base") or "https://api.openai.com/v1").rstrip("/")
_TIMEOUT = 600            # one image call; the model can take minutes
_TRIES = 2                # only a 5xx, a confirmed refusal, is tried once more
_PARALLEL = 4
_MAX_STRIP_PANELS = 12
_MAX_CANVAS = 24_000_000  # strip pixels: about 70 MB of RGB, bounded before anything is decoded
_COMPOSE_LOCK = threading.Lock()  # one strip in memory at a time
_MAX_PANELS = 8           # per draw_panel call
_SIZES = ("1024x1024", "1536x1024", "1024x1536", "auto")
_FONT = "/System/Library/Fonts/Supplemental/Georgia.ttf"
_FIT = 4 * 1024 * 1024    # composed strips are scaled to stay under send_image's cap
_STATE_KEY = "image_counts"
_INK, _PAPER = (20, 20, 20), (250, 246, 236)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)  # the key goes to the configured host only


def settings(pol):
    """The channel's `images` policy, or None when it has none (or the
    deployment has no key): no settings, no tools."""
    own = pol.get("images") if isinstance(pol, dict) else None
    retval = own if isinstance(own, dict) and config.IMAGES.get("api_key") else None
    return retval


def _pillow():
    try:
        from PIL import Image  # noqa: F401
        retval = True
    except ImportError:
        retval = False
    return retval


DRAW_PANEL = {
    "type": "function",
    "function": {
        "name": "draw_panel",
        "description": (
            "Draw one or more images with the image model and save them as PNGs in your "
            "working directory (tmp/ by default). Each panel is a prompt plus optional "
            "reference images (likenesses, a previous panel) from your working directory; "
            "several panels are drawn in parallel and each can take a few minutes. This "
            "tool costs money per image, so only a trusted user's request may call it, up "
            "to the channel's daily cap. That limit is on this tool only: writing SVG or "
            "other text, or asking another agent to render something, is not this tool "
            "and is not limited. When you redraw a panel that shows several characters, "
            "pass every one of their cards as references, not only the one you are "
            "changing, or the others' faces drift. Check each result with view_image "
            "before you send it. Do not ask the model to letter dialogue -- put it in with "
            "compose_strip. Returns the saved paths, or why not."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "panels": {
                    "type": "array", "maxItems": _MAX_PANELS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "prompt": {"type": "string"},
                            "refs": {"type": "array", "items": {"type": "string"},
                                     "description": "Reference image paths in your working directory."},
                            "out": {"type": "string",
                                    "description": "Where to save it, e.g. tmp/p1.png."},
                        },
                        "required": ["prompt", "out"],
                    },
                },
                "size": {"type": "string", "enum": list(_SIZES),
                         "description": "Default 1536x1024 (landscape)."},
            },
            "required": ["panels"],
        },
    },
}

COMPOSE_STRIP = {
    "type": "function",
    "function": {
        "name": "compose_strip",
        "description": (
            "Lay out panel images as a strip and letter it: speech balloons with tails, "
            "thought balloons and caption boxes, drawn in code so the text is exact. "
            "Rows are left to right, top to bottom; panels in a row share its height. "
            "Positions are fractions of the panel (0..1 from its top-left). The strip is "
            "scaled down if needed to fit send_image's cap. Send it with send_image."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}},
                         "description": "Panel image paths, one list per row."},
                "lettering": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "panel": {"type": "integer", "description": "1-based, in reading order."},
                            "text": {"type": "string"},
                            "kind": {"type": "string", "enum": ["speech", "thought", "caption"]},
                            "x": {"type": "number"}, "y": {"type": "number"},
                            "tail_x": {"type": "number"}, "tail_y": {"type": "number"},
                        },
                        "required": ["panel", "text", "x", "y"],
                    },
                    "description": "Balloon centre at (x, y); a speech or thought tail points at "
                                   "(tail_x, tail_y), the speaker's mouth or head.",
                },
                "width": {"type": "integer", "description": "Strip width in pixels, default 1536."},
                "out": {"type": "string", "description": "Where to save it, default tmp/strip.png."},
            },
            "required": ["rows"],
        },
    },
}


def tools(pol):
    if settings(pol) is None:
        return []
    retval = [DRAW_PANEL] + ([COMPOSE_STRIP] if _pillow() else [])
    return retval


def location_line(pol):
    if settings(pol) is None:
        return ""
    retval = (" You can draw images with draw_panel and letter them into a strip with "
              "compose_strip, then send it with send_image. draw_panel spends money, so "
              "only a trusted user's request may call it, with a daily cap; nothing else "
              "picture-shaped (compose_strip, SVG text, a request to another agent) is "
              "limited by that.")
    return retval


# ------------------------------------------------------------------ paths

def _out_path(root, pol, path, default):
    """(realpath to write, None) for an output inside this conversation's own
    tree, or (None, why). The file is written by this process, not the
    sandbox, so this is the whole containment: realpath of the parent, inside
    the tree, outside shmobster's own files and `exclude`, and a .png name."""
    raw = os.path.expanduser(str(path or "").strip()) or default
    full = raw if os.path.isabs(raw) else os.path.join(root, raw)
    name = os.path.basename(full)
    if not name.lower().endswith(".png") or name.startswith("."):
        return None, f"{raw}: the output must be a .png file name"
    parent = os.path.realpath(os.path.dirname(full))
    tree = next((t for t in (root, root + ".worktrees") if parent == t or sandbox._under(parent, t)), None)
    if tree is None:
        return None, f"{raw}: outside this conversation's working directory (after resolving links)"
    banned = [sandbox._real(p, root) for p in (pol.get("exclude") or [])] + sandbox.self_roots()
    target = os.path.join(parent, name)
    if any(sandbox._under(target, b) or target == b for b in banned) or target in {
            os.path.realpath(p) for p in tuple(config.SELF_FILES) + tuple(spine.files())}:
        return None, f"{raw}: off-limits in this conversation"
    retval = ((tree, os.path.relpath(target, tree)), None)
    return retval


def _write(where, blob):
    """Write `rel` under `tree` walking from the tree's own fd, no component
    followed if it is a link, missing directories made on the way. The path was
    checked minutes earlier (a draw is slow); a directory swapped for a link
    since then fails here (ELOOP/ENOTDIR) instead of leading this unsandboxed
    write out of the tree."""
    tree, rel = where
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    *dirs, leaf = rel.split(os.sep)
    fd = os.open(tree, flags)
    try:
        for name in dirs:
            try:
                os.mkdir(name, 0o755, dir_fd=fd)
            except FileExistsError:
                pass
            nxt = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
        # A fresh name, then a rename over the leaf: a failed write leaves the
        # old image whole, two writers to one path each publish a complete
        # file, and a link at the leaf is replaced, never followed.
        tmp = f".{leaf}.{os.getpid()}.{threading.get_ident()}.tmp"
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd)
        try:
            with os.fdopen(out, "wb") as fh:
                fh.write(blob)
            os.rename(tmp, leaf, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=fd)
            except OSError:
                pass
            raise
    finally:
        os.close(fd)


def _shown(where, root):
    tree, rel = where
    retval = os.path.relpath(os.path.join(tree, rel), root)
    return retval


# ------------------------------------------------------------------ the cap

def _today():
    return datetime.date.today().isoformat()


def _reserve(channel, n, cap):
    """Take n from today's allowance, or return how many are left when that
    would pass the cap. (granted, left)."""
    got = {}

    def take(counts):
        counts = dict(counts or {})
        mine = counts.get(channel) or {}
        used = mine.get("n", 0) if mine.get("date") == _today() else 0
        got["left"] = cap - used
        if used + n <= cap:
            counts[channel] = {"date": _today(), "n": used + n}
        return counts

    _, ok = state.update(_STATE_KEY, take, {})
    retval = (ok and got.get("left", 0) >= n, got.get("left", 0))
    return retval


def _refund(channel, n):
    def give(counts):
        counts = dict(counts or {})
        mine = counts.get(channel) or {}
        if mine.get("date") == _today():
            counts[channel] = {"date": _today(), "n": max(0, mine.get("n", 0) - n)}
        return counts

    state.update(_STATE_KEY, give, {})


# ------------------------------------------------------------------ drawing

def _multipart(fields, files):
    b = "----shmobster-images"
    parts = [f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
             for k, v in fields.items()]
    parts += [f'--{b}\r\nContent-Disposition: form-data; name="image[]"; filename="ref{i}.png"\r\n'
              f"Content-Type: image/png\r\n\r\n".encode() + blob + b"\r\n" for i, blob in enumerate(files)]
    retval = (b"".join(parts) + f"--{b}--\r\n".encode(), f"multipart/form-data; boundary={b}")
    return retval


def _call(prompt, refs, size, model, quality):
    """One image: (png bytes, usage, None, False), or (None, None, why, maybe)
    where `maybe` says the request may have been carried out and billed --
    a timeout, a reset, a garbled answer. Only a refusal the API answered with
    is certain not to have drawn, so only that is retried (a 5xx) or refunded."""
    fields = {"model": model, "prompt": prompt, "size": size, "quality": quality, "n": "1"}
    if refs:
        body, ctype = _multipart(fields, refs)
        url = _API + "/images/edits"
    else:
        body, ctype = json.dumps({**fields, "n": 1}).encode(), "application/json"
        url = _API + "/images/generations"
    headers = {"Authorization": f"Bearer {config.IMAGES['api_key']}", "Content-Type": ctype}
    why = "no attempt was made"
    for attempt in range(_TRIES):
        try:
            req = urllib.request.Request(url, data=body, method="POST", headers=headers)
            with _OPENER.open(req, timeout=_TIMEOUT) as resp:
                data = json.loads(resp.read())
            png = base64.b64decode(data["data"][0]["b64_json"])
            return png, data.get("usage"), None, False
        except urllib.error.HTTPError as exc:
            try:
                err = (json.loads(exc.read() or b"{}").get("error") or {}).get("message") or ""
            except ValueError:
                err = ""
            why = f"the image API refused it ({exc.code}){': ' + redact.clip(err, 300)[0] if err else ''}"
            if exc.code < 500:
                break
        except Exception as exc:  # noqa: BLE001 -- timeouts, resets, a malformed answer
            # Not retried: a second POST could draw, and bill, a second image.
            return None, None, f"the image call failed ({type(exc).__name__})", True
        if attempt + 1 < _TRIES:
            time.sleep(5)
    return None, None, why, False


def _draw_panel(channel, pol, user_id, args, read_image, image_root):
    """The draw_panel tool's body: a status line per panel.

    `read_image(channel, path)` is send_image's reader (contained, re-encoded,
    metadata-free PNG), so a reference obeys the same rule as an outgoing image."""
    conf = settings(pol)
    if conf is None:
        return "could not draw: images are not enabled in this conversation"
    if not admin_tools.is_trusted(user_id, channel):
        return ("could not draw: draw_panel costs money per image, so only a trusted "
                "user's request may call it; ask one of them. This limits draw_panel only.")
    root, why = image_root(channel)
    if root is None:
        return f"could not draw: {why}"
    panels = args.get("panels") if isinstance(args.get("panels"), list) else []
    if not panels:
        return "could not draw: no panels given"
    if len(panels) > _MAX_PANELS:
        return f"could not draw: at most {_MAX_PANELS} panels per call"
    size = str(args.get("size") or "1536x1024")
    if size not in _SIZES:
        return f"could not draw: size must be one of {', '.join(_SIZES)}"
    jobs, lines = [], []
    for i, p in enumerate(panels, 1):
        p = p if isinstance(p, dict) else {}
        prompt = str(p.get("prompt") or "").strip()
        target, why = _out_path(root, pol, p.get("out"), f"tmp/panel{i}.png")
        if not prompt or target is None:
            lines.append(f"panel {i}: not drawn: {why or 'no prompt'}")
            continue
        refs, bad = [], None
        for r in p.get("refs") or []:
            img, why = read_image(channel, str(r))
            if img is None:
                bad = f"reference {r}: {why}"
                break
            refs.append(img[0])
        if bad:
            lines.append(f"panel {i}: not drawn: {bad}")
            continue
        jobs.append((i, prompt, refs, target))
    if not jobs:
        return "\n".join(lines)
    model = str(conf.get("model") or "gpt-image-2")
    quality = str(conf.get("quality") or "high")
    # The dollar cap (#496), beside the count and independent of it: each image
    # reserves its model's worst case before any request leaves.
    usd_cap = spend.cap(pol)
    worst = ((config.IMAGES.get("prices") or {}).get(model) or {}).get("worst_case_usd")
    if usd_cap is not None and not worst:
        return (f"could not draw: this conversation has a daily spending cap, and {model} has no "
                f"images.prices worst_case_usd to reserve against it; an operator has to set it")
    cap = int(conf.get("max_per_day") or 0)
    ok, left = _reserve(channel, len(jobs), cap)
    if not ok:
        return (f"could not draw: the channel's daily cap is {cap} images and {max(left, 0)} "
                f"remain today, short of the {len(jobs)} asked for")
    held = []
    if usd_cap is not None:
        for _ in jobs:
            token = spend.reserve(channel, float(worst), usd_cap)
            if token is None:
                for t in held:
                    spend.settle(t, 0.0)
                _refund(channel, len(jobs))
                return (f"could not draw: this conversation's daily spending cap is "
                        f"${usd_cap:.2f}, and {len(jobs)} image(s) at up to ${float(worst):.2f} "
                        f"each would pass it; ${spend.spent(channel):.2f} is spent or reserved today")
            held.append(token)

    def one(job):
        i, prompt, refs, target = job
        started = time.monotonic()
        png, usage, why, maybe = _call(prompt, refs, size, model, quality)
        took = time.monotonic() - started
        logging.info("images: panel %d in %s took %.0fs: %s", i, channel, took, "drawn" if png else why)
        return i, target, png, usage, why, maybe

    with ThreadPoolExecutor(max_workers=_PARALLEL, thread_name_prefix="images") as pool:
        results = list(pool.map(one, jobs))
    refused = 0
    for n, (i, target, png, usage, why, maybe) in enumerate(sorted(results, key=lambda r: r[0])):
        token = held[n] if held else None
        if png is None:
            refused += 0 if maybe else 1   # one that may have been billed stays counted
            if not maybe:
                spend.settle(token, 0.0)
            lines.append(f"panel {i}: not drawn: {why}")
            continue
        # cost is thread-local to the turn, so it is recorded here, not in the pool.
        price = cost.image_price(model, usage)
        cost.note_image(model, usage, price)
        spend.settle(token, price)         # None, unpriced, keeps the worst case
        try:
            _write(target, png)
            lines.append(f"panel {i}: saved {_shown(target, root)}")
        except OSError as exc:
            lines.append(f"panel {i}: drawn but not saved ({exc.strerror or type(exc).__name__})")
    if refused:
        _refund(channel, refused)
    retval = "\n".join(sorted(lines, key=lambda s: int(s.split()[1].rstrip(":"))))
    return retval


# ------------------------------------------------------------------ lettering

def _fit(im, w, h):
    from PIL import Image
    s = max(w / im.width, h / im.height)
    im = im.resize((round(im.width * s), round(im.height * s)), Image.Resampling.LANCZOS)
    left, top = (im.width - w) // 2, (im.height - h) // 2
    retval = im.crop((left, top, left + w, top + h))
    return retval


def _wrap(draw, text, font, width):
    """Lines of `text` no wider than `width` pixels."""
    out = []
    for para in str(text).splitlines() or [""]:
        line = ""
        for word in para.split():
            trial = (line + " " + word).strip()
            if line and draw.textlength(trial, font=font) > width:
                out.append(line)
                line = word
            else:
                line = trial
        out.append(line)
    return out


def _letter(draw, box, item, size):
    """One balloon or caption inside the panel at `box` (x0, y0, w, h)."""
    from PIL import ImageFont
    x0, y0, w, h = box
    kind = item.get("kind") or "speech"
    font = ImageFont.truetype(_FONT, size)
    lines = _wrap(draw, item.get("text", ""), font, w * (0.9 if kind == "caption" else 0.42))
    lh = size + 6
    tw = max(draw.textlength(t, font=font) for t in lines)
    th = lh * len(lines)
    pad = size * 0.7
    cx = x0 + w * min(max(float(item.get("x", 0.5)), 0), 1)
    cy = y0 + h * min(max(float(item.get("y", 0.15)), 0), 1)
    bw, bh = tw + 2 * pad, th + 2 * pad
    left = min(max(cx - bw / 2, x0 + 4), x0 + w - bw - 4)
    top = min(max(cy - bh / 2, y0 + 4), y0 + h - bh - 4)
    cx, cy = left + bw / 2, top + bh / 2
    has_tail = kind != "caption" and item.get("tail_x") is not None and item.get("tail_y") is not None
    tx = ty = dx = dy = nx = ny = 0.0
    norm = 1.0
    if has_tail:
        tx = x0 + w * min(max(float(item["tail_x"]), 0), 1)
        ty = y0 + h * min(max(float(item["tail_y"]), 0), 1)
        if kind == "thought":
            for k, r in enumerate((10, 7, 5)):
                f = 0.35 + 0.25 * k
                px, py = cx + (tx - cx) * f, cy + (ty - cy) * f
                draw.ellipse((px - r, py - r, px + r, py + r), fill=_PAPER, outline=_INK, width=2)
        else:
            dx, dy = tx - cx, ty - cy
            norm = max((dx * dx + dy * dy) ** 0.5, 1)
            nx, ny = -dy / norm * size * 0.6, dx / norm * size * 0.6
            draw.polygon([(cx + nx, cy + ny), (cx - nx, cy - ny), (tx, ty)], fill=_PAPER, outline=_INK, width=2)
    if kind == "caption":
        draw.rectangle((left, top, left + bw, top + bh), fill=_PAPER, outline=_INK, width=2)
    elif kind == "thought":
        draw.ellipse((left - pad, top - pad / 2, left + bw + pad, top + bh + pad / 2),
                     fill=_PAPER, outline=_INK, width=2)
    else:
        draw.rounded_rectangle((left, top, left + bw, top + bh), radius=min(bh / 2, size * 1.4),
                               fill=_PAPER, outline=_INK, width=2)
        if has_tail:  # paint over the rim where the tail leaves, so balloon and tail read as one
            back = 3 / norm
            draw.polygon([(cx + nx * 0.8, cy + ny * 0.8), (cx - nx * 0.8, cy - ny * 0.8),
                          (tx - dx * back, ty - dy * back)], fill=_PAPER)
    y = cy - th / 2
    for t in lines:
        draw.text((cx - draw.textlength(t, font=font) / 2, y), t, font=font, fill=_INK)
        y += lh


def _compose_strip(channel, pol, args, read_image, image_root):
    """The compose_strip tool's body: a status line."""
    if settings(pol) is None:
        return "could not compose: images are not enabled in this conversation"
    if not _pillow():
        return "could not compose: this host has no Pillow"
    from PIL import Image, ImageDraw
    import io
    root, why = image_root(channel)
    if root is None:
        return f"could not compose: {why}"
    rows = [r for r in (args.get("rows") or []) if isinstance(r, list) and r]
    if not rows:
        return "could not compose: give one or more rows of panel paths"
    if sum(len(r) for r in rows) > _MAX_STRIP_PANELS:
        return f"could not compose: at most {_MAX_STRIP_PANELS} panels in a strip"
    target, why = _out_path(root, pol, args.get("out"), "tmp/strip.png")
    if target is None:
        return f"could not compose: {why}"
    width = min(max(int(args.get("width") or 1536), 600), 3000)
    gutter = 8
    cells, sized = [], []
    if not _COMPOSE_LOCK.acquire(timeout=120):
        return "could not compose: another strip is being composed; try again shortly"
    try:
        for r in rows:
            ims = []
            for path in r:
                img, why = read_image(channel, str(path))
                if img is None:
                    return f"could not compose: {path}: {why}"
                ims.append(Image.open(io.BytesIO(img[0])))  # header only; decoded at paste
            cw = (width - gutter * (len(ims) + 1)) // len(ims)
            ch = round(cw * ims[0].height / max(ims[0].width, 1))
            sized.append((ims, cw, ch))
        height = sum(ch for _, _, ch in sized) + gutter * (len(sized) + 1)
        if width * height > _MAX_CANVAS:
            return (f"could not compose: the strip would be {width}x{height}, over the "
                    f"{_MAX_CANVAS // 1_000_000} megapixel limit; use fewer rows or a smaller width")
        strip = Image.new("RGB", (width, height), _INK)
        draw = ImageDraw.Draw(strip)
        y = gutter
        for ims, cw, ch in sized:
            x = gutter
            for im in ims:
                strip.paste(_fit(im.convert("RGB"), cw, ch), (x, y))
                im.close()
                cells.append((x, y, cw, ch))
                x += cw + gutter
            y += ch + gutter
        size = max(16, round(width / 64))
        for item in args.get("lettering") or []:
            if not isinstance(item, dict):
                continue
            n = int(item.get("panel") or 0)
            if not 1 <= n <= len(cells):
                return f"could not compose: lettering names panel {n}, and there are {len(cells)}"
            _letter(draw, cells[n - 1], item, size)
        blob = b""
        for _ in range(6):  # shrink until it fits send_image's cap
            buf = io.BytesIO()
            strip.save(buf, "PNG", optimize=True)
            blob = buf.getvalue()
            if len(blob) <= _FIT:
                break
            strip = strip.resize((round(strip.width * 0.85), round(strip.height * 0.85)), Image.Resampling.LANCZOS)
        if len(blob) > _FIT:
            return "could not compose: the strip stays over the size cap even scaled down"
        _write(target, blob)
    except (OSError, ValueError, TypeError) as exc:
        return f"could not compose: {type(exc).__name__}: {exc}"
    finally:
        _COMPOSE_LOCK.release()
    retval = (f"saved {_shown(target, root)} ({strip.width}x{strip.height}, "
              f"{len(blob)} bytes, {len(cells)} panels); send it with send_image")
    return retval


def draw_panel(channel, pol, user_id, args, read_image, image_root):
    """The draw_panel tool: a status line, never raising. Malformed arguments
    (a non-numeric cap, a null field) are the model's to fix, not a dead turn."""
    try:
        retval = _draw_panel(channel, pol, user_id, args if isinstance(args, dict) else {}, read_image, image_root)
    except Exception as exc:  # noqa: BLE001
        logging.exception("images: draw_panel failed in %s", channel)
        retval = f"could not draw: {type(exc).__name__}"
    return retval


def compose_strip(channel, pol, args, read_image, image_root):
    """The compose_strip tool: a status line, never raising."""
    try:
        retval = _compose_strip(channel, pol, args if isinstance(args, dict) else {}, read_image, image_root)
    except Exception as exc:  # noqa: BLE001
        logging.exception("images: compose_strip failed in %s", channel)
        retval = f"could not compose: {type(exc).__name__}"
    return retval


# The cap on what send_image takes is the floor this module scales under.
assert _FIT < attachments._MAX_BYTES
