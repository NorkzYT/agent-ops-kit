"""The memory service: its embedding model, and the runs that it does not save. No container is started."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(KIT / "scripts"))
from git_sign_in import without_sign_in
from honcho_env import automated_env


class Embeddings(unittest.TestCase):
    def test_threads_follow_the_core_limit(self):
        service = re.findall(r"(?ms)^  ollama:\n(.*?)^  \S", (KIT / "docker-compose.yml").read_text())[0]
        value = dict(re.findall(r"(?m)^ +(cpus|LLAMA_ARG_THREADS): (\S+)$", service))
        self.assertEqual(value.get("cpus"), "${OLLAMA_CPUS:-2.0}")
        self.assertEqual(value.get("LLAMA_ARG_THREADS"), value["cpus"])


class AutomatedRuns(unittest.TestCase):
    def test_the_author_is_a_program_without_an_id(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            env, blocked = automated_env({"HERMES_HOME": "/home"}), without_sign_in({"HERMES_HOME": "/home"})
        self.assertEqual(json.loads(env.pop("HERMES_TURN_AUTHOR")), {"name": "automated run", "is_bot": True})
        self.assertEqual(env, blocked, "nothing else changes")
        self.assertEqual(env["HERMES_HOME"], "/home")


if __name__ == "__main__":
    unittest.main()
