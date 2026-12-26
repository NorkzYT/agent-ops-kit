import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import settings


class Settings(unittest.TestCase):
    def test_all_places_agree(self):
        defaults = json.loads((ROOT / "config/defaults.json").read_text())
        page = (ROOT / "docs/settings.md").read_text()
        self.assertEqual(defaults["retry_limit"], settings.RETRY_LIMIT)
        self.assertEqual(defaults["batch_size"], settings.BATCH_SIZE)
        self.assertIn(f"- Retry limit: {settings.RETRY_LIMIT}\n", page)
        self.assertIn(f"- Batch size: {settings.BATCH_SIZE}\n", page)
