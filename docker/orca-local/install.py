"""Install the optional private launcher. Do not touch public config or restart public Hermes."""
import hashlib
import http.client
import json
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

import yaml

from prepare import HERE, KIT, REVISION, runtime, stage
from relay import check_model, target

ROOT = Path.home() / ".local/share/agent-ops-kit/orca-local"
CACHE = Path.home() / ".cache/agent-ops-kit"
PLUGIN = "7dd3702933d5cc1ce1f0a44bba6525cc61ee6e16"
TOKENS = {"cl100k_base": "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
          "o200k_base": "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"}
PROJECT = "orca-hermes-local"


def run(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True)


def archive(repo, revision, dest, subtree=""):
    bare = CACHE / (repo.split("/")[1].removesuffix("-agent") + ".git")
    if not bare.exists():
        run("git", "init", "--bare", "-q", bare)
    git = ["git", "-C", bare]
    if subprocess.run([*git, "cat-file", "-e", revision + "^{commit}"], capture_output=True).returncode:
        run(*git, "fetch", "--depth=1", "https://github.com/" + repo + ".git", revision)
    dest.mkdir()
    with subprocess.Popen([*git, "archive", revision + subtree], stdout=subprocess.PIPE) as proc:
        subprocess.run(["tar", "-x", "-C", dest], stdin=proc.stdout, check=True)
        if proc.wait():
            raise SystemExit("Pinned archive unavailable")


def download(url, digest):
    cached = CACHE / digest
    if not cached.exists():
        with urllib.request.urlopen(url, timeout=90) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise SystemExit("Download failed verification")
        cached.write_bytes(data)
    if hashlib.sha256(cached.read_bytes()).hexdigest() != digest:
        raise SystemExit(f"Invalid cache at {cached}")
    return cached


def token_cache(dest):
    dest.mkdir()
    for encoding, expected in TOKENS.items():
        url = f"https://openaipublic.blob.core.windows.net/encodings/{encoding}.tiktoken"
        key = hashlib.sha1(url.encode()).hexdigest()
        shutil.copyfile(download(url, expected), dest / key)


def workspace_path(name):
    path = Path(name).expanduser().resolve(strict=True)
    if (not path.is_dir() or len(path.parts) < 3 or not re.fullmatch(r"/[A-Za-z0-9._/-]+", str(path))
            or path.parts[1] not in ("opt", "home", "srv", "mnt", "work")
            or Path.home().is_relative_to(path)
            or any(path.is_relative_to(Path.home() / hidden) for hidden in (".hermes", ".local", ".ssh"))
            or not os.access(path, os.R_OK | os.W_OK | os.X_OK)):
        raise SystemExit("Choose a writable project directory under /opt, /home, /srv, /mnt or /work")
    return path


