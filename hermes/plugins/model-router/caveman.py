"""Task-local guidance and recoverable filtering on the regular host."""
from collections import OrderedDict
from threading import Lock
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path.home() / ".local/share/agent-ops-kit/optional"
ENGINE = ROOT / "caveman-5.1.0"
FLAG = ROOT / "automatic-compression"
COMMAND = re.compile(
    r"(?:go test|(?:python3? (?:-[IB]+ )?-m )?pytest|python3? (?:-[IB]+ )?-m unittest"
    r"|make test(?:-[\w-]+)?)(?: [\w./=:+-]+)*", re.ASCII)
PROTECTED = re.compile(
    r"fail|error|warn|traceback|exception|panic|fatal|skip|denied|timeout|secret|password|"
    r"credential|token|api.key|private|security|auth|audit|privacy|vuln|crypto|permission|"
    r"payment|refund|invoice|billing|tax|credit|debit|money|ledger|finance|financial|"
    r"transaction|balance|card|settle|cash|tender|fraud|charge|release|deploy|prod|"
    r"[a-z0-9]{32}", re.I)
PASS = re.compile(
    r"(?:ok[ \t]+[\w./-]+[ \t]+(?:[\d.]+s|\(cached\))"
    r"|test[\w.]+ \([\w.]+\) \.\.\. ok"
    r"|[\w./-]+\.py::[\w:]+ PASSED +\[ *\d{1,3}%\])", re.ASCII)
SUMMARY = re.compile(r"(?:-+|OK|Ran \d+ tests in [\d.]+s|=* *\d+ passed in [\d.]+s *=*)")


def regular():
    home = Path.home() / ".hermes"
    return (Path(__file__).resolve().parent == home / "plugins/model-router"
            and Path(os.environ.get("HERMES_HOME") or home).resolve() == home)


def enabled():
    return regular() and FLAG.is_file() and ENGINE.is_file()


MODES = ("adaptive", "aggressive", "minimal", "off")
# Store only the mode, never the query or tool result. ACP can reuse task IDs.
_TURNS = OrderedDict()
_LOCK = Lock()
EXACT = re.compile(r"\b(?:verbatim|unabridged|unfiltered|uncompressed|raw|exact|"
                   r"every line|full (?:log|output|transcript)|do not compress)\b", re.I)
RESEARCH = re.compile(r"\b(?:research|strategy|analysis|analy[sz]e|literature|compare|"
                      r"evaluate|review|citations?|sources?)\b", re.I)
BROWSER = re.compile(r"\b(?:browse|browser|web|website|orca|snapshot|online|search)\b", re.I)
HANDOFF = re.compile(r"\b(?:delegate|handoff|specialists?|agents?|workers?|teams?|coder|"
                     r"implement|refactor|campaign|roadmap)\b", re.I)
REPEAT = re.compile(r"(?:OK|Done|Success|Build successful|Already up to date|"
                    r"All checks passed!?|Nothing to do|Task completed)[.]?")
BUILD = re.compile(r"make (?:build|check|lint|format-check)|npm run (?:build|lint|check)")


def default_mode(root):
    try:
        mode = (root / "compression-mode").read_text().strip()
    except FileNotFoundError:
        return "adaptive"
    except (OSError, UnicodeError):
        return "off"
    return mode if mode in MODES else "off"


def choose(text, mode):
    if (not text or mode == "off" or EXACT.search(text)
            or PROTECTED.search(re.sub(r"\bproducts?\b", "", text, flags=re.I))):
        return "off"
    first = text.strip().split("\n", 1)[0].strip().lower()
    if first.startswith("#caveman"):
        override = first.removeprefix("#caveman ").strip()
        if override != "adaptive":
            return override if override in MODES else "off"
        mode = "adaptive"
    if mode == "adaptive":
        if RESEARCH.search(text):
            return "minimal"
        if re.search(r"\b(?:repetitive|repeated|batch|bulk|benchmark suite)\b", text, re.I):
            return "aggressive"
    return mode


