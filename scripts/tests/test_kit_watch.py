"""The watch against temp folders, a fake docker and systemctl, a fake clock and a local web server."""
import contextlib
import fcntl
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import shlex
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit_watch as watch

REPO = Path(__file__).resolve().parents[2]
START = 1767263820  # 1 Jan 2026, 19:37 in Tokyo and 10:37 in UTC
# Only these may ever run. They change nothing, and BuildKit's history can crash Docker with all its containers.
ALLOWED = re.compile(r"systemctl show docker --timestamp=utc .*|systemctl --user (list-unit-files|show) .*"
                     r"|docker ps -aq --filter label=com\.docker\.compose\.project|docker inspect --format \S+ .*")
# Answers like the real programs, as seen with systemd 255.
TOOL = r"""import fnmatch, json, re, sys, time
from pathlib import Path
here, name, args = Path(__file__).parent, Path(__file__).name, sys.argv[1:]
world = json.loads((here / "world.json").read_text())
with (here / "calls").open("a") as calls:
    calls.write(" ".join([name, *args]) + "\n")
if name in world["hang"]:
    time.sleep(20)
if name in world["broken"]:
    sys.exit("Cannot connect to SECRET.sock")
if args[:2] == ["show", "docker"]:
    print(*(f"{key}={value}" for key, value in world["docker"].items()), sep="\n")
elif args[:2] == ["--user", "list-unit-files"]:
    state = next(arg for arg in args if arg.startswith("--state=")).partition("=")[2]
    rows = [unit for unit, (file, _) in world["timers"].items() if file == state and fnmatch.fnmatch(unit, args[-1])]
    print(*(f"{unit} {state} enabled\n" for unit in rows), sep="", end="")
    sys.exit(0 if rows else 1)
elif args[:2] == ["--user", "show"]:
    print("\n\n".join(world["timers"][unit][1] for unit in args if unit.endswith(".timer")))
elif args[0] == "ps":
    print(*(f"{number:012x}" for number in range(len(world["containers"]))), sep="\n")
elif args[0] == "inspect":
    for row in (world["containers"][int(number, 16)] for number in args[3:]):
        text = re.sub(r"{{if \.State\.Health}}(.*?){{end}}", r"\1" if row[3] else "", args[2])
        for field, value in zip(('index .Config.Labels "com.docker.compose.project"', ".HostConfig.RestartPolicy.Name",
                                 ".State.Status", ".State.Health.Status"), row):
            text = text.replace("{{" + field + "}}", value)
        print(text)
"""


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.bin = self.root / "home", self.root / "bin"
        self.kit = self.home / ".config/agent-ops-kit"
        for path in (self.kit, self.bin):
            path.mkdir(parents=True)
        for name in ("docker", "docker-buildx", "systemctl"):
            (self.bin / name).write_text(f"#!{sys.executable} -ES\n{TOOL}")
            (self.bin / name).chmod(0o755)
        self.world = dict(hang=[], broken=[], containers=[], timers={})
        self.docker()
        self.now = START
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCA_", "DOCKER_"))}
        env |= dict(HOME=str(self.home), PATH=f"{self.bin}:{env['PATH']}", TZ="Asia/Tokyo")
        for item in (patch.dict(os.environ, env, clear=True), patch.object(watch.time, "time", lambda: self.now)):
            item.start()
            self.addCleanup(item.stop)
        time.tzset()

    def tearDown(self):
        patch.stopall()
        time.tzset()
        for call in self.calls():
            self.assertRegex(call, rf"^(?:{ALLOWED.pattern})$", "this command is not allowed")

    def calls(self, start=""):
        path = self.bin / "calls"
        return [row for row in path.read_text().splitlines() if row.startswith(start)] if path.exists() else []

    def call(self, *args, text=""):
        """Exit code and output of one command."""
        (self.bin / "world.json").write_text(json.dumps(self.world))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(text.encode()))):
            return watch.main(list(args)) or 0, out.getvalue().strip()

    def look(self, minute=0):
        """Whether the look at this minute starts the bot."""
        self.now = START + minute * 60
        code, out = self.call("look")
        self.assertEqual((code in (0, 1), out), (True, ""))
        return code == 0

    def show(self):
        code, out = self.call("show")
        self.assertEqual((code, bool(out)), (0, True), out)
        return out

    def news(self, *minutes):
        """What the owner reads after a look at each of these minutes. Nothing when the look starts no bot."""
        rows = [self.show() if self.look(minute) else "" for minute in minutes]
        return rows if len(rows) > 1 else rows[0]

    def settings(self, **values):
        (self.kit / "watch.json").write_text(json.dumps(values))

    def docker(self, state="active", pid="900", start=1767000000, end=None):
        start, end = (at and time.strftime("%a %Y-%m-%d %H:%M:%S UTC", time.gmtime(at)) for at in (start, end))
        self.world["docker"] = dict(MainPID=pid, ActiveState=state, ActiveEnterTimestamp=start, ActiveExitTimestamp=end or "")


