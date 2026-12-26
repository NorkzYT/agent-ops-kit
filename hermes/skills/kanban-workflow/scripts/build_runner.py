"""Build-only poller. No repository credentials, chat prompts or remote command execution."""

from __future__ import annotations

import hashlib
import http.client
import io
import ipaddress
import json
import os
import plistlib
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PurePosixPath

HOME = Path.home() / ".kit-build"
# The installer embeds the reviewed allowlist in the checksum-pinned worker.
APPS = {}
LANE = "windows" if sys.platform == "win32" else "mac"
MAX_SIZE = 128 * 1024 * 1024


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate_job(job, lane):
    require(
        set(job) == {"id", "project", "sha", "digest", "lease"}, "Unexpected job fields"
    )
    for key, size in (("id", 64), ("digest", 64), ("sha", 40), ("lease", 32)):
        require(re.fullmatch(rf"[a-f0-9]{{{size}}}", job[key]), "Invalid " + key)
    require(
        job["project"] in (APPS if lane == "mac" else ("dotnet",)),
        "Wrong project or lane",
    )


def unpack(data, root, job):
    require(digest(data) == job["digest"], "Source archive mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        require(z.comment.decode("ascii") == job["sha"], "Archive commit mismatch")
        require(sum(i.file_size for i in z.infolist()) <= MAX_SIZE, "Archive too large")
        for i in z.infolist():
            path = PurePosixPath(i.filename)
            require(
                path.parts
                and not path.is_absolute()
                and not re.search(r"[\\:\x00-\x1f]", i.filename)
                and all(
                    p not in ("..", ".") and p.lower() != ".git" and p == p.rstrip(". ")
                    for p in path.parts
                ),
                "Invalid source path",
            )
            if i.is_dir():
                continue
            require(
                stat.S_IFMT(i.external_attr >> 16) in (0, stat.S_IFREG),
                "Non-file in archive",
            )
            out = root / path
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("xb") as f:
                f.write(z.read(i))
            out.chmod(0o555 if i.external_attr >> 16 & 0o111 else 0o444)


def fingerprints(root):
    result = {}
    for p in root.rglob("*"):
        require(not p.is_symlink(), "Unexpected link in source tree")
        if p.is_file():
            result[p] = digest(p.read_bytes())
    return result


def unchanged(before):
    return all(
        p.is_file() and not p.is_symlink() and digest(p.read_bytes()) == sha
        for p, sha in before.items()
    )


def run(cwd, *argv, timeout=1200):
    # Never inherit shell commands or Git/cloud credentials from the login session.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "PATH",
            "HOME",
            "USER",
            "LOGNAME",
            "TMPDIR",
            "TEMP",
            "TMP",
            "LANG",
            "LC_ALL",
            "SYSTEMROOT",
            "LOCALAPPDATA",
            "APPDATA",
            "USERPROFILE",
            "PROGRAMFILES",
            "WINDIR",
        }
    }
    env.update(GIT_TERMINAL_PROMPT="0", DOTNET_CLI_TELEMETRY_OPTOUT="1")
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        timeout=timeout,
        check=True,
    ).stdout


def simulator(family, cwd, scheme=None):
    sdk = run(cwd, "xcrun", "--sdk", "iphonesimulator", "--show-sdk-version").strip()
    require(re.fullmatch(r"\d+\.\d+(?:\.\d+)?", sdk), "Unknown iOS Simulator SDK")
    preferred = tuple(map(int, sdk.split(".")[:2]))
    eligible = None
    if scheme:
        # simctl also lists devices that Xcode cannot use for this scheme.
        report = run(
            cwd,
            "xcodebuild",
            "-project",
            scheme + ".xcodeproj",
            "-scheme",
            scheme,
            "-configuration",
            "Debug",
            "-showdestinations",
        )
        eligible = set()
        for line in report.splitlines():
            if line.strip().lower().startswith("ineligible destinations"):
                break
            if "error:" in line or not re.search(
                r"platform:\s*iOS Simulator\s*,", line
            ):
                continue
            match = re.search(r"\bid:\s*([a-fA-F0-9-]{36})\b", line)
            if match:
                eligible.add(match[1].upper())
    devices = json.loads(
        run(cwd, "xcrun", "simctl", "list", "devices", "available", "-j")
    )["devices"]
    choices = []
    for runtime, entries in devices.items():
        if ".iOS-" not in runtime:
            continue
        version = tuple(int(x) for x in runtime.split(".iOS-")[1].split("-"))
        for d in entries:
            model = d.get("deviceTypeIdentifier", "")
            if (
                version >= (18,)
                and d.get("isAvailable")
                and model.split(".")[-1].lower().startswith(family)
                and (eligible is None or d.get("udid", "").upper() in eligible)
            ):
                choices.append((version, runtime, model, d["name"]))
    require(
        choices,
        f"No eligible {family} simulator for {scheme or 'setup'} (iOS 18+). "
        f"Check iOS {sdk} in Xcode Settings > Components and create a {family} device.",
    )
    return max(choices, key=lambda item: (item[0][:2] == preferred, item))


