"""Short, turn-local escalation after a failed verification. No transcript storage."""

from collections import OrderedDict
from dataclasses import dataclass, replace
import hashlib
import json
import re
import threading
import time


# Only simple, foreground test commands. Never interpret arbitrary output, shell
# errors, cancelled commands or model claims as evidence of a failed test.
_TEST = re.compile(
    r"(?:go test|cargo test|pytest|python3? -m (?:pytest|unittest)|"
    r"(?:npm|pnpm|yarn) (?:run )?test|make test(?:-[\w.-]+)?|"
    r"(?:\./)?gradlew test\w*|swift test|xcodebuild test)(?:\s|$)"
)
_STEPS = (("medium", "medium"), ("medium", "high"), ("high", "medium"), ("high", "high"))


@dataclass
class Attempt:
    check: bytes
    count: int
    until: float
    edited: bool = False
    remaining: int = 6


class Attempts:
    """One check per turn, one increase per repair, never automatic Astra."""

    def __init__(self):
        self.entries = OrderedDict()
        self.lock = threading.Lock()

    def observe(self, *, session_id=None, turn_id=None, tool_name=None,
                args=None, result=None, status=None, **kwargs):
        if not session_id or not turn_id:
            return
        key = (session_id, turn_id)
        if tool_name in ("patch", "write_file", "edit_file") and status == "ok":
            with self.lock:
                if key in self.entries:
                    self.entries[key].edited = True
            return
        if tool_name != "terminal" or not isinstance(args, dict) or args.get("background"):
            return
        cmd = args.get("command")
        if (not isinstance(cmd, str) or len(cmd) > 2048 or not _TEST.match(cmd)
                or re.search(r"[;&|<>\n`$]", cmd) or status not in ("ok", "error")):
            return
        try:
            data = json.loads(result) if isinstance(result, str) else result
        except ValueError:
            return
        if not isinstance(data, dict) or data.get("error"):
            return
        code = data.get("exit_code")
        if type(code) is not int or code not in (0, 1, 2, 101):
            return
        check = hashlib.sha256((str(args.get("workdir", "")) + "\0" + cmd.strip()).encode()).digest()
        now = time.monotonic()
        with self.lock:
            old = self.entries.get(key)
            if code == 0:
                if old and old.check == check:
                    del self.entries[key]
                return
            if old and old.until > now:
                if not old.edited or old.check != check or old.count >= 3:
                    return  # repeated polling never escalates or renews a burst
                count = old.count + 1
            else:
                count = 1
            self.entries[key] = Attempt(check, count, now + 600)
            self.entries.move_to_end(key)
            if len(self.entries) > 512:
                self.entries.popitem(last=False)

    @staticmethod
    def baseline(decision, task, coding, current_tier):
        if not coding and task.control == "#pin" and current_tier in ("elevated", "high"):
            return replace(decision, tier=current_tier, effort="high", reasons=("pin",),
                           status_query=False, continuation=False, substantive=True, authorized_max=False)
        if decision.status_query or task.forced_routine or decision.forced_coding:
            return decision
        if task.authorized_max or task.forced_sol:
            return replace(decision, effort="high" if task.control == "#max" else "medium")
        if decision.continuation and decision.tier in ("high", "max", "routine"):
            return decision
        if coding:
            return replace(decision, tier="medium", effort="medium", reasons=("worker",))
        return replace(decision, tier="medium", effort="medium", reasons=("baseline",))

    def boost(self, decision, session, turn):
        with self.lock:
            old = self.entries.get((session, turn))
            if not old or old.until <= time.monotonic() or not old.remaining:
                return decision
            old.remaining -= 1
            tier, effort = _STEPS[old.count]
            return replace(decision, tier=tier, effort=effort, reasons=(f"test-failure:{old.count}",))