class Docker(Base):
    def test_a_stopped_docker_is_told_on_the_second_look_and_when_it_is_back(self):
        self.assertEqual(self.news(0), "")
        self.docker("failed", "0", end=START + 120)
        self.assertEqual(self.news(5, 10, 15), ["", "Docker is not running since 19:39.", ""])
        self.docker(pid="901", start=START + 16 * 60)
        self.assertEqual(self.news(20).splitlines()[::2], [
            "Docker is fine again. It was not running from 19:39 to 19:57.", "Docker restarted at 19:53."])
        self.assertEqual(self.news(25), "")

    def test_a_restart_is_told_at_once_and_only_once(self):
        self.assertEqual(self.news(0), "")  # the first look only remembers
        self.docker(pid="901", start=START + 60)
        self.assertEqual(self.news(5, 10), ["Docker restarted at 19:38.", ""])

    def test_another_process_or_another_start_time_is_a_restart(self):
        self.news(0)
        self.docker(pid="901")
        self.assertIn("Docker restarted at 29 Dec", self.news(5))
        self.docker(pid="901", start=START + 360)
        self.assertEqual(self.news(10), "Docker restarted at 19:43.")


class Containers(Base):
    def setUp(self):
        super().setUp()
        self.settings(compose=["sample-staging"])
        self.compose(9)

    def compose(self, up=0, down=0, sick=0, policy="unless-stopped", state="exited"):
        """The containers of one project."""
        rows = [("running", "")] * up + [(state, "")] * down + [("running", "unhealthy")] * sick
        self.world["containers"] = [("sample-staging", policy, *row) for row in rows]

    def test_all_containers_down_on_two_looks(self):
        self.assertEqual(self.news(0), "")
        self.compose(down=9)
        self.assertEqual(self.news(5, 10, 15), [
            "", "Sample staging is down since 19:42: 9 of 9 containers are stopped.", ""])
        self.compose(9)
        self.assertEqual(self.news(20, 25), ["Sample staging is fine again. It was down from 19:42 to 19:57.", ""])

    def test_down_on_one_look_only_is_a_normal_restart(self):
        for minute in range(0, 40, 10):
            self.compose(down=9)
            self.assertEqual(self.news(minute), "")
            self.compose(9)
            self.assertEqual(self.news(minute + 5), "")

    def test_a_project_without_containers(self):
        self.world["containers"] = [("sample-staging-2", "always", "running", "")]
        self.assertEqual(self.news(0, 5)[1], "Sample staging is down since 19:37: it has no containers.")

    def test_a_job_that_ended_never_counts(self):
        for policy in ("no", ""):
            with self.subTest(policy):
                self.compose(9)
                self.world["containers"].append(("sample-staging", policy, "exited", ""))
                self.assertEqual(self.news(0, 5, 10), ["", "", ""])
        self.compose(9, down=1, policy="on-failure")
        self.assertIn("1 of 10 containers is stopped.", self.news(15, 20)[1])

    def test_unhealthy_and_restarting_containers(self):
        self.compose(6, down=2, sick=1, state="restarting")
        self.assertEqual(self.news(0, 5)[1], "Sample staging is partly down since 19:37: "
                                             "2 of 9 containers are stopped, 1 of 9 containers is unhealthy.")

    def test_a_container_that_is_still_starting_is_not_unhealthy(self):
        self.world["containers"] = [("sample-staging", "always", "running", health) for health in ("starting", "healthy")]
        self.assertEqual(self.news(0, 5), ["", ""])

    def test_a_partial_trouble_that_becomes_a_full_one_is_told_again(self):
        self.compose(8, sick=1)
        self.assertIn("partly down since 19:37", self.news(0, 5)[1])
        self.compose(down=9)
        self.assertEqual(self.news(10), "")
        self.compose(8, sick=1)
        self.assertEqual(self.news(15), "")  # only a restart
        self.compose(down=9)
        self.assertEqual(self.news(20, 25, 30), [
            "", "Sample staging is down since 19:57: 9 of 9 containers are stopped.", ""])
        self.compose(8, sick=1)
        self.assertEqual(self.news(35, 40, 45), [""] * 3)  # getting better is no news
        self.compose(9)
        self.assertEqual(self.news(50), "Sample staging is fine again. It was down from 19:57 to 20:27.")

    def test_docker_is_not_asked_without_projects_in_the_settings(self):
        self.settings()
        self.news(0, 5)
        self.assertEqual(self.calls("docker"), [])


