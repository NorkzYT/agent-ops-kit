"""Exercise a paired worker against a disposable HTTPS queue without launching an agent."""

import io
import json
import os
import plistlib
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(KIT / "scripts/build-runners"))
sys.path.insert(0, str(KIT / "hermes/skills/kanban-workflow/scripts"))
import build_queue as q
import build_runner as runner
import server

SHA = "a" * 40


def archive(path="apps/ios/Phone.xcodeproj/project.pbxproj"):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.comment = SHA.encode()
        z.writestr(path, "source")
    return out.getvalue()


class Builds(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for module, key, value in (
            (q, "ROOT", self.root),
            (q, "REGISTRY", self.root / "projects.json"),
            (runner, "HOME", self.root),
        ):
            p = patch.object(module, key, value)
            p.start()
            self.addCleanup(p.stop)
        q.REGISTRY.write_text(
            json.dumps(
                {
                    "phone": {
                        "lane": "mac",
                        "repo": "acme/app",
                        "path": str(self.root),
                    }
                }
            )
        )
        self.recipes = {
            "phone": {
                "path": str(self.root),
                "apps": [["ios", "Phone", "iphone", "org.example.Phone", False]],
                "exclude": ["ios/SeparateTests"],
            },
            "pair": {
                "path": str(self.root),
                "apps": [
                    ["ios", "Tablet", "ipad", "org.example.pos", True],
                    ["mobile", "Handset", "iphone", "org.example.mobile", True],
                ],
            },
        }
        self.path = self.root / "recipes.json"
        self.path.write_text(json.dumps(self.recipes))
        allow = patch.dict(
            runner.APPS, {k: v["apps"] for k, v in q.mac_recipes(self.path).items()}
        )
        allow.start()
        self.addCleanup(allow.stop)
        self.data = archive()

    def test_local_recipes(self):
        with patch.dict(runner.APPS, clear=True):
            self.assertEqual(q.apps_for("pair"), self.recipes["pair"]["apps"])
        for field, value in (
            ("exclude", ["ios/../other"]),
            ("command", "sh"),
            ("apps", []),
            ("apps", [["../ios", "Phone", "iphone", "org.example.Phone", False]]),
            ("apps", [["ios", "-flag", "iphone", "org.example.Phone", False]]),
        ):
            self.path.write_text(
                json.dumps({"phone": dict(self.recipes["phone"], **{field: value})})
            )
            with self.assertRaises(ValueError):
                q.mac_recipes(self.path)

    def test_archive_scope(self):
        with patch.object(
            q,
            "git",
            side_effect=[
                b"git@github.com:Acme/App.git",
                b"",
                (SHA + "\trefs/heads/test").encode(),
                self.data,
            ],
        ) as git:
            q.snapshot(q.registry()["phone"], "phone", "test", SHA)
            self.assertEqual(
                git.call_args.args[-2:],
                ("apps/ios", ":(exclude)apps/ios/SeparateTests"),
            )

    def submit(self):
        with patch.object(q, "snapshot", return_value=self.data):
            return q.submit("phone", "feat/test", SHA, "card-1")

    def install_mac(self, launchctl):
        with (
            patch.object(sys, "platform", "darwin"),
            patch.object(runner, "LANE", "mac"),
            patch.dict(os.environ, HOME=str(self.root)),
            patch.object(os, "getuid", return_value=502),
            patch.object(runner, "run", return_value="staff"),
            patch.object(runner, "simulator"),
            patch.object(
                runner.shutil, "which", return_value="/usr/local/bin/xcodegen"
            ),
            patch.object(runner, "request"),
            patch.object(subprocess, "run", side_effect=launchctl),
        ):
            runner.install("100.64.0.1", "test-pin")

    def test_mac_missing_gui_keeps_pairing_and_agent_for_login(self):
        def no_desktop(cmd, **kwargs):
            self.assertIn(cmd[1], ("print", "bootstrap"))
            return subprocess.CompletedProcess(cmd, 125)

        with self.assertRaisesRegex(SystemExit, "paired.*desktop"):
            self.install_mac(no_desktop)
        label = "local.agent-ops-kit.build"
        plist = self.root / "Library/LaunchAgents" / (label + ".plist")
        self.assertTrue(plistlib.loads(plist.read_bytes())["RunAtLoad"])
        config = (self.root / "config.json").read_bytes()
        calls = []

        def desktop(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 113 if cmd[1] == "print" else 0)

        self.install_mac(desktop)
        self.assertEqual(calls[-1], ["launchctl", "bootstrap", "gui/502", str(plist)])
        self.assertEqual((self.root / "config.json").read_bytes(), config)

    def test_mac_retry_leaves_loaded_agent_alone(self):
        def loaded(cmd, **kwargs):
            self.assertEqual(
                cmd, ["launchctl", "print", "gui/502/local.agent-ops-kit.build"]
            )
            return subprocess.CompletedProcess(cmd, 0)

        self.install_mac(loaded)

    def test_idempotent_claim_and_interruption(self):
        first = self.submit()
        self.assertEqual(first["run_id"], self.submit()["run_id"])
        self.assertFalse(q.claim("windows"))
        job = q.claim("mac")
        self.assertFalse(q.claim("mac"))
        for _ in range(2):
            with q.database() as db:
                db.execute("UPDATE jobs SET expires=0")
            retry = q.claim("mac")
            self.assertNotEqual(job, retry)
            with self.assertRaises(ValueError):
                q.handle("mac", "source", job)
        self.assertEqual(q.status(job["id"])["status"], "interrupted")

    def test_refuse_wrong_source(self):
        self.submit()
        job = q.claim("mac")
        for data, sha in (
            (self.data, "b" * 40),
            (archive("../escape"), SHA),
            (archive("C:/file"), SHA),
        ):
            with self.assertRaises(ValueError):
                runner.unpack(
                    data, self.root, dict(job, sha=sha, digest=runner.digest(data))
                )
        with self.assertRaises(ValueError):
            runner.unpack(b"unexpected", self.root, job)
        with self.assertRaises(ValueError):
            runner.validate_job(dict(job, command="ignored"), "mac")
        with self.assertRaises(ValueError):
            runner.validate_job(job, "windows")

    def test_branch_moved_and_repo_mismatch(self):
        self.assertEqual(q.project_for("git@github.com:Acme/App.git", "mac"), "phone")
        with self.assertRaises(ValueError):
            q.project_for("https://github.com/other/app", "mac")
        with (
            patch.object(
                q,
                "git",
                side_effect=[
                    b"https://github.com/acme/app",
                    b"",
                    b"b" * 40 + b"\trefs/heads/feat/test",
                ],
            ),
            self.assertRaisesRegex(ValueError, "head changed"),
        ):
            q.submit("phone", "feat/test", SHA, "a")

    def test_pair_requires_both_distinct_apps(self):
        job = {"project": "pair", "sha": SHA, "lane": "mac", "digest": "d" * 64}
        result = {
            "project": "pair",
            "sha_tested": SHA,
            "digest": job["digest"],
            "dirty_tree": False,
            "status": "pass",
            "tests": {"passed": 2, "skipped": 0, "failed": 0},
            "artifacts": ["a", "b"],
            "simulators": [],
        }
        for scheme, kind, bundle in (
            ("Tablet", "ipad", "org.example.pos"),
            ("Handset", "iphone", "org.example.mobile"),
        ):
            result["simulators"].append(
                {
                    "scheme": scheme,
                    "kind": kind,
                    "bundle_id": bundle,
                    "name": kind,
                    "os": "18",
                    "udid": kind,
                    "tests": {"passed": 1, "failed": 0, "skipped": 0},
                    "screenshots": ["shot"],
                    "result_bundle": "report",
                    "build_exit": 0,
                    "test_exit": 0,
                    "install_exit": 0,
                    "launch_exit": 0,
                }
            )
        q.validate_result(job, result)
        for field, bad in (
            ("bundle_id", "org.example.pos"),
            ("kind", "ipad"),
            ("scheme", "Tablet"),
            ("test_exit", 1),
            ("launch_exit", None),
            ("screenshots", []),
        ):
            sim = result["simulators"][1]
            with patch.dict(sim, {field: bad}), self.assertRaises(ValueError):
                q.validate_result(job, result)

    def test_dirty_tree(self):
        self.submit()
        job = q.claim("mac")

        def modify(app, root, *args):
            f = next(iter(runner.fingerprints(root)))
            f.chmod(0o600)
            f.write_text("different")

        with (
            patch.object(runner, "xcode", modify),
            patch.object(sys, "platform", "linux"),
        ):
            self.assertEqual(
                runner.execute(job, self.data, self.root, "mac")["status"], "fail"
            )

    def test_reject_mismatched_evidence(self):
        self.submit()
        job = q.claim("mac")
        for payload in (
            {"sha_tested": "b" * 40},
            {"dirty_tree": True},
            {"simulators": []},
            {"tests": {"passed": 0}},
        ):
            ev = {
                "status": "pass",
                "sha_tested": SHA,
                "digest": job["digest"],
                "project": "phone",
                "artifacts": ["report"],
                "dirty_tree": False,
                "tests": {"passed": 3, "failed": 0, "skipped": 0},
            }
            ev.update(payload)
            with self.assertRaises((ValueError, KeyError)):
                q.handle("mac", "finish", dict(job, evidence=ev))
        self.assertEqual(q.status(job["id"])["status"], "running")

    def test_dotnet_runner(self):
        job = {
            "project": "dotnet",
            "id": "a" * 64,
            "lease": "0" * 32,
            "sha": SHA,
            "digest": runner.digest(self.data),
        }

        def fake(cwd, *cmd):
            self.assertEqual(cmd[0], "dotnet")
            if cmd[1] == "test":
                (self.root / "test.trx").write_text(
                    '<TestRun><Counters passed="4" failed="0" notExecuted="0"/></TestRun>'
                )

        with patch.object(runner, "run", fake):
            result = runner.execute(job, self.data, self.root, "windows")
        q.validate_result(dict(job, lane="windows"), result)
        self.assertEqual(result["tests"]["passed"], 4)

    def test_simulator_uses_sdk_and_scheme_destinations(self):
        def device(version):
            return {
                "name": "iPhone 17",
                "deviceTypeIdentifier": "apple.iPhone-17",
                "isAvailable": True,
                "udid": f"AAAA000{version}-0000-0000-0000-000000000000",
            }

        devices = json.dumps(
            {
                "devices": {
                    f"com.apple.CoreSimulator.SimRuntime.iOS-26-{i}": [device(i)]
                    for i in (1, 2, 3)
                }
            }
        )
        lines = [
            "{ platform:iOS Simulator, arch:x86_64, id:"
            + device(i)["udid"]
            + ", name:iPhone 17 }"
            for i in (1, 2, 3)
        ]
        destinations = ""

        def fake(cwd, *cmd, **kwargs):
            if cmd == ("xcrun", "--sdk", "iphonesimulator", "--show-sdk-version"):
                return "26.2\n"
            if cmd[:3] == ("xcrun", "simctl", "list"):
                return devices
            self.assertIn("-showdestinations", cmd)
            self.assertIn(cmd[cmd.index("-scheme") + 1], ("Phone", "Tablet"))
            return destinations

        with patch.object(runner, "run", fake):
            self.assertEqual(runner.simulator("iphone", self.root)[0], (26, 2))
            destinations = "\n".join(lines)
            self.assertEqual(runner.simulator("iphone", self.root, "Phone")[0], (26, 2))
            destinations = (
                lines[0]
                + '\nIneligible destinations for the "Phone" scheme:\n'
                + lines[1]
            )
            self.assertEqual(runner.simulator("iphone", self.root, "Phone")[0], (26, 1))
            destinations = "{ platform:iOS Simulator, id:placeholder, name:Any iOS Simulator Device }"
            with self.assertRaisesRegex(ValueError, "Phone.*26.2"):
                runner.simulator("iphone", self.root, "Phone")
            destinations = lines[1]
            with self.assertRaisesRegex(ValueError, "Tablet.*26.2"):
                runner.simulator("ipad", self.root, "Tablet")
            tablet = dict(device(2), deviceTypeIdentifier="apple.iPad-Pro")
            devices = json.dumps({"devices": {"apple.iOS-26-2": [tablet]}})
            self.assertEqual(
                runner.simulator("ipad", self.root, "Tablet")[2], "apple.iPad-Pro"
            )

    def test_https_cycle(self):
        cert, key = self.root / "c.pem", self.root / "k.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-x509",
                "-subj",
                "/CN=test",
                "-keyout",
                key,
                "-out",
                cert,
            ],
            stderr=subprocess.DEVNULL,
            check=True,
        )
        pin = runner.digest(ssl.PEM_cert_to_DER_cert(cert.read_text()))
        with server.Server(("127.0.0.1", 0), server.Handler) as srv:
            srv.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            srv.ctx.load_cert_chain(cert, key)
            srv.peers = {"127.0.0.1": "mac"}
            srv.pairing_until = 10**10
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            config = {"host": "100.64.0.1", "pin": pin, "token": "b" * 64}
            conn = runner.http.client.socket.create_connection

            def local(host, *args, **kw):
                return conn(srv.server_address, *args, **kw)

            def fake(cwd, *cmd, **kw):
                if "--show-sdk-version" in cmd:
                    return "18.2"
                if "-showdestinations" in cmd:
                    return "{ platform:iOS Simulator, id:" + "2" * 36 + ", name:Phone }"
                if cmd[:3] == ("xcrun", "simctl", "list"):
                    return json.dumps(
                        {
                            "devices": {
                                "com.apple.CoreSimulator.SimRuntime.iOS-18-2": [
                                    {
                                        "name": "Phone",
                                        "udid": "2" * 36,
                                        "deviceTypeIdentifier": "apple.iPhone-16",
                                        "isAvailable": True,
                                    }
                                ]
                            }
                        }
                    )
                if cmd[:3] == ("xcrun", "simctl", "create"):
                    return "1" * 36
                if cmd[0] == "xcodebuild":
                    self.assertIn("CODE_SIGNING_ALLOWED=NO", cmd)
                    app = (
                        Path(cmd[cmd.index("-derivedDataPath") + 1])
                        / "Build/Products/Debug-iphonesimulator/Phone.app"
                    )
                    app.mkdir(parents=True, exist_ok=True)
                    (app / "Info.plist").write_bytes(
                        plistlib.dumps({"CFBundleIdentifier": "org.example.Phone"})
                    )
                if cmd[1] == "xcresulttool":
                    return json.dumps(
                        {"passedTests": 5, "failedTests": 0, "skippedTests": 0}
                    )
                if "screenshot" in cmd:
                    Path(cmd[-1]).write_bytes(b"\x89PNG\r\n\x1a\n")
                return ""

            try:
                with (
                    patch.object(runner.http.client.socket, "create_connection", local),
                    patch.object(runner, "run", fake),
                    patch.object(runner.time, "sleep"),
                ):
                    with self.assertRaisesRegex(ValueError, "Certificate"):
                        runner.request(
                            dict(config, pin="wrong"), "pair", {"lane": "mac"}
                        )
                    runner.request(config, "pair", {"lane": "mac"})
                    with self.assertRaisesRegex(ValueError, "403"):
                        runner.request(dict(config, token="c" * 64), "claim")
                    job = self.submit()
                    runner.cycle(config)
                    result = q.status(job["run_id"])
                    self.assertEqual(result["status"], "completed")
                    self.assertEqual(json.loads(result["output"])["tests"]["passed"], 5)
                    self.assertFalse(list(self.root.glob("*.zip")))
            finally:
                srv.shutdown()
                thread.join()
