import errno
import os.path
import socket
import sys
import time
import unittest
from unittest import mock

from pyrimaa import aei, board, gameroom
from pyrimaa.aei import EngineController, EngineException, EngineResponse
from pyrimaa.gameroom import process_alive


class MockEngine:
    def __init__(self, expected):
        self.log = None
        self.expected = expected
        self.event = 0
        self._closed = False

    def is_running(self):
        return False if self._closed else True

    def send(self, msg):
        if self._closed:
            raise Exception("Mock engine send called after cleanup.")
        expected = self.expected[self.event]
        if expected[0] == "raise":
            self.event += 1
            raise expected[1]
        if expected[0] != "s":
            raise Exception(f"Mock engine send called when expecting, {expected}")
        if msg.rstrip() != expected[1]:
            raise Exception(
                f"Mock engine send called with unexpected message ({msg}) "
                f"expected ({expected[1]})."
            )
        self.event += 1

    def readline(self, timeout=None):
        if self._closed:
            raise Exception("Mock engine readline called after cleanup.")
        expected = self.expected[self.event]
        if expected[0] != "r":
            raise Exception(
                f"Mock engine readline called when expecting, {expected[1]}"
            )
        self.event += 1
        return expected[1]

    def waitfor(self, msg, timeout=0.5):
        if self._closed:
            raise Exception("Mock engine waitfor called after cleanup.")
        msg = msg.rstrip()
        expected = self.expected[self.event]
        if expected[0] not in ["r", "raise"]:
            raise Exception(f"Mock engine waitfor called when expecting, {expected}")
        responses = []
        while expected[0] == "r" and expected[1] != msg:
            responses.append(expected[1])
            self.event += 1
            expected = self.expected[self.event]
        if expected[0] == "r" and msg == expected[1]:
            responses.append(expected[1])
        elif expected[0] == "send_response":
            pass
        elif expected[0] == "raise":
            self.event += 1
            raise expected[1]()
        else:
            raise Exception(
                f"Mock engine waitfor called with unexpected message ({msg})"
            )
        self.event += 1
        return responses

    def cleanup(self):
        if self._closed:
            raise Exception("Mock engine cleanup called multiple times.")
        self._closed = True


class MockLog:
    def __init__(self):
        self.debugging = ""
        self.information = ""
        self.warning = ""

    def debug(self, message):
        self.debugging += message + "\n"

    def info(self, message):
        self.information += message + "\n"

    def warn(self, message):
        self.warning += message + "\n"


protocol0 = [
    ("s", "aei"),
    ("r", "id name Mock0"),
    ("r", "id author Janzert"),
    ("r", "aeiok"),
    ("s", "isready"),
    ("r", "readyok"),
    ("s", "newgame"),
    (
        "s",
        "setposition w "
        "[rrrrrrrrdhcemchd                                DHCMECHDRRRRRRRR]",
    ),
]

bad_protocol = [
    ("s", "aei"),
    ("r", "protocol-version abc"),
    ("r", "id name Mock"),
    ("r", "id author Janzert"),
    ("r", "aeiok"),
    ("s", "isready"),
    ("r", "readyok"),
    ("s", "newgame"),
    (
        "s",
        "setposition g "
        "[rrrrrrrrdhcemchd                                DHCMECHDRRRRRRRR]",
    ),
    ("s", "go"),
    ("s", "stop"),
    ("s", "quit"),
]

protocol1 = [
    ("s", "aei"),
    ("r", "protocol-version 1"),
    ("r", "id name Mock"),
    ("r", "id author Janzert"),
    ("r", "aeiok"),
    ("s", "isready"),
    ("r", "log Engine running"),
    ("r", "readyok"),
    ("r", ""),
    ("r", "log Engine initialized"),
    ("s", "setoption name depth value 4"),
    ("s", "newgame"),
    (
        "s",
        "setposition g "
        "[rrrrrrrrdhcemchd                                DHCMECHDRRRRRRRR]",
    ),
    ("s", "go"),
    ("s", "stop"),
    ("r", "info depth 4"),
    ("r", "bestmove Hb2n Ed2n"),
    ("s", "makemove Hb2n Ed2n"),
    ("s", "go ponder"),
    ("s", "quit"),
]

bad_isready_response = [
    ("s", "aei"),
    ("r", "protocol-version 1"),
    ("r", "id name Mock"),
    ("r", "id author Janzert"),
    ("r", "aeiok"),
    ("s", "isready"),
    ("r", "readyok"),
    ("s", "newgame"),
    ("s", "isready"),
    ("r", "log Engine shutting down"),
    ("send_response",),
]