def xcode(app, root, work, evidence):
    folder, scheme, kind, bundle, generate = app
    cwd = root / "apps" / folder
    sim = {"kind": kind, "bundle_id": bundle, "scheme": scheme, "screenshots": []}
    evidence["simulators"].append(sim)
    out = work / scheme
    out.mkdir()
    if generate:
        run(cwd, "xcodegen", "generate")
    require(
        (cwd / (scheme + ".xcodeproj/project.pbxproj")).is_file(), "Missing project"
    )
    version, runtime, model, name = simulator(kind, cwd, scheme)
    udid = run(
        cwd, "xcrun", "simctl", "create", "Kit-" + uuid.uuid4().hex[:10], model, runtime
    ).strip()
    require(re.fullmatch("[0-9A-Fa-f-]{36}", udid), "Invalid simulator ID")
    dest = "platform=iOS Simulator,id=" + udid
    sim.update(
        name=name, os="iOS " + ".".join(map(str, version)), udid=udid, destination=dest
    )
    result = out / "tests.xcresult"
    shot = out / "launch.png"
    build = [
        "-project",
        scheme + ".xcodeproj",
        "-scheme",
        scheme,
        "-configuration",
        "Debug",
        "-destination",
        dest,
        "-derivedDataPath",
        str(out / "DerivedData"),
        "-parallel-testing-enabled",
        "NO",
        "CODE_SIGNING_ALLOWED=NO",
        "CODE_SIGNING_REQUIRED=NO",
    ]
    product = (
        out / "DerivedData/Build/Products/Debug-iphonesimulator" / (scheme + ".app")
    )
    try:
        run(cwd, "xcrun", "simctl", "boot", udid)
        run(cwd, "xcrun", "simctl", "bootstatus", udid, "-b", timeout=240)
        for step, cmd in (
            ("build", ["xcodebuild", "build-for-testing", *build]),
            (
                "test",
                [
                    "xcodebuild",
                    "test-without-building",
                    *build,
                    "-resultBundlePath",
                    str(result),
                ],
            ),
            ("install", ["xcrun", "simctl", "install", udid, str(product)]),
            ("launch", ["xcrun", "simctl", "launch", udid, bundle]),
        ):
            if step == "install":
                with (product / "Info.plist").open("rb") as f:
                    require(
                        plistlib.load(f)["CFBundleIdentifier"] == bundle,
                        "Wrong app bundle",
                    )
            sim[step + "_exit"] = 1
            log = run(cwd, *cmd)
            (out / (step + ".log")).write_text(log)
            sim[step + "_exit"] = 0
            if step == "test":
                counts = json.loads(
                    run(
                        cwd,
                        "xcrun",
                        "xcresulttool",
                        "get",
                        "test-results",
                        "summary",
                        "--path",
                        str(result),
                    )
                )
                sim["tests"] = {
                    k: counts[k + "Tests"] for k in ("passed", "failed", "skipped")
                }
                require(
                    sim["tests"]["passed"] > 0 and not sim["tests"]["failed"],
                    "No passing test suite",
                )
                sim["result_bundle"] = str(result)
        time.sleep(2)
        run(cwd, "xcrun", "simctl", "io", udid, "screenshot", str(shot))
        require(
            shot.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), "Missing screenshot"
        )
        sim["screenshots"].append(str(shot))
        evidence["artifacts"].extend([str(shot), str(result)])
        for key in sim["tests"]:
            evidence["tests"][key] += sim["tests"][key]
    finally:
        run(cwd, "xcrun", "simctl", "delete", udid, timeout=120)


