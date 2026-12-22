#!/usr/bin/env python
"""Interface to the arimaa gameserver.

Usage: gameroom.py [play|move opponent_name or game_number] [side to play]

Starts and controls an engine then plays a game or move on the server as
specified by the command line arguments. Configuration is provided in the file
'gameroom.cfg'.

The first argument specifies what existing game to join and whether to
play the full game or just one move. Using 'play' indicates the full game
should be played. 'move' will play only one move at most then exit, if it is
the opponent's move the interface will exit immediately. This is handy for
postal games.

The second argument specifies which side to join. The side is given by a
single letter (i.e. g or s). (w or b will also currently work but may be
removed in the future)

"""

import logging
import optparse
import os
import os.path
import re
import signal
import socket
import sys
import time
import traceback
from configparser import ConfigParser, NoOptionError
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request as URLRequest
from urllib.request import urlopen

from pyrimaa import aei

_GR_CGI = "bot1gr.cgi"

# arimaa.com gives a setup at least a minute of move time at every time
# control (matchRules.html). The server's state doesn't say so, so it's
# sent to engines as tcsetup.
SETUP_MINIMUM = 60

# Waiting for the opponent's move (see OpponentPolling), in seconds.
#
# A request the server is asked to hold isn't always answered when the
# opponent moves: the answer can come up to about 2 seconds later, on the
# bot's clock.
HOLD_MARGIN = 5  # stop holding this long before the opponent's move time is up
QUICK_TIME = 10  # then ask at short intervals for this long
QUICK_INTERVAL = 0.5  # from the start of one request to the start of the next
MINIMUM_HOLD = 3  # after that, the least time to ask for

log = logging.getLogger("gameroom")
netlog = logging.getLogger("gameroom.net")
positionlog = logging.getLogger("gameroom.position")
enginelog = logging.getLogger("gameroom.engine")
console = None


class LoginError(Exception):
    """The gameroom refused a login."""


class EngineCrashException(Exception):
    pass


def post(url, values, logname="network"):
    """Send a post request to the specified url."""
    data = urlencode(values).encode("utf-8")
    # The gameroom now returns 404 unless the Referer is a gameroom page.
    req = URLRequest(url, data, headers={"Referer": url})
    oldtimeout = socket.getdefaulttimeout()
    if values.get("wait", 0) != 0:
        stimeout = max(5, values["maxwait"] + 2)
    else:
        stimeout = 5
    netlog.debug("Setting server connection timeout to %d", stimeout)
    socket.setdefaulttimeout(stimeout)
    try:
        body = ""
        try_num = 0
        while True:
            try_num += 1
            timedout = False
            try:
                try:
                    netlog.debug("%s request:\n%s", logname, req.data)
                    response = urlopen(req)
                    body = response.read().decode("utf-8")
                except socket.timeout:
                    netlog.debug("Socket timed out to server")
                    body = ""
                    timedout = True
            except HTTPError as err:
                # The server answers requests it won't allow with 404.
                log.error(
                    "The gameroom returned HTTP %d %s for %s; the server may be "
                    "refusing the request.",
                    err.code,
                    err.reason,
                    url,
                )
                raise
            except URLError as err:
                if isinstance(err.reason, socket.timeout):
                    # time out probably in urlopen
                    netlog.debug("Socket timed out with URLError: %s", err)
                    body = ""
                    timedout = True
                elif (
                    isinstance(err.reason, socket.gaierror)
                    and getattr(err.reason, "errno", None) == 10060
                ):
                    netlog.debug("URLError: getaddressinfo connection timed out")
                    body = ""
                elif isinstance(err.reason, ConnectionError):
                    # Refused or reset, as while the server restarts: retry.
                    netlog.debug("URLError: connection failed: %s", err.reason)
                    body = ""
                else:
                    raise
            except OSError as err:
                netlog.debug(f"OSError from connection: {str(err)} {repr(err)}")
                body = ""
            if body != "" or try_num == 5:
                break
            if timedout:
                netlog.info("Timed out connecting to server retrying (%d).", try_num)
                socket.setdefaulttimeout(stimeout + try_num)
            else:
                netlog.info("Retrying connection in %d seconds", try_num**2)
                time.sleep(try_num**2)
    finally:
        socket.setdefaulttimeout(oldtimeout)
    netlog.debug("%s response body:\n%s", logname, body)
    info = parsebody(body)
    if "error" in info:
        log.error("Error in response to %s: %s", logname, info["error"])
        if info["error"].startswith("Gameserver: No Game Data") or info[
            "error"
        ].startswith("Gameserver: Invalid Session Id"):
            raise ValueError(
                f"Game server did not recognize game session: {info['error']}"
            )
    return info


