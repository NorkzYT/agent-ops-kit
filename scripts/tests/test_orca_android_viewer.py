"""Exercise the viewer without touching a device."""
import http.client
import json
from pathlib import Path
import sys
from threading import Thread
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "android-viewer"))
import viewer
sys.path.pop(0)


class LocalDisplay(unittest.TestCase):
    def test_renew_stream_before_returning_a_blank_frame(self):
        with patch.object(viewer, "select", return_value=([], 10, 12)):
            display = viewer.Display("adb", "emulator-5554")
        display.worker = Mock()
        display.frame = b"before"

        def wait_for_frame(predicate, timeout):
            if display.frame == b"before":
                display.frame = display.worker = None
            else:
                display.frame = b"after"
            return predicate()

        with patch.object(display.condition, "wait_for", side_effect=wait_for_frame), \
                patch.object(viewer.threading, "Thread") as thread:
            self.assertEqual(display.next(), b"after")
            thread.return_value.start.assert_called_once()

    def test_single_transport(self):
        devices = "emulator-5554 device product:test transport_id:17\n"
        with patch.object(viewer.subprocess, "check_output", side_effect=[
                devices, "Physical size: 800x1200", "emulator-5556", devices]):
            display = viewer.Display("adb", "emulator-5554")
            self.assertEqual(display.target, ["adb", "-t", "17"])
            with self.assertRaises(ValueError):
                display.input(["home"])
            for name in ("emulator-5556", "usb", "emulator-5554;pwd"):
                with self.assertRaises(ValueError):
                    viewer.select("adb", name)

    def test_only_fixed_actions(self):
        self.assertEqual(viewer.command(["tap", 0, 11], 10, 12), ["tap", "0", "11"])
        self.assertEqual(viewer.command(["swipe", 0, 1, 2, 3, 150], 10, 12)[-1], "150")
        for data in (["shell"], ["tap", 10, 0], ["tap", True, 1], ["tap", -1, 1],
                     ["text", "secret"], ["back", 0], ["swipe", 0, 1, 2, 3, 9999]):
            with self.assertRaises(ValueError):
                viewer.command(data, 10, 12)

    def test_loopback_auth_and_input(self):
        with viewer.ThreadingHTTPServer(("127.0.0.1", 0), viewer.Handler) as server:
            server.host = "127.0.0.1:" + str(server.server_port)
            server.display = Mock(width=10, height=12)
            server.display.next.return_value = b"sample"
            server.auth = b"Bearer test"
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                def post(path, **headers):
                    conn = http.client.HTTPConnection(server.host, timeout=3)
                    try:
                        conn.request("POST", path, json.dumps(["back"]), headers)
                        response = conn.getresponse()
                        return response.status, response.read()
                    finally:
                        conn.close()
                good = dict(Origin="http://" + server.host, Authorization="Bearer test")
                server.display.last_viewer = 0
                server.display.last = 1
                for change in ({"Host": "other"}, {"Origin": "null"}, {"Authorization": "wrong"}):
                    self.assertEqual(post("/input", **{**good, **change})[0], 403)
                    self.assertEqual(post("/keepalive", **{**good, **change})[0], 403)
                self.assertEqual(server.display.last_viewer, 0)
                self.assertEqual(post("/keepalive", **good)[0], 204)
                self.assertGreater(server.display.last_viewer, 0)
                self.assertEqual(server.display.last, 1)
                server.display.next.assert_not_called()
                server.display.input.assert_not_called()
                server.display.last_viewer = 0
                self.assertEqual(post("/frame", **good), (200, b"sample"))
                self.assertGreater(server.display.last_viewer, 0)
                self.assertEqual(post("/input", **good)[0], 204)
                server.display.input.assert_called_once_with(["back"])
            finally:
                server.shutdown()
