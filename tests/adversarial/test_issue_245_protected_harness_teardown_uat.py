"""Issue #245: protected create_server harnesses join LAN workers before cleanup.

The earlier protected-harness report is still a valid contract: a test that
starts ``create_server`` against a temporary userdata tree must stop the
process-global LAN worker before that tree can be removed. This is required
even for a held identity, since stopping an unstarted worker is a safe no-op.
HTTP shutdown and ``server_close`` only close listeners; they do not satisfy
the worker-join requirement.

The common scanner also verifies unittest's reverse ``addCleanup`` order, so
this acceptance check catches a superficially present but too-late stop.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
PROTECTED_HARNESSES = (
    "tests/adversarial/test_issue_152_media_keys_http_malformed_input.py",
    "tests/adversarial/test_issue_152_media_keys_hold_uat.py",
    "tests/adversarial/test_issue_163_clone_auth_http_uat.py",
    "tests/adversarial/test_issue_165_held_identity_vpn_startup.py",
)


def _load_lifecycle_scanner():
    scanner_path = Path(__file__).resolve().with_name(
        "test_issue_212_harness_teardown_boundaries.py"
    )
    spec = importlib.util.spec_from_file_location("_issue_245_lifecycle_scanner", scanner_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_scanner = _load_lifecycle_scanner()


class ProtectedHarnessTeardownUAT(unittest.TestCase):
    def test_every_named_protected_harness_stops_lan_workers_before_temp_cleanup(self) -> None:
        """A no-op stop remains mandatory when create_server skipped discovery."""
        self.maxDiff = None
        failures: list[str] = []
        missing: list[str] = []
        for relative_path in PROTECTED_HARNESSES:
            harness = REPO_ROOT / relative_path
            if not harness.is_file():
                missing.append(relative_path)
                continue
            failures.extend(
                _scanner.harness_failures(
                    harness.read_text(encoding="utf-8"), filename=relative_path
                )
            )

        self.assertEqual(missing, [], "protected harness unexpectedly absent")
        self.assertEqual(failures, [], "\n".join(failures))
