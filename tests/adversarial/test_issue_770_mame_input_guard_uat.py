"""Adversarial UAT for issue #770: the input-device guard must not break Golden Tee.

Issue #770: commit 1856111 ("Extend input-device guard to all systems")
changed the guard from lindbergh-only to every system by default
(`systems: ["*"]`). Since then, Golden Tee (gtfore06.zip, standalone MAME)
is unplayable whenever the fix is enabled.

Invariants taken from the issue (not from the current implementation):

- "Removing the 4 GameCube pads (14 -> 10) never reaches the 8-device goal"
  on the reporter's box (14 joystick devices: arcade sticks, Sony pads,
  Sinden guns/mice, 4 GameCube virtual pads).
- "every USB group is a singleton (verified by running the guard's
  `joystick_groups()` on the live topology)" -- Step 2 provably no-ops there.
- "Standalone MAME shows no >8 crash on this box -- it runs fine with
  14 devices."
- Suggested fix, quoted: "Exempt `mame` ... instead of the `*` default;
  and/or Don't act when removal can't reach the limit (14-4=10 > 8 here)".

These tests drive `main(["gameStart", ...])` against a fake sysfs/proc tree
in the style of `AllSystemsInputGuardTests` in `tests/test_admin_fixes.py`.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.device.fix_assets import lindbergh_input_guard


class FakeGuardHost:
    """A sysfs/proc tree with a Wii U GameCube adapter and its daemon."""

    ADAPTER = "5-1.4"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.devices = root / "sys" / "bus" / "usb" / "devices"
        self.drivers = root / "sys" / "bus" / "usb" / "drivers"
        self.proc = root / "proc"
        (self.drivers / "usb").mkdir(parents=True)
        for action in ("bind", "unbind"):
            (self.drivers / "usb" / action).write_text("", encoding="utf-8")
        self.add_usb_device(self.ADAPTER, "057e", "0337")
        self.add_process(100, ["python3", "emulatorlauncher.py"], ppid=1, start="777")

    def add_usb_device(self, usb_id: str, vendor: str, product: str) -> None:
        device = self.devices / usb_id
        device.mkdir(parents=True, exist_ok=True)
        (device / "idVendor").write_text(vendor + "\n", encoding="utf-8")
        (device / "idProduct").write_text(product + "\n", encoding="utf-8")
        (device / "driver").mkdir(exist_ok=True)
        interface = self.devices / f"{usb_id}:1.0"
        interface.mkdir(exist_ok=True)

    def add_process(self, pid: int, argv, ppid: int = 1, start: str = "500") -> None:
        folder = self.proc / str(pid)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        fields = ["S", str(ppid)] + ["0"] * 17 + [start]
        (folder / "stat").write_text(
            f"{pid} ({Path(argv[0]).name[:15]}) " + " ".join(fields), encoding="utf-8"
        )

    def kill(self, pid: int, _signal: int) -> None:
        folder = self.proc / str(pid)
        for child in folder.iterdir():
            if child.is_file() or child.is_symlink():
                child.unlink()
        folder.rmdir()

    def driver_action(self, action: str) -> str:
        return (self.drivers / "usb" / action).read_text(encoding="utf-8")


class Issue770MameInputGuardTests(unittest.TestCase):
    """Golden Tee regression: mame must keep the adapter; futile removal must no-op."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.host = FakeGuardHost(root)
        self.input = root / "sys" / "class" / "input"
        self.input.mkdir(parents=True)
        # js0-js9: ten grouped singleton pads (the live box's sticks/pads/
        # guns, each its own USB group); js10-js13 stand in for the daemon's
        # four virtual GameCube ports (no USB parent). 14 nodes, limit 8.
        for index in range(10):
            (self.input / f"js{index}").mkdir()
            self._attach_usb_parent(index, f"1-{index}")
        for index in range(10, 14):
            (self.input / f"js{index}").mkdir()
        guard = lindbergh_input_guard

        def kill(pid: int, sig: int) -> None:
            self.host.kill(pid, sig)
            for index in range(10, 14):
                try:
                    (self.input / f"js{index}").rmdir()
                except FileNotFoundError:
                    pass

        self.host.add_process(4242, ["/usr/bin/wii-u-gc-adapter"])
        for patcher in (
            mock.patch.object(guard, "USB_DEVICES_ROOT", self.host.devices),
            mock.patch.object(guard, "USB_DRIVERS_ROOT", self.host.drivers),
            mock.patch.object(guard, "SYS_INPUT_ROOT", self.input),
            mock.patch.object(guard, "PROC_ROOT", self.host.proc),
            mock.patch.object(guard, "RUNTIME_ROOT", root / "run"),
            mock.patch.object(guard, "STATE_PATH", root / "run" / "state.json"),
            mock.patch.object(guard, "LOCK_PATH", root / "run" / "state.lock"),
            mock.patch.object(guard, "SWITCH2_GUARD_STATE", root / "run" / "switch2.json"),
            mock.patch.object(guard, "SWITCH2_GUARD_CONFIG", root / "missing.json"),
            mock.patch.object(guard, "CONFIG_PATH", root / "config.json"),
            mock.patch.object(guard, "LOG_PATH", root / "guard.log"),
            mock.patch.object(guard, "UDEV_RESTART_GRACE_SECONDS", 0),
            mock.patch.object(guard.time, "sleep"),
            mock.patch.object(guard.os, "kill", side_effect=kill),
            mock.patch.object(guard, "spawn_watchdog"),
            mock.patch.object(guard.os, "getppid", return_value=100),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.guard = guard

    def _attach_usb_parent(self, js_index: int, usb_id: str) -> None:
        self.host.add_usb_device(usb_id, "054c", "09cc")
        (self.input / f"js{js_index}" / "device").symlink_to(self.host.devices / usb_id)

    def _log(self) -> str:
        return self.guard.LOG_PATH.read_text(encoding="utf-8")

    def test_mame_gtfore06_launch_keeps_adapter_and_daemon(self) -> None:
        # Issue: "Standalone MAME shows no >8 crash on this box -- it runs
        # fine with 14 devices." Suggested fix: "Exempt `mame` ... instead
        # of the `*` default".
        self.guard.main(
            ["gameStart", "mame", "mame", "mame", "/userdata/roms/mame/gtfore06.zip"]
        )
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")

    def test_mame_exemption_is_case_insensitive(self) -> None:
        # Boundary: `main` lowercases the system token, so an uppercase
        # "MAME" hook argument must stay exempt too.
        self.guard.main(
            ["gameStart", "MAME", "mame", "mame", "/userdata/roms/mame/gtfore06.zip"]
        )
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")

    def test_live_topology_leaves_devices_untouched_for_non_exempt_system(self) -> None:
        # Issue: "Removing the 4 GameCube pads (14 -> 10) never reaches the
        # 8-device goal" and "Don't act when removal can't reach the limit
        # (14-4=10 > 8 here)". All ten grouped pads are singletons, so
        # Step 2 provably no-ops and the guard must not pay the cost of
        # acting (daemon kill, unbind, udev churn) with zero benefit.
        self.guard.main(["gameStart", "lindbergh", "lindbergh-loader", "", "x.zip"])
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")
        self.assertIn("leaving devices untouched", self._log())

    def test_futility_boundary_exact_shortfall_still_acts(self) -> None:
        # Boundary of "Don't act when removal can't reach the limit":
        # removable == overflow must ACT (only a strict shortfall no-ops).
        # 12 nodes (8 grouped singletons + 4 virtual): removable is 4,
        # overflow is 4, so pausing the adapter exactly reaches the limit.
        for index in (8, 9):
            (self.input / f"js{index}" / "device").unlink()
            (self.input / f"js{index}").rmdir()
        self.assertEqual(self.guard.joystick_count(), 12)
        self.guard.main(["gameStart", "lindbergh", "lindbergh-loader", "", "x.zip"])
        self.assertFalse((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), FakeGuardHost.ADAPTER)
        self.assertNotIn("leaving devices untouched", self._log())

    def test_protected_multifunction_group_is_not_counted_as_detachable(self) -> None:
        # "protects light guns": a multi-port Sinden group must not inflate
        # the removable estimate. 13 nodes: 4 virtual + a 4-node protected
        # Sinden group + 5 singletons. The guns are neither detachable nor
        # counted toward the limit.
        for index in range(10):
            link = self.input / f"js{index}" / "device"
            if link.is_symlink():
                link.unlink()
            try:
                (self.input / f"js{index}").rmdir()
            except FileNotFoundError:
                pass
        for index in range(5):
            (self.input / f"js{index}").mkdir(exist_ok=True)
            self._attach_usb_parent(index, f"9-{index}")
        self.host.add_usb_device("7-1", "054c", "09cc")
        for index in range(5, 9):
            (self.input / f"js{index}").mkdir(exist_ok=True)
            (self.input / f"js{index}" / "device").symlink_to(self.host.devices / "7-1")
        # All four nodes share USB parent 7-1, so one name file covers the group.
        (self.host.devices / "7-1" / "name").write_text(
            "Sinden Lightgun\n", encoding="utf-8"
        )
        groups = self.guard.joystick_groups()
        config = self.guard.load_config()
        sinden_group = next(g for g in groups if g["usb_id"] == "7-1")
        self.assertEqual(len(sinden_group["joysticks"]), 4)
        self.assertEqual(self.guard.detachable_count(groups, config), 0)
        self.assertEqual(self.guard.joystick_count(), 13)
        # Light guns are not SDL joysticks, so the guarded count is nine: one
        # over. Pausing the adapter's four virtual pads covers it, and the
        # protected Sinden group is never unbound.
        self.assertEqual(self.guard.joystick_count(config), 9)
        self.guard.main(["gameStart", "lindbergh", "lindbergh-loader", "", "x.zip"])
        self.assertFalse((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "5-1.4")
        self.assertNotIn("7-1", self._log())

    def test_singleton_groups_are_never_detachable(self) -> None:
        # Issue: "every USB group is a singleton (verified by running the
        # guard's `joystick_groups()` on the live topology)".
        groups = self.guard.joystick_groups()
        self.assertGreater(len(groups), 0)
        for group in groups:
            self.assertEqual(len(group["joysticks"]), 1)
        config = self.guard.load_config()
        self.assertEqual(self.guard.detachable_count(groups, config), 0)

    def test_malformed_config_still_exempts_mame(self) -> None:
        # Error path: an unreadable/corrupt config.json falls back to
        # defaults, and the defaults must still exempt mame (limit 8).
        self.guard.CONFIG_PATH.write_text("{not json", encoding="utf-8")
        config = self.guard.load_config()
        self.assertIn("mame", config["adapter_exempt_systems"])
        self.guard.main(
            ["gameStart", "mame", "mame", "mame", "/userdata/roms/mame/gtfore06.zip"]
        )
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")


if __name__ == "__main__":
    unittest.main()
