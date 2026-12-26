"""Execute via stdin in the private agent before switching the user launcher."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request

import acp
import honcho
import mcp
from ruamel.yaml import YAML


def post(path, **params):
    req = urllib.request.Request("http://relay:11434/v1/" + path,
                                 data=json.dumps(params).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=86400) as response:
        return json.load(response)


def main():
    workspace, model = sys.argv[1:]
    if any(line.split()[1] == "00000000" for line in Path("/proc/net/route").read_text().splitlines()[1:]):
        sys.exit("Unexpected default route in the private agent")
    with tempfile.TemporaryFile(dir=workspace) as check:
        check.write(b"workspace check")
    subprocess.run([sys.executable, "-I", "-c", "import agent, mcp"], check=True)
    if not all(shutil.which(tool) for tool in ("git", "hermes", "make", "rg")):
        sys.exit("Missing private workspace tools")
    home = Path("/state/.hermes")
    for cfg in [home / "config.yaml", *(home / "profiles").glob("*/config.yaml")]:
        config = YAML(typ="safe").load(cfg)
        if (config["model"]["default"] != model or config["model"]["base_url"] != "http://relay:11434/v1"
                or config["fallback_providers"] or config["auxiliary"]["allow_cloud_fallback"]
                or config["delegation"]["fallback_providers"]
                or json.loads(cfg.with_name("honcho.json").read_text())["baseUrl"] != "http://memory:8000"):
            sys.exit("Unexpected private profile configuration")
    if not (home / "profiles/coder/config.yaml").is_file():
        sys.exit("Missing private worker")
    # Use synthetic input. Verify the real private path, including the Docker route to Ollama.
    if len(post("embeddings", model="qwen3-embedding:8b", input="kit check")["data"][0]["embedding"]) != 1536:
        sys.exit("Unexpected embedding size")
    reply = post("chat/completions", model=model, max_tokens=8,
                 messages=[dict(role="user", content="Reply OK.")])
    if not reply["choices"][0]["message"]["content"].strip():
        sys.exit("Empty response from the local chat model")


if __name__ == "__main__":
    main()