def unquote(qstr):
    """Unquote a string from the server."""
    qstr = qstr.replace("%13", "\n")
    qstr = qstr.replace("%25", "%")
    return qstr


def parsebody(body):
    """Parse a message from the server returning a dict."""
    data = {}
    lines = body.splitlines()
    for line in lines:
        equal_ix = line.find("=")
        if equal_ix > 0:
            key = line[:equal_ix]
            data[key] = unquote(line[equal_ix + 1 :])
    return data


def log_response(response, unexpected=None):
    if response.type == "info":
        enginelog.info("%s", response.message)
    elif response.type == "log":
        if response.message.startswith("Error:"):
            enginelog.error("%s", response.message)
        elif response.message.startswith("Warning:"):
            enginelog.warning("%s", response.message)
        elif response.message.startswith("Debug:"):
            enginelog.debug("%s", response.message)
        else:
            enginelog.info("%s", response.message)
    elif unexpected is not None:
        if response.type not in ["info", "log"]:
            log.warning(f"Unexpected response {unexpected} ({response.type}).")


class OpponentPolling:
    """When to ask the server for the opponent's move during one turn.

    First a held request, until HOLD_MARGIN seconds before the opponent's
    move time is up. Then a request every QUICK_INTERVAL, to see the move
    soon after it's made; at fast time controls that's from the start of the
    turn. If the opponent is still thinking after QUICK_TIME of that, held
    requests again, so a long think on reserve doesn't flood the server.
    Those are a quarter of the move time, to notice a broken tcp connection.
    """

    def __init__(self, movetime, moveused, now):
        self.movetime = movetime
        self.hold_until = now + max(0, movetime - HOLD_MARGIN - moveused)
        self.quick_until = self.hold_until + QUICK_TIME
        self.next_request = now + QUICK_INTERVAL

    def next(self, now):
        """The next request, as (seconds to sleep before sending it, seconds
        to ask the server to hold it)."""
        delay = max(0, self.next_request - now)
        now += delay
        self.next_request = now + QUICK_INTERVAL
        hold = int(self.hold_until - now)
        if hold < 1:
            hold = 0
            if now >= self.quick_until:
                hold = max(MINIMUM_HOLD, self.movetime // 4)
        return delay, hold


class Table:
    def __init__(self, gameroom, tableinfo):
        self.min_move_time = 5
        self.min_timeleft = 5
        self.ponder = True
        self.gameroom = gameroom
        self.gid = tableinfo["gid"]
        self.side = tableinfo["side"]
        self.sid = None
        self.auth = ""
        self.state = {}
        self.sent_tc = {
            "tcmove": None,
            "tcreserve": None,
            "tcpercent": None,
            "tcmax": None,
            "tctotal": None,
            "tcturns": None,
            "tcturntime": None,
            "tcsetup": None,
        }

    def _check_engine(self, timeout=None):
        if self.engine.engine.proc.poll() is not None:
            raise EngineCrashException("Process gone")
        try:
            response = self.engine.get_response(timeout)
            log_response(response)
            return response
        except socket.timeout:
            raise
        except OSError as exc:
            if hasattr(exc, "args") and len(exc.args) > 0 and exc.args[0] == 32:
                raise EngineCrashException("Socket reset") from exc
            else:
                raise

    def _update_timecontrol(self, state):
        tc_vars = [
            "tcmove",
            "tcreserve",
            "tcpercent",
            "tcmax",
            "tctotal",
            "tcturns",
            "tcturntime",
        ]
        for var in tc_vars:
            if var not in state:
                continue
            # A time control given without a percent has an empty tcpercent,
            # which the server plays as 0.
            value = state[var] or "0"
            if self.sent_tc.get(var, None) != value:
                log.info("Sending %s of %s to engine.", var, value)
                self.engine.setoption(var, value)
                self.sent_tc[var] = value
        if self.sent_tc.get("tcsetup") != SETUP_MINIMUM:
            log.info("Sending tcsetup of %s to engine.", SETUP_MINIMUM)
            self.engine.setoption("tcsetup", SETUP_MINIMUM)
            self.sent_tc["tcsetup"] = SETUP_MINIMUM

    @staticmethod
    def _turn_move_time(state):
        """Move time for this turn: tcmove, but at least SETUP_MINIMUM
        for a setup (plycount 0 and 1)."""
        movetime = int(state["tcmove"])
        if int(state.get("plycount", 0)) <= 1:
            movetime = max(movetime, SETUP_MINIMUM)
        return movetime

    @classmethod
    def _stop_time(cls, state, starttime, reserve):
        """When the turn's time runs out: its move time plus the reserve,
        cut short by a turn time limit, which doesn't cut a setup's
        minimum short."""
        movetime = cls._turn_move_time(state)
        stoptime = starttime + movetime + reserve
        turntime = int(state.get("tcturntime") or 0)
        if turntime > 0:  # 0 is no limit
            turntime = max(turntime, movetime)
            if starttime + turntime < stoptime:
                stoptime = int(starttime + turntime)
        return stoptime

    def reserveseat(self):
        gameroom = self.gameroom
        values = {
            "gid": self.gid,
            "side": self.side,
            "sid": gameroom.sid,
            "action": "reserve",
        }
        self.seat = post(gameroom.url, values, "Table.reserveseat")
        self.url = self.seat["base"] + "/" + self.seat["cgi"]

    def sitdown(self):
        values = {"sid": self.seat["tid"], "grid": self.seat["grid"], "action": "sit"}
        response = post(self.url, values, "Table.sitdown")
        try:
            self.sid = response["sid"]
        except KeyError:
            pass

    def leave(self):
        values = {"sid": self.sid, "auth": self.auth, "action": "leave"}
        try:
            response = post(self.url, values, "Table.leave")
        except URLError:
            return False
        try:
            ret = bool(int(response.get("ok", 0)))
        except ValueError:
            ret = False
        return ret

    def updatestate(self, wait=0):
        lastchange = 0
        if self.state and (self.state.get("lastchange", "") != ""):
            lastchange = self.state["lastchange"]
        values = {
            "sid": self.sid,
            "what": "gamestate",
            "wait": 0,
            "lastchange": lastchange,
        }
        if wait:
            values["wait"] = 1
            values["maxwait"] = wait
        gamestate = post(self.url, values, "Table.updatestate")
        if gamestate.get("auth", "") != "":
            self.auth = gamestate["auth"]
        self.state = gamestate
        return gamestate

    def startgame(self):
        values = {"sid": self.sid, "action": "startmove", "auth": self.auth}
        response = post(self.url, values, "Table.startgame")
        try:
            ret = bool(int(response.get("ok", 0)))
        except ValueError:
            ret = False
        return ret

    def move(self, move):
        values = {"sid": self.sid, "action": "move", "move": move, "auth": self.auth}
        if move.lower() == "resign":
            values["action"] = "resign"
            values["move"] = ""
        response = post(self.url, values, "Table.move")
        try:
            ret = bool(int(response.get("ok", 0)))
        except ValueError:
            ret = False
        return ret

    def chat(self, message):
        values = {"sid": self.sid, "action": "chat", "chat": message, "auth": self.auth}
        response = post(self.url, values, "Table.chat")
        try:
            ret = bool(int(response.get("ok", 0)))
        except ValueError:
            ret = False
        return ret

    def _awaiting_opponent(self, state, opside):
        """True while the game hasn't started and the opponent isn't seated.

        A move, a result or the bot's own turn all mean the game is on,
        whatever the opponent's presence flag says: it follows the seat's
        open poll, so a hiccup on their side can clear it mid-move.
        """
        return (
            state.get("starttime", "") == ""
            and state.get("result", "") == ""
            and state.get("turn") != self.side
            and int(state.get(opside + "present", "0")) < 1
        )

    def _wait_for_opponent(self, state, opside, since):
        """Poll every 10 s, for up to 5 minutes from `since`, until the
        opponent sits or the game starts. Returns the latest state."""
        while time.time() - since < 5 * 60 and self._awaiting_opponent(state, opside):
            time.sleep(10)
            state = self.updatestate()
        return state

    def playgame(self, engine, greeting, onemove=False):
        self.engine = engine
        if self.side == "w":
            opside = "b"
        else:
            opside = "w"
        opmove_re = re.compile(rf"\b(\d+{opside} [^\n]+)\n[^\n]*$")
        opplayer = opside + "player"
        state = self.updatestate()
        if int(state.get("postal", "0")) and (
            state.get(opplayer, "") == "" or state.get("turn", "") != self.side
        ):
            log.info("Postal game and it's not my turn")
            return

        engine.newgame()
        resps = engine.isready()
        for response in resps:
            log_response(response, unexpected="after newgame command")

        self._update_timecontrol(state)
        resps = engine.isready()
        for response in resps:
            log_response(response, unexpected="after timecontrol sent")

        if len(state.get("moves", "")) > 4:
            log.info("Catching engine up to current move.")
            moves = state["moves"].splitlines()
            if len(moves) > 2:
                # the last move in the list is blank,
                # i.e. the server is waiting for it
                if state.get("turn", "") == self.side:
                    # the second to last move is also sent to the engine below
                    # when it's our turn so don't send it either now.
                    sendto = -2
                else:
                    sendto = -1
                for move in moves[:sendto]:
                    steps = move.split()[1:]
                    log.debug(f"sending move to engine: {' '.join(steps)}")
                    engine.makemove(" ".join(steps))
                    resps = engine.isready()
                    for response in resps:
                        log_response(response, unexpected="while sending moves")

        if int(state.get("plycount", "0")) <= 1:
            # send a greeting if it's the first move of the game.
            self.chat(greeting)

        oplogged = False
        while state.get("result", "") == "":
            turnchange = time.time()
            polling = None
            while state.get("result", "") == "" and state.get("turn") != self.side:
                if onemove:
                    return
                try:
                    # eat any log, info, etc. messages the engine has sent
                    while True:
                        self._check_engine(0)
                except socket.timeout:
                    pass
                if polling is None:
                    polling = OpponentPolling(
                        self._turn_move_time(state),
                        int(state.get(opside + "used", 0)),
                        turnchange,
                    )
                delay, hold = polling.next(time.time())
                if delay:
                    time.sleep(delay)
                state = self.updatestate(hold)
                if not oplogged and state.get(opplayer, "") != "":
                    opname = state[opplayer]
                    if opname.startswith("*"):
                        opname = opname[2:]
                    log.info("Playing against %s", opname)
                    engine.setoption("rating", state[self.side + "rating"])
                    engine.setoption("opponent", opname)
                    engine.setoption("opponent_rating", state[opside + "rating"])
                    engine.setoption("rated", state.get("rated", 1))
                    oplogged = True
                if (
                    state.get(opplayer, "") != ""
                    and state.get("timecontrol", "") != ""
                    and self._awaiting_opponent(state, opside)
                ):
                    state = self._wait_for_opponent(state, opside, turnchange)
                    if self._awaiting_opponent(state, opside):
                        log.info("%s left before game started", state[opplayer])
                        return
            if not oplogged and state.get(opplayer, "") != "":
                opname = state[opplayer]
                if opname.startswith("*"):
                    opname = opname[2:]
                log.info("Playing against %s", opname)
                engine.setoption("rating", state[self.side + "rating"])
                engine.setoption("opponent", opname)
                engine.setoption("opponent_rating", state[opside + "rating"])
                engine.setoption("rated", state.get("rated", 1))
                oplogged = True
            if not oplogged and int(state.get("postal", "0")) < 1:
                # if the game hasn't started and not postal wait some more
                state = self.updatestate(300)
                continue
            gotmove = opmove_re.search(state.get("moves", ""))
            if gotmove:
                gotmove = gotmove.group(1)
                log.info("Received move %s", gotmove)
                enginemove = " ".join(gotmove.split()[1:])
                engine.makemove(enginemove)
            else:
                log.info("Starting game")
                self.startgame()
            positionlog.info("\n%s", state["position"])
            if state.get("result", "") == "":
                try:
                    # eat any log, info, etc. messages the engine has sent
                    while True:
                        self._check_engine(0)
                except socket.timeout:
                    pass
                tused_key = f"{self.side}used"
                if tused_key in state:
                    moveused = int(state[tused_key])
                else:
                    moveused = 0
                starttime = time.time() - moveused
                timeusedname = "moveused"
                gusedname = "gused"
                susedname = "sused"
                if engine.protocol_version == 0:
                    timeusedname = "tcmoveused"
                    gusedname = "wused"
                    susedname = "bused"
                engine.setoption(timeusedname, moveused)
                self._update_timecontrol(state)
                if engine.protocol_version == 0:
                    engine.setoption("wreserve", state["tcwreserve2"])
                    engine.setoption("breserve", state["tcbreserve2"])
                else:
                    engine.setoption("greserve", state["tcwreserve2"])
                    engine.setoption("sreserve", state["tcbreserve2"])
                if "wused" in state:
                    engine.setoption(gusedname, state["wused"])
                if "bused" in state:
                    engine.setoption(susedname, state["bused"])
                if "lastmoveused" in state:
                    if engine.protocol_version == 0:
                        engine.setoption("tclastmoveused", state["lastmoveused"])
                    engine.setoption("lastmoveused", state["lastmoveused"])
                engine.go()
                stopsent = False
                myreserve = f"tc{self.side}reserve2"
                stoptime = self._stop_time(state, starttime, int(state[myreserve]))
                stoptime -= self.min_timeleft
                waittime = 10
                secondtimeupdate = False
                while True:
                    now = time.time()
                    if not stopsent and now + waittime > stoptime:
                        waittime = (stoptime - now) + 0.2
                        if waittime < 0:
                            waittime = 0
                    if not stopsent and now >= stoptime:
                        # try and get a move before time runs out
                        engine.stop()
                        log.info("Engine sent stop command to prevent timeout")
                        waittime = 10
                        stopsent = True
                    try:
                        response = self._check_engine(waittime)
                        if response.type == "bestmove":
                            break
                        if (
                            response.type == "info"
                            and response.message.startswith("time")
                            and not secondtimeupdate
                        ):
                            engine.setoption(timeusedname, int(time.time() - starttime))
                            secondtimeupdate = True
                    except socket.timeout:
                        pass
                engine.makemove(response.move)
                endtime = time.time()
                if (
                    self.min_move_time > endtime - starttime
                    and int(state.get("plycount", 0)) > 1
                ):
                    stime = self.min_move_time - (endtime - starttime)
                    if stime > 0:
                        log.info("Waiting %.2f seconds before sending move", stime)
                        time.sleep(stime)
                log.info("Sending move %s", response.move)
                self.move(response.move)
                if self.ponder and not stopsent:
                    engine.go("ponder")
                state = self.updatestate()
                positionlog.info("\n%s", state["position"])
        win = "I won"
        if state["result"].lower()[0] != self.side.lower():
            win = "I lost"
        log.info("Game over, %s result: '%s'", win, state["result"])
        log.info("Getting permanent id from %s", self.gid)
        permanent_id = state.get("finishedId", None)
        get_id_tries = 0
        while not permanent_id and get_id_tries <= 3:
            time.sleep(2 * get_id_tries)
            permanent_id = post(
                self.gameroom.url,
                {"action": "findgameid", "tid": self.gid},
                "Table.findgameid",
            ).get("gid", None)
            get_id_tries += 1
        if permanent_id:
            log.info("Permanent game id is #%s", permanent_id)


class GameRoom:
    def __init__(self, url):
        if url.endswith("/"):
            self.url = url + _GR_CGI
        else:
            self.url = url + "/" + _GR_CGI
        self.sid = None

    def login(self, username, password):
        values = {"username": username, "password": password, "action": "login"}
        response = post(self.url, values, "GameRoom.login")
        if "sid" not in response:
            raise LoginError(response.get("error", "no session id in reply"))
        self.sid = response["sid"]
        log.info("Logged into gameroom as %s", username)

    def logout(self):
        if not self.sid:
            log.warning("GameRoom.logout called before sid set.")
            return "0"
        values = {"sid": self.sid, "action": "leave"}
        response = post(self.url, values, "GameRoom.logout")
        try:
            ret = bool(int(response["ok"]))
        except KeyError:
            ret = False
        return ret

    def newgame(self, side, timecontrol="2/2/100/2/0", rated=False):
        if rated:
            rated = 1
        else:
            rated = 0

        if (side != "b") and (side != "w"):
            raise ValueError(f"Invalid value for side, {side}")

        values = {
            "timecontrol": timecontrol,
            "rated": rated,
            "side": side,
            "sid": self.sid,
            "action": "newGame",
        }
        tableinfo = post(self.url, values, "GameRoom.newgame")
        tableinfo = parsebody(list(tableinfo.values())[0])
        return Table(self, tableinfo)

    def mygames(self):
        values = {"sid": self.sid, "what": "myGames"}
        gamedata = post(self.url, values, "GameRoom.mygames")
        games = []
        for gameid, gameinfo in gamedata.items():
            if re.match(r"\d+:[wb]", gameid):
                games.append(parsebody(gameinfo))
        return games

    def opengames(self):
        values = {"sid": self.sid, "what": "join"}
        gamedata = post(self.url, values, "GameRoom.opengames")
        games = []
        for gameid, gameinfo in gamedata.items():
            if re.match(r"\d+:[wb]", gameid):
                games.append(parsebody(gameinfo))
        return games


def parseargs(args):
    parser = optparse.OptionParser(
        usage="usage: %prog [-c CONFIG] [-b BOT] [-o NAME=VALUE]... "
        "[play|move opponent|id] [side]",
        description="Interface to the Arimaa gameserver",
        epilog="".join(
            [
                "Positional arguments: ",
                "'play' or 'move' as the first argument specify whether to play ",
                "an existing full game or just one move before exiting . They ",
                "must be followed by either the name of the opponents game to ",
                "join or an explicit game number. ",
                "The side to play can be given by itself or following the ",
                "previous arguments.",
            ]
        ),
    )
    parser.add_option(
        "-c", "--config", default="gameroom.cfg", help="Configuration file to use."
    )
    parser.add_option("-b", "--bot", help="bot section to use from configuration.")
    parser.add_option(
        "-o",
        "--option",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="engine option to set for this run, after the bot section's "
        "bot_ options (may be repeated).",
    )
    options, args = parser.parse_args(args)
    ret = {}
    ret["config"] = options.config
    ret["bot"] = options.bot
    ret["engine_options"] = []
    for option in options.option:
        name, sep, value = option.partition("=")
        if not sep or not name.strip():
            raise ValueError(f"Engine option must be NAME=VALUE: {option}")
        ret["engine_options"].append((name.strip(), value.strip()))
    if len(args) < 2:
        ret.update({"against": "", "side": "b", "onemove": False})
        return ret
    first = args[1].lower()
    if len(first) == 1 and first in "wbgs":
        ret.update({"against": "", "side": first, "onemove": False})
        return ret
    if first == "play" or first == "move":
        if len(args) < 3:
            raise ValueError("Not enough arguments given for command")
        ret.update({"against": args[2].lower()})
        if len(args) > 3:
            ret["side"] = args[3].lower()
        else:
            ret["side"] = ""
        if first == "move":
            ret["onemove"] = True
        else:
            ret["onemove"] = False
        return ret
    parser.print_help()
    raise ValueError("Bad commandline arguments")


def touch_run_file(run_dir, rfile):
    filename = os.path.join(run_dir, rfile)
    run_file = open(filename, "w")
    run_file.write(f"{os.getpid()}\n")
    run_file.close()
    log.info(f"Created run file at {filename}")


def remove_run_file(run_dir, rfile):
    filename = os.path.join(run_dir, rfile)
    try:
        os.remove(filename)
    except OSError:
        pass
    log.info(f"Removed run file at {filename}")


def process_alive(pid):
    """Whether process `pid` is running, so a run file left by a bot that
    died (a crash, a reboot) doesn't count as a game in progress."""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(
                ctypes.c_void_p(handle), ctypes.byref(code)
            ):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True  # someone else's process
    except OSError:
        return False
    return True


def how_many_bots(run_dir):
    files = os.listdir(run_dir)
    count = 0
    for filename in files:
        if filename.endswith(".bot"):
            with open(os.path.join(run_dir, filename)) as run_file:
                try:
                    if process_alive(int(run_file.read())):
                        count += 1
                except ValueError:
                    pass
    return count


def already_playing(run_dir, gameid, side):
    isplaying = False
    runfn = os.path.join(run_dir, f"{gameid}{side}.bot")
    try:
        with open(runfn) as run_file:
            try:
                isplaying = process_alive(int(run_file.read()))
            except ValueError:
                pass
    except OSError:
        pass
    if isplaying:
        log.info(
            f"The file {runfn} indicates we are already playing at {gameid} "
            f"on side {side}"
        )
    return isplaying


def str_loglevel(strlevel):
    strlevel = strlevel.lower()
    if strlevel == "debug":
        return logging.DEBUG
    elif strlevel == "info":
        return logging.INFO
    elif strlevel == "warning":
        return logging.WARNING
    elif strlevel == "error":
        return logging.ERROR
    else:
        raise ValueError("Unrecognised logging level")


def shutdown_engine(engine_ctl):
    try:
        engine_ctl.quit()
    except OSError:
        pass
    for _ in range(30):
        if engine_ctl.engine.proc.poll() is not None:
            break
        time.sleep(1)
    else:
        log.warning("Engine did not exit in 30 seconds, killing process")
        try:
            if sys.platform == "win32":
                import ctypes

                handle = int(engine_ctl.engine.proc._handle)
                ctypes.windll.kernel32.TerminateProcess(handle, 0)
            else:
                os.kill(engine_ctl.engine.proc.pid, signal.SIGTERM)
        except OSError:
            # don't worry about errors when trying to kill the engine
            pass
    engine_ctl.cleanup()
    time.sleep(1)


def init_logging(config):
    aeilog = logging.getLogger("gameroom.aei")
    if config.has_section("Logging"):
        logdir = config.get("Logging", "directory")
        if not os.path.exists(logdir):
            print(f"Log directory '{logdir}' not found, attempting to create it.")
            os.makedirs(logdir)
        logfilename = f"{time.strftime('%Y%m%d-%H%M')}-{str(os.getpid())}"
        logfilename = os.path.join(logdir, logfilename)
        if config.has_option("Logging", "level"):
            loglevel = str_loglevel(config.get("Logging", "level"))
        else:
            loglevel = logging.WARN

        logging.basicConfig(
            level=loglevel,
            filename=logfilename + ".log",
            datefmt="%Y-%m-%d %H:%M:%S",
            format="%(asctime)s %(levelname)s:%(name)s:%(message)s",
        )

        if config.has_option("Logging", "console") and config.getboolean(
            "Logging", "console"
        ):
            global console
            if console is None:
                console = logging.StreamHandler()
            if config.has_option("Logging", "console_level"):
                conlevel = str_loglevel(config.get("Logging", "console_level"))
            else:
                conlevel = logging.INFO
            console.setLevel(conlevel)
            logging.getLogger("").addHandler(console)

        if config.has_option("Logging", "net_level"):
            netlevel = str_loglevel(config.get("Logging", "net_level"))
            netlog.setLevel(netlevel)

        if config.has_option("Logging", "engine_level"):
            enginelevel = str_loglevel(config.get("Logging", "engine_level"))
            enginelog.setLevel(enginelevel)

        if config.has_option("Logging", "aei_level"):
            aeilog.setLevel(str_loglevel(config.get("Logging", "aei_level")))

        positionlog.setLevel(logging.ERROR)
        if config.has_option("Logging", "log_position") and config.getboolean(
            "Logging", "log_position"
        ):
            positionlog.setLevel(logging.INFO)

        if config.has_option("Logging", "separate_net_log") and config.getboolean(
            "Logging", "separate_net_log"
        ):
            netfmt = logging.Formatter(
                fmt="%(asctime)s %(levelname)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
            nethandler = logging.FileHandler(logfilename + "-net.log")
            nethandler.setFormatter(netfmt)
            netlog.addHandler(nethandler)
            netlog.propagate = False
            log.info(
                f"Created net log file {logfilename}-net.log at level "
                f"{logging.getLevelName(netlevel)}"
            )


def run_game(options, config):
    run_dir = config.get("global", "run_dir")
    if not os.path.exists(run_dir):
        log.warning(
            f"Run file directory '{run_dir}' not found, attempting to create it."
        )
        os.makedirs(run_dir)
    bot_count = how_many_bots(run_dir)
    if bot_count >= config.getint("global", "max_bots"):
        log.info(
            f"Max number of bot limit {config.getint('global', 'max_bots')} "
            f"reached, need to wait until some bots finish."
        )
        return

    if options["bot"]:
        bot_section = options["bot"]
    else:
        bot_section = config.get("global", "default_engine")
    if config.has_option(bot_section, "communication_method"):
        com_method = config.get(bot_section, "communication_method").lower()
    else:
        com_method = "stdio"
    enginecmd = config.get(bot_section, "cmdline")

    gameid_or_opponent = options["against"]
    unknowns_caught = 0
    bot_crashes = 0
    while True:
        try:
            engine_com = aei.get_engine(com_method, enginecmd, logname="gameroom.aei")
            engine_ctl = aei.EngineController(engine_com)
        except OSError as exc:
            log.error("Could not start the engine; exception thrown: %s", exc)
            return 1

        try:
            for option in config.options(bot_section):
                if option.startswith("bot_"):
                    value = config.get(bot_section, option)
                    engine_ctl.setoption(option[4:], value)
                    log.info("Setting bot option %s = %s", option[4:], value)
            for name, value in options.get("engine_options", []):
                engine_ctl.setoption(name, value)
                log.info("Setting option %s = %s from the command line", name, value)
            resps = engine_ctl.isready()
            for response in resps:
                log_response(response, "while sending bot options")

            try:
                bot_username = config.get(bot_section, "username")
                bot_password = config.get(bot_section, "password")
            except NoOptionError:
                try:
                    bot_username = config.get("global", "username")
                    bot_password = config.get("global", "password")
                except NoOptionError:
                    log.error("Could not find username/password in config.")
                    return 1
            bot_greeting = config.get(bot_section, "greeting")

            gameroom = GameRoom(config.get("global", "gameroom_url"))
            try:
                gameroom.login(bot_username, bot_password)
            except LoginError as exc:
                log.error("Could not log in as %s: %s", bot_username, exc)
                shutdown_engine(engine_ctl)
                return 1
            side = options["side"]
            if side == "g":
                side = "w"
            elif side == "s":
                side = "b"
            table = None
            if gameid_or_opponent == "":
                log.info("Starting a new game")
                if side == "":
                    side = "b"
                timecontrol = config.get(bot_section, "timecontrol")
                rated = config.getboolean(bot_section, "rated")
                log.info(f"Will play on side {side}, using timecontrol {timecontrol}")
                table = gameroom.newgame(side, timecontrol, rated)
            else:
                # look through my games for correct opponent and side
                games = gameroom.mygames()
                for game in games:
                    if (
                        gameid_or_opponent == game["player"].lower()
                        or gameid_or_opponent == game["gid"]
                    ):
                        if (
                            side == ""
                            or side == game["side"]
                            and not already_playing(run_dir, game["gid"], game["side"])
                        ):
                            table = Table(gameroom, game)
                            log.info("Found in progress game")
                            break
                if table is None:
                    games = gameroom.opengames()
                    for game in games:
                        if (
                            gameid_or_opponent == game["player"].lower()
                            or gameid_or_opponent == game["gid"]
                        ):
                            if (
                                side == ""
                                or side == game["side"]
                                and not already_playing(
                                    run_dir, game["gid"], game["side"]
                                )
                            ):
                                table = Table(gameroom, game)
                                log.info("Found game to join")
                                break
                if table is None:
                    log.error(
                        "Could not find game against %s with side '%s'",
                        gameid_or_opponent,
                        side,
                    )
                    engine_ctl.quit()
                    engine_ctl.cleanup()
                    return 1
            # Set the game to play in to current game id in case of a restart
            gameid_or_opponent = table.gid

            if options["against"] != "":
                joinmsg = (
                    f"Joined game gid={table.gid} side={table.side}; "
                    f"against {options['against']}"
                )
            else:
                joinmsg = (
                    f"Created game gid={table.gid} side={table.side}; "
                    f"waiting for opponent"
                )
            log.info(joinmsg)
            if console is None:
                print(joinmsg)
            # force the std streams to flush so the bot starter script used
            # on the arimaa.com server can pick up the join message
            sys.stdout.flush()
            sys.stderr.flush()

            if config.has_option(bot_section, "ponder"):
                table.ponder = config.getboolean(bot_section, "ponder")
                if table.ponder:
                    log.info("Set pondering on.")
                else:
                    log.info("Set pondering off.")
            else:
                table.ponder = False
            if config.has_option("global", "min_move_time"):
                table.min_move_time = config.getint("global", "min_move_time")
                log.info("Set minimum move time to %d seconds.", table.min_move_time)
            else:
                table.min_move_time = 5
            if config.has_option("global", "min_time_left"):
                table.min_timeleft = config.getint("global", "min_time_left")
                log.info(f"Setting emergency stop time to {table.min_timeleft} seconds")
            else:
                table.min_timeleft = 5
        except HTTPError:
            # Already logged by post(); retrying won't help.
            shutdown_engine(engine_ctl)
            return 1
        except:
            shutdown_engine(engine_ctl)
            raise

        try:
            try:
                log.info("Joining game on %s side", table.side)
                table.reserveseat()
                table.sitdown()
                table.updatestate()
                engine_ctl.setoption("rated", table.state.get("rated", 1))
                try:
                    touch_run_file(run_dir, f"{table.gid}{table.side}.bot")
                    time.sleep(1)  # Give the server a small break.
                    log.info("Starting play")
                    table.playgame(engine_ctl, bot_greeting, options["onemove"])
                finally:
                    log.info("Leaving game")
                    remove_run_file(run_dir, f"{table.gid}{table.side}.bot")
                    table.leave()
                break
            finally:
                shutdown_engine(engine_ctl)
        except EngineCrashException as exc:
            bot_crashes += 1
            if bot_crashes >= 1000:
                log.error("Bot engine crashed 1000 times, giving up.")
                return 2
            log.error("Bot engine crashed (%s), restarting.", exc.args[0])
            time.sleep(1)
        except Exception:
            unknowns_caught += 1
            if unknowns_caught > 5:
                log.error(
                    f"Caught 6 unknown exceptions, giving up.\n{traceback.format_exc()}"
                )
                return 2
            log.error(
                f"Caught unkown exception #{unknowns_caught}, restarting.\n"
                f"{traceback.format_exc()}"
            )
            time.sleep(2)


def main(args=sys.argv):
    """Main entry for script.

    Parses the command line. Reads 'gameroom.cfg' for the configuration.
    Starts the engine and gives it any initial configuration. Joins or creates
    the specified game. Then finally controls the engine passing it the game
    information and sending engine responses back to the server.

    """
    try:
        options = parseargs(args)
    except ValueError:
        print(f"Command not understood '{' '.join(args[1:])}'")
        return 2

    config = ConfigParser()
    config_filename = options["config"]
    files_read = config.read(config_filename)
    if len(files_read) == 0:
        print(f"Could not open '{config_filename}'")
        print("this file must be readable and contain the configuration")
        print("for connecting to the gameroom.")
        return 1

    init_logging(config)
    return run_game(options, config)


if __name__ == "__main__":
    sys.exit(main())
