"""Security boundary: issue #245's runtime UAT must not expose test admin HTTP to a LAN."""

from __future__ import annotations

import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_UAT = REPOSITORY_ROOT / "tests/adversarial/test_issue_245_protected_harness_runtime_uat.py"


class PublicHttpHarnessTests(unittest.TestCase):
    def test_runtime_uat_does_not_start_known_credentials_on_plain_http(self) -> None:
        """Known test credentials must never be reachable through the production LAN bind."""
        source = RUNTIME_UAT.read_text(encoding="utf-8")
        self.assertFalse(
            '"HTTP_ONLY": "1"' in source and '"DRONE_APP_PASSWORD": "changeme"' in source,
            "runtime UAT starts a plain-HTTP admin listener with known credentials; "
            "create_server binds that listener to 0.0.0.0",
        )


if __name__ == "__main__":
    unittest.main()
