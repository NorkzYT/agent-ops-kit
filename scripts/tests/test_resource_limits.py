"""Resource limits against temp folders and a fake systemctl. Never touches the units or settings of this computer."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import resource_watch as watch

REPO = Path(__file__).resolve().parents[2]
START = 1767250800  # 1 Jan 2026
KNOBS = ("AGENTS_CPU_WEIGHT", "SANDBOX_CPU_WEIGHT", "SANDBOX_CPUS", "DESKTOP_CPU_WEIGHT", "RESOURCE_WATCH_TRACE", "PREFIX")
DROPIN = "50-agent-ops-cpu.conf"
SYSTEMCTL = """import sys
from pathlib import Path
here = Path(__file__).parent
with (here / "systemctl.calls").open("a") as calls:
    calls.write(" ".join(sys.argv[1:]) + "\\n")
sys.exit((here / "broken").exists())
"""


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.bin = self.root / "home", self.root / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        (self.bin / "systemctl").write_text(f"#!{sys.executable}\n{SYSTEMCTL}")
        (self.bin / "systemctl").chmod(0o755)
        env = {key: value for key, value in os.environ.items() if key not in KNOBS}
        env |= dict(HOME=str(self.home), PATH=f"{self.bin}:{env['PATH']}", XDG_RUNTIME_DIR=str(self.root / "run"))
        change = patch.dict(os.environ, env, clear=True)
        change.start()
        self.addCleanup(change.stop)

    def calls(self):
        path = self.bin / "systemctl.calls"
        return path.read_text().splitlines() if path.exists() else []

    def files(self, folder):
        return {str(path.relative_to(folder)): path.read_text() for path in folder.rglob("*") if path.is_file()}


class Install(Base):
    def script(self, *args, code=0, **env):
        result = subprocess.run(["bash", str(REPO / "scripts/resource-limits-install.sh"), *args], capture_output=True,
                                text=True, env=os.environ | env)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def render(self, **env):
        self.script("--render-only", str(self.root / "out"), **env)
        return self.files(self.root / "out")

    def test_renders_without_touching_the_computer(self):
        files = self.render()
        self.assertEqual(set(files), {
            "agents.slice", "agents-sandbox.slice", "agent-ops-resource-watch.service", "agent-ops-resource-watch.timer",
            *(f"{unit}.d/{DROPIN}" for unit in ("hermes-fg-.scope", "hermes-worker-.scope", "orca-serve.service",
                                                "hermes-gateway.service", r"app-orca\x2dide-.scope"))})
        self.assertEqual((self.calls(), self.files(self.home)), ([], {}))
        self.assertIn("\nCPUWeight=30\n", files["agents.slice"])
        self.assertNotIn("CPUQuota", files["agents.slice"])
        self.assertIn("\nCPUWeight=20\nCPUQuota=1200%\n", files["agents-sandbox.slice"])
        for unit in ("hermes-fg-.scope", "hermes-worker-.scope"):
            self.assertEqual(files[f"{unit}.d/{DROPIN}"], "[Scope]\nSlice=agents.slice\n")
        self.assertEqual(files[f"orca-serve.service.d/{DROPIN}"], "[Service]\nCPUWeight=500\n")
        self.assertEqual(files[fr"app-orca\x2dide-.scope.d/{DROPIN}"], "[Scope]\nCPUWeight=500\n")
        self.assertIn("\nOnCalendar=minutely\n", files["agent-ops-resource-watch.timer"])

    def test_takes_values_from_the_environment(self):
        files = self.render(AGENTS_CPU_WEIGHT="40", SANDBOX_CPU_WEIGHT="9", SANDBOX_CPUS="6", DESKTOP_CPU_WEIGHT="800",
                            RESOURCE_WATCH_TRACE="/srv/sample/trace.ndjson")
        self.assertIn("CPUWeight=40\n", files["agents.slice"])
        self.assertIn("CPUWeight=9\nCPUQuota=600%\n", files["agents-sandbox.slice"])
        self.assertIn("CPUWeight=800\n", files[f"hermes-gateway.service.d/{DROPIN}"])
        self.assertIn(" SANDBOX_CPUS=6 RESOURCE_WATCH_TRACE=/srv/sample/trace.ndjson\n",
                      files["agent-ops-resource-watch.service"])

    def test_refuses_wrong_values_before_writing(self):
        for name, value in (("AGENTS_CPU_WEIGHT", "100"), ("AGENTS_CPU_WEIGHT", "0"), ("SANDBOX_CPU_WEIGHT", "x"),
                            ("SANDBOX_CPUS", "3"), ("SANDBOX_CPUS", "4.5"), ("SANDBOX_CPUS", "08"),
                            ("DESKTOP_CPU_WEIGHT", "10001"), ("DESKTOP_CPU_WEIGHT", "a[$(id)]"),
                            ("RESOURCE_WATCH_TRACE", "/a b"), ("RESOURCE_WATCH_TRACE", "/a\nExecStart=/b")):
            with self.subTest(name=name, value=value):
                self.assertIn(name, self.script(code=2, **{name: value}))
        for args in (("--render-only",), ("--what",), ("--remove", "x"), ("",)):
            self.script(*args, code=2)
        self.assertEqual((self.calls(), self.files(self.home)), ([], {}))

    def test_installs_twice_and_removes_only_its_own_files(self):
        units = self.home / ".config/systemd/user"
        other = units / "orca-serve.service.d/own.conf"
        other.parent.mkdir(parents=True)
        other.write_text("[Service]\nNice=1\n")
        self.script()
        first = self.files(units)
        self.script()
        self.assertEqual(self.files(units), first)
        calls = self.calls()
        self.assertEqual(calls[-1], "--user enable --now agent-ops-resource-watch.timer")
        self.assertIn("--user set-property --runtime agents-sandbox.slice CPUQuota=1200%", calls)
        self.assertFalse([call for call in calls if "start " in call or "stop" in call])  # also no restart
        lowered = self.root / "run/systemd/user.control/orca-serve.service.d/50-CPUWeight.conf"
        lowered.parent.mkdir(parents=True)
        lowered.touch()
        self.script("--remove")
        self.assertEqual([path for path in units.rglob("*") if path != other.parent], [other])
        self.assertFalse(lowered.exists())
        self.assertIn("--user disable --now agent-ops-resource-watch.timer", self.calls())
        self.script("--remove")


class Root(Base):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "prefix"
        self.values(background_bytes=0, background_ratio=10, bytes=0, ratio=20)

    def values(self, **values):
        folder = self.prefix / "proc/sys/vm"
        folder.mkdir(parents=True, exist_ok=True)
        for name, value in values.items():
            (folder / f"dirty_{name}").write_text(f"{value}\n")

    def script(self, *args, code=0):
        result = subprocess.run(["bash", str(REPO / "scripts/resource-limits-root.sh"), *args], capture_output=True,
                                text=True, env=os.environ | dict(PREFIX=str(self.prefix)))
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        log = self.prefix / "commands.log"
        commands = log.read_text().replace(str(self.prefix), "").splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return commands

    def test_applies_live_and_restarts_nothing(self):
        weight = self.prefix / "sys/fs/cgroup/system.slice/docker.service/cpu.weight"
        weight.parent.mkdir(parents=True)
        weight.write_text("100\n")
        self.assertEqual(self.script("apply"), [
            "sysctl -q -p /etc/sysctl.d/90-agent-ops-dirty.conf", "systemctl daemon-reload",
            "systemctl set-property --runtime docker.service CPUWeight=500"])
        self.assertEqual(self.files(self.prefix / "etc"), {
            "sysctl.d/90-agent-ops-dirty.conf": "vm.dirty_background_bytes=33554432\nvm.dirty_bytes=134217728\n",
            **{f"systemd/system/{name}.service.d/{DROPIN}": "[Service]\nCPUWeight=500\n"
               for name in ("tailscaled", "ssh", "docker", "containerd")}})
        weight.write_text("500\n")
        self.assertEqual(len(self.script("apply")), 2)

    def test_removes_only_its_files_and_restores_the_first_values(self):
        other = self.prefix / "etc/systemd/system/docker.service.d/own.conf"
        other.parent.mkdir(parents=True)
        other.write_text("[Service]\n")
        self.script("apply")
        self.values(background_bytes=33554432, background_ratio=0, bytes=134217728, ratio=0)
        self.script("apply")  # must not save its own values
        self.assertEqual(self.script("remove"), [
            "sysctl -q -w vm.dirty_background_ratio=10", "sysctl -q -w vm.dirty_ratio=20", "systemctl daemon-reload"])
        self.assertEqual(self.files(self.prefix / "etc"), {"systemd/system/docker.service.d/own.conf": "[Service]\n"})
        self.assertFalse((self.prefix / "var/lib/agent-ops-kit").exists())
        self.assertEqual(self.script("remove"), ["systemctl daemon-reload"])

    def test_a_file_written_by_hand_is_not_taken_for_the_earlier_values(self):
        by_hand = self.prefix / "etc/sysctl.d/90-agent-ops-dirty.conf"
        by_hand.parent.mkdir(parents=True)
        by_hand.write_text("vm.dirty_bytes=134217728\n")
        self.values(background_bytes=33554432, background_ratio=0, bytes=134217728, ratio=0)
        self.script("apply")
        self.assertEqual(self.script("remove")[:2],
                         ["sysctl -q -w vm.dirty_background_ratio=10", "sysctl -q -w vm.dirty_ratio=20"])

    def test_restores_values_that_were_bytes(self):
        self.values(background_bytes=1000000, background_ratio=0, bytes=2000000, ratio=0)
        self.script("apply")
        self.assertEqual(self.script("remove")[:2], [
            "sysctl -q -w vm.dirty_background_bytes=1000000", "sysctl -q -w vm.dirty_bytes=2000000"])

    def test_status_changes_nothing(self):
        before = self.files(self.prefix)
        self.assertEqual(self.script("status"), [])
        self.script(code=2)
        self.assertEqual(self.files(self.prefix), before)

    @unittest.skipIf(os.geteuid() == 0, "needs a user without root")
    def test_needs_root_without_a_prefix(self):
        result = subprocess.run(["bash", str(REPO / "scripts/resource-limits-root.sh"), "apply"], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stderr), (1, "Run it with sudo\n"))


class Watch(Base):
    def setUp(self):
        super().setUp()
        self.now, self.trace = START, self.root / "trace.ndjson"
        for item in (patch.object(watch, "PROC", self.root / "proc"), patch.object(watch, "CGROUP", self.root / "cgroup"),
                     patch.object(watch.time, "time", lambda: self.now)):
            item.start()
            self.addCleanup(item.stop)
        self.apps = watch.user_group() / "app.slice"
        self.sandbox = watch.user_group() / "agents.slice/agents-sandbox.slice"
        for folder in (self.root / "proc/pressure", self.apps, self.sandbox / "test-1.scope", self.sandbox.parent / "a.scope",
                       self.sandbox.parent / "b.scope"):
            folder.mkdir(parents=True)
        (self.root / "proc/loadavg").write_text("7.50 6.00 5.00 1/2 3\n")
        for folder in (self.sandbox, self.sandbox.parent):
            (folder / "cpu.stat").write_text("usage_usec 9\nnr_throttled 2\nthrottled_usec 1234\n")
        (self.sandbox.parent / "cpu.max").write_text("max 100000\n")
        self.cpus(12)

    def cpus(self, count):
        (self.sandbox / "cpu.max").write_text(f"{count * 100000} 100000\n")

    def press(self, folder, suffix, values):
        for kind in watch.LIMITS:
            (folder / f"{kind}{suffix}").write_text(
                f"some avg10=99.00 avg60={values.get(kind, 0):.2f} avg300=0.00 total=1\nfull avg10=0.00 avg60=88.00 avg300=0.00 total=1\n")

    def run_once(self, code=0, system=None, **values):
        self.press(self.apps, ".pressure", values)
        self.press(self.root / "proc/pressure", "", system or values)
        self.now += 60
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = watch.main([])
        self.assertEqual(result, code, err.getvalue())
        return out.getvalue()

    def rows(self):
        return [json.loads(line) for line in (self.home / ".config/agent-ops-kit/resource-watch.log").read_text().splitlines()]

    def quotas(self):
        return [call.rpartition("=")[2] for call in self.calls()]

    def stall(self, at, gap, cpu, name="eventLoop.stalls"):
        with self.trace.open("a") as file:
            file.write(json.dumps(dict(name=name, endTimeUnixNano=str(int(at * 1e9)), attributes={
                "eventLoop.maxGapMs": gap, "eventLoop.maxGapCpuMs": cpu})) + "\n")

    def test_writes_one_short_line_and_says_nothing(self):
        self.assertEqual(self.run_once(cpu=5), "")
        (row,) = self.rows()
        self.assertEqual(row, dict(at=START + 60, cpu=5, io=0, memory=0, apps=dict(cpu=5, io=0, memory=0), load=7.5,
                                   agents=dict(scopes=2, throttled=1234, cpus=0),
                                   sandbox=dict(scopes=1, throttled=1234, cpus=12), stall=None, level="calm"))
        self.assertLess(len(json.dumps(row)), 500)
        self.assertEqual((self.home / ".config/agent-ops-kit/resource-watch.log").stat().st_mode & 0o777, 0o600)

    def test_a_spike_is_no_news(self):
        self.assertEqual([self.run_once(cpu=value) for value in (99, 99, 0, 99, 99, 0)], [""] * 6)
        self.assertEqual(self.quotas(), [])

    def test_warns_once_and_tells_the_end_once(self):
        out = [self.run_once(io=50) for _ in range(5)]
        self.assertEqual([bool(text) for text in out], [False, False, True, False, False])
        self.assertIn("The computer is overloaded: the desktop waits for the disk (50% of the last minute).", out[2])
        out = [self.run_once() for _ in range(6)]
        self.assertEqual(out, [""] * 4 + ["The computer is no longer overloaded.\n", ""])
        self.assertEqual(self.quotas(), [])  # a busy disk is no reason to take CPUs away

    def test_critical_cpu_lowers_the_quota_in_steps_and_calm_restores_it(self):
        self.run_once(cpu=80)
        self.run_once(cpu=80)
        self.assertIn("badly overloaded: the desktop waits for CPUs (80% of the last minute). "
                      "Test machines may use only 6 CPUs", self.run_once(cpu=80))
        self.cpus(6)
        self.run_once(cpu=80)
        self.cpus(4)
        self.run_once(cpu=80)
        self.assertEqual(self.quotas(), ["600%", "400%"])  # never below 4
        out = [self.run_once(cpu=50) for _ in range(5)]
        self.assertTrue(out[-1].startswith("The computer is overloaded"))
        self.assertEqual(len(self.quotas()), 2)  # still not calm
        out = [self.run_once() for _ in range(6)]
        self.assertIn("Test machines may use 12 CPUs again.", out[4])
        self.assertEqual(self.quotas(), ["600%", "400%", "1200%"])
        for call in self.calls():
            self.assertRegex(call, r"^--user set-property --runtime agents-sandbox\.slice CPUQuota=\d+%$")

    def test_a_failed_change_is_tried_again(self):
        (self.bin / "broken").touch()
        for _ in range(4):
            self.run_once(cpu=80)
        self.assertEqual(self.quotas(), ["600%", "600%"])
        self.assertFalse(watch.load(watch.STATE)["lowered"])

    def test_without_test_machines_there_is_nothing_to_lower(self):
        for path in (self.sandbox / "cpu.stat", self.sandbox / "cpu.max"):
            path.unlink()
        for _ in range(4):
            self.run_once(cpu=80)
        self.assertEqual((self.quotas(), self.rows()[-1]["sandbox"], self.rows()[-1]["level"]), ([], None, "critical"))

    def test_agents_that_wait_for_their_own_quota_are_no_overload(self):
        self.assertEqual([self.run_once(system=dict(cpu=99, io=99)) for _ in range(5)], [""] * 5)
        self.assertEqual((self.rows()[-1]["cpu"], self.quotas()), (99, []))
        for path in self.apps.iterdir():
            path.unlink()
        with patch.object(self, "press", lambda *_: None):  # without numbers for the apps those of the computer count
            self.assertIn("(99% of the last minute)", "".join(self.run_once() for _ in range(5)))

    def test_a_gap_starts_the_count_again(self):
        self.run_once(cpu=80)
        self.run_once(cpu=80)
        self.now += 3600
        self.assertEqual([bool(self.run_once(cpu=80)) for _ in range(3)], [False, False, True])

    def test_reads_the_newest_stall(self):
        os.environ["RESOURCE_WATCH_TRACE"] = str(self.trace)
        self.stall(START, 9000, 8000)
        self.trace.write_text(self.trace.read_text() + "x" * 300_000 + "\n")
        self.stall(START + 170, 46000, 300)
        self.stall(START + 175, 1, 1, name="mentions eventLoop.stalls")
        with self.trace.open("a") as file:
            file.write('{"name": "eventLoop.stalls", "cut')
        self.run_once(io=90)
        self.run_once(io=90)
        self.assertIn("The desktop server stood still for 46 s, and it hardly used a CPU", self.run_once(io=90))
        self.assertEqual(self.rows()[-1]["stall"], [46000, 300])
        self.now += 300
        self.run_once()
        self.assertIsNone(self.rows()[-1]["stall"])  # old
        self.trace.unlink()
        self.run_once()

    def test_the_log_stays_small(self):
        with patch.object(watch, "LOG_BYTES", 1000):
            for _ in range(30):
                self.run_once()
        folder = self.home / ".config/agent-ops-kit"
        logs = sorted(folder.glob("resource-watch.log*"))
        self.assertEqual([path.name for path in logs], ["resource-watch.log", "resource-watch.log.1"])
        self.assertLess(sum(path.stat().st_size for path in logs), 3000)

    def test_survives_a_damaged_state_and_names_a_real_error(self):
        self.run_once()
        for text in ("{", "[]", '{"at": 1}'):
            (self.home / ".config/agent-ops-kit/resource-watch.json").write_text(text)
            self.run_once()
        os.environ["SANDBOX_CPUS"] = "2"
        self.run_once(code=1)

    def test_show_remembers_nothing(self):
        self.press(self.apps, ".pressure", {})
        self.press(self.root / "proc/pressure", "", {})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(watch.main(["--show"]), 0)
        self.assertEqual((json.loads(out.getvalue())["load"], self.files(self.home)), (7.5, {}))

    def test_the_service_command_runs_from_the_checkout(self):
        """The real command of the unit. With the real /proc it says nothing on its first run and leaves no message."""
        subprocess.run(["bash", str(REPO / "scripts/resource-limits-install.sh"), "--render-only", str(self.root / "out")], check=True)
        unit = (self.root / "out/agent-ops-resource-watch.service").read_text()
        row = dict(line.split("=", 1) for line in unit.splitlines() if "=" in line)
        if not Path("/proc/pressure/cpu").exists():
            self.skipTest("this kernel has no pressure numbers")
        subprocess.run(shlex.split(row["ExecStart"]), cwd=row["WorkingDirectory"], check=True)
        self.assertEqual(len(self.rows()), 1)
        self.assertFalse((self.home / ".config/agent-ops-kit/watch/state.json").exists())


if __name__ == "__main__":
    unittest.main()
