import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from configparser import ConfigParser
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl

from pyrimaa import gameroom

GR_URL = "http://arimaa.example/arimaa/gameroom"
LOBBY_URL = GR_URL + "/bot1gr.cgi"


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body.encode("utf-8")


class FakeServer:
    """Stands in for urlopen, answering each request with a canned reply.

    `replies` maps an action (or `what`) value to a reply body or to an
    exception instance to raise.
    """

    def __init__(self, replies):
        self.replies = replies
        self.requests = []

    def __call__(self, req):
        values = dict(parse_qsl(req.data.decode("utf-8")))
        self.requests.append((req, values))
        reply = self.replies[values.get("action", values.get("what"))]
        if isinstance(reply, Exception):
            raise reply
        return FakeResponse(reply)

    def actions(self):
        return [v.get("action", v.get("what")) for _, v in self.requests]


def game_entry(gid, side, player):
    """A game list entry as the bot lobby sends it, keyed <gid>:<side>."""
    return f"{gid}:{side}=gid={gid}%13side={side}%13player={player}%13"


def dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", ""])
    proc.wait()
    return proc.pid


class ParseTest(unittest.TestCase):
    def test_unquote(self):
        self.assertEqual(gameroom.unquote("a%13b%25c"), "a\nb%c")

    def test_parsebody(self):
        body = "&junkvar=xxxx\nsid=abc\nnote=1+1=2\nnovalue\n=noname\n--END--\n"
        self.assertEqual(
            gameroom.parsebody(body),
            {"&junkvar": "xxxx", "sid": "abc", "note": "1+1=2"},
        )

    def test_parsebody_nested(self):
        outer = gameroom.parsebody(game_entry("12", "w", "bot_x"))
        self.assertEqual(
            gameroom.parsebody(outer["12:w"]),
            {"gid": "12", "side": "w", "player": "bot_x"},
        )


class ParseArgsTest(unittest.TestCase):
    def test_defaults(self):
        opts = gameroom.parseargs(["gameroom"])
        self.assertEqual(opts["config"], "gameroom.cfg")
        self.assertEqual(opts["against"], "")
        self.assertEqual(opts["side"], "b")
        self.assertFalse(opts["onemove"])

    def test_side_only(self):
        opts = gameroom.parseargs(["gameroom", "-c", "x.cfg", "g"])
        self.assertEqual(opts["config"], "x.cfg")
        self.assertEqual(opts["side"], "g")

    def test_play_and_move(self):
        opts = gameroom.parseargs(["gameroom", "play", "Bot_Foo", "s"])
        self.assertEqual(opts["against"], "bot_foo")
        self.assertEqual(opts["side"], "s")
        self.assertFalse(opts["onemove"])
        opts = gameroom.parseargs(["gameroom", "move", "1234"])
        self.assertEqual(opts["against"], "1234")
        self.assertEqual(opts["side"], "")
        self.assertTrue(opts["onemove"])

    def test_engine_options(self):
        opts = gameroom.parseargs(
            [
                "gameroom",
                "-o",
                "pace_move=15",
                "--option",
                " pace_reserve = 2m ",
                "play",
                "1234",
            ]
        )
        self.assertEqual(
            opts["engine_options"], [("pace_move", "15"), ("pace_reserve", "2m")]
        )
        self.assertEqual(opts["against"], "1234")
        self.assertEqual(gameroom.parseargs(["gameroom"])["engine_options"], [])
        self.assertRaises(ValueError, gameroom.parseargs, ["gameroom", "-o", "pace"])
        self.assertRaises(ValueError, gameroom.parseargs, ["gameroom", "-o", "=1"])

    def test_bad_args(self):
        with mock.patch("sys.stdout"):
            self.assertRaises(ValueError, gameroom.parseargs, ["gameroom", "play"])
            self.assertRaises(ValueError, gameroom.parseargs, ["gameroom", "x"])