def probe(provider):
    host = target(provider["base_url"])
    models = list(dict.fromkeys([provider["default_model"], *provider["models"]]))
    vision = None
    for name in [*models, "qwen3-embedding:8b"]:
        conn = http.client.HTTPConnection(host, 11434, timeout=30)
        try:
            conn.request("POST", "/api/show", json.dumps({"model": name}), {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise SystemExit(f"Install the local Ollama tag {name} before continuing")
            metadata = json.load(response)
            check_model(name, metadata)
            caps = metadata.get("capabilities", [])
            if name in models and "completion" not in caps:
                raise SystemExit(f"Expected a chat model for {name}")
            if name == models[0] and "tools" not in caps:
                raise SystemExit("The default chat model needs tool support")
            if name not in models and "embedding" not in caps:
                raise SystemExit("Expected an embedding model")
            if "vision" in caps and name in models and not vision:
                vision = name
        finally:
            conn.close()
    return vision


def build():
    doc = yaml.safe_load((HERE / "compose.yaml").read_text())
    for image in {s["image"] for key, s in doc["services"].items() if key != "agent"}:
        if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode:
            run("docker", "pull", image)
    run("docker", "build", "--build-arg", "BASE=" + doc["x-image"], "-t",
        doc["services"]["agent"]["image"], HERE)


def prepare_runtime(new):
    source = new / "upstream"
    archive("NousResearch/hermes-agent", REVISION, source)
    venv = new.parent / "venv"
    # Use the standalone Python pinned by this exact Hermes release.
    manifest = json.loads((source / "pm/lock.json").read_text())
    artifact = manifest["packages"]["python"]["artifacts"]["linux-x64"]
    run("tar", "-xzf", download(artifact["url"], artifact["sha256"]), "-C", new)
    os.environ["UV_PROJECT_ENVIRONMENT"] = str(venv)
    run("uv", "sync", "--frozen", "--no-install-project", "--no-dev", "--extra", "acp",
        "--extra", "mcp", "--python", new / "python/bin/python3", cwd=source)
    run("uv", "pip", "install", "--python", venv / "bin/python", "honcho-ai==2.11.0")
    runtime(new, venv)
    (new / "runtime-revision").write_text(REVISION + "\n")


def prepare(root, workspace, provider, vision):
    CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as temp:
        new = Path(temp) / "new"
        new.mkdir(mode=0o700)
        plugin = Path(temp) / "plugin"
        archive("plastic-labs/honcho", PLUGIN, plugin, ":hermes-plugin-honcho")
        stage(new, Path.home() / ".hermes", provider, workspace, plugin, vision)
        token_cache(new / "tokens")
        prepare_runtime(new)
        run("docker", "compose", "config", "-q", cwd=new)
        build()
        new.rename(root)


def main():
    if platform.system() != "Linux" or platform.machine() != "x86_64" or os.getuid() == 0:
        raise SystemExit("Run as the Hermes user on Linux x86-64")
    os.umask(0o022)  # Private root 0700. Container service UIDs read individual mounted files.
    # Keep Compose interpolation and project selection independent of the caller.
    for key in list(os.environ):
        if key.startswith("COMPOSE_") or key in ("LOCAL_WORKSPACE", "LOCAL_UID", "LOCAL_GID",
                "DB_PASSWORD", "CHAT_MODELS", "LOCAL_MODEL", "OLLAMA_BASE_URL", "EMBED_MODEL"):
            del os.environ[key]
    source = Path.home() / ".hermes/config.yaml"
    provider = yaml.safe_load(source.read_text()).get("providers", {}).get("ollama")
    if not provider:
        raise SystemExit("Configure providers.ollama first. See docs/orca-hermes.md")
    saved = ROOT / "workspace"
    workspace = workspace_path(os.environ.get("ORCA_WORKSPACE", saved.read_text() if saved.exists() else KIT))
    vision = probe(provider)
    label = "label=com.docker.compose.project=" + PROJECT
    containers = subprocess.check_output(["docker", "ps", "-aq", "--filter", label], text=True).split()
    for cid in containers:
        owner = subprocess.check_output(["docker", "inspect", "-f",
            '{{index .Config.Labels "com.docker.compose.project.working_dir"}}', cid], text=True).strip()
        if owner != str(ROOT) or not ROOT.exists():
            raise SystemExit("Another installation owns this Compose project")
    if ROOT.exists():
        if ROOT.is_symlink() or ROOT.stat().st_mode & 0o077 or ROOT.stat().st_uid != os.getuid():
            raise SystemExit("Expected a private user-owned installation")
        if not saved.exists() or saved.read_text() != str(workspace):
            raise SystemExit("Existing workspace differs. Review the private installation before changing access")
        for name in ("hermes", "relay.py", "compose.yaml"):
            if (ROOT / name).read_bytes() != (HERE / name).read_bytes():
                raise SystemExit("Existing installation differs from kit. Review changes before replacing services")
        if (json.loads((ROOT / "models.json").read_text()) != list(dict.fromkeys(
                [provider["default_model"], *provider["models"]]))
                or f"OLLAMA_BASE_URL={provider['base_url']}" not in (ROOT / ".env").read_text().splitlines()):
            raise SystemExit("Local tags or endpoint changed. Review the existing installation first")
    else:
        if subprocess.check_output(["docker", "volume", "ls", "-q", "--filter", label]):
            raise SystemExit("Private volumes already exist. Restore the matching installation")
        prepare(ROOT, workspace, provider, vision)
    run("docker", "compose", "up", "-d", "--no-recreate", "--pull", "never", "--wait",
        "--wait-timeout", "220", cwd=ROOT)
    with (HERE / "verify.py").open("rb") as check:
        subprocess.run(["docker", "compose", "exec", "-T", "agent", "python3", "-",
                        workspace, provider["default_model"]], stdin=check, check=True, cwd=ROOT)
    run(sys.executable, HERE / "bind.py", ROOT, "activate")
    print(f"Private Hermes active. Writable workspace {workspace}. Start a new Orca chat.")


if __name__ == "__main__":
    main()
