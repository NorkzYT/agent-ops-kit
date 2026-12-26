from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import rates


class Rates(unittest.TestCase):
    def test_tax_uses_the_standard_rate(self):
        self.assertEqual(rates.tax(200), round(200 * rates.STANDARD, 2))

    def test_reduced_rate(self):
        self.assertEqual(rates.tax(200, rates.REDUCED), 10)
