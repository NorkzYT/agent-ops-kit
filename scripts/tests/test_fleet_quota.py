import sys
from pathlib import Path
import unittest
import tempfile

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fleet_quota import Plain, render, credentials


class Quota(unittest.TestCase):
    def test_scope_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            profile = home / "worker"
            profile.mkdir()
            original = "CLIPROXY_API_KEY=test\nCLAUDE_MAX_PROXY_API_KEY=test\nDISCORD_BOT_TOKEN=omit\n"
            (home / ".env").write_text(original)
            dest = profile / ".env"
            dest.symlink_to(home / ".env")
            credentials(home, profile)
            self.assertNotIn("DISCORD", dest.read_text())
            self.assertEqual((home / ".env").read_text(), original)
            self.assertEqual(dest.stat().st_mode & 0o777, 0o600)

    def test_both_directions_and_scope(self):
        gpt = dict(provider="custom", api_key="${CLIPROXY_API_KEY}", base_url="http://127.0.0.1:1111/v1")
        opus = dict(provider="custom", key_env="CLAUDE_MAX_PROXY_API_KEY", model="opus",
                    base_url="http://127.0.0.1:2222/v1")
        source = dict(model=gpt, fallback_providers=[opus], delegation={})
        model = "gpt-6.2-sol"
        result = render(source, model)
        self.assertEqual(result["model"]["default"], model)
        self.assertEqual(result["fallback_providers"][0], opus)
        self.assertEqual(result["delegation"]["fallback_providers"][0]["model"], model)
        self.assertNotIn("default", gpt)
        text = yaml.dump(result, Dumper=Plain, sort_keys=False)
        self.assertNotRegex(text, r"[&*]id\d")
        self.assertEqual(yaml.safe_load(text), result)
        with self.assertRaises(ValueError):
            render(source, "private")
        opus["base_url"] = "https://example.org/v1"
        with self.assertRaises(ValueError):
            render(source, model)