def dotnet(root, out, evidence):
    run(root, "dotnet", "build", "--configuration", "Debug")
    run(
        root,
        "dotnet",
        "test",
        "--configuration",
        "Debug",
        "--no-build",
        "--logger",
        "trx",
        "--results-directory",
        str(out),
    )
    for report in out.glob("*.trx"):
        counts = ET.parse(report).find(".//{*}Counters").attrib
        for key, field in (
            ("passed", "passed"),
            ("failed", "failed"),
            ("skipped", "notExecuted"),
        ):
            evidence["tests"][key] += int(counts[field])
        evidence["artifacts"].append(str(report))
    require(
        evidence["tests"]["passed"] > 0 and not evidence["tests"]["failed"],
        "Missing or failed tests",
    )


def execute(job, data, work, lane):
    validate_job(job, lane)
    root = work / "src"
    root.mkdir()
    unpack(data, root, job)
    original = fingerprints(root)
    require(original, "Empty source")
    evidence = {
        "status": "pass",
        "sha_tested": job["sha"],
        "project": job["project"],
        "digest": job["digest"],
        "repo_dir": str(root),
        "dirty_tree": False,
        "simulators": [],
        "artifacts": [],
        "failures": [],
        "tests": {"passed": 0, "failed": 0, "skipped": 0},
    }
    try:
        if sys.platform == "darwin":
            for path in original:
                os.chflags(path, stat.UF_IMMUTABLE)
        if lane == "mac":
            for app in APPS[job["project"]]:
                xcode(app, root, work, evidence)
        else:
            dotnet(root, work, evidence)
    except subprocess.CalledProcessError as exc:
        (work / "failure.log").write_text(exc.stdout or "")
        # Keep raw output on the worker. Report actionable diagnostics only.
        errors = [
            line
            for line in (exc.stdout or "").splitlines()
            if "error:" in line or " failed" in line
        ]
        evidence["status"] = "fail"
        evidence["failures"] = [f"{exc.cmd[0]} {exc.cmd[1]} exit {exc.returncode}"] + [
            s[:300] for s in errors[:5]
        ]
    finally:
        if sys.platform == "darwin":
            for path in original:
                if path.exists() and not path.is_symlink():
                    os.chflags(path, 0)
        if not unchanged(original):
            evidence.update(status="fail", dirty_tree=True)
            evidence["failures"].append("Source modified during validation")
    return evidence


def request(config, action, payload=None):
    host = config["host"]
    require(
        ipaddress.ip_address(host) in ipaddress.ip_network("100.64.0.0/10"),
        "Not a tailnet address",
    )
    # Pin the exact server certificate before sending a token or any data.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(host, 9447, timeout=45, context=ctx)
    try:
        conn.connect()
        require(
            digest(conn.sock.getpeercert(binary_form=True)) == config["pin"],
            "Certificate mismatch",
        )
        conn.request(
            "POST",
            "/" + action,
            json.dumps(payload or {}).encode(),
            {"Authorization": "Bearer " + config["token"]},
        )
        response = conn.getresponse()
        require(response.status == 200, f"Queue HTTP {response.status}")
        data = response.read(MAX_SIZE + 1)
        require(len(data) <= MAX_SIZE, "Result too large")
        return data if action == "source" else json.loads(data)
    finally:
        conn.close()


def cycle(config):
    pending = HOME / "pending.json"
    if not pending.exists():
        job = request(config, "claim")
        if not job:
            return
        validate_job(job, LANE)
        ticket = {k: job[k] for k in ("id", "lease")}
        source = request(config, "source", ticket)
        work = Path(tempfile.mkdtemp(prefix=job["id"][:12] + "-", dir=HOME))
        try:
            evidence = execute(job, source, work, LANE)
        except (
            ValueError,
            OSError,
            KeyError,
            subprocess.TimeoutExpired,
            zipfile.BadZipFile,
        ) as exc:
            evidence = {
                "status": "blocked",
                "blocker": str(exc)[:250],
                "sha_tested": job["sha"],
                "project": job["project"],
                "digest": job["digest"],
            }
        # Retain the reports, screenshots and logs, discard disposable build inputs and products.
        shutil.rmtree(work / "src", ignore_errors=True)
        for app in APPS.get(job["project"], ()):
            shutil.rmtree(work / app[1] / "DerivedData", ignore_errors=True)
        tmp = pending.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(ticket, evidence=evidence)))
        tmp.replace(pending)
    try:
        request(config, "finish", json.loads(pending.read_text()))
    except ValueError as exc:
        if str(exc) == "Queue HTTP 409":
            pending.rename(HOME / ("rejected-" + uuid.uuid4().hex + ".json"))
        raise
    pending.unlink()