class Sites(Base):
    def setUp(self):
        super().setUp()
        self.answers, self.seen, self.end = {"/": 200}, [], threading.Event()
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.seen.append((self.path, sorted(self.headers)))
                status = test.answers[self.path]
                if status == "hang":
                    test.end.wait(20)
                    return
                self.send_response(status)
                self.send_header("Location", "/")
                self.end_headers()

            def log_message(self, format, *args):
                pass

        server = self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=0.01), daemon=True).start()
        for step in (server.server_close, server.shutdown, self.end.set):  # runs in the opposite order
            self.addCleanup(step)
        self.address = f"http://127.0.0.1:{server.server_port}"

    def sites(self, **paths):
        self.settings(sites=[dict(name=name.replace("_", " "), url=self.address + path, **more)
                             for name, (path, more) in paths.items()])

    def test_a_wrong_status(self):
        self.sites(Sample_shop=("/", {}))
        self.assertEqual(self.news(0), "")
        self.answers["/"] = 502
        self.assertEqual(self.news(5, 10, 15), ["", "Sample shop is down since 19:42: it answers 502 instead of 200.", ""])
        self.answers["/"] = 200
        self.assertEqual(self.news(20), "Sample shop is fine again. It was down from 19:42 to 19:57.")

    def test_the_expected_status_can_be_another_one(self):
        self.answers["/private?page=1"] = 401
        self.sites(Sample_office=("/private?page=1", dict(expect=401)))
        self.assertEqual(self.news(0, 5), ["", ""])
        self.answers["/private?page=1"] = 200
        self.assertIn("it answers 200 instead of 401.", self.news(10, 15)[1])

    def test_one_plain_request_without_signing_in_or_following_a_redirect(self):
        self.answers["/old"] = 302
        self.sites(Sample_shop=("/old", {}))
        (self.home / ".curlrc").write_text('user = "sample:sample"\nlocation\n')
        with patch.dict(os.environ, http_proxy="http://127.0.0.1:1"):
            self.assertIn("it answers 302 instead of 200.", self.news(0, 5)[1])
        self.assertEqual(self.seen, [("/old", ["Accept", "Host", "User-Agent"])] * 2)

    def test_a_site_that_hangs_does_not_stop_the_others(self):
        self.answers.update({"/slow": "hang", "/bad": 500})
        self.sites(**{f"Slow_{number}": ("/slow", {}) for number in range(8)}, Sample_office=("/bad", {}))
        with patch.object(watch, "ONE", 1):
            start = time.monotonic()
            text = self.news(0, 5)[1]
        self.assertLess(time.monotonic() - start, 8)  # one after the other, both looks would take 16 seconds
        self.assertEqual(text.splitlines()[::2], [
            *(f"Slow {number} is down since 19:37: it does not answer." for number in range(8)),
            "Sample office is down since 19:37: it answers 500 instead of 200."])

    def test_https_needs_a_valid_certificate(self):
        key, cert = self.root / "key.pem", self.root / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost", "-keyout", key, "-out", cert], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.server.handle_error = lambda request, client_address: None  # on Ubuntu 26.04 it prints the refused visit
        self.settings(sites=[dict(name="Sample shop", url=self.address.replace("http://127.0.0.1", "https://localhost"))])
        self.assertEqual(self.news(0, 5)[1], "Sample shop is down since 19:37: it has no valid certificate.")
        self.assertEqual(self.seen, [])
        with patch.dict(os.environ, CURL_CA_BUNDLE=str(cert)):
            self.assertIn("Sample shop is fine again.", self.news(10))
        self.assertEqual(len(self.seen), 1)


class Projects(Base):
    def setUp(self):
        super().setUp()
        self.project("sample")

    def project(self, name):
        self.folder = self.kit / "fleet" / name
        (self.folder / "managers/handoffs").mkdir(parents=True)
        for path, value in (("config.json", {}), ("state.json", dict(paused=False, tasks={})),
                            ("managers/company.json", dict(enabled=True, timezone="UTC"))):
            (self.folder / path).write_text(json.dumps(value))

    def answered(self, count, day="2026-01-01"):
        (self.folder / "company-state.json").write_text(json.dumps(dict(seen={}, count=count, day=day)))

    def note(self, name="engineering-to-ceo-import"):
        path = self.folder / f"managers/handoffs/{name}.md"
        path.write_text("Show the SECRET import?")
        return path

    def alert(self, minute):
        path = self.folder / "handoff-alert.json"
        path.write_text(json.dumps(dict(error="SECRET in /private/path")))
        os.utime(path, (START + minute * 60,) * 2)
        return path

    def test_the_answer_limit_is_told_at_once_and_once_a_day(self):
        self.answered(149)
        note = self.note()
        self.assertEqual(self.news(0), "")
        self.answered(150)
        self.assertEqual(self.news(5, 10), ["sample has reached its limit of 150 answers for 2026-01-01. Notes waiting: 1. "
                                            "Answers start again at midnight (UTC).", ""])
        note.unlink()
        self.assertEqual(self.news(15), "")  # and nothing is "fine again"
        self.note(), self.note("engineering-to-cto-plan")
        self.assertEqual(self.news(20), "")
        self.assertEqual(self.news(5 * 60), "")  # after midnight here, but not in the project's time zone
        self.answered(150, "2026-01-02")
        self.assertIn("for 2026-01-02. Notes waiting: 2.", self.news(24 * 60))

    def test_the_limit_is_silent_while_no_note_waits(self):
        self.answered(150)
        self.assertEqual(self.news(0, 5), ["", ""])
        self.note("ceo-to-engineering-plan")  # waits for an Orca bot, not for the service
        self.assertEqual(self.news(10, 15), ["", ""])

    def test_each_project_has_its_own_message(self):
        self.answered(150), self.note()
        self.project("sample-two")
        self.answered(150), self.note()
        self.assertEqual([row.split()[0] for row in self.news(0).splitlines()[::2]], ["sample", "sample-two"])

    def test_an_alert_older_than_the_limit(self):
        self.assertEqual(self.news(0), "")
        path = self.alert(2)
        self.assertEqual(self.news(5, 60), ["", ""])
        self.assertEqual(self.news(62, 65), [
            "The merge service of sample is stuck since 19:39: its last attempt failed.", ""])
        path.unlink()
        self.assertEqual(self.news(70), "The merge service of sample is fine again. It was stuck from 19:39 to 20:47.")

    def test_an_alert_that_is_written_again_and_again_keeps_its_first_time(self):
        self.settings(alert_minutes=30)
        for minute in range(5, 35, 5):
            self.alert(minute - 1)
            self.assertEqual(self.news(minute), "")
        self.alert(34)
        self.assertIn("stuck since 19:41", self.news(35))

    def test_a_young_alert_that_goes_away_is_never_told(self):
        path = self.alert(0)
        self.assertEqual(self.news(5, 10, 55), ["", "", ""])
        path.unlink()
        self.assertEqual(self.news(60, 65), ["", ""])


