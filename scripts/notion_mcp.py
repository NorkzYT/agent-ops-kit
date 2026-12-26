"""Register the hosted OAuth endpoint without touching credentials or other servers."""
import argparse
from pathlib import Path
import shutil
import tempfile

import yaml

SERVER = {"url": "https://mcp.notion.com/mcp", "auth": "oauth"}


def register(path, apply=False):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular Hermes config")
    original = path.read_text()
    doc = yaml.safe_load(original)
    servers = doc.get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("Expected an MCP mapping")
    if "notion" in servers:
        if servers["notion"] != SERVER:
            raise ValueError("Existing notion entry differs. Review it before changing it.")
        return "Registered. Authenticate with hermes mcp login notion"
    if not apply:
        return "Would register Notion OAuth. Use APPLY=1 to install."
    if "mcp_servers" in doc:
        node, = [v for k, v in yaml.compose(original).value if k.value == "mcp_servers"]
        if node.flow_style:
            replacement = yaml.safe_dump({**servers, "notion": SERVER}, default_flow_style=True,
                                         width=100000).strip()
            updated = original[:node.start_mark.index] + replacement + original[node.end_mark.index:]
        else:
            at = node.start_mark.index
            updated = original[:at] + 'notion: {url: https://mcp.notion.com/mcp, auth: oauth}\n' + (
                ' ' * node.start_mark.column) + original[at:]
    else:
        updated = original + "\n" + yaml.safe_dump({"mcp_servers": {"notion": SERVER}})
    if yaml.safe_load(updated) != {**doc, "mcp_servers": {**servers, "notion": SERVER}}:
        raise ValueError("Unexpected configuration change")
    folder = Path(tempfile.mkdtemp(prefix="before-notion-", dir=path.parent))
    backup = folder / "config.yaml"
    shutil.copy2(path, backup)
    candidate = folder / "new"
    candidate.write_text(updated)
    candidate.chmod(0o600)
    if path.read_text() != original or backup.read_text() != original:
        raise ValueError("Config changed during installation")
    candidate.replace(path)
    return f"Registered. Backup {backup}. Authenticate with hermes mcp login notion"


def retained(path):
    # A forced render must not disconnect existing MCP servers.
    if path.exists():
        servers = (yaml.safe_load(path.read_text()) or {}).get("mcp_servers")
        if servers:
            if not isinstance(servers, dict):
                raise ValueError("Expected an MCP mapping")
            return yaml.safe_dump({"mcp_servers": servers})
    return ""


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--config", type=Path, default=Path.home() / ".hermes/config.yaml")
    cli.add_argument("--apply", action="store_true")
    cli.add_argument("--retain", action="store_true")
    args = cli.parse_args()
    try:
        print(retained(args.config) if args.retain else register(args.config, args.apply))
    except (OSError, ValueError, yaml.YAMLError, AttributeError) as exc:
        cli.error(str(exc) if type(exc) is ValueError else "Check config path and YAML")