@mock.patch("pyrimaa.gameroom.time.sleep")
class PostTest(unittest.TestCase):
    def test_sends_referer_and_parses_reply(self, _sleep):
        server = FakeServer({"login": "sid=abc\n--END--\n"})
        with mock.patch("pyrimaa.gameroom.urlopen", server):
            info = gameroom.post(LOBBY_URL, {"action": "login", "username": "u"})
        self.assertEqual(info, {"sid": "abc"})
        req, values = server.requests[0]
        # arimaa.com answers 404 unless the Referer is a gameroom page.
        self.assertEqual(req.get_header("Referer"), LOBBY_URL)
        self.assertEqual(values, {"action": "login", "username": "u"})

    def test_unknown_session_raises(self, _sleep):
        server = FakeServer({"move": "error=Gameserver: Invalid Session Id\n"})
        with mock.patch("pyrimaa.gameroom.urlopen", server):
            with self.assertLogs("gameroom", "ERROR"):
                self.assertRaises(
                    ValueError, gameroom.post, LOBBY_URL, {"action": "move"}
                )

    def test_empty_reply_retried_five_times(self, sleep):
        server = FakeServer({"x": ""})
        with mock.patch("pyrimaa.gameroom.urlopen", server):
            self.assertEqual(gameroom.post(LOBBY_URL, {"action": "x"}), {})
        self.assertEqual(len(server.requests), 5)
        self.assertEqual(sleep.call_count, 4)

    def test_windows_connect_timeout_retried(self, _sleep):
        timeout = URLError(socket.gaierror(10060, "timed out"))
        replies = iter([timeout, timeout, FakeResponse("ok=1\n")])

        def urlopen(req):
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        with mock.patch("pyrimaa.gameroom.urlopen", urlopen):
            self.assertEqual(gameroom.post(LOBBY_URL, {"action": "x"}), {"ok": "1"})

    def test_refused_connection_retried(self, _sleep):
        refused = URLError(ConnectionRefusedError(10061, "refused"))
        replies = iter([refused, refused, FakeResponse("ok=1\n")])

        def urlopen(req):
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        with mock.patch("pyrimaa.gameroom.urlopen", urlopen):
            self.assertEqual(gameroom.post(LOBBY_URL, {"action": "x"}), {"ok": "1"})

    def test_other_lookup_error_raised(self, _sleep):
        err = URLError(socket.gaierror(-2, "Name or service not known"))
        server = FakeServer({"x": err})
        with mock.patch("pyrimaa.gameroom.urlopen", server):
            with self.assertRaises(URLError) as ctx:
                gameroom.post(LOBBY_URL, {"action": "x"})
        self.assertIs(ctx.exception, err)
        self.assertEqual(len(server.requests), 1)

    def test_http_error_logged_and_raised(self, _sleep):
        server = FakeServer({"x": HTTPError(LOBBY_URL, 404, "Not Found", {}, None)})
        with mock.patch("pyrimaa.gameroom.urlopen", server):
            with self.assertLogs("gameroom", "ERROR") as logs:
                self.assertRaises(HTTPError, gameroom.post, LOBBY_URL, {"action": "x"})
        self.assertIn("HTTP 404", logs.output[0])
        self.assertIn("refusing", logs.output[0])
        self.assertEqual(len(server.requests), 1)


