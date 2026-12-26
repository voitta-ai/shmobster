"""Whether the network is down, as opposed to something being wrong with us (#676).

A laptop has no network for seconds or minutes after it wakes, and a machine
that never sleeps loses it too. Three things must tell that apart from a fault
of their own: the watchdog, whose exit ends every running turn and open card; a
turn whose model call just failed on every vendor; and a finished answer that
cannot be posted. They all ask here.

Down is anything but Slack's own answer: no route, no DNS, a TLS error, or a
page that is not Slack's, such as the sign-in page of a hotel or a proxy. An
error from Slack is still Slack, so a revoked token reads as up. So does a
fault of this process: one that can open no more files reaches nothing either,
and waiting for a network that is there would keep it deaf for good."""
import http.client
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request

_TIMEOUT_SEC = 5
_POLL_SEC = 5
# What one question may need at once: a socket, the resolver's, the CA file.
_DESCRIPTORS = 8

_LOCK = threading.Lock()
_CLIENT = None        # the ingest's Slack client, for its address, proxy and TLS
_LAST = (0.0, True)   # (monotonic time it was answered, up)


def use(client):
    """Ask with `client`'s settings from now on. Before that nothing is down."""
    global _CLIENT
    _CLIENT = client


def _starved():
    """Whether this process cannot open the files a question needs."""
    held = []
    try:
        for _ in range(_DESCRIPTORS):
            held.append(os.open(os.devnull, os.O_RDONLY))
        retval = False
    except OSError:
        retval = True
    finally:
        for fd in held:
            os.close(fd)
    return retval


def _ask(client):
    """One api.test, which needs no token. Not through the SDK: it logs an ERROR
    for each failure, and turns a page that is not Slack's into Slack's shape."""
    if _starved():
        logging.error("network: this process can open no more files, so it cannot tell whether the network is up")
        return True
    try:
        handlers = [urllib.request.HTTPSHandler(context=client.ssl)]
        if client.proxy:
            handlers.append(urllib.request.ProxyHandler({"http": client.proxy, "https": client.proxy}))
        opener = urllib.request.build_opener(*handlers)
        request = urllib.request.Request(client.base_url + "api.test", data=b"", method="POST")
        try:
            with opener.open(request, timeout=_TIMEOUT_SEC) as resp:
                body = resp.read(65536)
        except urllib.error.HTTPError as exc:
            body = exc.read(65536)
        answer = json.loads(body)
        retval = isinstance(answer, dict) and "ok" in answer
    except (OSError, http.client.HTTPException, ValueError):
        retval = False
    except Exception:  # noqa: BLE001 -- our bug, not an outage
        logging.exception("network: could not ask whether the network is up")
        retval = True
    return retval


def up():
    """Whether Slack can be reached from here now. Threads that ask together
    share one answer, so a slow one is not waited out once per thread."""
    global _LAST
    client = _CLIENT
    if client is None:
        return True
    asked = time.monotonic()
    with _LOCK:
        if _LAST[0] < asked:
            answer = _ask(client)
            _LAST = (time.monotonic(), answer)
        retval = _LAST[1]
    return retval


def came_back(until):
    """For a caller whose request just failed. True once the network is back, if
    it was down: make the same request again. False when it is up, so something
    else failed, and when it is still down at `until` (wall clock)."""
    if up():
        return False
    since = time.time()
    logging.warning("network: Slack cannot be reached; waiting for the network to return")
    retval = False
    while not retval and time.time() < until:
        time.sleep(_POLL_SEC)
        retval = up()
    logging.warning("network: %s after ~%ds", "back" if retval else "gave up waiting", int(time.time() - since))
    return retval