def install(host, pin):
    require(
        sys.platform in ("darwin", "win32"),
        "Use the dedicated Mac or Windows build account",
    )
    HOME.mkdir(mode=0o700, exist_ok=True)
    os.environ["PATH"] = (
        "/opt/homebrew/bin:/usr/local/bin:" + os.environ["PATH"]
        if LANE == "mac"
        else os.environ["PATH"]
    )
    if LANE == "mac":
        require(
            os.getuid() and "admin" not in run(HOME, "id", "-Gn").split(),
            "Use a standard build-only account",
        )
        run(HOME, "xcodebuild", "-version")
        require(shutil.which("xcodegen"), "Install XcodeGen on this Mac")
        for kind in ("iphone", "ipad"):
            simulator(kind, HOME)
    else:
        run(HOME, "dotnet", "--version")
    path = HOME / "config.json"
    config = {"host": host, "pin": pin, "token": uuid.uuid4().hex + uuid.uuid4().hex}
    if path.exists():
        config = json.loads(path.read_text())
        require(
            (config["host"], config["pin"]) == (host, pin),
            "Different server already configured",
        )
    else:
        with path.open("x") as f:
            json.dump(config, f)
    request(config, "pair", {"lane": LANE})
    script = HOME / "build_runner.py"
    if Path(__file__).resolve() != script:
        shutil.copyfile(__file__, script)
    args = [sys.executable, "-IB", str(script)]
    if LANE == "mac":
        label = "local.agent-ops-kit.build"
        plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
        plist.parent.mkdir(exist_ok=True, parents=True)
        plist.write_bytes(
            plistlib.dumps(
                {
                    "Label": label,
                    "ProgramArguments": args,
                    "RunAtLoad": True,
                    "KeepAlive": True,
                    "EnvironmentVariables": {"PATH": os.environ["PATH"]},
                    "StandardErrorPath": str(HOME / "runner.log"),
                }
            )
        )
        domain = f"gui/{os.getuid()}"
        # A retry must not interrupt an active simulator build. The saved
        # LaunchAgent is also loaded at login if setup ran outside the GUI.
        loaded = subprocess.run(
            ["launchctl", "print", domain + "/" + label],
            capture_output=True,
            check=False,
        )
        if loaded.returncode == 0:
            print(
                "Runner paired. LaunchAgent already loaded. Updates take effect at next login."
            )
            return
        result = subprocess.run(
            ["launchctl", "bootstrap", domain, str(plist)], check=False
        )
        if result.returncode == 125:
            raise SystemExit(
                f"Runner paired. LaunchAgent saved, but {domain} rejected startup. "
                "Sign in to the build user's Mac desktop to load it. "
                "Keep ~/.kit-build/config.json and check the queue before retrying."
            )
        result.check_returncode()
    else:
        subprocess.run(
            [
                "schtasks",
                "/Create",
                "/TN",
                "KitBuild",
                "/SC",
                "ONLOGON",
                "/RL",
                "LIMITED",
                "/IT",
                "/TR",
                subprocess.list2cmdline(args),
                "/F",
            ],
            check=True,
        )
        subprocess.run(["schtasks", "/Run", "/TN", "KitBuild"], check=True)
    print("Runner paired. Keep the build account signed in.")


if __name__ == "__main__":
    if os.name == "posix":
        os.umask(0o077)
    if len(sys.argv) == 4 and sys.argv[1] == "install":
        install(*sys.argv[2:])
    else:
        cfg = json.loads((HOME / "config.json").read_text())
        while True:
            try:
                cycle(cfg)
            except (OSError, ValueError, http.client.HTTPException) as exc:
                print(str(exc), file=sys.stderr, flush=True)
            time.sleep(10)