@mock.patch("pyrimaa.gameroom.time.sleep")
class GameRoomTest(unittest.TestCase):
    def test_url(self, _sleep):
        self.assertEqual(gameroom.GameRoom(GR_URL).url, LOBBY_URL)
        self.assertEqual(gameroom.GameRoom(GR_URL + "/").url, LOBBY_URL)

    def test_login(self, _sleep):
        server = FakeServer({"login": "sid=abc\n"})
        room = gameroom.GameRoom(GR_URL)
        with mock.patch("pyrimaa.gameroom.urlopen", server):
            room.login("bot_x", "pw")
        self.assertEqual(room.sid, "abc")
        _, values = server.requests[0]
        self.assertEqual(values["username"], "bot_x")
        self.assertEqual(values["password"], "pw")

    def test_login_refused(self, _sleep):
        msg = "Gameroom: Problem with Password. Does not match the expected value."
        server = FakeServer({"login": f"error={msg}\n"})
        room = gameroom.GameRoom(GR_URL)
        with mock.patch("pyrimaa.gameroom.urlopen", server):
            with self.assertLogs("gameroom", "ERROR"):
                with self.assertRaises(gameroom.LoginError) as ctx:
                    room.login("bot_x", "wrong")
        self.assertEqual(str(ctx.exception), msg)
        self.assertIsNone(room.sid)

    def test_logout_before_login(self, _sleep):
        room = gameroom.GameRoom(GR_URL)
        with self.assertLogs("gameroom", "WARNING"):
            self.assertEqual(room.logout(), "0")

    def test_game_lists(self, _sleep):
        server = FakeServer(
            {
                "myGames": game_entry("12", "w", "bot_a") + "\nnum=1\n",
                "join": game_entry("13", "b", "bot_b")
                + "\n"
                + game_entry("14", "w", "bot_c")
                + "\nnum=2\n",
            }
        )
        room = gameroom.GameRoom(GR_URL)
        room.sid = "abc"
        with mock.patch("pyrimaa.gameroom.urlopen", server):
            mine = room.mygames()
            open_games = room.opengames()
        self.assertEqual(mine, [{"gid": "12", "side": "w", "player": "bot_a"}])
        self.assertEqual([g["gid"] for g in open_games], ["13", "14"])

    def test_newgame_bad_side(self, _sleep):
        room = gameroom.GameRoom(GR_URL)
        self.assertRaises(ValueError, room.newgame, "g")


class TableTimeTest(unittest.TestCase):
    """The time control sent to the engine and the turn's stop time."""

    def setUp(self):
        self.table = gameroom.Table(None, {"gid": "1", "side": "w"})
        self.table.engine = mock.Mock()

    def test_sends_tcsetup_once(self):
        state = {"tcmove": "15", "tcreserve": "60", "tcturntime": "0"}
        self.table._update_timecontrol(state)
        self.table._update_timecontrol(state)
        calls = self.table.engine.setoption.call_args_list
        self.assertEqual(calls.count(mock.call("tcsetup", 60)), 1)
        self.assertIn(mock.call("tcmove", "15"), calls)
        self.assertEqual(len(calls), 4)

    def test_empty_percent_sent_as_zero(self):
        self.table._update_timecontrol({"tcmove": "3", "tcpercent": ""})
        self.assertIn(
            mock.call("tcpercent", "0"), self.table.engine.setoption.call_args_list
        )
        self.table.engine.setoption.reset_mock()
        self.table._update_timecontrol({"tcmove": "3", "tcpercent": ""})
        self.table.engine.setoption.assert_not_called()

    def test_setup_gets_a_minute(self):
        for ply in ("0", "1"):
            state = {"tcmove": "15", "plycount": ply}
            self.assertEqual(gameroom.Table._turn_move_time(state), 60)
            self.assertEqual(gameroom.Table._stop_time(state, 1000, 30), 1090)
        state = {"tcmove": "15", "plycount": "2"}
        self.assertEqual(gameroom.Table._turn_move_time(state), 15)
        self.assertEqual(gameroom.Table._stop_time(state, 1000, 30), 1045)
        slow = {"tcmove": "120", "plycount": "0"}
        self.assertEqual(gameroom.Table._turn_move_time(slow), 120)

    def test_turntime_does_not_cut_the_setup_minute(self):
        setup = {"tcmove": "15", "plycount": "0", "tcturntime": "30"}
        self.assertEqual(gameroom.Table._stop_time(setup, 1000, 60), 1060)
        setup["tcturntime"] = "90"
        self.assertEqual(gameroom.Table._stop_time(setup, 1000, 60), 1090)
        move = {"tcmove": "15", "plycount": "4", "tcturntime": "30"}
        self.assertEqual(gameroom.Table._stop_time(move, 1000, 60), 1030)
        move["tcturntime"] = "0"  # no limit
        self.assertEqual(gameroom.Table._stop_time(move, 1000, 60), 1075)


