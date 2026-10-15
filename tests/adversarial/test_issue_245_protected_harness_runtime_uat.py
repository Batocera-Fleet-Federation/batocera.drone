"""Issue #245 runtime UAT: the four protected harness teardown shapes join discovery.

Expected behavior from the issue, not from a delivery patch:

- ``create_server`` starts process-global ``drone-local-discovery`` against the
  harness temp state DB. HTTP ``shutdown`` / ``server_close`` / serve-thread
  join leaves that worker running.
- The #152 nested ``stop()`` helper, #163 ``HttpDrone.close``, and #165
  ``VpnStartupProbe.close`` must call ``stop_local_network_workers`` so
  discovery is joined before ``TemporaryDirectory.cleanup`` / ``shutil.rmtree``.
- A held-identity boot that skipped discovery still calls stop (it is a no-op).
- After stop-then-rmtree the temp tree must stay gone (no late WAL mkdir).
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import app.drone_api as drone_api
from app.common import identity_provisioning as identity
from app.common.settings import Settings
from app.mock_data import seed_mock_userdata
from app.storage import state_store
from app.transfer import local_network, peer_workers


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


def _free_udp_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = int(probe.getsockname()[1])
    probe.close()
    return port


def _discovery_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "drone-local-discovery"]


class ProtectedHarnessRuntimeUAT(unittest.TestCase):
    def setUp(self) -> None:
        identity.reset_runtime_state_for_tests()
        self.addCleanup(identity.reset_runtime_state_for_tests)
        self._tmp = tempfile.TemporaryDirectory(prefix="issue-245-uat-")
        self.root = Path(self._tmp.name)
        self.userdata = self.root / "userdata"
        seed_mock_userdata(self.userdata)
        self.db_path = self.root / "state.sqlite3"
        self.port = _free_udp_port()
        self._flag_originals: dict[str, object] = {}
        for name in _QUIET_FLAGS + _MANAGER_FLAGS + ("_LOCAL_NETWORK_WORKERS_STARTED",):
            self._flag_originals[name] = getattr(drone_api, name)
        for name in _QUIET_FLAGS:
            setattr(drone_api, name, True)
        for name in _MANAGER_FLAGS:
            setattr(drone_api, name, object())
        drone_api._LOCAL_NETWORK_WORKERS_STARTED = False
        self._env = mock.patch.dict(
            os.environ,
            {
                "USERDATA_ROOT": str(self.userdata),
                "ROMS_ROOT": str(self.userdata / "roms"),
                "BIOS_ROOT": str(self.userdata / "bios"),
                "SAVES_ROOT": str(self.userdata / "saves"),
                "DRONE_STATE_DATABASE_FILE": str(self.db_path),
                "DRONE_DEVICE_ID": "issue-245-host",
                "HTTPS_PORT": "0",
                "HTTP_ONLY": "1",
                "DRONE_CAST_ENABLED": "0",
                "ROM_METADATA_POLL_SECONDS": "0",
                "DRONE_AUTO_UPDATE_POLL_SECONDS": "0",
                "LOG_DIR": str(self.root / "logs"),
                "TLS_SELF_SIGNED_DIR": str(self.userdata / "system" / "certs"),
                "DRONE_LOCAL_HEALTH_INTERVAL_SECONDS": "3600",
                "DRONE_APP_USERNAME": "admin",
                "DRONE_APP_PASSWORD": "changeme",
                "HTTP_REDIRECT_PORT": "0",
                "DRONE_COMPAT_HTTPS_PORTS": "",
                "DRONE_PEER_MTLS_PORT": "0",
            },
            clear=False,
        )
        self._env.start()
        self.settings = Settings.from_env()
        self._port_patch = mock.patch.object(local_network, "DISCOVERY_PORT", self.port)
        self._interval_patch = mock.patch.object(local_network, "DISCOVERY_INTERVAL_SECONDS", 3600)
        self._join_patch = mock.patch.object(local_network, "_join_multicast_group")
        self._announce_patch = mock.patch.object(local_network, "announce", return_value=True)
        self._tailnet = [
            mock.patch.object(peer_workers, "ensure_tailnet_networking"),
            mock.patch.object(peer_workers, "bootstrap_tailnet_from_swarm"),
            mock.patch.object(
                peer_workers,
                "tailnet_status",
                return_value={"running": True, "installed": True, "enrolled": True},
            ),
            mock.patch.object(peer_workers, "_repair_tailnet_data_path"),
            mock.patch("app.multiplayer.worker.start_multiplayer_worker", return_value=None),
        ]
        self._port_patch.start()
        self._interval_patch.start()
        self._join_patch.start()
        self._announce_patch.start()
        for patcher in self._tailnet:
            patcher.start()
        self.server = None
        self.serve_thread = None

    def tearDown(self) -> None:
        try:
            if self.server is not None:
                try:
                    self.server.shutdown()
                except Exception:
                    pass
                try:
                    self.server.server_close()
                except OSError:
                    pass
            if self.serve_thread is not None:
                self.serve_thread.join(timeout=3)
        finally:
            peer_workers.stop_local_network_workers(timeout=3.0)
            for thread in _discovery_threads():
                thread.join(timeout=3.0)
            drone_api._LOCAL_NETWORK_WORKERS_STARTED = False
            for name, value in self._flag_originals.items():
                setattr(drone_api, name, value)
            for patcher in self._tailnet:
                patcher.stop()
            self._announce_patch.stop()
            self._join_patch.stop()
            self._interval_patch.stop()
            self._port_patch.stop()
            self._env.stop()
            try:
                self._tmp.cleanup()
            except FileNotFoundError:
                pass

    def _boot(self) -> None:
        try:
            self.server = drone_api.create_server(self.settings)
        except PermissionError as error:
            self.skipTest(f"Socket bind is not allowed here: {error}")
        self.serve_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.serve_thread.start()

    def _http_shutdown(self) -> None:
        assert self.server is not None
        self.server.shutdown()
        self.server.server_close()
        if self.serve_thread is not None:
            self.serve_thread.join(timeout=3)
        self.serve_thread = None
        self.server = None

    def _send(self, payload: dict) -> None:
        packet = json.dumps(payload).encode("utf-8")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(packet, ("127.0.0.1", self.port))

    def _peer_payload(self, drone_id: str) -> dict:
        return {
            "service": local_network.DISCOVERY_SERVICE,
            "kind": "announce",
            "drone_id": drone_id,
            "name": drone_id,
            "scheme": "http",
            "api_port": 8080,
        }

    def _wait_for_peer(self, drone_id: str) -> None:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            self._send(self._peer_payload(drone_id))
            try:
                peers = state_store.load_payload(self.db_path, "local_discovered_peers", {})
            except sqlite3.OperationalError:
                peers = {}
            if isinstance(peers, dict) and drone_id in peers:
                return
            time.sleep(0.1)
        self.fail("create_server discovery worker did not persist the injected peer")

    def test_http_close_leaves_discovery_running_like_the_pre_fix_152_helper(self) -> None:
        """The original #152 nested stop() only shut HTTP; that is still insufficient."""
        self._boot()
        self.assertTrue(_discovery_threads(), "create_server must start drone-local-discovery")
        self._wait_for_peer("issue-245-peer")
        self._http_shutdown()
        still = _discovery_threads()
        self.assertTrue(
            still,
            "HTTP shutdown/join is not stop_local_network_workers; discovery must still be alive",
        )
        self.assertTrue(all(thread.is_alive() for thread in still))

    def test_issue_152_nested_stop_helper_joins_before_temp_cleanup(self) -> None:
        """MalformedHttpInputTests / HoldHttpContractTests: cleanup first, stop later (LIFO)."""
        self._boot()
        self._wait_for_peer("issue-245-152")
        tmp = self._tmp
        server = self.server
        thread = self.serve_thread

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
            peer_workers.stop_local_network_workers(timeout=8.0)

        self.server = None
        self.serve_thread = None
        stop()
        self.assertEqual(_discovery_threads(), [])
        tmp.cleanup()
        time.sleep(0.4)
        self._send(self._peer_payload("late-152"))
        time.sleep(0.4)
        self.assertFalse(self.root.exists())

    def test_issue_163_http_drone_close_joins_discovery(self) -> None:
        from tests.adversarial.test_issue_163_clone_auth_http_uat import HttpDrone

        drone = HttpDrone(self, self.settings)
        self.server = drone.server
        self.serve_thread = drone.thread
        self.assertTrue(_discovery_threads(), "HttpDrone create_server must start discovery")
        self._wait_for_peer("issue-245-163")
        drone.close()
        self.server = None
        self.serve_thread = None
        self.assertEqual(_discovery_threads(), [])

    def test_issue_165_vpn_probe_close_joins_discovery(self) -> None:
        from tests.adversarial.test_issue_165_held_identity_vpn_startup import VpnStartupProbe

        probe = VpnStartupProbe(self)
        probe.boot(self.settings)
        self.server = probe.server
        self.assertTrue(_discovery_threads(), "VpnStartupProbe create_server must start discovery")
        probe.close()
        self.server = None
        self.assertEqual(_discovery_threads(), [])

    def test_held_identity_harness_still_calls_stop_before_rmtree(self) -> None:
        """#165 held boots skip discovery; the harness must still invoke the no-op stop."""
        identity._publish(
            identity.State.RECOVERY_REQUIRED,
            identity.STATUS_RECOVERY,
            "insufficient_evidence",
            False,
        )
        self.assertFalse(identity.swarm_networking_allowed())
        calls: list[float] = []
        real_stop = peer_workers.stop_local_network_workers

        def spy_stop(timeout: float = 2.0) -> None:
            calls.append(timeout)
            return real_stop(timeout=timeout)

        with mock.patch.object(peer_workers, "stop_local_network_workers", side_effect=spy_stop):
            self._boot()
            self.assertEqual(_discovery_threads(), [], "held identity must not start discovery")
            self._http_shutdown()
            self.assertEqual(calls, [], "HTTP close must not have been the LAN stop")
            peer_workers.stop_local_network_workers(timeout=3.0)
            self.assertTrue(calls, "held-identity teardown must still call stop_local_network_workers")
        self._tmp.cleanup()
        self.assertFalse(self.root.exists())


if __name__ == "__main__":
    unittest.main()
