"""Terminal client for an already-open hosted chat before MCP discovery."""
import json
from pathlib import Path
import runpy
import sys


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Supply one quoted shell command for the configured Pi")
    run = runpy.run_path(str(Path(__file__).with_name("tail_ssh.py")))["run"]
    result = json.loads(run(sys.argv[1]))
    if result.get("error"):
        sys.exit(result["error"])
    print(result["output"], end="")
    sys.exit(result["exit_code"])
