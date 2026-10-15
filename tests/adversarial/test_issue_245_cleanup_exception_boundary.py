"""Issue #245 boundary: HTTP close errors must not skip the LAN worker stop.

The protected #152 HTTP harness registers a cleanup callback after registering
TemporaryDirectory.cleanup, so unittest runs the HTTP callback first. If HTTP
shutdown raises before the callback reaches stop_local_network_workers, unittest
continues with TemporaryDirectory.cleanup while process-global discovery is
still using the temporary state database. This UAT injects that close failure
and records worker state at the actual temp cleanup boundary.

Adjudication (#245 round 3): the failing callback is protected harness code
(test_issue_152_media_keys_http_malformed_input.py ``stop``; the same
shutdown-before-stop shape exists in test_issue_152_media_keys_hold_uat.py).
No application change can make the harness's own later stop call run after
that callback raises, so this red assertion is an out-of-scope harness
follow-up, not a blocking #245 gate. The expectation is unchanged; the suite
stays enabled for scheduled runs and is reported via out_of_scope suite_ids.
"""

from __future__ import annotations

import tempfile
import threading
import unittest
from unittest import mock

import app.drone_api as drone_api
from app.transfer import peer_workers


_QUIET_FLAGS = (
    "_ROM_METADATA_POLLER_STARTED",
    "_ROM_METADATA_WATCHER_STARTED",
    "_GAME_PROCESS_MONITOR_STARTED",
    "_AUTOMATION_POLLER_STARTED",
    "_NETWORK_SHARE_BOOT_REPLAY_ATTEMPTED",
    "_NETWORK_SHARE_WATCHDOG_STARTED",
    "_NFS_EXPORT_BOOT_REPLAY_ATTEMPTED",
    "_SMTP_BOOTSTRAP_ATTEMPTED",
    "_SMTP_SHARING_POLLER_STARTED",
    "_AUDIT_EMAIL_POLLER_STARTED",
    "_TAILNET_BOOTSTRAP_ATTEMPTED",
    "_TAILNET_SHARING_POLLER_STARTED",
    "_STREAMDECK_SUPERVISOR_STARTED",
    "_VPN_AUTO_CONNECT_ATTEMPTED",
    "_VPN_SELF_HEAL_POLLER_STARTED",
    "_VPN_SHARING_POLLER_STARTED",
)
_MANAGER_FLAGS = ("_DOWNLOAD_MANAGER", "_TORRENT_MANAGER")


def _discovery_threads() -> list[threading.Thread]:
    return [
        thread
        for thread in threading.enumerate()
        if thread.name == "drone-local-discovery" and thread.is_alive()
    ]


class CleanupExceptionBoundaryTests(unittest.TestCase):
    def test_http_shutdown_error_still_stops_discovery_before_temp_cleanup(self) -> None:
        """A failed HTTP shutdown must not let unittest remove a live worker's DB."""
        import importlib.util
        from pathlib import Path

        harness_path = Path(__file__).resolve().with_name(
            "test_issue_152_media_keys_http_malformed_input.py"
        )
        spec = importlib.util.spec_from_file_location(
            "_issue_245_malformed_http_harness", harness_path
        )
        self.assertIsNotNone(spec)
        harness = importlib.util.module_from_spec(spec)
        self.assertIsNotNone(spec.loader)
        spec.loader.exec_module(harness)
        case = harness.MalformedHttpInputTests("test_malformed_json_is_a_client_error")
        observations: list[bool] = []
        original_cleanup = tempfile.TemporaryDirectory.cleanup
        real_stop = peer_workers.stop_local_network_workers
        case_tmp = None
        originals = {
            name: getattr(drone_api, name)
            for name in _QUIET_FLAGS + _MANAGER_FLAGS + ("_LOCAL_NETWORK_WORKERS_STARTED",)
        }

        def observed_cleanup(instance, *args, **kwargs):
            if instance is case_tmp:
                observations.append(bool(_discovery_threads()))
                # Keep the probe itself hygienic even when this assertion records
                # the regression: stop first, then let the real temp cleanup run.
                real_stop(timeout=8.0)
            return original_cleanup(instance, *args, **kwargs)

        cleanup_patch = mock.patch.object(
            tempfile.TemporaryDirectory, "cleanup", observed_cleanup
        )
        cleanup_patch.start()
        try:
            for name in _QUIET_FLAGS:
                setattr(drone_api, name, True)
            for name in _MANAGER_FLAGS:
                setattr(drone_api, name, object())
            drone_api._LOCAL_NETWORK_WORKERS_STARTED = False
            with mock.patch.dict(
                "os.environ",
                {
                    "DRONE_CAST_ENABLED": "0",
                    "HTTP_REDIRECT_PORT": "0",
                    "DRONE_COMPAT_HTTPS_PORTS": "",
                    "DRONE_PEER_MTLS_PORT": "0",
                    "DRONE_LOCAL_HEALTH_INTERVAL_SECONDS": "3600",
                    "ROM_METADATA_POLL_SECONDS": "0",
                    "DRONE_AUTO_UPDATE_POLL_SECONDS": "0",
                },
            ):
                case.setUp()
            case_tmp = case._tmp
            self.assertTrue(_discovery_threads(), "create_server did not start discovery")

            def fail_shutdown() -> None:
                raise OSError("injected listener shutdown failure")

            case.server.shutdown = fail_shutdown
            try:
                case.doCleanups()
            except OSError:
                # TestCase still runs the remaining cleanup callbacks after one
                # callback fails, including TemporaryDirectory.cleanup.
                pass

            self.assertEqual(len(observations), 1, "temp cleanup callback did not run")
            self.assertFalse(
                observations[0],
                "discovery was alive when unittest reached TemporaryDirectory.cleanup",
            )
        finally:
            # setUp can fail after starting some resources; unconditional cleanup
            # keeps this adversarial probe from contaminating later suites.
            try:
                if case_tmp is not None and case._cleanups:
                    case.doCleanups()
            finally:
                server = getattr(case, "server", None)
                if server is not None:
                    try:
                        server.server_close()
                    except OSError:
                        pass
                real_stop(timeout=8.0)
                for name, value in originals.items():
                    setattr(drone_api, name, value)
                cleanup_patch.stop()


if __name__ == "__main__":
    unittest.main()
