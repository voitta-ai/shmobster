"""The shmobster mascot (#642): the avatar this agent posts under, and the
dance that goes with the upgrade announcement on a major version.

The art lives in the repository's `assets/` folder. Slack needs a public URL
for both, and this repository is public, so the defaults point at the files
under the release's own tag: a release cannot show a dance from a later one.
The gateway sends the file itself, so it needs a path.

Config (`mascot` in shmobster-config.json), every key optional:
- `avatar_url`: the Slack icon. Empty string turns the override off.
- `avatar_file`: the picture set on the gateway's Signal and Matrix accounts
  at boot (PNG or JPEG). Empty string leaves those pictures alone.
- `dance_url`: the GIF Slack shows.
- `dance_file`: the GIF the gateway sends."""
import functools
import logging
import os

from . import __version__, config

_ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
_RAW = "https://raw.githubusercontent.com/voitta-ai/shmobster/v{version}/assets/{name}"
_CUSTOMIZE = "chat:write.customize"


def _default_url(name):
    retval = _RAW.format(version=__version__, name=name)
    return retval


def avatar_url():
    """The icon URL, or "" when the config turns the override off."""
    conf = config.MASCOT
    retval = conf["avatar_url"] if "avatar_url" in conf else _default_url("avatar.png")
    return retval


def avatar_file():
    """The gateway avatar's path, or "" when the config turns it off."""
    conf = config.MASCOT
    retval = conf["avatar_file"] if "avatar_file" in conf else os.path.join(_ASSETS, "avatar.png")
    return retval


def question_url():
    """The moving picture on a question card that waits for an answer (#763)."""
    retval = _default_url("question.gif")
    return retval


def dance_url():
    retval = config.MASCOT.get("dance_url") or _default_url("dance.gif")
    return retval


def dance_file():
    retval = config.MASCOT.get("dance_file") or os.path.join(_ASSETS, "dance.gif")
    return retval


def install_slack_icon(scopes):
    """Make every chat.postMessage in this process carry the avatar as its icon,
    unless the call names its own. Returns whether it did.

    Wrapped on the SDK's class, not on `app.client`: Bolt builds a fresh client
    for each incoming event, so a patch on one instance would miss most replies.
    Only the icon is set, never the username, so history still reads these
    posts as this agent's (identity). Slack honours `icon_url` only with the
    `chat:write.customize` scope, and an install from an older manifest does not
    hold it, so without it nothing is changed and the app's own icon stays.
    The app's profile picture is separate and set in the Slack app settings."""
    url = avatar_url()
    if not url:
        logging.info("mascot: Slack icon override is off (mascot.avatar_url is empty)")
        return False
    if _CUSTOMIZE not in scopes:
        logging.info("mascot: the bot token lacks %s, so posts keep the app's own icon; "
                     "reinstall from deploy/slack-app-manifest.yaml to use the avatar", _CUSTOMIZE)
        return False
    import slack_sdk

    original = slack_sdk.WebClient.chat_postMessage
    if getattr(original, "_mascot", False):
        return True

    @functools.wraps(original)
    def post(self, **kwargs):
        if "icon_url" not in kwargs and "icon_emoji" not in kwargs:
            kwargs["icon_url"] = url
        return original(self, **kwargs)

    post._mascot = True
    slack_sdk.WebClient.chat_postMessage = post
    logging.info("mascot: posts carry the avatar %s", url)
    return True