class OpponentPollingTest(unittest.TestCase):
    """When the server is asked for the opponent's move."""

    def requests(self, movetime, thinks, moveused=0, trip=0.2, held=None):
        """The (send time, hold) of each request while the opponent thinks,
        with a server that answers a held request after `held` seconds, or
        the whole hold."""
        now = 0
        polling = gameroom.OpponentPolling(movetime, moveused, now)
        sent = []
        while now < thinks:
            delay, hold = polling.next(now)
            now += delay
            sent.append((now, hold))
            now += trip + (hold if held is None else min(hold, held))
        return sent

    def test_fast_moves_polled_at_intervals_from_the_start(self):
        for movetime in (3, 4, 5):
            sent = self.requests(movetime, 5)
            self.assertTrue(all(hold == 0 for _, hold in sent), sent)
            self.assertEqual([at for at, _ in sent], [i / 2 for i in range(1, 11)])

    def test_slow_reply_is_not_followed_by_a_burst(self):
        sent = self.requests(3, 6, trip=1.2)
        gaps = [b[0] - a[0] for a, b in zip(sent, sent[1:])]
        self.assertTrue(all(gap >= 1.2 - 1e-9 for gap in gaps), gaps)

    def test_longer_moves_held_first(self):
        sent = self.requests(15, 14)
        self.assertEqual(sent[0], (0.5, 9))
        self.assertTrue(all(hold == 0 for _, hold in sent[1:]), sent)
        self.assertLess(len(sent), 12)

    def test_early_answer_is_held_again(self):
        sent = self.requests(60, 50, held=20)
        self.assertEqual([hold for _, hold in sent], [54, 34, 14])

    def test_time_already_used_shortens_the_hold(self):
        self.assertEqual(self.requests(60, 1, moveused=20)[0][1], 34)
        self.assertEqual(self.requests(60, 1, moveused=90)[0][1], 0)

    def test_long_think_goes_back_to_holding(self):
        for movetime, held in ((3, 3), (60, 15)):
            sent = self.requests(movetime, 300)
            quick = [at for at, hold in sent if hold == 0]
            self.assertLessEqual(len(quick), 21)
            late = [hold for at, hold in sent if at > quick[-1]]
            self.assertGreater(len(late), 5)
            self.assertEqual(set(late), {held})


class PlayGameTest(unittest.TestCase):
    """The play loop, with the server's states given in order."""

    over = {"result": "wt", "finishedId": "5", "position": ""}

    def play(self, side, states):
        """Play through `states`; returns how long each request asked the
        server to hold it."""
        table = gameroom.Table(None, {"gid": "1", "side": side})
        table.updatestate = mock.Mock(side_effect=states)
        table.chat = table.startgame = mock.Mock()
        engine = mock.Mock()
        engine.isready.return_value = []
        engine.engine.proc.poll.return_value = None
        engine.get_response.side_effect = socket.timeout
        clock = [1000.0]

        def sleep(seconds):
            clock[0] += seconds

        with mock.patch("pyrimaa.gameroom.time") as time:
            time.time.side_effect = lambda: clock[0]
            time.sleep.side_effect = sleep
            table.playgame(engine, "hi")
        waits = [
            call[0][0] if call[0] else 0 for call in table.updatestate.call_args_list
        ]
        return waits, clock[0] - 1000

    def test_waits_for_an_opponent_without_a_time_control(self):
        waits, _ = self.play("w", [{"turn": "w"}, self.over])
        self.assertEqual(waits, [0, 300])

    def test_opponents_turn_polled_by_time_control(self):
        thinking = {
            "turn": "w",
            "plycount": "4",
            "starttime": "1",
            "wplayer": "* Someone",
            "brating": "1500",
            "wrating": "1500",
            "tcmove": "3",
        }
        waits, slept = self.play("b", [thinking] * 5 + [self.over])
        self.assertEqual(waits, [0] * 6)
        self.assertEqual(slept, 2.5)
        slow = dict(thinking, tcmove="60")
        waits, _ = self.play("b", [slow, slow, self.over])
        self.assertEqual(waits, [0, 54, 54])


