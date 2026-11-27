#!/usr/bin/env python
"""Accept arimaa.com gameroom invitations for a bot and play them.

Usage: invite_controller.py [-c CONFIG] [-b BOT]

Logs the bot's account in to the gameroom lobby the way the web client
does and asks the lobby for its state every 20 to 30 seconds. That keeps
the bot listed as online (clients such as Howdah offer to invite only
players who are), and shows the invitations sent to it. Invitations whose
time control and rated setting are allowed in the [invites] section of the
config are accepted, and each accepted game is played by running
'gameroom play <game id> <side>' with the same config; the rest are
declined with a reason. See gameroom_example.cfg for the settings.

"""

import http.cookiejar
import json
import logging
import math
import optparse
import os
import random
import re
import subprocess
import sys
import time
from configparser import ConfigParser, NoOptionError, NoSectionError
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, build_opener
from urllib.request import Request as URLRequest

from pyrimaa.gameroom import how_many_bots
from pyrimaa.util import TimeControl, _parse_timefield

log = logging.getLogger("invites")

USER_AGENT = "AEI invite_controller (Arimaa bot)"
TIMEOUT = 30


class LobbyError(Exception):
    pass


class _NoRedirect(HTTPRedirectHandler):
    # The login answers with a redirect that sets the session cookie.
    def redirect_request(self, *args, **kwargs):
        return None


def _page_text(page):
    """The text of an HTML page, shortened, for a log line."""
    text = re.sub(r"<[^>]*>", " ", page)
    return " ".join(text.split())[:200]