aeiok_timeout = [
    ("s", "aei"),
    ("raise", socket.timeout),
]

aei_send_error = [
    ("raise", IOError),
]


class EngineControllerTest(unittest.TestCase):
    def test_protocol_versions(self):
        eng = MockEngine(protocol0)
        ctl = EngineController(eng)
        self.assertEqual(ctl.ident["name"], "Mock0")
        self.assertEqual(ctl.ident["author"], "Janzert")
        self.assertEqual(ctl.protocol_version, 0)
        ctl.newgame()
        pos = board.Position(board.Color.GOLD, 4, board.BASIC_SETUP)
        ctl.setposition(pos)
        ctl.cleanup()
        # bad protocol version
        eng = MockEngine(bad_protocol)
        eng.log = MockLog()
        ctl = EngineController(eng)
        self.assertIn("Unrecognized protocol version", eng.log.warning)
        pos = board.Position(board.Color.GOLD, 4, board.BASIC_SETUP)
        ctl.newgame()
        ctl.setposition(pos)
        ctl.go()
        ctl.stop()
        ctl.quit()

    def test_controller(self):
        eng = MockEngine(protocol1)
        ctl = EngineController(eng)
        self.assertEqual(ctl.ident["name"], "Mock")
        self.assertEqual(ctl.ident["author"], "Janzert")
        self.assertEqual(ctl.protocol_version, 1)
        self.assertEqual(ctl.is_running(), True)
        self.assertRaises(socket.timeout, ctl.get_response)
        resp = ctl.get_response()
        self.assertIsInstance(resp, EngineResponse)
        self.assertEqual(resp.type, "log")
        self.assertEqual(
            resp.message, eng.expected[eng.event - 1][1].split("log ", 1)[1]
        )
        ctl.setoption("depth", 4)
        ctl.newgame()
        pos = board.Position(board.Color.GOLD, 4, board.BASIC_SETUP)
        ctl.setposition(pos)
        ctl.go()
        ctl.stop()
        resp = ctl.get_response()
        self.assertEqual(resp.type, "info")
        self.assertEqual(
            resp.message, eng.expected[eng.event - 1][1].split("info ", 1)[1]
        )
        resp = ctl.get_response()
        self.assertEqual(resp.type, "bestmove")
        self.assertEqual(
            resp.move, eng.expected[eng.event - 1][1].split("bestmove ", 1)[1]
        )
        ctl.makemove("Hb2n Ed2n")
        ctl.go("ponder")
        ctl.quit()
        ctl.cleanup()
        # bad response to isready
        eng = MockEngine(bad_isready_response)
        ctl = EngineController(eng)
        ctl.newgame()
        self.assertRaises(EngineException, ctl.isready)
        # timeout waiting for aeiok
        eng = MockEngine(aeiok_timeout)
        self.assertRaises(EngineException, EngineController, eng)
        # IOError sending aei
        eng = MockEngine(aei_send_error)
        self.assertRaises(EngineException, EngineController, eng)

    def test_isready_skips_blank_lines(self):
        eng = MockEngine(
            [
                ("s", "aei"),
                ("r", "protocol-version 1"),
                ("r", "aeiok"),
                ("s", "isready"),
                ("r", "readyok"),
                ("s", "isready"),
                ("r", "log Warning: Unrecognized option received: tcsetup"),
                ("r", ""),
                ("r", "readyok"),
            ]
        )
        ctl = EngineController(eng)
        responses = ctl.isready()
        self.assertEqual([r.type for r in responses], ["log"])

    def _check_engine(self, eng):
        self.assertEqual(eng.is_running(), True)
        eng.send("aei\n")
        response = eng.waitfor("aeiok")
        self.assertEqual(response[-1], "aeiok")
        self.assertRaises(socket.timeout, eng.readline, timeout=0.05)
        eng.send("isready\n")
        response = eng.readline()
        self.assertEqual(response, "readyok")
        eng.send("quit\n")
        eng.waitfor("log")
        self.assertRaises(EngineException, eng.waitfor, "invalid", timeout=0.05)
        eng.cleanup()
        self.assertEqual(eng.active, False)

    def test_stdioengine(self):
        eng = aei.get_engine("stdio", "simple_engine")
        self.assertIsInstance(eng, aei.StdioEngine)
        self._check_engine(eng)
        eng = aei.get_engine("stdio", "simple_engine", "aei")
        self._check_engine(eng)

    def _start_hanging_engine(self):
        """An engine that answers aei and then hangs: it ignores quit, the
        end of its input and SIGTERM. The shell has more to run after it, so
        no shell replaces itself with the engine. Returns it and its pid."""
        script = os.path.join(os.path.dirname(__file__), "hanging_engine.py")
        eng = aei.get_engine("stdio", f"{sys.executable} {script} && echo done")
        eng.send("aei\n")
        lines = eng.waitfor("aeiok", timeout=15)
        pid = int(next(line for line in lines if line.startswith("id pid")).split()[2])
        self.addCleanup(self._kill, pid)
        self.assertNotEqual(pid, eng.proc.pid)
        self.assertTrue(process_alive(pid))
        return eng, pid

    def _kill(self, pid):
        if process_alive(pid):
            os.kill(pid, 9)

    def assertGone(self, pid):
        end = time.time() + 5
        while process_alive(pid) and time.time() < end:
            time.sleep(0.05)
        self.assertFalse(process_alive(pid))

    @mock.patch("pyrimaa.aei.STOP_TIME", 0.5)
    def test_cleanup_stops_hanging_engine_behind_the_shell(self):
        eng, pid = self._start_hanging_engine()
        start = time.time()
        eng.cleanup()
        self.assertLess(time.time() - start, 10)
        self.assertGone(pid)
        self.assertFalse(eng.is_running())
        self.assertFalse(eng.proc_com.is_alive())

    @mock.patch("pyrimaa.aei.STOP_TIME", 0.5)
    def test_gameroom_shutdown_stops_hanging_engine(self):
        eng, pid = self._start_hanging_engine()
        controller = mock.Mock(engine=eng, cleanup=eng.cleanup)
        with mock.patch("pyrimaa.gameroom.time"):  # no 30 second wait
            with self.assertLogs("gameroom", "WARNING"):
                gameroom.shutdown_engine(controller)
        self.assertGone(pid)

    def test_cleanup_leaves_other_processes_alone(self):
        other, other_pid = self._start_hanging_engine()
        eng, pid = self._start_hanging_engine()
        with mock.patch("pyrimaa.aei.STOP_TIME", 0.5):
            eng.cleanup()
            self.assertGone(pid)
            self.assertTrue(process_alive(other_pid))
            self.assertTrue(other.is_running())
            other.cleanup()
        self.assertGone(other_pid)

    @unittest.skipUnless(sys.platform == "win32", "Windows process ids")
    def test_windows_older_process_is_not_a_child(self):
        # A reused process id: the older process looks like the newer's child.
        older, older_pid = self._start_hanging_engine()
        newer, newer_pid = self._start_hanging_engine()
        children = aei._get_child_pids()
        children[newer.proc.pid].append(older.proc.pid)
        aei._kill_proc_tree(newer.proc.pid, children)
        self.assertGone(newer_pid)
        self.assertTrue(process_alive(older_pid))
        newer.cleanup()
        older.cleanup()
        self.assertGone(older_pid)

    def test_socketengine(self):
        path = os.path.dirname(__file__)
        adapter_path = os.path.join(path, "socketadapter.py")
        adapter_cmd = f"{sys.executable} {adapter_path}"
        eng = aei.get_engine("socket", adapter_cmd)
        self.assertIsInstance(eng, aei.SocketEngine)
        self._check_engine(eng)
        eng = aei.get_engine("socket", adapter_cmd, "aei")
        self.assertIsInstance(eng, aei.SocketEngine)
        self._check_engine(eng)
        eng = aei.get_engine("2008cc", adapter_cmd + " --legacy")
        self._check_engine(eng)

    def test_socketengine_port_in_use(self):
        # SocketEngine listens on 40015 and moves to the next port while the
        # address is in use. The error number for that differs by platform.
        path = os.path.dirname(__file__)
        adapter_cmd = f"{sys.executable} {os.path.join(path, 'socketadapter.py')}"
        real_socket = socket.socket

        class FirstPortInUse(real_socket):
            def bind(self, address):
                if address[1] == 40015:
                    raise OSError(errno.EADDRINUSE, os.strerror(errno.EADDRINUSE))
                return super().bind(address)

        with mock.patch.object(aei.socket, "socket", FirstPortInUse):
            eng = aei.get_engine("socket", adapter_cmd)
        self.assertNotEqual(eng.sock.getsockname()[1], 40015)
        self._check_engine(eng)