class OpponentWaitTest(unittest.TestCase):
    """Waiting for the opponent to sit before the game starts."""

    def setUp(self):
        self.table = gameroom.Table(None, {"gid": "1", "side": "b"})

    def test_awaiting_only_before_start_and_while_absent(self):
        waiting = {"turn": "w", "starttime": "", "wpresent": "0"}
        self.assertTrue(self.table._awaiting_opponent(waiting, "w"))
        for change in (
            {"wpresent": "1795925497"},
            {"starttime": "1795925526"},
            {"turn": "b"},
            {"result": "wt"},
        ):
            state = dict(waiting, **change)
            self.assertFalse(self.table._awaiting_opponent(state, "w"), change)

    @mock.patch("pyrimaa.gameroom.time.sleep")
    def test_setup_ends_the_wait_while_opponent_looks_absent(self, sleep):
        # Game 540436: gold set up while its presence flag read 0, and the
        # bot didn't see the setup until the flag came back 2m15s later.
        before = {"turn": "w", "starttime": "", "wpresent": "0"}
        setup = {"turn": "b", "starttime": "1795925526", "wpresent": "0"}
        self.table.updatestate = mock.Mock(side_effect=[before, setup])
        state = self.table._wait_for_opponent(before, "w", gameroom.time.time())
        self.assertIs(state, setup)
        self.assertEqual(self.table.updatestate.call_count, 2)
        self.assertEqual(sleep.call_count, 2)

    @mock.patch("pyrimaa.gameroom.time.sleep")
    def test_gives_up_after_five_minutes(self, _sleep):
        before = {"turn": "w", "starttime": "", "wpresent": "0"}
        self.table.updatestate = mock.Mock(return_value=before)
        since = gameroom.time.time() - 5 * 60
        state = self.table._wait_for_opponent(before, "w", since)
        self.assertTrue(self.table._awaiting_opponent(state, "w"))
        self.table.updatestate.assert_not_called()


class RunFileTest(unittest.TestCase):
    def setUp(self):
        self.run_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.run_dir)

    def write_run_file(self, name, content):
        with open(os.path.join(self.run_dir, name), "w") as f:
            f.write(content)

    def test_touch_and_remove(self):
        with self.assertLogs("gameroom", "INFO"):
            gameroom.touch_run_file(self.run_dir, "5w.bot")
        with open(os.path.join(self.run_dir, "5w.bot")) as f:
            self.assertEqual(int(f.read()), os.getpid())
        with self.assertLogs("gameroom", "INFO"):
            gameroom.remove_run_file(self.run_dir, "5w.bot")
        self.assertEqual(os.listdir(self.run_dir), [])

    def test_how_many_bots(self):
        self.write_run_file("1w.bot", f"{os.getpid()}\n")
        self.write_run_file("2b.bot", f"{os.getpid()}\n")
        self.write_run_file("3w.bot", "not a pid\n")
        self.write_run_file("notes.txt", f"{os.getpid()}\n")
        self.write_run_file("4w.bot", f"{dead_pid()}\n")
        self.assertEqual(gameroom.how_many_bots(self.run_dir), 2)

    def test_already_playing_live_process(self):
        self.write_run_file("7w.bot", f"{os.getpid()}\n")
        with self.assertLogs("gameroom", "INFO") as logs:
            self.assertTrue(gameroom.already_playing(self.run_dir, "7", "w"))
        self.assertIn("already playing", logs.output[0])

    def test_already_playing_no_run_file(self):
        with mock.patch.object(gameroom.log, "info") as info:
            self.assertFalse(gameroom.already_playing(self.run_dir, "7", "w"))
        info.assert_not_called()

    def test_already_playing_bad_run_file(self):
        self.write_run_file("7w.bot", "not a pid\n")
        self.assertFalse(gameroom.already_playing(self.run_dir, "7", "w"))

    def test_already_playing_dead_process(self):
        self.write_run_file("7w.bot", f"{dead_pid()}\n")
        with mock.patch.object(gameroom.log, "info") as info:
            self.assertFalse(gameroom.already_playing(self.run_dir, "7", "w"))
        info.assert_not_called()


