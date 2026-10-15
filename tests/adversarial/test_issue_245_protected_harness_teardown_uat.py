"""Issue #245: protected create_server harnesses join LAN workers before cleanup.

The earlier protected-harness report is still a valid contract: a test that
starts ``create_server`` against a temporary userdata tree must stop the
process-global LAN worker before that tree can be removed. This is required
even for a held identity, since stopping an unstarted worker is a safe no-op.
HTTP shutdown and ``server_close`` only close listeners; they do not satisfy
the worker-join requirement.

The common scanner also verifies unittest's reverse ``addCleanup`` order, so
this acceptance check catches a superficially present but too-late stop.

The original #212 follow-up named seven stop-before-cleanup sites across the
four protected files. A comment, an import, or HTTP close is not a stop.
"""

from __future__ import annotations

import ast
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

# Seven teardown sites the #212 scanner reported as missing a stop-before-cleanup.
NAMED_STOP_SITES = (
    ("tests/adversarial/test_issue_152_media_keys_http_malformed_input.py", "MalformedHttpInputTests", "setUp"),
    ("tests/adversarial/test_issue_152_media_keys_hold_uat.py", "HoldHttpContractTests", "setUp"),
    ("tests/adversarial/test_issue_163_clone_auth_http_uat.py", "HttpDrone", "close"),
    ("tests/adversarial/test_issue_163_clone_auth_http_uat.py", "CloneAuthHttpUAT", "setUp"),
    ("tests/adversarial/test_issue_165_held_identity_vpn_startup.py", "VpnStartupProbe", "close"),
    ("tests/adversarial/test_issue_165_held_identity_vpn_startup.py", "HeldIdentityVpnStartupUAT", "setUp"),
    ("tests/adversarial/test_issue_165_held_identity_vpn_startup.py", "HeldIdentityDoesNotScheduleVpnThreads", "setUp"),
)

LAN_STOP = "stop_local_network_workers"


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


def _call_attr(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_lan_stop_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and _call_attr(node) == LAN_STOP


def _method(tree: ast.AST, class_name: str, method_name: str) -> ast.FunctionDef:
    for cls in tree.body:
        if isinstance(cls, ast.ClassDef) and cls.name == class_name:
            for node in cls.body:
                if isinstance(node, ast.FunctionDef) and node.name == method_name:
                    return node
    raise AssertionError(f"{class_name}.{method_name} missing")


def _site_invokes_lan_stop(fn: ast.FunctionDef) -> bool:
    if any(_is_lan_stop_call(child) for child in ast.walk(fn)):
        return True
    for child in ast.walk(fn):
        if not isinstance(child, ast.Call) or _call_attr(child) != "addCleanup" or not child.args:
            continue
        arg = child.args[0]
        if isinstance(arg, ast.Name) and arg.id == LAN_STOP:
            return True
        if isinstance(arg, ast.Attribute) and arg.attr == LAN_STOP:
            return True
    return False


def _without_lan_stops(source: str) -> str:
    """Drop live ``stop_local_network_workers`` calls so a regression is detectable."""
    tree = ast.parse(source)

    class StripStops(ast.NodeTransformer):
        def visit_Call(self, node: ast.Call):
            self.generic_visit(node)
            if _is_lan_stop_call(node):
                return ast.Constant(value=None)
            if _call_attr(node) == "addCleanup" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Name) and arg.id == LAN_STOP:
                    return ast.Constant(value=None)
                if isinstance(arg, ast.Attribute) and arg.attr == LAN_STOP:
                    return ast.Constant(value=None)
            return node

    stripped = StripStops().visit(tree)
    ast.fix_missing_locations(stripped)
    return ast.unparse(stripped)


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

    def test_each_of_the_seven_named_sites_still_calls_create_server_and_stops(self) -> None:
        """The #212 report named seven paths; each must still own a real stop."""
        missing_create: list[str] = []
        missing_stop: list[str] = []
        for relative_path, class_name, method_name in NAMED_STOP_SITES:
            source = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
            tree = ast.parse(source, filename=relative_path)
            method = _method(tree, class_name, method_name)
            class_node = next(
                node
                for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == class_name
            )
            uses_create = any(
                _call_attr(child) in {"create_server", "HttpDrone", "VpnStartupProbe"}
                for child in ast.walk(class_node)
            )
            if not uses_create:
                missing_create.append(f"{relative_path}:{class_name}")
            if not _site_invokes_lan_stop(method):
                missing_stop.append(f"{relative_path}:{class_name}.{method_name}")
        self.assertEqual(missing_create, [])
        self.assertEqual(missing_stop, [])

    def test_http_only_close_without_lan_stop_still_fails_the_scanner(self) -> None:
        """HTTP shutdown/server_close is not stop_local_network_workers."""
        source = '''
import unittest, tempfile
from app.drone_api import create_server
class HttpOnly(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.server = create_server(None)
        def stop():
            self.server.shutdown()
            self.server.server_close()
        self.addCleanup(stop)
'''
        failures = _scanner.harness_failures(source, only_classes={"HttpOnly"})
        self.assertTrue(failures)

    def test_comment_or_import_is_not_a_stop(self) -> None:
        source = '''
import unittest, tempfile
from app.drone_api import create_server
from app.transfer.peer_workers import stop_local_network_workers
class CommentOnly(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.server = create_server(None)
    def tearDown(self):
        # stop_local_network_workers()
        pass
'''
        failures = _scanner.harness_failures(source, only_classes={"CommentOnly"})
        self.assertTrue(failures)

    def test_helper_http_close_without_lan_stop_still_fails(self) -> None:
        """Issue #163's HttpDrone.close used to omit the join; that shape is still unsafe."""
        source = '''
import unittest, tempfile, shutil
from app.drone_api import create_server
class HttpDrone:
    def __init__(self, case, settings):
        self.server = create_server(settings)
    def close(self):
        self.server.shutdown()
        self.server.server_close()
class CloneCase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(shutil.rmtree, "/tmp/x")
    def test_one(self):
        drone = HttpDrone(self, None)
        drone.close()
'''
        failures = _scanner.harness_failures(source)
        self.assertTrue(any("HttpDrone.close" in item for item in failures))

    def test_inverted_addcleanup_lifo_is_still_a_failure(self) -> None:
        source = '''
import unittest, tempfile
from app.drone_api import create_server
from app.transfer.peer_workers import stop_local_network_workers
class UnsafeLifo(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        def stop():
            stop_local_network_workers()
        self.addCleanup(stop)
        self.server = create_server(None)
        self.addCleanup(self._tmp.cleanup)
'''
        failures = _scanner.harness_failures(source, only_classes={"UnsafeLifo"})
        self.assertTrue(any("LIFO" in item for item in failures))

    def test_stripping_lan_stops_from_each_protected_file_fails_the_scanner(self) -> None:
        """If a fixer reverts the seven joins, this suite must fail rather than go vacuous."""
        self.maxDiff = None
        silent: list[str] = []
        for relative_path in PROTECTED_HARNESSES:
            original = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
            stripped = _without_lan_stops(original)
            self.assertNotEqual(
                stripped,
                ast.unparse(ast.parse(original)),
                f"{relative_path} had no stop_local_network_workers calls to strip",
            )
            failures = _scanner.harness_failures(stripped, filename=relative_path)
            if not failures:
                silent.append(relative_path)
        self.assertEqual(silent, [], "scanner stayed green after removing LAN stops")


if __name__ == "__main__":
    unittest.main()