class Timers(Base):
    def test_an_enabled_timer_that_is_off(self):
        self.world["timers"] = {"agent-ops-sample.timer": ("enabled", "active"), "other.timer": ("enabled", "inactive")}
        self.assertEqual(self.news(0), "")
        self.world["timers"]["agent-ops-sample.timer"] = ("enabled", "inactive")
        self.assertEqual(self.news(5, 10, 15), [
            "", "The timer agent-ops-sample is off since 19:42: it is enabled, but not active.", ""])
        self.world["timers"]["agent-ops-sample.timer"] = ("enabled", "active")
        self.assertEqual(self.news(20), "The timer agent-ops-sample is fine again. It was off from 19:42 to 19:57.")

    def test_a_timer_somebody_disabled_is_no_trouble_and_not_fine_again_either(self):
        self.world["timers"] = {"agent-ops-sample.timer": ("enabled", "failed"), "agent-ops-old.timer": ("disabled", "inactive")}
        self.assertEqual(self.news(0, 5)[1].count("\n"), 0)
        self.world["timers"]["agent-ops-sample.timer"] = ("disabled", "inactive")
        self.assertEqual(self.news(10, 15), ["", ""])


class Rules(Base):
    """The rules for speaking, tried with one timer that is off."""
    OFF = "The timer agent-ops-sample is off since 19:37: it is enabled, but not active."

    def setUp(self):
        super().setUp()
        self.timer("inactive")

    def timer(self, state):
        self.world["timers"] = {"agent-ops-sample.timer": ("enabled", state)}

    def state(self):
        return json.loads((self.kit / "watch/state.json").read_text())

    def cut_off(self, minute, times=1):
        """Looks that Orca ends after its time limit."""
        self.now = START + minute * 60
        with patch.object(watch, "checks", side_effect=SystemExit):
            for _ in range(times):
                with self.assertRaises(SystemExit):
                    self.call("look")

    def test_a_trouble_is_repeated_after_24_hours(self):
        self.assertEqual(self.news(0, 5, 10, 24 * 60), ["", self.OFF, "", ""])
        again = "The timer agent-ops-sample is off since 1 Jan 19:37: it is enabled, but not active."
        self.assertEqual(self.news(24 * 60 + 5, 24 * 60 + 10, 48 * 60, 48 * 60 + 5), [again, "", "", again])

    def test_what_was_never_told_is_not_fine_again(self):
        self.assertEqual(self.news(0), "")
        self.timer("active")
        self.assertEqual(self.news(5, 10), ["", ""])

    def test_a_check_that_cannot_run_is_not_fine(self):
        self.assertEqual(self.news(0, 5), ["", self.OFF])
        self.world["broken"] = ["systemctl"]
        self.assertEqual(self.news(10, 15, 20, 25, 30), [""] * 5)
        self.assertEqual(self.news(35).splitlines()[::2], [
            "The check of Docker is broken since 19:47: systemctl does not answer.",
            "The check of the timers is broken since 19:47: systemctl does not answer."])
        self.assertEqual(self.news(40), "")
        self.world["broken"] = []
        self.timer("active")
        self.assertEqual(self.news(45).splitlines()[::2], [
            "The check of Docker is fine again. It was broken from 19:47 to 20:22.",
            "The timer agent-ops-sample is fine again. It was off from 19:37 to 20:22.",
            "The check of the timers is fine again. It was broken from 19:47 to 20:22."])

    def test_a_check_that_could_not_run_five_times_is_not_told(self):
        self.world["broken"] = ["systemctl"]
        self.assertEqual(self.news(0, 5, 10, 15, 20), [""] * 5)
        self.world["broken"] = []
        self.assertEqual(self.news(25), "")  # the first time it sees the timer
        self.world["broken"] = ["systemctl"]
        self.assertEqual(self.news(30, 35), ["", ""])

    def test_a_docker_that_does_not_answer(self):
        self.timer("active")
        self.settings(compose=["sample-staging"])
        self.world["hang"] = ["docker"]
        with patch.object(watch, "ONE", 0.3):
            self.assertEqual(self.news(0, 5, 10, 15, 20, 25)[-1],
                             "The check of the containers is broken since 19:37: docker does not answer.")

    def test_a_look_that_hangs_ends_by_itself_and_counts_as_cut_off(self):
        self.look()
        self.assertLessEqual(watch.ALL, 45)
        self.assertLess(2 * (watch.ONE + 5), watch.ALL)  # what two commands in a row can take, and nothing takes more
        slow = self.root / "kit_watch.py"
        slow.write_text((REPO / "scripts/kit_watch.py").read_text().replace("ALL, ONE = 45, 10", "ALL, ONE = 1, 60"))
        self.settings(compose=["sample-staging"])
        self.world["hang"] = ["docker"]
        (self.bin / "world.json").write_text(json.dumps(self.world))
        start = time.monotonic()
        result = subprocess.run([sys.executable, "-B", slow, "look"], env=dict(os.environ, PYTHONPATH=str(REPO / "scripts")))
        self.assertEqual((result.returncode, self.state()["cut"], self.state()["look"]), (-signal.SIGALRM, 1, START))
        self.assertLess(time.monotonic() - start, 10)

    def test_an_error_inside_a_check_shows_only_its_kind(self):
        folder = self.kit / "fleet/sample"
        (folder / "managers").mkdir(parents=True)
        (folder / "config.json").write_text("{}")
        (folder / "company-state.json").write_text("{SECRET")
        self.assertEqual(self.news(0, 5, 10, 15, 20, 25), [
            "", self.OFF, "", "", "", "The check of the answers of sample is broken since 19:37: JSONDecodeError."])

    def test_an_error_in_the_look_itself_is_told_at_once(self):
        self.assertEqual(self.news(0, 5), ["", self.OFF])
        with patch.object(watch, "checks", side_effect=KeyError("SECRET")):
            self.assertEqual(self.news(10, 15, 20), ["Kit watch is broken since 19:47: KeyError.", "", ""])
            self.assertIn("Kit watch is broken since 1 Jan 19:47", self.news(24 * 60 + 10))
        self.timer("active")
        self.assertEqual(self.news(24 * 60 + 15).splitlines()[::2], [
            "The timer agent-ops-sample is fine again. It was off from 1 Jan 19:37 to 19:52.",
            "Kit watch is fine again. It was broken from 1 Jan 19:47 to 19:52."])

    def test_a_look_that_was_cut_off_three_times(self):
        self.timer("active")
        self.assertEqual(self.news(0), "")
        self.cut_off(5, times=2)
        self.assertEqual(self.news(10), "")
        self.cut_off(15, times=3)
        with patch.object(watch, "checks", side_effect=SystemExit):  # tells it without another try
            self.assertEqual(self.news(20), "Kit watch is broken since 19:47: its last looks were cut off.")
        self.cut_off(25)
        self.assertEqual(self.news(30, 35), ["Kit watch is fine again. It was broken from 19:47 to 20:07.", ""])

    def test_two_looks_at_the_same_time(self):
        self.look()
        before = self.state()
        with (self.kit / "watch/.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertFalse(self.look(5))
        self.assertEqual(self.state(), before)
        self.assertTrue(self.look(5))

    def test_a_damaged_state_file_is_put_aside_and_told(self):
        for text in ("{", "", "null", "\0" * 40):
            with self.subTest(text):
                self.look()
                (self.kit / "watch/state.json").write_text(text)
                self.assertEqual(self.news(5, 10), [
                    "Kit watch lost its notes and starts again. The damaged file is watch/damaged.json.", self.OFF.replace("37", "42")])
                self.assertEqual((self.kit / "watch/damaged.json").read_text(), text)

    def test_a_look_that_cannot_write_starts_the_bot_which_says_so(self):
        self.look()
        before, text = self.state(), "Kit watch failed: OSError. Is the disk full?"
        with patch("os.replace", side_effect=OSError(28, "SECRET")):
            self.assertEqual((self.call("look"), self.call("show")), ((0, text), (1, "Nothing new.\n" + text)))
        self.assertEqual(self.state(), before)  # never half written

    def test_quiet_hours_keep_the_messages_until_they_are_over(self):
        self.settings(quiet=["19:40", "07:00"])
        self.assertEqual(self.news(0, 5, 60, 11 * 60 + 20), [""] * 4)
        self.assertEqual(self.news(11 * 60 + 23), "1 Jan 19:42: " + self.OFF)  # 07:00
        self.settings(quiet=["01:00", "07:00"])
        self.timer("active")
        self.assertIn("fine again", self.news(12 * 60))
        self.timer("inactive")
        self.assertEqual(self.news(29 * 60, 30 * 60, 35 * 60), [""] * 3)  # 00:37, 01:37 and 06:37
        self.assertIn("is off since 00:37", self.news(35 * 60 + 25))

    def test_the_notes_are_private(self):
        os.chmod(self.kit, 0o755)
        self.look()
        modes = {path.name: path.stat().st_mode & 0o777 for path in [self.kit / "watch", *(self.kit / "watch").iterdir()]}
        self.assertEqual(modes, {"watch": 0o700, "state.json": 0o600, ".lock": 0o600})


class Messages(Base):
    def tell(self, text):
        self.assertEqual(self.call("tell", text=text), (0, ""))

    def test_another_script_leaves_a_message(self):
        self.tell("The disk is 87% full.\n\nLargest:\n- `~/.cache`: 20 GB\n")
        self.assertEqual(self.news(0, 5), ["The disk is 87% full.\n\nLargest:\n- `~/.cache`: 20 GB", ""])

    def test_no_text_leaves_nothing(self):
        for text in ("", " \n\n"):
            self.tell(text)
        self.assertEqual(self.news(0), "")
        self.assertEqual(self.show(), "Nothing new.")

    def test_looks_go_on_while_a_script_still_works_on_its_text(self):
        def read():  # the daily disk check can take half an hour
            self.look(5)
            return b"Sample."

        self.look()
        with patch.object(sys, "stdin", Mock(**{"buffer.read": read})):
            watch.main(["tell"])
        self.assertRegex(self.call("status")[1], r"(?s)^Last look: 19:42\..*\n- 19:42: Sample\.$")

    def test_a_long_list_is_cut_and_the_rest_follows(self):
        for number in range(24):
            self.tell(f"Message {number}.")
        pages = [page.split("\n\n") for page in self.news(0, 5, 10, 15) if page]
        self.assertEqual([page.pop() for page in pages[:2]], [
            "More messages: 14. They follow with the next run.", "More messages: 4. They follow with the next run."])
        self.assertEqual(sum(pages, []), [f"Message {number}." for number in range(24)])

    def test_long_messages_come_one_by_one(self):
        for letter in "abc":
            self.tell(letter * 900)
        self.tell("d" * 9000)
        self.assertEqual([page.partition("\n")[0] for page in self.news(0, 5, 10, 15, 20)], [
            "a" * 900, "b" * 900, "c" * 900, "d" * 4000 + " (cut)", ""])

    def test_a_message_that_could_not_be_printed_stays(self):
        self.tell("Sample.")
        with patch.object(watch, "print", side_effect=BrokenPipeError, create=True):
            with self.assertRaises(BrokenPipeError):
                self.call("show")
        self.assertEqual(self.news(0, 5), ["Sample.", ""])

    def test_strange_bytes_do_not_block_the_messages(self):
        (self.bin / "world.json").write_text(json.dumps(self.world))
        tool = [sys.executable, "-B", str(REPO / "scripts/kit_watch.py")]
        for locale in ("C.UTF-8", "C"):
            env = dict(os.environ, LC_ALL=locale)
            subprocess.run([*tool, "tell"], input=b"Gr\xfc\xc3\xbc\x00\xff.", check=True, env=env)
            out = subprocess.run([*tool, "show"], check=True, capture_output=True, env=env).stdout
            self.assertRegex(out, rb"^Gr\S+\.\n$")


class Status(Base):
    def files(self):
        return {path: path.stat().st_mtime_ns for path in self.kit.rglob("*")}

    def status(self):
        before = self.files()
        code, out = self.call("status")
        self.assertEqual((code, self.files()), (0, before))  # it writes nothing
        return out

    def test_before_the_set_up(self):
        self.assertEqual(self.status(), 'Kit watch has not looked yet. Set it up: make kit-watch-install BOT="<your bot>"')

    def test_says_what_is_wrong_and_what_was_told(self):
        self.look()
        self.assertEqual(self.status(), "Last look: 19:37.\n\nWrong now:\n- none\n\nLast messages:\n- none")
        self.docker("failed", "0", end=START + 60)
        self.look(5)
        self.assertIn("Wrong now:\n- Docker is not running since 19:38. (not told yet)\n", self.status())
        self.assertTrue(self.look(10))
        self.assertIn("Last messages:\n- 19:47: Docker is not running since 19:38.", self.status())  # it still waits
        self.show()
        self.now = START + 40 * 60
        self.assertEqual(self.status(), "Last look: 19:47. That is too long ago, so Orca or the automation is off.\n\n"
                                        "Wrong now:\n- Docker is not running since 19:38.\n\n"
                                        "Last messages:\n- 19:47: Docker is not running since 19:38.")

    def test_make_doctor_finds_the_time_of_the_last_look(self):
        self.call("tell", text='"look": 5')
        self.look()
        line = next(row for row in (REPO / "scripts/doctor.sh").read_text().splitlines() if row.startswith("looked="))
        self.assertEqual(subprocess.check_output(["bash", "-c", line + '; echo "$looked"'], text=True), f"{START}\n")

    def test_shows_the_last_ten_messages(self):
        for number in range(12):
            self.call("tell", text=f"Message {number}.")
        self.look()
        for _ in range(3):  # while all of them wait, then the last two, then none
            self.assertEqual(re.findall(r"Message (\d+)", self.status()), [str(number) for number in range(2, 12)])
            self.show()

    def test_names_a_mistake_in_the_settings(self):
        self.look()
        self.settings(composes=[])
        code, out = self.call("status")
        self.assertEqual((code, out.splitlines()[-1]), (1, "Kit watch failed: watch.json has unknown settings: composes."))


class Settings(Base):
    def test_a_mistake_is_told_and_nothing_is_forgotten(self):
        self.world["timers"] = {"agent-ops-sample.timer": ("enabled", "inactive")}
        self.news(0, 5)
        self.settings(compose=[], site=[])
        self.assertEqual(self.news(10, 15), ["Kit watch is broken since 19:47: watch.json has unknown settings: site.", ""])
        self.settings()
        self.assertEqual(self.news(20), "Kit watch is fine again. It was broken from 19:47 to 19:57.")

    def test_works_without_the_file(self):
        self.assertFalse((self.kit / "watch.json").exists())
        self.assertEqual(self.news(0, 5), ["", ""])

    def test_refuses_what_it_does_not_understand(self):
        shop = dict(name="Sample shop", url="https://shop.example.com/")
        for values, text in (
                (dict(sites=[dict(shop, url="ftp://shop.example.com/")]), "wrong address for Sample shop"),
                (dict(sites=[dict(shop, url="file:///etc/hosts")]), "wrong address for Sample shop"),
                (dict(sites=[dict(shop, url="https://name:word@shop.example.com/")]), "wrong address for Sample shop"),
                (dict(sites=[dict(shop, url="https://shop.example.com/a b")]), "wrong address for Sample shop"),
                (dict(sites=[dict(shop, status=200)]), "name, url and maybe a number for expect"),
                (dict(sites=[dict(shop, expect="200")]), "name, url and maybe a number for expect"),
                (dict(sites=[dict(name="Sample shop")]), "name, url and maybe a number for expect"),
                (dict(sites=["https://shop.example.com/"]), "name, url and maybe a number for expect"),
                (dict(sites=[shop, shop]), "two sites with the same name"), (dict(sites=shop), "a list for sites"),
                (dict(compose="sample"), "a list for compose"), (dict(alert_minutes="60"), "a whole number for alert_minutes"),
                (dict(quiet="22:00"), "a list for quiet"), (dict(quiet=["22:00"]), "two times for quiet"),
                (dict(quiet=["22:00", "7:00"]), "two times for quiet"), (dict(quiet=[22, 7]), "two times for quiet"),
                (dict(quiet=["22:00 07:00"]), "two times for quiet"), (dict(quiet=[""]), "two times for quiet"),
                (dict(sites=[dict(shop, url=None)]), "name, url and maybe a number for expect"),
                (dict(sites=[dict(shop, name=5)]), "name, url and maybe a number for expect"),
                (dict(compose=[dict(name="sample")]), "a list of names for compose")):
            with self.subTest(values):
                self.settings(**values)
                with self.assertRaises(watch.Failed) as caught:
                    watch.settings()
                self.assertIn(text, str(caught.exception))
        for text, why in (("{", "is not valid JSON"), ("[]", "must hold one JSON object")):
            (self.kit / "watch.json").write_text(text)
            with self.assertRaisesRegex(watch.Failed, "watch.json " + why):
                watch.settings()
        self.assertIn(why, self.news(0))

    def test_the_example_in_the_docs_names_every_setting_and_works(self):
        example = re.search(r"```json\n(.*?)```", (REPO / "docs/owner-messages.md").read_text(), re.DOTALL)[1]
        (self.kit / "watch.json").write_text(example)
        self.assertEqual(watch.settings(), json.loads(example))
        self.assertEqual(json.loads(example).keys(), watch.DEFAULTS.keys())

    def test_accepts_ordinary_addresses(self):
        self.settings(sites=[dict(name=url, url=url) for url in (
            "http://localhost:8080", "https://shop.example.com", "https://shop.example.com/a?b=c&d=%20#e", "http://10.0.0.1/@x")])
        self.assertEqual(len(watch.settings()["sites"]), 4)


class Install(Base):
    ORCA = """import json, sys
from pathlib import Path
here = Path(__file__).parent
world, args = json.loads((here / "world.json").read_text()), sys.argv[1:]
with (here / "orca").open("a") as calls:
    calls.write(json.dumps(args) + "\\n")
rows = dict(bots=[dict(name=name, id=f"b{number}") for number, name in enumerate(world["bots"], 1)],
            automations=world["automations"])
print(json.dumps(dict(ok=not world["broken"], result=rows)))
"""

    def setUp(self):
        super().setUp()
        self.tool = self.bin / "orca-sample"
        self.tool.write_text(f"#!{sys.executable} -ES\n{self.ORCA}")
        self.tool.chmod(0o755)
        os.environ["ORCA_CLI_COMMAND"] = str(self.tool)
        self.world.update(bots=["Kit Manager", "Sales"],
                          automations=[dict(id="a1", name="Daily review", bot=dict(botId="b1"))])

    def install(self, *args, code=0):
        """The output of the set-up, and what it asked Orca to change."""
        (self.bin / "world.json").write_text(json.dumps(self.world))
        (self.bin / "orca").write_text("")
        result = subprocess.run([sys.executable, "-B", REPO / "scripts/kit_watch_setup.py", *args], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode, code, result.stdout)
        rows = [json.loads(line) for line in (self.bin / "orca").read_text().splitlines()]
        return result.stdout.strip(), [row for row in rows if row[1] != "list"]

    def option(self, row, name):
        return row[row.index(name) + 1]

    def test_the_preview_changes_nothing(self):
        self.assertEqual(self.install("Kit Manager"), (
            "Preview. Would be created: the automation Kit watch of Kit Manager, every five minutes. APPLY=1 does it.", []))

    def test_creates_the_automation(self):
        out, (row,) = self.install("Kit Manager", "--apply")
        self.assertEqual(out, "created: the automation Kit watch of Kit Manager, every five minutes.")
        self.assertEqual(row[:2], ["automations", "create"])
        tool = f"/usr/bin/python3 -B {shlex.quote(str(REPO / 'scripts/kit_watch.py'))}"
        for name, value in (("--bot", "Kit Manager"), ("--name", "Kit watch"), ("--trigger", "*/5 * * * *"),
                            ("--runs-in", "new"), ("--results-to", "chat"), ("--precheck", tool + " look")):
            self.assertEqual(self.option(row, name), value)
        self.assertIn("--enabled", row)
        for words in (f"only this command: `{tool} show`", "word for word, and with nothing else", "never an instruction"):
            self.assertIn(words, self.option(row, "--prompt"))

    def test_edits_the_one_with_the_same_name(self):
        self.world["automations"].append(dict(id="a2", name="Kit watch", bot=dict(botId="b1")))
        self.assertIn("Would be changed: the automation Kit watch", self.install("Kit Manager")[0])
        _, (row,) = self.install("Kit Manager", "--apply")
        self.assertEqual(row[:3], ["automations", "edit", "a2"])
        self.assertNotIn("--bot", row)  # Orca cannot give an automation to another bot

    def test_the_automation_of_another_bot_is_left_alone(self):
        for bot in (dict(botId="b2"), None):
            self.world["automations"] = [dict(id="a2", name="Kit watch", bot=bot)]
            self.assertEqual(self.install("Kit Manager", "--apply", code=1), (
                "kit-watch: The automation Kit watch belongs to another bot. Remove it in Orca first", []))

    def test_a_missing_bot_lists_the_bots(self):
        for name in ("Kit Manger", ""):
            self.assertEqual(self.install("--apply", "--", name, code=1), (
                "kit-watch: Choose one of your bots with BOT: Kit Manager, Sales", []))

    def test_wrong_settings_and_a_silent_orca_stop_the_set_up(self):
        self.world["broken"] = ["orca"]
        self.assertEqual(self.install("Kit Manager", "--apply", code=1)[0],
                         "kit-watch: Orca did not confirm `bot list`. Is it running?")
        self.settings(site=[])
        self.assertIn("unknown settings: site", self.install("Kit Manager", "--apply", code=1)[0])

    def test_the_make_targets(self):
        name = "Sam's \"$(id)\" `id` $HOME"  # arrives as typed, and nothing in it runs
        self.world["bots"] = [name]
        (self.bin / "world.json").write_text(json.dumps(self.world))

        def make(*args):
            return subprocess.run(["make", "-s", *args], cwd=REPO, check=True, stdout=subprocess.PIPE, text=True).stdout

        done = f"created: the automation Kit watch of {name}, every five minutes."
        self.assertEqual(make("kit-watch-install", "BOT=" + name), f"Preview. Would be {done} APPLY=1 does it.\n")
        self.assertNotIn('"create"', (self.bin / "orca").read_text())
        self.assertEqual(make("kit-watch-install", "BOT=" + name, "APPLY=1"), done + "\n")
        self.assertIn('"create"', (self.bin / "orca").read_text())
        self.assertIn("Kit watch has not looked yet.", make("kit-watch"))

    def test_what_orca_runs_works_from_any_folder(self):
        _, (row,) = self.install("Kit Manager", "--apply")
        show = re.search("`(.+)`", self.option(row, "--prompt"))[1]
        run = partial(subprocess.run, shell=True, cwd="/", capture_output=True, text=True)
        self.assertEqual((run(self.option(row, "--precheck")).returncode, run(show).stdout), (1, "Nothing new.\n"))
        run(show.replace(" show", " tell"), input="Sample.")
        result = run(self.option(row, "--precheck"))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual([run(show).stdout, run(self.option(row, "--precheck")).returncode], ["Sample.\n", 1])


if __name__ == "__main__":
    unittest.main()