def concise(user_message="", session_id="", turn_id="", **kwargs):
    if not enabled():
        return None
    from . import task_intent as ti
    raw = "\n".join(ti.user_part_texts(user_message))
    text = ti.genuine_user_text(raw).split("[Orca workspace context]", 1)[0].strip()
    if "[Content of " in raw or "[The user sent " in raw or re.search(r"#priv(?:acy|ate)\b", raw, re.I):
        text = ""
    # Leave the router's own leading tier marker in its original position.
    first, _, rest = text.partition("\n")
    if first.strip().lower() in (*ti.CONTROL_MAX, *ti.CONTROL_MIN, *ti.CONTROL_SOL, *ti.CONTROL_CODING, "#pin"):
        text = rest.strip()
    mode = choose(text, default_mode(ROOT))
    if session_id and turn_id:
        with _LOCK:
            key = (session_id, turn_id)
            _TURNS[key] = mode
            _TURNS.move_to_end(key)
            if len(_TURNS) > 256:
                _TURNS.popitem(last=False)
    if mode == "off":
        return None
    if mode == "adaptive" and not (HANDOFF.search(text) or BROWSER.search(text)):
        return None  # Keep ordinary turns free of extra prompt tokens.
    if mode == "minimal":
        hint = "Skip repeated progress. Preserve nuance, sources, uncertainty and requested detail."
        if HANDOFF.search(text):
            hint += " Ask specialists for distinct findings with evidence."
    else:
        hint = "Brief progress. Preserve errors, risks and requested detail."
        if HANDOFF.search(text) or mode == "aggressive":
            hint += " For handoffs give goal, constraints and checks. Request findings, sources and gaps."
        if mode == "aggressive":
            hint += " Report only changes and counts internally. Keep final answers natural."
    if BROWSER.search(text):
        hint += (" For Orca snapshots prefer --compact, scope with --selector when safe, "
                 "repeat with --delta and restore --full for missing context.")
    return {"context": f"<caveman-guidance>{hint}</caveman-guidance>"}


def transform(command, output, returncode, mode="adaptive"):
    minimum = 1024 if mode == "aggressive" else 4096
    if (mode not in ("adaptive", "aggressive") or type(returncode) is not int or returncode != 0
            or not isinstance(output, str) or not isinstance(command, str)
            or not minimum <= len(output) <= 128 * 1024
            or not output.isascii() or PROTECTED.search(command)
            or PROTECTED.search(output) or not enabled()):
        return None
    if BUILD.fullmatch(command.strip()):
        # Lossless run length encoding. No shell arguments, free text or files.
        line = output.partition("\n")[0]
        if not REPEAT.fullmatch(line):
            return None
        # Hermes may strip the last newline. Keep the exact ending in the notice.
        count = output.count("\n") + int(not output.endswith("\n"))
        if count >= 40 and output.removesuffix("\n") == "\n".join([line] * count):
            ending = "with" if output.endswith("\n") else "no"
            return f"[Caveman: {count} identical lines, LF separators, {ending} final LF]\n{line}\n"
        return None
    if not COMMAND.fullmatch(command.strip()):
        return None
    rows = output.splitlines(keepends=True)
    count = 0
    for line in rows:
        if not PASS.fullmatch(line.rstrip("\r\n")):
            break
        count += 1
    minimum_rows = 20 if mode == "aggressive" else 40
    if count < minimum_rows or any(line.strip() and not SUMMARY.fullmatch(line.strip())
                                   for line in rows[count:]):
        return None
    data = "".join(rows[:count]).encode()
    home = ROOT / "recovery"
    try:
        home.mkdir(mode=0o700, exist_ok=True)
        if home.is_symlink() or home.stat().st_mode & 0o077:
            return None
        # Never pass provider credentials or the agent environment to the binary.
        opts = dict(env={"CAVEMAN_HOME": str(home), "HOME": str(Path.home())},
                    capture_output=True, check=True, timeout=2)
        result = subprocess.run([ENGINE, "compress"], input=data, **opts)
        stats = json.loads(result.stderr)
        handle = stats["recovery_handle"]
        if not re.fullmatch(r"ccr_[0-9a-f]{32}", handle) or not result.stdout.strip():
            return None
        note = (f"[Caveman: {count} passing test rows, abbreviated. Restore rows from the kit "
                f"with make caveman-recover HANDLE={handle}]\n")
        short = note + result.stdout.decode().rstrip("\n") + "\n" + "".join(rows[count:])
        if len(short) > len(output) * 0.8:
            return None
        if subprocess.run([ENGINE, "retrieve", handle], stdin=subprocess.DEVNULL, **opts).stdout != data:
            return None
        return short
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError):
        return None


def tool_result(tool_name="", args=None, result=None, status="", **kwargs):
    """After Hermes redaction and evidence capture. Preserve the rest of the envelope."""
    if (tool_name != "terminal" or status != "ok" or not isinstance(args, dict)
            or not isinstance(result, str) or len(result) < 1024 or not enabled()):
        return None
    with _LOCK:
        mode = _TURNS.get((kwargs.get("session_id"), kwargs.get("turn_id")))
    if mode not in ("adaptive", "aggressive") or default_mode(ROOT) == "off":
        return None
    try:
        payload = json.loads(result)
    except ValueError:
        return None
    if (not isinstance(payload, dict) or payload.get("error") is not None
            or set(payload) - {"output", "exit_code", "error", "verification_evidence"}):
        return None
    short = transform(args.get("command"), payload.get("output"), payload.get("exit_code"), mode)
    if short:
        payload["output"] = short
        return json.dumps(payload, ensure_ascii=False)
    return None
