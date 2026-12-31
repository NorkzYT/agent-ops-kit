"""Opt-in, user-local tools. No agent proxy, provider changes or automatic scans."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

ROOT = Path.home() / ".local/share/agent-ops-kit/optional"
UA = ROOT / "understand-2.10.6"
ENGINE = ROOT / "caveman-5.1.0"
LINKS = {Path.home() / ".understand-anything-plugin": UA,
         Path.home() / ".hermes/skills/understand-anything": UA / "skills"}
PINS = {
    "understand": ("KnowifyLab/Understand-Anything", "2.10.6",
                   "54e829d41abaf6bcb15241cb96b9173e572951f2e0b8c59d51d352c48dc0a999"),
    "caveman": ("JuliusBrussee/caveman", "5.1.0",
                 "488f97b08a56d5ed27608da2dd6c5420a1f26ac816a2acd3b3ba76c7634e3707"),
}


def source(tool, tmp):
    repo, version, digest = PINS[tool]
    url = f"https://codeload.github.com/{repo}/tar.gz/refs/tags/v{version}"
    archive = tmp / "source.tgz"
    with urllib.request.urlopen(url, timeout=90) as response, archive.open("wb") as out:
        shutil.copyfileobj(response, out)
    with archive.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise SystemExit("Unexpected upstream archive. Review the pin.")
    with tarfile.open(archive) as tar:
        tar.extractall(tmp, filter="data")
    return tmp / (repo.split("/")[1] + "-" + version)


def engine(binary, home, *args, **kw):
    return subprocess.run([binary, *args], env=dict(os.environ, CAVEMAN_HOME=str(home)),
                          check=True, **kw)


def benchmark(binary):
    error = b"2026-01-01 12:00:01 ERROR synthetic failure ABC123"
    data = b"2026-01-01 12:00:00 INFO worker job completed\n" * 200 + error + b"\n"
    with tempfile.TemporaryDirectory() as tmp:
        result = engine(binary, tmp, "compress", input=data, capture_output=True)
        stats = json.loads(result.stderr)
        recovered = engine(binary, tmp, "retrieve", stats["recovery_handle"], stdout=subprocess.PIPE)
        if recovered.stdout != data or error not in result.stdout or stats["ratio"] <= 0:
            raise SystemExit("Compression or recovery check failed")
        print(f"Synthetic log, estimated tokens {stats['tokens_before']} -> {stats['tokens_after']}. "
              "Error retained. Exact recovery passed.")


ROUTER = Path(__file__).resolve().parents[1] / "hermes/plugins/model-router"


def automatic_installed():
    installed = Path.home() / ".hermes/plugins/model-router"
    return all((installed / name).is_file() and (installed / name).read_bytes() == (ROUTER / name).read_bytes()
               for name in ("caveman.py", "task_intent.py", "__init__.py", "plugin.yaml"))


def gateway_status():
    lifecycle = runpy.run_path(str(Path(__file__).with_name("specialist-activate.py")))
    gateway = lifecycle["gateway_state"](lifecycle["gateway_unit"]())
    pending = lifecycle["restart_pending"](Path.home() / ".hermes", gateway)
    if pending:
        return "restart pending (plugin or config newer than gateway). When idle run make hermes-restart from your terminal."
    if pending is False:
        return "started after installed files changed (check a real turn to confirm use)"
    return "load state unknown (" + gateway["state"] + ")"


def benchmark_hook():
    transform = runpy.run_path(str(ROUTER / "caveman.py"))["transform"]
    listing = "".join(f"ok  example.org/pkg/module{i} 0.032s\n" for i in range(200))
    with tempfile.TemporaryDirectory() as tmp:
        transform.__globals__.update(ROOT=Path(tmp), enabled=lambda: True)
        short = transform("go test ./...", listing, 0)
        if not short or transform("go test ./...", listing + "WARNING: sample", 0):
            raise SystemExit("Automatic filter benchmark failed")
        repeated = "All checks passed!\n" * 300
        collapsed = transform("make lint", repeated, 0)
        if not collapsed or transform("make lint", repeated, 1) or transform("make lint", repeated, 0, "minimal"):
            raise SystemExit("Automatic mode benchmark failed")
        print(f"Repeated lint success lines: {len(repeated)} -> {len(collapsed)} bytes. Failed and minimal untouched.")
        print(f"Automatic test listing, {len(listing.encode())} -> {len(short.encode())} bytes "
              "including recovery instructions. Warning passed through.")


def graph(plugin, project, query):
    subprocess.run(["node", plugin / "scripts/query-graph.mjs", "--project", project,
                    "--max-tokens", "1500", "--", query], check=True)


def linked(path, target):
    return path.is_symlink() and path.readlink() == target


def install(tool, dest):
    if tool == "understand":
        for path, target in LINKS.items():
            if os.path.lexists(path) and not linked(path, target):
                raise SystemExit(f"Refusing to replace {path}")
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            tmp = Path(folder)
            repo = source(tool, tmp)
            if tool == "understand":
                plugin = repo / "understand-anything-plugin"
                for args in (["install", "--frozen-lockfile", "--ignore-scripts"],
                             ["--filter", "@understand-anything/core", "build"], ["run", "build"]):
                    subprocess.run(["pnpm", *args], cwd=plugin, check=True)
                sample = tmp / "sample/.ua"
                sample.mkdir(parents=True)
                shutil.copy(plugin / "packages/dashboard/public/knowledge-graph.json", sample)
                graph(plugin, sample.parent, "architecture")
                plugin.rename(dest)
            else:
                binary = tmp / "engine"
                subprocess.run(["go", "build", "-mod=readonly", "-o", binary,
                                "./engine/cmd/caveman-engine"], cwd=repo, check=True)
                benchmark(binary)
                binary.rename(dest)
    if tool == "understand":
        for path, target in LINKS.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            if not linked(path, target):
                path.symlink_to(target)
    print("Installed", dest)


def required(key):
    value = os.environ.get(key)
    if not value:
        raise SystemExit(f"Set {key} on the make command line")
    return value


def project_dir():
    path = Path(required("PROJECT")).resolve()
    if not path.is_dir():
        raise SystemExit("PROJECT must be a directory")
    return path


def main(action):
    tool, op = action.split("-", 1)
    dest = UA if tool == "understand" else ENGINE
    flag = ROOT / "compression-enabled"
    automatic = ROOT / "automatic-compression"
    if op == "status":
        print(dest, "present" if dest.exists() else "missing")
        if tool == "understand":
            for path, target in LINKS.items():
                print(path, "linked" if linked(path, target) else "unlinked")
        else:
            cm = runpy.run_path(str(ROUTER / "caveman.py"))
            print("Kit mode:", cm["default_mode"](ROOT) if automatic.is_file() else "off")
            print("Regular Hermes hook files", "match kit" if automatic_installed() else "missing or different")
            print("Automatic hook flag", "enabled" if automatic.is_file() else "disabled")
            print("Host gateway:", gateway_status())
            print("Explicit stdin compression", "enabled" if flag.is_file() else "disabled")
        return
    if op == "install":
        install(tool, dest)
        return
    if op == "mode":
        mode = required("MODE")
        cm = runpy.run_path(str(ROUTER / "caveman.py"))
        if mode not in cm["MODES"]:
            raise SystemExit("Choose MODE=adaptive, aggressive, minimal or off")
        if not automatic_installed() or not automatic.is_file() or not ENGINE.is_file():
            raise SystemExit("Install matching automatic hooks and run make caveman-enable first")
        with tempfile.NamedTemporaryFile(mode="w", dir=ROOT, delete=False) as out:
            out.write(mode + "\n")
        Path(out.name).replace(ROOT / "compression-mode")
        print(f"Automatic mode: {mode}. Applies to new turns in a matching plugin.")
        return
    if op == "disable":
        automatic.unlink(missing_ok=True)
        flag.unlink(missing_ok=True)
        return
    if not dest.exists():
        raise SystemExit(f"Run make {tool}-install first")
    if op == "query":
        graph(UA, project_dir(), required("QUERY"))
    elif op == "update":
        project = project_dir()
        if not all(linked(p, t) for p, t in LINKS.items()):
            raise SystemExit("Check make understand-status before refreshing")
        if os.environ.get("APPLY") != "1" or os.environ.get("DRY_RUN") == "1":
            print("In a trusted Hermes session opened in", project, "run /understand --no-auto-update")
            return
        if project == Path.home() or project == Path("/"):
            raise SystemExit("Choose a specific project")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from git_sign_in import env_files_keep_block
        from honcho_env import automated_env
        # Without a profile Hermes takes the one of HERMES_HOME, or the one that `hermes profile use` keeps, or the main folder.
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
        active = home / "active_profile"
        if home.parent.name != "profiles" and active.exists():
            name = active.read_text(encoding="utf-8-sig").strip().lower()
            home = home / "profiles" / name if name not in ("", "default") else home
        try:
            env_files_keep_block(home)
        except (OSError, ValueError) as error:
            raise SystemExit(str(error)) from None
        # Single-query mode sends slash commands literally. Request the skill explicitly.
        subprocess.run(["hermes", "chat", "--oneshot", "-q",
                        "Load the understand skill and run its incremental analysis of the current "
                        "directory with --no-auto-update. Keep graph files local. Do not publish, "
                        "install hooks, or edit source. Report freshness and incomplete coverage."],
                       cwd=project, check=True, env=dict(automated_env(), HERMES_HOME=str(home)))
        graph(UA, project, "architecture")
    elif op in ("benchmark", "enable"):
        benchmark(ENGINE)
        benchmark_hook()
        if op == "enable":
            if automatic_installed():
                automatic.touch(mode=0o600)
                print("Regular Hermes automatic hook enabled. See make caveman-status for mode.")
            else:
                print("Only stdin enabled. Install the matching regular model-router for automatic compression.")
            flag.touch(mode=0o600)
    elif op in ("compress", "recover"):
        home = ROOT / "recovery"
        if op == "compress" and not flag.is_file():
            raise SystemExit("Run make caveman-enable first")
        home.mkdir(mode=0o700, exist_ok=True)
        engine(ENGINE, home, *(["compress"] if op == "compress" else ["retrieve", required("HANDLE")]))
    else:
        raise SystemExit("Unknown command")


if __name__ == "__main__":
    main(sys.argv[1])
