"""Tests for the offline private-data scanner used by knowledge-classify.

All sensitive-looking values are synthetic and satisfy the detectors' checksums.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import private_data_scan as scanner  # noqa: E402


def req(*user_texts, system=None, tool=None):
    msgs = [{"role": "system", "content": system}] if system else []
    msgs += [{"role": "user", "content": t} for t in user_texts]
    if tool:
        msgs.append({"role": "tool", "tool_call_id": "c1", "content": tool})
    return {"messages": msgs}


# Synthetic test fixtures (NOT real secrets) --------------------------------- #
SSN = "219-09-9999"            # valid area/group/serial pattern
PAN = "4242 4242 4242 4242"    # Luhn-valid test card
ABA = "021000021"             # valid ABA checksum (well-known test routing no.)
IBAN = "GB82 WEST 1234 5698 7654 32".replace(" ", "")  # valid mod-97 example
FAKE_SECRET = "api_key = AKIAIOSFODNN7EXAMPLE"
FAKE_PEM = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"


class PrivateDataScan(unittest.TestCase):
    def _private(self, request, expect):
        d = scanner.scan_request(request)
        self.assertTrue(d.private, f"expected private for {expect}: got {d.reasons}")
        self.assertIn(expect, d.reasons)

    def test_ssn(self):
        self._private(req(f"my ssn is {SSN}"), "ssn")

    def test_ssn_invalid_area_is_public(self):
        d = scanner.scan_request(req("number 000-12-3456 is not an ssn"))
        self.assertNotIn("ssn", d.reasons)

    def test_pan_luhn(self):
        self._private(req(f"card {PAN}"), "pan")

    def test_pan_non_luhn_public(self):
        d = scanner.scan_request(req("order 1234 5678 9012 3456 shipped"))
        self.assertNotIn("pan", d.reasons)

    def test_aba(self):
        self._private(req(f"routing {ABA}"), "aba")

    def test_iban(self):
        self._private(req(f"iban {IBAN}"), "iban")

    def test_secret_literal(self):
        self._private(req(FAKE_SECRET), "secret")

    def test_private_key(self):
        self._private(req(FAKE_PEM), "private_key")

    def test_credentials_pair(self):
        self._private(req("username: alice\npassword: hunter2ish"), "credentials")

    def test_url_creds(self):
        self._private(req("clone https://user:pw@example.com/x.git"), "credentials")

    def test_chat_tags_are_plain_text(self):
        self.assertFalse(scanner.scan_request(req("#private #privacy #local draft this reply")).private)

    def test_configured_term_and_path(self):
        d = scanner.scan_request(req("open the ProjectNeptune brief at /vault/secrets/x"),
                                 private_terms=["ProjectNeptune"], private_paths=["/vault/"])
        self.assertTrue(d.private)
        self.assertIn("term", d.reasons)
        self.assertIn("path", d.reasons)

    def test_public_payload(self):
        d = scanner.scan_request(req("what's the weather like in Paris tomorrow?"))
        self.assertFalse(d.private, d.reasons)

    def test_inspects_system_and_tool_results(self):
        self.assertTrue(scanner.scan_request(req("hi", system=f"context: {SSN}")).private)
        self.assertTrue(scanner.scan_request(req("hi", tool=f"file contents: {FAKE_SECRET}")).private)

    def test_responses_api_shape(self):
        r = {"instructions": "assist", "input": [{"role": "user", "content": f"ssn {SSN}"}]}
        self.assertTrue(scanner.scan_request(r).private)

    def test_reasons_never_contain_content(self):
        d = scanner.scan_request(req(f"ssn {SSN} card {PAN}"))
        blob = "".join(d.reasons)
        self.assertNotIn("219", blob)
        self.assertNotIn("4242", blob)


if __name__ == "__main__":
    unittest.main()