class Lobby:
    """A login to the gameroom lobby, made as the web client makes it."""

    def __init__(self, url):
        self.base = url.rstrip("/") + "/"
        self.cookies = http.cookiejar.CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.cookies), _NoRedirect)
        self.sid = None

    def _request(self, url, form=None, json_body=None):
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
        elif form is not None:
            data = urlencode(form).encode("utf-8")
        else:
            data = None
        # The gameroom answers 404 unless the Referer is a gameroom page.
        req = URLRequest(
            url,
            data,
            headers={
                "Referer": url.split("?")[0],
                "User-Agent": USER_AGENT,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with self.opener.open(req, timeout=TIMEOUT) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except HTTPError as err:
            body = err.read().decode("utf-8", "replace")
            if err.code in (301, 302, 303):
                return err.code, body
            if err.code == 404:
                raise LobbyError(
                    f"the server refused {url.split('?')[0]} (404)"
                ) from None
            raise LobbyError(f"HTTP {err.code} from {url.split('?')[0]}") from None
        except (URLError, OSError) as err:
            raise LobbyError(f"network error: {err}") from err

    def login(self, username, password):
        self.cookies.clear()
        self.sid = None
        status, page = self._request(
            self.base + "login.cgi",
            form={"email": username, "password": password, "timezone": "0"},
        )
        for cookie in self.cookies:
            if cookie.name == "sid":
                self.sid = cookie.value
        if self.sid is None:
            raise LobbyError(f"login refused: {_page_text(page)}")
        log.info("Logged in to the lobby as %s", username)

    def state(self):
        """The lobby's state (ASIP 2.0 'state'), as the web lobby polls it."""
        status, body = self._request(
            self.base + "client2gr.cgi",
            json_body={"action": "state", "sid": self.sid},
        )
        try:
            reply = json.loads(body)
        except ValueError:
            raise LobbyError(f"bad state reply: {body[:200]!r}") from None
        if not isinstance(reply, dict):
            raise LobbyError("bad state reply")
        if "error" in reply:
            raise LobbyError(f"state: {reply['error']}")
        return reply

    def accept(self, inviter_id, created):
        # A script gets a redirect (the browser an "accepted" page); the
        # game then shows in the state's mygames.
        url = f"{self.base}acceptInvite.cgi?id={inviter_id}&ts={created}"
        status, page = self._request(url)
        if status not in (301, 302, 303) and "accepted" not in page.lower():
            raise LobbyError(f"accept failed: {_page_text(page)}")

    def decline(self, inviter_id, created, reason):
        status, page = self._request(
            self.base + "declineInvite.cgi",
            form={"reason": reason, "id": inviter_id, "ts": created},
        )
        if status not in (301, 302, 303) and "declined" not in page.lower():
            raise LobbyError(f"decline failed: {_page_text(page)}")

    def set_invites(self, on):
        """Turns the account's invitation flag on or off.

        This is the form on the lobby's 'Invite Me Status' page; a GET of
        the page only shows it. The flag is the account's, kept across
        logins, and shows as 'inviteme' in the state's online list.
        """
        field = "yesinvite" if on else "noinvite"
        status, page = self._request(self.base + "inviteMe.cgi", form={field: "Update"})
        text = " ".join(_page_text(page).lower().split())
        expected = "currently seeking" if on else "currently not seeking"
        if expected not in text:
            raise LobbyError(f"setting invitations failed: {_page_text(page)}")


def entries(state, key):
    """A list from the state reply, which may come as a list or an object."""
    value = state.get(key) or []
    if isinstance(value, dict):
        value = list(value.values())
    return [v for v in value if isinstance(v, dict)]


def invites_on(state, username):
    """Whether the user's invitation flag is on, from the state's online
    list, or None if they aren't listed.

    The lobby treats inviteme as a number ("1", "1 ", or "" when off).
    """
    me = state.get("me")
    my_id = str(me.get("id", "")) if isinstance(me, dict) else ""
    for player in entries(state, "online"):
        if (my_id and str(player.get("id", "")) == my_id) or str(
            player.get("username", "")
        ).lower() == username.lower():
            try:
                return float(str(player.get("inviteme", "")).strip() or 0) > 0
            except ValueError:
                return False
    return None


def normalize_tc(tc):
    return "".join(str(tc).split()).lower()


# The fields of a time control, in order, with the unit a bare number is
# in. A 0 in the last three means no limit.
TC_FIELDS = [
    ("move", "m"),
    ("reserve", "m"),
    ("percent", None),
    ("max_reserve", "m"),
    ("limit", "h"),
    ("max_turntime", "m"),
]
TC_DEFAULTS = ["100", "0", "0", "0"]
UNLIMITED_ZERO = ("max_reserve", "limit", "max_turntime")


def _tc_values(tc):
    """The fields of a TimeControl as comparable values: seconds (or a
    percent), infinity for no limit, and ("t", n) for a turn limit."""
    return {
        "move": tc.move,
        "reserve": tc.reserve,
        "percent": tc.percent,
        "max_reserve": tc.max_reserve or math.inf,
        "limit": ("t", tc.turn_limit) if tc.turn_limit else tc.time_limit or math.inf,
        "max_turntime": tc.max_turntime or math.inf,
    }


class TimeControlSpec:
    """A time control to accept, with exact values, ranges or wildcards.

    Each '/' field of the time control can be a value ('2m'), a range
    with inclusive bounds ('30s-2m', '-2m' for at most, '2m-' for at
    least) or '*' for any value. Values are read as in a time control,
    so '1m' and '60s' are the same. A 0 in the last three fields means no
    limit, as in a time control, and counts as larger than any bound. The
    game limit can be in turns ('80t', '-80t'); a turn range only matches
    turn limits and a time range only time limits. Fields left off the
    end are the time control defaults (100/0/0/0, but a percent of 0 when
    only two fields are given, as in a time control), so 'at most' for
    every field needs them all: '-1m/-10m/*/*/*/*'.
    """

    def __init__(self, text):
        self.text = normalize_tc(text)
        fields = self.text.split("/")
        if not 2 <= len(fields) <= len(TC_FIELDS):
            raise ValueError(f"invites: bad time control {text!r}")
        # As in a time control, two fields have a percent of 0 (arimaa.com
        # adds nothing for 2/2).
        defaults = ["0", "0", "0", "0"] if len(fields) == 2 else TC_DEFAULTS
        fields += defaults[len(fields) - 2 :]
        try:
            self.ranges = [
                self._parse_field(name, unit, field)
                for (name, unit), field in zip(TC_FIELDS, fields)
            ]
        except ValueError as exc:
            raise ValueError(f"invites: bad time control {text!r}: {exc}") from None

    @staticmethod
    def _parse_value(name, unit, value):
        if name == "limit" and value.endswith("t"):
            return ("t", int(value[:-1]))
        if unit is None:
            return int(value)
        return _parse_timefield(value, unit)

    @classmethod
    def _parse_field(cls, name, unit, field):
        """(low, high) for the field, either None for no bound."""
        if field == "*":
            return (None, None)
        if "-" not in field:
            value = cls._parse_value(name, unit, field)
            if value == 0 and name in UNLIMITED_ZERO:
                value = math.inf
            return (value, value)
        low, high = field.split("-", 1)
        if not low and not high:
            raise ValueError(f"empty range in {name}")
        low = cls._parse_value(name, unit, low) if low else None
        high = cls._parse_value(name, unit, high) if high else None
        if name == "limit":
            turns = {isinstance(b, tuple) for b in (low, high) if b is not None}
            if len(turns) > 1:
                raise ValueError("game limit range mixes turns and time")
        return (low, high)

    def matches(self, tc):
        """Whether the TimeControl tc is one this spec accepts."""
        values = _tc_values(tc)
        for (name, _), (low, high) in zip(TC_FIELDS, self.ranges):
            value = values[name]
            bound = low if low is not None else high
            if bound is None:
                continue
            # Turns only compare with turns, time only with time.
            if isinstance(value, tuple) != isinstance(bound, tuple):
                return False
            if low is not None and value < low:
                return False
            if high is not None and value > high:
                return False
        return True


class Policy:
    """Which invitations to accept, for one bot.

    Each setting comes from the bot's [<bot section>.invites] section if
    it has it there, else from [invites].
    """

    def __init__(self, config, bot_section):
        sections = [f"{bot_section}.invites", "invites"]

        def get(option, default):
            for section in sections:
                if config.has_option(section, option):
                    return config.get(section, option)
            return default

        tcs = re.split(r"[,\n]", get("timecontrols", ""))
        self.tc_specs = [TimeControlSpec(tc) for tc in tcs if tc.strip()]
        self.timecontrols = [spec.text for spec in self.tc_specs]
        self.rated = get("rated", "unrated").strip().lower()
        if self.rated not in ("rated", "unrated", "both"):
            raise ValueError(
                f"invites: rated must be rated, unrated or both, not {self.rated!r}"
            )
        self.max_games = int(get("max_games", "1"))
        count = get("count_run_dir", "no").strip().lower()
        if count not in ("yes", "no", "true", "false", "on", "off", "1", "0"):
            raise ValueError(f"invites: count_run_dir must be yes or no, not {count!r}")
        self.count_run_dir = count in ("yes", "true", "on", "1")
        self.poll_interval = max(20, min(30, int(get("poll_interval", "25"))))

    def refusal(self, invitation):
        """Why the invitation can't be accepted, or None if it can."""
        try:
            tc = TimeControl(normalize_tc(invitation.get("timecontrol", "")))
        except ValueError:
            tc = None
        if tc is None or not any(spec.matches(tc) for spec in self.tc_specs):
            return f"I only play at {', '.join(self.timecontrols)}."
        rated = str(invitation.get("rated", "0")) == "1"
        if rated and self.rated == "unrated":
            return "I only play unrated games."
        if not rated and self.rated == "rated":
            return "I only play rated games."
        return None


class Controller:
    def __init__(self, config, config_path, bot_section, username, password):
        self.config = config
        self.config_path = config_path
        self.bot_section = bot_section
        self.username = username
        self.password = password
        self.policy = Policy(
            config, bot_section or config.get("global", "default_engine")
        )
        self.lobby = Lobby(config.get("global", "gameroom_url"))
        self.run_dir = config.get("global", "run_dir", fallback="")
        self.games = {}  # gid -> Popen
        self.handled = set()  # (inviter id, createdts)
        self.accepted = {}  # createdts -> (inviter username, time accepted)
        # The invitation flag as first seen, restored on exit, and as of
        # the latest state or change.
        self.invites_found = None
        self.invites_now = None

    def reap(self):
        for gid, proc in list(self.games.items()):
            if proc.poll() is not None:
                log.info("Game %s finished (exit %s)", gid, proc.returncode)
                del self.games[gid]

    def launch(self, gid, side):
        args = [sys.executable, "-m", "pyrimaa.gameroom", "-c", self.config_path]
        if self.bot_section:
            args += ["-b", self.bot_section]
        args += ["play", gid, side]
        log.info("Starting gameroom for game %s as %s", gid, side)
        self.games[gid] = subprocess.Popen(args)

    def start_accepted(self, state):
        """Starts a player for each accepted game that appears in mygames.

        The game made from an invitation has the invitation's createdts.
        """
        for game in entries(state, "mygames"):
            created = str(game.get("createdts", ""))
            gid = str(game.get("id", ""))
            if created not in self.accepted or not gid or gid in self.games:
                continue
            del self.accepted[created]
            if str(game.get("wusername", "")).lower() == self.username.lower():
                side = "w"
            else:
                side = "b"
            self.launch(gid, side)
        for created, (inviter, when) in list(self.accepted.items()):
            if time.time() - when > 300:
                log.warning(
                    "Accepted game against %s never appeared; giving up", inviter
                )
                del self.accepted[created]

    def answer(self, state):
        for inv in entries(state, "invitedmegames"):
            inviter_id = str(inv.get("invitor", ""))
            created = str(inv.get("createdts", ""))
            key = (inviter_id, created)
            if key in self.handled or not inviter_id or not created:
                continue
            self.handled.add(key)
            opponent = inv.get("opponent") or {}
            inviter = opponent.get("username", inviter_id)
            tc = inv.get("timecontrol", "")
            rated = "rated" if str(inv.get("rated", "0")) == "1" else "unrated"
            reason = self.policy.refusal(inv)
            if reason is None and self.busy() >= self.policy.max_games:
                reason = "I'm playing all the games I can; please try again later."
            if reason:
                log.info(
                    "Declining %s's invitation (%s, %s): %s", inviter, tc, rated, reason
                )
                self.lobby.decline(inviter_id, created, reason)
                continue
            log.info("Accepting %s's invitation (%s, %s)", inviter, tc, rated)
            self.lobby.accept(inviter_id, created)
            self.accepted[created] = (inviter, time.time())

    def running_elsewhere(self):
        """Games with a live run file in run_dir (count_run_dir): this
        controller's own, and any other program's that shares the
        directory to share the bot's game limit."""
        if not self.policy.count_run_dir or not self.run_dir:
            return 0
        try:
            return how_many_bots(self.run_dir)
        except OSError:
            return 0

    def busy(self):
        """Game slots taken: games playing (this controller's, or with
        count_run_dir every live run file's), plus accepted ones not started."""
        return max(len(self.games), self.running_elsewhere()) + len(self.accepted)

    def slots_free(self):
        return self.busy() < self.policy.max_games

    def update_invites(self, state):
        """Turns the invitation flag off while every game slot is taken and
        on while one is free, sending a change only when it's needed."""
        found = invites_on(state, self.username)
        if found is None:
            return
        if self.invites_found is None:
            self.invites_found = found
        self.invites_now = found
        wanted = self.slots_free()
        if wanted != found:
            log.info("Turning invitations %s", "on" if wanted else "off")
            self.lobby.set_invites(wanted)
            self.invites_now = wanted

    def restore_invites(self):
        """Leaves the invitation flag as it was found."""
        if self.invites_found is None or self.invites_now == self.invites_found:
            return
        try:
            if self.lobby.sid is None:
                self.lobby.login(self.username, self.password)
            log.info(
                "Turning invitations %s again", "on" if self.invites_found else "off"
            )
            self.lobby.set_invites(self.invites_found)
            self.invites_now = self.invites_found
        except LobbyError as exc:
            log.warning("Could not restore the invitation setting: %s", exc)

    def run(self):
        failures = 0
        while True:
            if os.path.exists("stop_invites"):
                log.info("Exiting after finding the stop file 'stop_invites'")
                self.restore_invites()
                return 0
            try:
                if self.lobby.sid is None:
                    self.lobby.login(self.username, self.password)
                state = self.lobby.state()
                self.reap()
                self.answer(state)
                if self.accepted:
                    # The game is made when the invitation is accepted.
                    time.sleep(3)
                    state = self.lobby.state()
                    self.start_accepted(state)
                self.update_invites(state)
                failures = 0
            except LobbyError as exc:
                failures += 1
                log.warning("Lobby request failed (%d in a row): %s", failures, exc)
                # The login may have expired or been ended; log in again.
                self.lobby.sid = None
                if failures >= 3:
                    time.sleep(min(600, 30 * 2 ** (failures - 3)))
            time.sleep(self.policy.poll_interval + random.uniform(-2, 2))


def main(args=sys.argv):
    opt_parser = optparse.OptionParser(
        usage="usage: %prog [-c CONFIG] [-b BOT]",
        description="Accept gameroom invitations for a bot and play them.",
    )
    opt_parser.add_option(
        "-c", "--config", default="gameroom.cfg", help="Configuration file to use."
    )
    opt_parser.add_option("-b", "--bot", help="Bot section to use.")
    options, args = opt_parser.parse_args(args)
    if len(args) > 1:
        print(f"Unrecognized command line arguments: {args[1:]}")
        return 1
    config = ConfigParser()
    if not config.read(options.config):
        print(f"Could not open '{options.config}'.")
        return 1

    logfmt = logging.Formatter(
        fmt="%(asctime)s %(levelname)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    try:
        log_dir = config.get("Logging", "directory")
    except (NoOptionError, NoSectionError):
        log_dir = "."
    os.makedirs(log_dir, exist_ok=True)
    loghandler = logging.FileHandler(
        os.path.join(log_dir, "invites-" + time.strftime("%Y-%m") + ".log")
    )
    loghandler.setFormatter(logfmt)
    log.addHandler(loghandler)
    consolehandler = logging.StreamHandler()
    consolehandler.setFormatter(logfmt)
    log.addHandler(consolehandler)
    log.setLevel(logging.INFO)
    log.propagate = False

    bot_section = options.bot or config.get("global", "default_engine")
    try:
        username = config.get(bot_section, "username")
        password = config.get(bot_section, "password")
    except (NoOptionError, NoSectionError):
        try:
            username = config.get("global", "username")
            password = config.get("global", "password")
        except NoOptionError:
            log.error("Could not find username/password in config.")
            return 1

    try:
        controller = Controller(config, options.config, options.bot, username, password)
    except ValueError as exc:
        print(exc)
        return 1
    if not controller.policy.timecontrols:
        print(
            f"No time controls to accept: set timecontrols in [{bot_section}.invites]"
            " or [invites]."
        )
        return 1
    try:
        return controller.run()
    except KeyboardInterrupt:
        log.info("Stopped; games already started keep playing.")
        controller.restore_invites()
        return 0


if __name__ == "__main__":
    sys.exit(main())