@mock.patch("pyrimaa.gameroom.time.sleep")
class RunGameTest(unittest.TestCase):
    """run_game up to the point of joining, with a fake engine and server."""

    def setUp(self):
        self.run_dir = tempfile.mkdtemp()
        self.config = ConfigParser()
        self.config.read_dict(
            {
                "global": {
                    "gameroom_url": GR_URL,
                    "run_dir": self.run_dir,
                    "max_bots": "2",
                    "default_engine": "bot",
                    "username": "bot_x",
                    "password": "pw",
                },
                "bot": {
                    "cmdline": "unused",
                    "greeting": "hi",
                    "timecontrol": "30s/1m",
                    "rated": "False",
                },
            }
        )
        self.engine_ctl = mock.MagicMock()
        self.engine_ctl.isready.return_value = []
        self.engine_ctl.engine.proc.poll.return_value = 0
        patches = [
            mock.patch("pyrimaa.gameroom.aei.get_engine"),
            mock.patch(
                "pyrimaa.gameroom.aei.EngineController",
                return_value=self.engine_ctl,
            ),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        shutil.rmtree(self.run_dir)

    def run_game(self, server, against="", side="w"):
        options = {"bot": None, "against": against, "side": side, "onemove": False}
        with mock.patch("pyrimaa.gameroom.urlopen", server):
            return gameroom.run_game(options, self.config)

    def test_login_refused(self, _sleep):
        server = FakeServer({"login": "error=Gameroom: Problem with Password.\n"})
        with self.assertLogs("gameroom", "ERROR") as logs:
            self.assertEqual(self.run_game(server), 1)
        self.assertTrue(any("Could not log in as bot_x" in m for m in logs.output))
        self.assertEqual(server.actions(), ["login"])
        self.engine_ctl.quit.assert_called_once()
        self.engine_ctl.cleanup.assert_called_once()

    def test_http_error_at_login(self, _sleep):
        server = FakeServer({"login": HTTPError(LOBBY_URL, 404, "Not Found", {}, None)})
        with self.assertLogs("gameroom", "ERROR") as logs:
            self.assertEqual(self.run_game(server), 1)
        self.assertIn("HTTP 404", logs.output[0])
        self.assertEqual(server.actions(), ["login"])
        self.engine_ctl.quit.assert_called_once()
        self.engine_ctl.cleanup.assert_called_once()

    def test_skips_game_another_process_is_playing(self, _sleep):
        with open(os.path.join(self.run_dir, "12w.bot"), "w") as f:
            f.write(f"{os.getpid()}\n")
        server = FakeServer(
            {
                "login": "sid=abc\n",
                "myGames": game_entry("12", "w", "bot_a") + "\n",
                "join": "num=0\n",
            }
        )
        with self.assertLogs("gameroom", "INFO") as logs:
            self.assertEqual(self.run_game(server, against="12"), 1)
        self.assertTrue(any("already playing" in m for m in logs.output))
        self.assertTrue(any("Could not find game" in m for m in logs.output))
        self.assertEqual(server.actions(), ["login", "myGames", "join"])


if __name__ == "__main__":
    unittest.main()
