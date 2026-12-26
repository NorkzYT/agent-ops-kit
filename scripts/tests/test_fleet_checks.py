from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_checks as checks
import fleet_company as company

URL = "https://api.example.com/v1/customers"
HOUR = 3600


class Server(BaseHTTPRequestHandler):
    """Sends every visitor on to another page."""

    def do_GET(self):
        self.server.seen.append((self.path, dict(self.headers)))
        self.send_response(302 if self.path == "/start" else 200)
        self.send_header("Location", "/private")
        self.send_header("Set-Cookie", "a=b")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class Checks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "sample"
        (self.folder / "managers/handoffs").mkdir(parents=True)
        self.put("state.json", dict(paused=False, tasks={}))
        self.settings(check_hosts=["api.example.com"])
        self.entries(dict(name="customers", url=URL, expect=401, why="Customer data"))
        self.now, self.answers, self.asked, self.heard = 1704067200, {URL: 401}, [], []
        for item in (patch.object(checks, "status", side_effect=self.status),
                     patch.object(company, "respond", side_effect=self.respond),
                     patch.object(company, "brief"),
                     patch.object(company.time, "time", side_effect=lambda: self.now)):
            item.start()
            self.addCleanup(item.stop)

    def put(self, name, value):
        (self.folder / name).write_text(value if isinstance(value, str) else json.dumps(value))

    def settings(self, **more):
        self.put("managers/company.json", dict(enabled=True, timezone="UTC", **more))

    def entries(self, *rows):
        self.put("managers/checks.json", list(rows))

    def status(self, url):
        self.asked.append(url)
        return self.answers[url]

    def respond(self, folder, role, name, request, known):
        self.heard.append((role, name, request))
        return "Ruled", None

    def pass_after(self, seconds=180, answer=None):
        self.now += seconds
        self.answers[URL] = answer or self.answers[URL]
        self.assertNotIn("skip", company.run(self.folder))
        return len(self.heard)

    def report(self):
        path = self.folder / "managers/CHECKS.md"
        return path.read_text() if path.exists() else None

    def test_off_without_hosts(self):
        for settings in (dict(), dict(check_hosts=[])):
            self.settings(**settings)
            self.pass_after(answer=200)
            self.assertIsNone(self.report())
        self.settings(check_hosts="api.example.com")  # not a list, so part of a name must not count as a host
        self.pass_after()
        self.assertIn("Nothing is checked: check_hosts must be a list", self.report())
        self.assertEqual((self.asked, self.heard), ([], []))

    def test_runs_every_six_hours_and_keeps_the_result(self):
        self.pass_after()
        self.pass_after()
        self.assertEqual(self.asked, [URL])
        self.assertEqual(company.facts(self.folder)["signed_out_checks"], {"customers": [URL, 401, 401, "2024-01-01 00:03"]})
        for part in ("customers", "expected 401", "got 401", "2024-01-01 00:03", "Customer data"):
            self.assertIn(part, self.report())
        self.pass_after(6 * HOUR)
        self.assertEqual(self.asked, [URL, URL])
        self.settings()
        self.pass_after()
        self.assertEqual((company.facts(self.folder)["signed_out_checks"], self.report()), ({}, None))

    def test_only_plain_addresses_of_listed_hosts(self):
        for url in ("http://api.example.com/", "https://other.example.com/", "https://api.example.com.evil.example/",
                    "https://evil.example/api.example.com", "https://example.com/", "https://api.example.com:8443/",
                    "https://api.example.com:443/", "https://user:pass@api.example.com/", "https://api.example.com@evil.example/",
                    "https://api.example.com/?key=1", "https://api.example.com/#top", "https://API.example.com/",
                    "https://api.example.com/a b", "https://api.example.com/a\r\nCookie: x", "https://api.example.com\\@evil.example/",
                    "file:///etc/hosts", "//api.example.com/", "", None, 5, [URL]):
            self.entries(dict(name="bad", url=url, expect=200), dict(name="customers", url=URL, expect=401))
            self.assertEqual(self.pass_after(6 * HOUR), 0)
            self.assertIn("Entry 1 is not checked", self.report())
            self.assertNotIn("pass@", self.report())
        self.assertEqual(set(self.asked), {URL})

    def test_a_check_is_one_get_that_follows_nothing(self):
        server = HTTPServer(("127.0.0.1", 0), Server)
        server.seen, opened = [], []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def connect(host, timeout):
            opened.append((host, timeout))
            return HTTPConnection("127.0.0.1", server.server_port, timeout=timeout)

        proxy = dict.fromkeys(("HTTPS_PROXY", "https_proxy", "ALL_PROXY"), "http://127.0.0.1:9")
        with patch.object(checks, "HTTPSConnection", connect), patch.dict("os.environ", proxy):
            self.assertEqual(self.ask("https://api.example.com/start"), 302)
            self.assertEqual(self.ask("https://api.example.com"), 200)
        self.assertEqual(opened, [("api.example.com", 20)] * 2)
        self.assertEqual([path for path, _ in server.seen], ["/start", "/"])
        for _, headers in server.seen:
            self.assertEqual({name.lower() for name in headers} - {"host", "accept-encoding", "user-agent"}, set())

    ask = staticmethod(checks.status)

    def test_no_connection_is_unreachable(self):
        for error in (ConnectionRefusedError(), TimeoutError(), checks.HTTPException("bad answer")):
            with patch.object(checks, "HTTPSConnection") as connection:
                connection.return_value.request.side_effect = error
                self.assertEqual(self.ask(URL), "unreachable")

    def test_a_wrong_status_is_reported_once_after_two_passes(self):
        self.assertEqual(self.pass_after(answer=200), 0)
        self.assertEqual(self.pass_after(), 1)  # retried on the next pass, not after six hours
        role, name, request = self.heard[0]
        self.assertEqual((role, name), ("ceo", "operations-to-ceo-check-customers.md"))
        for part in (URL, "Expected: 401", "Seen: 200", "Customer data"):
            self.assertIn(part, request)
        for _ in range(3):
            self.assertEqual(self.pass_after(6 * HOUR), 1)
        self.assertEqual(self.pass_after(6 * HOUR, 401), 1)
        self.assertEqual(self.pass_after(6 * HOUR, 200), 1)
        self.assertEqual(self.pass_after(), 2)

    def test_one_wrong_answer_is_not_an_incident(self):
        for answer in (200, 401, "unreachable", 401, 500, "unreachable", 401):
            self.assertEqual(self.pass_after(6 * HOUR, answer), 0)

    def test_unreachable_is_never_called_a_wrong_status(self):
        self.pass_after(answer="unreachable")
        self.assertEqual(self.pass_after(), 1)
        self.assertIn("Seen: unreachable", self.heard[0][2])
        self.assertNotIn("status", self.heard[0][2])
        self.assertIn("got unreachable", self.report())

    def test_a_changed_check_starts_again(self):
        self.pass_after(answer=200)
        self.entries(dict(name="customers", url=URL, expect=403))
        self.assertEqual(self.pass_after(), 0)
        self.assertEqual(self.pass_after(), 1)

    def test_a_bad_list_never_stops_the_pass(self):
        good = dict(name="customers", url=URL, expect=401)
        rows = [5, {}, dict(good, expect="401"), dict(good, name="Bad Name"), good, good]
        for number, bad in enumerate(("{", {"name": "x"}, rows)):
            self.put("managers/checks.json", bad)
            (self.folder / f"managers/handoffs/operator-to-cto-topic{number}.md").write_text("Question")
            self.assertEqual(self.pass_after(6 * HOUR), number + 1)
        self.assertEqual(self.asked, [URL])
        self.assertEqual([line[:7] for line in self.report().splitlines() if "is not checked" in line],
                         ["- Entry"] * 5)
        self.answers.update({f"{URL}/{n}": 401 for n in range(12)})
        self.entries(*(dict(good, name=f"n{n}", url=f"{URL}/{n}") for n in range(12)))
        self.asked.clear()
        self.pass_after()
        self.assertEqual(len(self.asked), checks.LIMIT)
        with patch.object(checks, "load", side_effect=RuntimeError("broken")):
            self.pass_after()

    def test_an_unreadable_list_keeps_an_open_incident(self):
        self.pass_after(answer=200)
        self.pass_after()
        rows = (self.folder / "managers/checks.json").read_text()
        self.put("managers/checks.json", "[")
        self.pass_after()
        self.assertIn("Nothing is checked", self.report())
        self.assertIn("got 200", self.report())
        self.put("managers/checks.json", rows)
        self.assertEqual(self.pass_after(6 * HOUR), 1)


if __name__ == "__main__":
    unittest.main()
