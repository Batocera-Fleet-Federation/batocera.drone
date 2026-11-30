import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.device import admin_fixes
from app.device.fix_assets import game_crash_notifier, lindbergh_input_guard, switch2_gamecube_guard, switch_gui_launcher
from app.drone_api import Settings
from app.web import handlers_system


class FakeGameCubeHost:
    """A sysfs/proc tree with a Wii U GameCube adapter and its userspace daemon."""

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
        self.add_usb_device("3-1", "054c", "09cc")  # DualShock 4 stays untouched
        self.add_process(100, ["python3", "emulatorlauncher.py"], ppid=1, start="777")

    def add_usb_device(self, usb_id: str, vendor: str, product: str) -> None:
        device = self.devices / usb_id
        device.mkdir(parents=True)
        (device / "idVendor").write_text(vendor + "\n", encoding="utf-8")
        (device / "idProduct").write_text(product + "\n", encoding="utf-8")
        (device / "driver").mkdir()
        interface = self.devices / f"{usb_id}:1.0"  # interfaces have no ids and are skipped
        interface.mkdir()

    def add_process(self, pid: int, argv, ppid: int = 1, start: str = "500") -> None:
        folder = self.proc / str(pid)
        folder.mkdir(parents=True)
        (folder / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in argv) + b"\0")
        fields = ["S", str(ppid)] + ["0"] * 17 + [start]
        (folder / "stat").write_text(f"{pid} ({Path(argv[0]).name[:15]}) " + " ".join(fields), encoding="utf-8")

    def kill(self, pid: int, _signal: int) -> None:
        folder = self.proc / str(pid)
        for child in folder.iterdir():
            child.unlink()
        folder.rmdir()

    def driver_action(self, action: str) -> str:
        return (self.drivers / "usb" / action).read_text(encoding="utf-8")

    def patches(self):
        guard = switch2_gamecube_guard
        return [
            mock.patch.object(guard, "USB_DEVICES_ROOT", self.devices),
            mock.patch.object(guard, "USB_DRIVERS_ROOT", self.drivers),
            mock.patch.object(guard, "SYS_INPUT_ROOT", self.root / "sys" / "class" / "input"),
            mock.patch.object(guard, "PROC_ROOT", self.proc),
            mock.patch.object(guard, "RUNTIME_ROOT", self.root / "run"),
            mock.patch.object(guard, "STATE_PATH", self.root / "run" / "state.json"),
            mock.patch.object(guard, "LOCK_PATH", self.root / "run" / "state.lock"),
            mock.patch.object(guard, "CONFIG_PATH", self.root / "config.json"),
            mock.patch.object(guard, "LOG_PATH", self.root / "guard.log"),
            mock.patch.object(guard, "UDEV_RESTART_GRACE_SECONDS", 0),
            mock.patch.object(guard.time, "sleep"),
            mock.patch.object(guard.os, "kill", side_effect=self.kill),
            mock.patch.object(guard, "spawn_watchdog"),
        ]


GENERATOR_SOURCE = '''def generate(emulator, rom):
    commandArray = ["./"+emulator+".AppImage", "-f",  "-g", rom ]
    return commandArray
'''

LEGACY_GENERATOR_SOURCE = '''def generate(emulator, rom):
    commandArray = ["./"+emulator+".AppImage", "-f",  "-g", rom ]
    # >>> gui-autoload hotfix (smash): legacy
    if emulator in ('eden', 'citron') and '01006A800016E000' in str(rom).upper():
        commandArray = ["/bin/bash", "/userdata/system/rgs/generators/yuzu/gui-autoload.sh", emulator, str(rom)]
    # <<< gui-autoload hotfix
    return commandArray
'''


def build_settings(root: Path) -> Settings:
    env = {
        "USERDATA_ROOT": str(root),
        "ROMS_ROOT": str(root / "roms"),
        "BIOS_ROOT": str(root / "bios"),
        "SAVES_ROOT": str(root / "saves"),
        "DRONE_STATE_DATABASE_FILE": str(root / "state.sqlite3"),
        "DRONE_DEVICE_ID": "admin-fixes-test",
    }
    with mock.patch.dict("os.environ", env, clear=True):
        return Settings.from_env()


def write_generator(root: Path, source: str = GENERATOR_SOURCE) -> Path:
    path = root / "system" / "rgs" / "generators" / "yuzu" / "yuzuMainlineGenerator.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def write_switch_library(root: Path) -> None:
    switch = root / "roms" / "switch"
    switch.mkdir(parents=True, exist_ok=True)
    (switch / "Smash [01006A800016E000].xci").write_bytes(b"rom")
    (switch / "Mario.nsp").write_bytes(b"rom")
    (switch / "notes.txt").write_text("ignore", encoding="utf-8")
    (switch / "gamelist.xml").write_text(
        "<gameList><game><path>./Smash [01006A800016E000].xci</path>"
        "<name>Super Smash Bros. Ultimate</name></game></gameList>",
        encoding="utf-8",
    )


class AdminFixManagerTests(unittest.TestCase):
    def test_lindbergh_guard_enable_and_disable_are_reversible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = build_settings(Path(tmp))
            enabled = admin_fixes.set_fix_enabled(settings, admin_fixes.LINDBERGH_INPUT_GUARD_ID, True)
            hook = Path(tmp) / "system" / "scripts" / admin_fixes.HOOK_FILENAME
            self.assertTrue(enabled["enabled"])
            self.assertTrue(enabled["managed"])
            self.assertTrue(hook.is_file())
            self.assertTrue(hook.stat().st_mode & 0o100)

            disabled = admin_fixes.set_fix_enabled(settings, admin_fixes.LINDBERGH_INPUT_GUARD_ID, False)
            self.assertFalse(disabled["enabled"])
            self.assertFalse(hook.exists())

    def test_crash_notifier_enable_and_disable_are_reversible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = build_settings(Path(tmp))
            hook = Path(tmp) / "system" / "scripts" / admin_fixes.CRASH_NOTIFIER_HOOK_FILENAME
            self.assertEqual(admin_fixes.get_fix(settings, admin_fixes.CRASH_NOTIFIER_ID)["status"], "disabled")
            enabled = admin_fixes.set_fix_enabled(settings, admin_fixes.CRASH_NOTIFIER_ID, True)
            self.assertTrue(enabled["enabled"])
            self.assertTrue(enabled["managed"])
            self.assertTrue(hook.is_file())
            self.assertTrue(hook.stat().st_mode & 0o100)
            self.assertTrue((Path(tmp) / "system" / "game-crash-notifier" / "config.json").is_file())
            # The Lindbergh guard stays independent of this fix.
            self.assertFalse(admin_fixes.get_fix(settings, admin_fixes.LINDBERGH_INPUT_GUARD_ID)["enabled"])

            disabled = admin_fixes.set_fix_enabled(settings, admin_fixes.CRASH_NOTIFIER_ID, False)
            self.assertFalse(disabled["enabled"])
            self.assertFalse(hook.exists())

    def test_switch2_gamecube_guard_enable_and_disable_are_reversible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = build_settings(Path(tmp))
            fix_id = admin_fixes.SWITCH2_GAMECUBE_GUARD_ID
            hook = Path(tmp) / "system" / "scripts" / admin_fixes.SWITCH2_GAMECUBE_GUARD_HOOK_FILENAME
            self.assertEqual(admin_fixes.get_fix(settings, fix_id)["status"], "disabled")
            enabled = admin_fixes.set_fix_enabled(settings, fix_id, True)
            self.assertEqual(enabled["status"], "enabled")
            self.assertTrue(hook.stat().st_mode & 0o100)
            self.assertEqual(enabled["log_path"], str(Path(tmp) / "system" / "logs" / "switch2-gamecube-guard.log"))
            config = json.loads((Path(tmp) / "system" / "switch2-gamecube-guard" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(config["systems"], ["switch2"])
            self.assertEqual(config["usb_ids"], ["057e:0337"])
            # Independent of the other input guard.
            self.assertFalse(admin_fixes.get_fix(settings, admin_fixes.LINDBERGH_INPUT_GUARD_ID)["enabled"])

            hook.write_text("# edited\n", encoding="utf-8")
            self.assertEqual(admin_fixes.get_fix(settings, fix_id)["status"], "modified")

            # A non-/userdata root never runs the hook's USB restore.
            with mock.patch.object(admin_fixes.subprocess, "run") as run:
                disabled = admin_fixes.set_fix_enabled(settings, fix_id, False)
            run.assert_not_called()
            self.assertFalse(disabled["enabled"])
            self.assertFalse(hook.exists())

    def test_switch_library_uses_gamelist_names_and_supported_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = build_settings(root)
            write_switch_library(root)
            games = admin_fixes.list_switch_games(settings)
            self.assertEqual([game["name"] for game in games], ["Mario", "Super Smash Bros. Ultimate"])
            self.assertNotIn("notes.txt", [game["path"] for game in games])

    def test_switch_fix_migrates_legacy_smash_patch_and_keeps_dynamic_selection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = build_settings(root)
            generator = write_generator(root, LEGACY_GENERATOR_SOURCE)
            write_switch_library(root)
            smash = "Smash [01006A800016E000].xci"

            legacy_status = admin_fixes.get_fix(settings, admin_fixes.SWITCH_GUI_WORKAROUND_ID)
            self.assertTrue(legacy_status["enabled"])
            self.assertTrue(legacy_status["legacy_detected"])
            self.assertFalse(legacy_status["managed"])
            self.assertEqual(legacy_status["selected_games"], [smash])

            status = admin_fixes.set_fix_enabled(
                settings,
                admin_fixes.SWITCH_GUI_WORKAROUND_ID,
                True,
                scope="selected",
                selected_games=[smash],
            )
            source = generator.read_text(encoding="utf-8")
            config = json.loads((root / "system" / "switch-gui-workaround" / "config.json").read_text())
            self.assertTrue(status["enabled"])
            self.assertTrue(status["managed"])
            self.assertIn(admin_fixes.SWITCH_GENERATOR_MARKER_START, source)
            self.assertIn("'eden-legacy'", source)
            self.assertIn("'eden-pgo'", source)
            self.assertIn("'citron-legacy'", source)
            self.assertNotIn("# >>> gui-autoload hotfix", source)
            self.assertEqual(config["selected_games"], [smash])
            self.assertEqual(config["game_names"][smash], "Super Smash Bros. Ultimate")
            compile(source, str(generator), "exec")

            disabled = admin_fixes.set_fix_enabled(
                settings,
                admin_fixes.SWITCH_GUI_WORKAROUND_ID,
                False,
                scope="all",
                selected_games=[],
            )
            source = generator.read_text(encoding="utf-8")
            config = json.loads((root / "system" / "switch-gui-workaround" / "config.json").read_text())
            self.assertFalse(disabled["enabled"])
            self.assertNotIn(admin_fixes.SWITCH_GENERATOR_MARKER_START, source)
            self.assertEqual(config["scope"], "all")
            self.assertFalse(config["enabled"])

    def test_switch_disable_removes_the_legacy_patch_directly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = build_settings(root)
            generator = write_generator(root, LEGACY_GENERATOR_SOURCE)
            write_switch_library(root)
            admin_fixes.set_fix_enabled(
                settings,
                admin_fixes.SWITCH_GUI_WORKAROUND_ID,
                False,
                scope="selected",
                selected_games=["Smash [01006A800016E000].xci"],
            )
            source = generator.read_text(encoding="utf-8")
            self.assertNotIn("# >>> gui-autoload hotfix", source)
            self.assertIn('commandArray = ["./"+emulator+".AppImage", "-f",  "-g", rom ]', source)

    def test_switch_reenable_repairs_an_older_managed_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = build_settings(root)
            generator = write_generator(root)
            write_switch_library(root)
            smash = "Smash [01006A800016E000].xci"
            admin_fixes.set_fix_enabled(
                settings,
                admin_fixes.SWITCH_GUI_WORKAROUND_ID,
                True,
                scope="selected",
                selected_games=[smash],
            )
            old_source = generator.read_text(encoding="utf-8").replace(
                admin_fixes.SWITCH_EMULATOR_CONDITION,
                "if emulator in ('eden', 'citron'):",
            )
            generator.write_text(old_source, encoding="utf-8")
            self.assertEqual(admin_fixes.get_fix(settings, admin_fixes.SWITCH_GUI_WORKAROUND_ID)["status"], "modified")

            repaired = admin_fixes.set_fix_enabled(
                settings,
                admin_fixes.SWITCH_GUI_WORKAROUND_ID,
                True,
                scope="selected",
                selected_games=[smash],
            )
            self.assertTrue(repaired["managed"])
            self.assertIn(admin_fixes.SWITCH_EMULATOR_CONDITION, generator.read_text(encoding="utf-8"))

    def test_switch_fix_refuses_unknown_generator_without_modifying_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = build_settings(root)
            generator = write_generator(root, "def generate():\n    return []\n")
            before = generator.read_bytes()
            with self.assertRaisesRegex(OSError, "layout is not recognized"):
                admin_fixes.set_fix_enabled(settings, admin_fixes.SWITCH_GUI_WORKAROUND_ID, True)
            self.assertEqual(generator.read_bytes(), before)


class InstalledFixAssetTests(unittest.TestCase):
    def test_lindbergh_selection_protects_lightguns_and_single_controllers(self) -> None:
        groups = [
            {"usb_id": "1-1", "names": ["Sinden Lightgun", "Sinden Lightgun"], "joysticks": ["js0", "js1"]},
            {"usb_id": "1-2", "names": ["Nintendo GameCube Adapter"] * 4, "joysticks": ["js2", "js3", "js4", "js5"]},
            {"usb_id": "1-3", "names": ["DualShock 4"], "joysticks": ["js6"]},
        ]
        config = {
            "protected_name_patterns": ["sinden", "light[ -]?gun"],
            "candidate_name_patterns": ["gamecube", "nintendo.*adapter"],
        }
        selected = lindbergh_input_guard.select_groups_to_detach(groups, 4, config)
        self.assertEqual([group["usb_id"] for group in selected], ["1-2"])


class AllSystemsInputGuardTests(unittest.TestCase):
    """The input-device guard checks every system but pauses the GameCube adapter only for detach_systems."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.host = FakeGameCubeHost(root)
        self.input = root / "sys" / "class" / "input"
        self.input.mkdir(parents=True)
        for index in range(5):
            (self.input / f"js{index}").mkdir()  # real pads
        for index in range(5, 9):
            (self.input / f"js{index}").mkdir()  # the daemon's virtual GameCube ports
        guard = lindbergh_input_guard

        def kill(pid: int, sig: int) -> None:
            self.host.kill(pid, sig)
            for index in range(5, 9):
                (self.input / f"js{index}").rmdir()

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

    def test_lindbergh_launch_over_the_limit_pauses_the_adapter_then_restores_it(self) -> None:
        self.guard.main(["gameStart", "lindbergh", "lindbergh-loader", "", "/userdata/roms/lindbergh/vt3.zip"])
        self.assertEqual(self.host.driver_action("unbind"), "5-1.4")
        self.assertFalse((self.host.proc / "4242").exists())
        self.assertNotEqual(self.host.driver_action("unbind"), "3-1")
        (self.host.devices / "5-1.4" / "driver").rmdir()  # the kernel drops the driver link on unbind
        with mock.patch.object(self.guard, "start_daemon") as start:
            self.guard.main(["gameStop", "lindbergh", "lindbergh-loader", "", "/userdata/roms/lindbergh/vt3.zip"])
        self.assertEqual(self.host.driver_action("bind"), "5-1.4")
        start.assert_called_once_with(["/usr/bin/wii-u-gc-adapter"])
        self.assertFalse(self.guard.STATE_PATH.exists())

    def test_other_systems_over_the_limit_keep_every_controller(self) -> None:
        # emulatorlauncher has already assigned joystick indexes; removing the
        # adapter's pads would shift the arcade sticks onto the wrong indexes.
        for system in ("cps1", "mame", "snes"):
            self.guard.main(["gameStart", system, "libretro", "fbneo", "x.zip"])
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")
        self.assertFalse(self.guard.STATE_PATH.exists())
        self.assertIn("not in detach_systems", self.guard.LOG_PATH.read_text(encoding="utf-8"))

    def test_configured_detach_systems_extend_adapter_removal(self) -> None:
        self.guard.CONFIG_PATH.write_text(json.dumps({"detach_systems": ["lindbergh", "CPS1"]}), encoding="utf-8")
        self.guard.main(["gameStart", "cps1", "libretro", "fbneo", "x.zip"])
        self.assertEqual(self.host.driver_action("unbind"), "5-1.4")

    def test_light_guns_are_not_counted_toward_the_limit(self) -> None:
        # Four sticks, the adapter's four pads and four light-gun nodes are 12
        # js nodes but only eight SDL joysticks, which is at the limit.
        (self.input / "js0").rmdir()
        for index in range(9, 13):
            (self.input / f"js{index}" / "device").mkdir(parents=True)
            (self.input / f"js{index}" / "device" / "name").write_text("Sinden lightgun\n", encoding="utf-8")
        self.assertEqual(self.guard.joystick_count(self.guard.load_config()), 8)
        self.guard.main(["gameStart", "lindbergh", "lindbergh-loader", "", "x.zip"])
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")

    def test_under_the_limit_changes_nothing(self) -> None:
        for index in range(5, 9):
            (self.input / f"js{index}").rmdir()
        self.guard.main(["gameStart", "snes", "libretro", "snes9x", "x.zip"])
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")

    def test_gamecube_systems_and_switch2_keep_the_adapter(self) -> None:
        self.guard.CONFIG_PATH.write_text(json.dumps({"detach_systems": ["*"]}), encoding="utf-8")
        for system in ("gamecube", "switch2"):
            self.guard.main(["gameStart", system, "e", "c", "x.rom"])
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")

    def _attach_usb_parent(self, js_index: int, usb_id: str) -> None:
        """Give a fake js node a USB parent, like a real pad or stick."""
        self.host.add_usb_device(usb_id, "054c", "09cc")
        (self.input / f"js{js_index}" / "device").symlink_to(self.host.devices / usb_id)

    def test_mame_launch_over_the_limit_keeps_the_adapter(self) -> None:
        # Standalone MAME shows no over-limit crash; pausing the adapter only
        # yanks already-mapped inputs (e.g. Golden Tee, #770).
        self.guard.main(["gameStart", "mame", "mame", "mame", "/userdata/roms/mame/gtfore06.zip"])
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")

    def test_launch_leaves_devices_untouched_when_removal_cannot_reach_the_limit(self) -> None:
        # 13 devices: 9 grouped single-controller pads plus the daemon's 4
        # virtual pads.  Pausing the adapter frees only 4, still over the
        # limit of 8, so the guard must not pay the cost of acting (#770).
        for index in range(5):
            self._attach_usb_parent(index, f"1-{index}")
        for index in range(9, 13):
            (self.input / f"js{index}").mkdir()
            self._attach_usb_parent(index, f"2-{index}")
        self.guard.main(["gameStart", "lindbergh", "lindbergh-loader", "", "x.zip"])
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")
        self.assertIn("leaving devices untouched", self.guard.LOG_PATH.read_text(encoding="utf-8"))


class Switch2GameCubeGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.host = FakeGameCubeHost(Path(self._tmp.name))
        for patcher in self.host.patches():
            patcher.start()
            self.addCleanup(patcher.stop)
        self.guard = switch2_gamecube_guard

    def test_game_start_stops_the_daemon_and_detaches_only_the_adapter(self) -> None:
        self.host.add_process(4242, ["/usr/bin/wii-u-gc-adapter"])
        self.guard.main(["gameStart", "switch2", "eglantine", "eglantine", "/userdata/roms/switch2/DK.nsp"])

        self.assertFalse((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), FakeGameCubeHost.ADAPTER)
        state = self.guard.load_state()
        self.assertEqual(state["adapters"], [FakeGameCubeHost.ADAPTER])
        self.assertEqual(state["daemons"], [["/usr/bin/wii-u-gc-adapter"]])
        self.guard.spawn_watchdog.assert_called_once()

    def test_game_stop_rebinds_and_restarts_the_recorded_daemon(self) -> None:
        self.host.add_process(4242, ["/usr/bin/wii-u-gc-adapter", "--flag"])
        self.guard.main(["gameStart", "switch2", "eglantine", "eglantine", "rom"])
        (self.host.devices / FakeGameCubeHost.ADAPTER / "driver").rmdir()  # what the kernel does on unbind

        with mock.patch.object(self.guard.subprocess, "Popen") as popen:
            self.guard.main(["gameStop", "switch2", "eglantine", "eglantine", "rom"])
        self.assertEqual(self.host.driver_action("bind"), FakeGameCubeHost.ADAPTER)
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/wii-u-gc-adapter", "--flag"])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        self.assertFalse(self.guard.STATE_PATH.exists())

    def test_restore_does_not_start_a_second_daemon_when_udev_already_did(self) -> None:
        self.host.add_process(4242, ["/usr/bin/wii-u-gc-adapter"])
        self.guard.main(["gameStart", "switch2", "orchid", "orchid", "rom"])
        self.host.add_process(5555, ["/usr/bin/wii-u-gc-adapter"])
        with mock.patch.object(self.guard.subprocess, "Popen") as popen:
            self.guard.main(["gameStop", "switch2", "orchid", "orchid", "rom"])
        popen.assert_not_called()
        self.assertFalse(self.guard.STATE_PATH.exists())

    def test_only_the_outermost_wrapper_is_recorded_for_restart(self) -> None:
        self.host.add_process(300, ["/bin/sh", "/usr/bin/wii-u-gc-adapter-daemon"])
        self.host.add_process(301, ["/usr/bin/wii-u-gc-adapter"], ppid=300)
        self.guard.main(["gameStart", "switch2", "lichii", "lichii", "rom"])
        self.assertFalse((self.host.proc / "300").exists())
        self.assertFalse((self.host.proc / "301").exists())
        self.assertEqual(self.guard.load_state()["daemons"], [["/bin/sh", "/usr/bin/wii-u-gc-adapter-daemon"]])

    def test_other_systems_and_hosts_without_an_adapter_are_left_alone(self) -> None:
        self.host.add_process(4242, ["/usr/bin/wii-u-gc-adapter"])
        self.guard.main(["gameStart", "gamecube", "dolphin", "dolphin", "rom"])
        self.assertTrue((self.host.proc / "4242").exists())
        self.assertEqual(self.host.driver_action("unbind"), "")

        self.host.kill(4242, 15)
        (self.host.devices / FakeGameCubeHost.ADAPTER / "idProduct").write_text("0306\n", encoding="utf-8")
        self.guard.main(["gameStart", "switch2", "eglantine", "eglantine", "rom"])
        self.assertEqual(self.host.driver_action("unbind"), "")
        self.assertFalse(self.guard.STATE_PATH.exists())
        self.guard.spawn_watchdog.assert_not_called()

    def test_configured_systems_extend_the_guard(self) -> None:
        self.guard.CONFIG_PATH.write_text(json.dumps({"systems": ["switch2", "switch"]}), encoding="utf-8")
        self.guard.main(["gameStart", "switch", "eden", "eden", "rom"])
        self.assertEqual(self.host.driver_action("unbind"), FakeGameCubeHost.ADAPTER)

    def test_watchdog_restores_after_the_launcher_disappears(self) -> None:
        self.guard.main(["gameStart", "switch2", "eglantine", "eglantine", "rom"])
        (self.host.devices / FakeGameCubeHost.ADAPTER / "driver").rmdir()
        self.host.kill(100, 9)  # emulatorlauncher died without gameStop
        self.guard.watch(100, "777")
        self.assertEqual(self.host.driver_action("bind"), FakeGameCubeHost.ADAPTER)
        self.assertFalse(self.guard.STATE_PATH.exists())

    def test_crash_signature_is_detected_but_launcher_error_level_is_not(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        crashed = game_crash_notifier.assess_launch("...\n*** stack smashing detected ***: terminated\n", 40, "", config)
        self.assertTrue(crashed["crashed"])
        # The launcher logs all emulator stderr as ERROR on every exit.
        clean = game_crash_notifier.assess_launch("2026 ERROR (emulatorlauncher.py:604):runCommand [INFO] fine", 600, "", config)
        self.assertFalse(clean["crashed"])

    def test_hotkeygen_traceback_is_not_a_crash_but_launcher_traceback_is(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        noise = (
            "Traceback (most recent call last):\n"
            '  File "/usr/bin/hotkeygen", line 564, in <module>\n'
            "    do_new_context(new_context_name)\n"
            "ProcessLookupError: [Errno 3] No such process\n"
        )
        self.assertFalse(game_crash_notifier.assess_launch(noise + "[INFO] ok\n", 600, "", config)["crashed"])
        real = (
            "Traceback (most recent call last):\n"
            '  File "/usr/lib/python3/site-packages/configgen/emulatorlauncher.py", line 700, in <module>\n'
            "KeyError: 'core'\n"
        )
        self.assertTrue(game_crash_notifier.assess_launch(noise + real, 600, "", config)["crashed"])
        # The launcher logs its own line straight after the hotkeygen exception
        # on every exit; that line must not make the helper's traceback count.
        followed = noise + "2026-10-10 22:25:22,994 ERROR (emulatorlauncher.py:601):runCommand FFB: haptic 0\n"
        self.assertFalse(game_crash_notifier.assess_launch(followed, 600, "", config)["crashed"])
        self.assertFalse(game_crash_notifier.launcher_traceback(self.HOTD_STDERR))

    def test_short_session_needs_kernel_evidence(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        self.assertFalse(game_crash_notifier.assess_launch("", 3, "", config)["crashed"])
        killed = game_crash_notifier.assess_launch("", 3, "Out of memory: Killed process 5", config)
        self.assertTrue(killed["crashed"])
        self.assertFalse(game_crash_notifier.assess_launch("", 300, "Out of memory: Killed process 5", config)["crashed"])

    def test_kernel_evidence_respects_the_session_window(self) -> None:
        dmesg = "[   10.0] retroarch[1]: segfault at 0\n[  500.0] retroarch[2]: segfault at 0\n"
        self.assertIn("retroarch[2]", game_crash_notifier.kernel_evidence(dmesg, 495.0, 505.0))
        self.assertEqual(game_crash_notifier.kernel_evidence(dmesg, 100.0, 200.0), "")

    def test_messages_name_game_give_an_action_and_point_to_the_logs(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        verdict = game_crash_notifier.assess_launch("stack smashing detected", 5, "", config)
        first, second = game_crash_notifier.build_messages("snes", "/userdata/roms/snes/Super Mario World.zip", verdict, 12, config)
        self.assertIn("Super Mario World (snes) crashed", first)
        self.assertIn("12 controllers", second)
        self.assertIn("Unplug some and relaunch.", second)
        self.assertIn("Details: Debug > Game Crashes.", second)

    def test_details_pointer_survives_when_the_action_is_long(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        verdict = game_crash_notifier.assess_launch("stack smashing detected", 5, "", config)
        verdict["action"] = "Check the ROM, any required BIOS and this system's emulator settings, then relaunch."
        for message in game_crash_notifier.build_messages("snes", "x.zip", verdict, 4, config):
            self.assertLessEqual(len(message), game_crash_notifier.TOAST_MAX_CHARS)
        second = game_crash_notifier.build_messages("snes", "x.zip", verdict, 4, config)[1]
        self.assertTrue(second.endswith(" Details: Debug > Game Crashes."), second)
        self.assertIn("...", second)

    def test_default_memory_corruption_toasts_are_not_cut(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        verdict = game_crash_notifier.assess_launch("stack smashing detected", 5, "", config)
        first, second = game_crash_notifier.build_messages("snes", "/userdata/roms/snes/Super Mario World.zip", verdict, 4, config)
        self.assertEqual(first, "Super Mario World (snes) crashed: the emulator hit a memory-corruption error.")
        self.assertEqual(second, "Unplug USB controllers or adapters and relaunch. Details: Debug > Game Crashes.")

    def test_controller_toast_omits_device_names_and_hostname(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        verdict = game_crash_notifier.assess_launch("stack smashing detected", 5, "", config)
        messages = game_crash_notifier.build_messages("snes", "x.zip", verdict, 12, config)
        for text in messages:
            self.assertNotIn("GameCube", text)
            self.assertNotIn("Lightgun", text)
            self.assertNotIn("box", text)

    def test_every_crash_toast_stays_under_the_length_limit(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        long_rom = "/userdata/roms/snes/" + "A very long game title " * 10 + ".zip"
        signatures = [
            "stack smashing detected", "segmentation fault", "core dumped", "Aborted",
            "illegal instruction", "bus error", "Failed to load content",
        ]
        for signature in signatures:
            verdict = game_crash_notifier.assess_launch(signature, 5, "", config)
            for joysticks in (0, 12):
                for message in game_crash_notifier.build_messages("snes", long_rom, verdict, joysticks, config):
                    self.assertLessEqual(len(message), game_crash_notifier.TOAST_MAX_CHARS)
        self.assertTrue(game_crash_notifier.toast_text("x" * 200).endswith("..."))

    def test_actions_are_cause_specific_and_skip_controller_hint_for_other_causes(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        missing = game_crash_notifier.assess_launch("Failed to load content", 5, "", config)
        _, action = game_crash_notifier.build_messages("snes", "x.zip", missing, 12, config)
        self.assertIn("ROM file and any required BIOS", action)
        self.assertNotIn("controllers", action)
        few = game_crash_notifier.assess_launch("stack smashing detected", 5, "", config)
        _, action = game_crash_notifier.build_messages("snes", "x.zip", few, 4, config)
        self.assertNotIn("controllers connected", action)
        oom = game_crash_notifier.assess_launch("", 3, "Out of memory: Killed process 5", config)
        _, action = game_crash_notifier.build_messages("snes", "x.zip", oom, 4, config)
        self.assertIn("lighter core", action)

    def test_joystick_names_are_grouped_with_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for index, name in enumerate(["Pad  A", "Pad  A", "Gun"]):
                device = Path(tmp) / f"js{index}" / "device"
                device.mkdir(parents=True)
                (device / "name").write_text(name + "\n", encoding="utf-8")
            with mock.patch.object(game_crash_notifier, "SYS_INPUT_ROOT", Path(tmp)):
                self.assertEqual(game_crash_notifier.joystick_names(), ["Pad A (x2)", "Gun"])

    def test_notifications_send_in_order_and_stop_when_es_never_answers(self) -> None:
        sent = []
        with mock.patch.object(game_crash_notifier.time, "sleep"), \
             mock.patch.object(game_crash_notifier, "post_toast", side_effect=lambda m: sent.append(m) or True):
            self.assertEqual(game_crash_notifier.send_notifications(["one", "two"]), 2)
        self.assertEqual(sent, ["one", "two"])
        clock = iter(range(0, 1000, 20))
        with mock.patch.object(game_crash_notifier.time, "sleep"), \
             mock.patch.object(game_crash_notifier.time, "time", side_effect=lambda: next(clock)), \
             mock.patch.object(game_crash_notifier, "post_toast", return_value=False):
            self.assertEqual(game_crash_notifier.send_notifications(["one", "two"]), 0)

    def test_log_reader_handles_truncated_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stderr.log"
            path.write_text("old\nnew crash\n", encoding="utf-8")
            self.assertEqual(game_crash_notifier.read_new_text(path, 4), "new crash\n")
            self.assertEqual(game_crash_notifier.read_new_text(path, 9999), "old\nnew crash\n")

    def test_watch_sends_toast_only_for_crashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "stderr.log"
            log_path.write_text("fine\n*** stack smashing detected ***\n", encoding="utf-8")
            state = {"pid": 1, "start_time": None, "system": "snes", "rom": "Game.zip",
                     "started": 0, "start_uptime": None, "stderr_offset": 0}
            with mock.patch.object(game_crash_notifier, "LAUNCH_STDERR", log_path), \
                 mock.patch.object(game_crash_notifier, "LOG_PATH", Path(tmp) / "notifier.log"), \
                 mock.patch.object(game_crash_notifier, "HISTORY_PATH", Path(tmp) / "history.jsonl"), \
                 mock.patch.object(game_crash_notifier, "launcher_is_alive", return_value=False), \
                 mock.patch.object(game_crash_notifier, "read_dmesg", return_value=""), \
                 mock.patch.object(game_crash_notifier, "joystick_count", return_value=2), \
                 mock.patch.object(game_crash_notifier, "send_notifications", return_value=2) as notify:
                game_crash_notifier.watch(state)
                notify.assert_called_once()
                self.assertIn("Game (snes) crashed", notify.call_args[0][0][0])
                log_path.write_text("all good\n", encoding="utf-8")
                notify.reset_mock()
                with mock.patch.object(game_crash_notifier.time, "time", return_value=10_000):
                    game_crash_notifier.watch(state)
                notify.assert_not_called()

    # Trimmed from the es_launch_stdout.log batocera-r5 wrote when House of the
    # Dead 4 (lindbergh) died a second after starting: no crash text anywhere,
    # only the launcher's exit status.
    HOTD_LAUNCHER_LOG = (
        "[0000.000] INFO> Starting $ ./hod4M.elf\n"
        "2026-10-10 22:25:22,994 DEBUG (hotkeygen.py:50):set_hotkeygen_context hotkeygen: resetting to default context\n"
        "2026-10-10 22:25:24,249 DEBUG (emulatorlauncher.py:691):launch Exiting configgen with status 9\n"
    )
    HOTD_STDERR = (
        "evmapy: no process found\n"
        "Traceback (most recent call last):\n"
        '  File "/usr/bin/hotkeygen", line 564, in <module>\n'
        "ProcessLookupError: [Errno 3] No such process\n"
        "ERROR: ld.so: object '/usr/bin/lindbergh/lindbergh.so' from LD_PRELOAD cannot be preloaded: ignored.\n"
    )

    def test_silent_early_exit_with_error_status_is_a_crash(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        verdict = game_crash_notifier.assess_launch(self.HOTD_STDERR, 6, "", config, self.HOTD_LAUNCHER_LOG)
        self.assertTrue(verdict["crashed"])
        self.assertEqual(verdict["signature"], "exit-status-9")
        self.assertIn("status 9", verdict["reason"])
        # Without the launcher log the same session is indistinguishable from a quit.
        self.assertFalse(game_crash_notifier.assess_launch(self.HOTD_STDERR, 6, "", config)["crashed"])

    def test_error_status_after_a_long_session_or_clean_status_is_not_a_crash(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        self.assertFalse(game_crash_notifier.assess_launch("", 900, "", config, self.HOTD_LAUNCHER_LOG)["crashed"])
        clean = "launch Exiting configgen with status 0\n"
        self.assertFalse(game_crash_notifier.assess_launch("", 3, "", config, clean)["crashed"])

    def test_signal_logged_by_the_launcher_marks_only_faults_as_crashes(self) -> None:
        config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
        segv = "Emulator terminated by signal (Segmentation fault: 11)\nlaunch Exiting configgen with status 0\n"
        verdict = game_crash_notifier.assess_launch("", 1800, "", config, segv)
        self.assertTrue(verdict["crashed"])
        self.assertEqual(verdict["signature"], "signal-SIGSEGV")
        # Batocera ends games with SIGTERM/SIGKILL; those must stay quiet.
        for notice in ("Terminated: 15", "Killed: 9", "Hangup: 1"):
            text = f"Emulator terminated by signal ({notice})\nlaunch Exiting configgen with status 0\n"
            self.assertFalse(game_crash_notifier.assess_launch("", 3, "", config, text)["crashed"])

    def test_launcher_outcome_uses_the_last_launch_in_the_log(self) -> None:
        text = "Exiting configgen with status 9\nExiting configgen with status 0\n"
        self.assertEqual(game_crash_notifier.launcher_outcome(text), (None, 0))
        self.assertEqual(game_crash_notifier.launcher_outcome(""), (None, None))

    def test_launcher_log_reader_keeps_the_end_of_a_long_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stdout.log"
            path.write_text("old\n" + "x" * 100 + "\nExiting configgen with status 9\n", encoding="utf-8")
            tail = game_crash_notifier.read_new_tail(path, 4, limit=40)
            self.assertIn("Exiting configgen with status 9", tail)
            self.assertNotIn("old", tail)

    def test_watch_records_a_silent_crash_that_the_game_crashes_page_lists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stderr_path, stdout_path = root / "stderr.log", root / "stdout.log"
            stderr_path.write_text("previous launch\n" + self.HOTD_STDERR, encoding="utf-8")
            stdout_path.write_text("previous launch\nExiting configgen with status 0\n" + self.HOTD_LAUNCHER_LOG, encoding="utf-8")
            skip_err, skip_out = len("previous launch\n"), len("previous launch\nExiting configgen with status 0\n")
            state = {"pid": 1, "start_time": None, "system": "lindbergh", "rom": "/userdata/roms/lindbergh/hotd4a/elf/hotd4a.game",
                     "started": 1000, "start_uptime": None, "stderr_offset": skip_err, "stdout_offset": skip_out}
            history = root / "system" / "game-crash-notifier" / "history.jsonl"
            with mock.patch.object(game_crash_notifier, "LAUNCH_STDERR", stderr_path), \
                 mock.patch.object(game_crash_notifier, "LAUNCH_STDOUT", stdout_path), \
                 mock.patch.object(game_crash_notifier, "HISTORY_PATH", history), \
                 mock.patch.object(game_crash_notifier, "LOG_PATH", root / "notifier.log"), \
                 mock.patch.object(game_crash_notifier, "launcher_is_alive", return_value=False), \
                 mock.patch.object(game_crash_notifier.time, "time", return_value=1006), \
                 mock.patch.object(game_crash_notifier, "read_dmesg", return_value=""), \
                 mock.patch.object(game_crash_notifier, "joystick_count", return_value=2), \
                 mock.patch.object(game_crash_notifier, "send_notifications", return_value=2) as notify:
                game_crash_notifier.watch(state)
            notify.assert_called_once()
            self.assertIn("hotd4a (lindbergh) crashed", notify.call_args[0][0][0])
            from app.device import crash_history
            listed = crash_history.list_crashes(build_settings(root))["crashes"]
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["signature"], "exit-status-9")
            self.assertIn("Exiting configgen with status 9", listed[0]["log_excerpt"])
            self.assertNotIn("previous launch", listed[0]["log_excerpt"])

    def test_game_start_records_both_log_offsets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "stderr.log").write_text("12345", encoding="utf-8")
            with mock.patch.object(game_crash_notifier, "LAUNCH_STDERR", root / "stderr.log"), \
                 mock.patch.object(game_crash_notifier, "LAUNCH_STDOUT", root / "missing.log"), \
                 mock.patch.object(game_crash_notifier, "proc_start_time", return_value="1"), \
                 mock.patch.object(game_crash_notifier, "spawn_watcher") as spawn:
                game_crash_notifier.on_game_start(["gameStart", "snes", "libretro", "snes9x", "a.zip"], 42)
            state = spawn.call_args[0][0]
            self.assertEqual((state["stderr_offset"], state["stdout_offset"]), (5, 0))

    def test_switch_launcher_uses_gui_only_for_selected_games(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            switch_root = root / "roms" / "switch"
            switch_root.mkdir(parents=True)
            selected_rom = switch_root / "Smash.xci"
            other_rom = switch_root / "Mario.nsp"
            selected_rom.write_bytes(b"rom")
            other_rom.write_bytes(b"rom")
            config = root / "config.json"
            config.write_text(json.dumps({
                "enabled": True,
                "scope": "selected",
                "selected_games": ["Smash.xci"],
                "game_names": {"Smash.xci": "Super Smash Bros. Ultimate"},
            }), encoding="utf-8")
            wrapper = root / "wrapper.sh"
            wrapper.write_text("#!/bin/bash\n", encoding="utf-8")

            with mock.patch.object(switch_gui_launcher, "CONFIG", config), \
                 mock.patch.object(switch_gui_launcher, "SWITCH_ROOT", switch_root), \
                 mock.patch.object(switch_gui_launcher, "WRAPPER", wrapper), \
                 mock.patch.object(switch_gui_launcher, "EMU_ROOT", root), \
                 mock.patch.object(switch_gui_launcher.os, "execv", side_effect=RuntimeError) as execute:
                with self.assertRaises(RuntimeError):
                    switch_gui_launcher.main(["eden-legacy", str(selected_rom)])
                self.assertEqual(execute.call_args.args[0], "/bin/bash")
                self.assertEqual(execute.call_args.args[1][-1], "Super Smash Bros. Ultimate")

                execute.reset_mock()
                with self.assertRaises(RuntimeError):
                    switch_gui_launcher.main(["eden-legacy", str(other_rom)])
                self.assertEqual(execute.call_args.args[0], str(root / "eden-legacy.AppImage"))
                self.assertEqual(execute.call_args.args[1][-3:-1], ["-f", "-g"])


class _FakeHandler:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.response = None

    def _send_json(self, status_code: int, payload: dict, cache_key=None, extra_headers=None) -> None:
        self.response = (status_code, payload)


def build_handler(settings: Settings):
    class Handler(handlers_system.HandlersSystemMixin, _FakeHandler):
        pass

    return Handler(settings)


class AdminFixHandlerTests(unittest.TestCase):
    def test_update_validates_boolean_and_unknown_fix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handler = build_handler(build_settings(Path(tmp)))
            handler._handle_admin_fix_update("missing", {"enabled": "yes"})
            self.assertEqual(handler.response[0], 400)
            handler._handle_admin_fix_update("missing", {"enabled": True})
            self.assertEqual(handler.response[0], 404)

    def test_list_returns_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handler = build_handler(build_settings(Path(tmp)))
            handler._handle_admin_fixes_list()
            status, payload = handler.response
            self.assertEqual(status, 200)
            self.assertEqual({fix["id"] for fix in payload["fixes"]}, {
                admin_fixes.LINDBERGH_INPUT_GUARD_ID,
                admin_fixes.SWITCH2_GAMECUBE_GUARD_ID,
                admin_fixes.CRASH_NOTIFIER_ID,
                admin_fixes.SWITCH_GUI_WORKAROUND_ID,
                admin_fixes.SINDEN_RECOIL_ID,
                admin_fixes.GAMECUBE_ADAPTER_FIX_ID,
            })

    def test_sinden_profiles_can_be_saved_disabled_enabled_and_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handler = build_handler(build_settings(root))
            fix = admin_fixes.SINDEN_RECOIL_ID
            hook = root / "system" / "scripts" / admin_fixes.SINDEN_RECOIL_HOOK_FILENAME
            profile = {"system": "mame", "rom": "custom/area51.zip", "preset": "single"}
            handler._handle_admin_fix_update(fix, {"enabled": False, "recoil_profile": profile})
            self.assertEqual(handler.response[0], 200)
            self.assertEqual(handler.response[1]["fix"]["recoil_profiles"], {"mame/custom/area51.zip": "single"})
            self.assertFalse(hook.exists())

            handler._handle_admin_fix_update(fix, {"enabled": True})
            self.assertEqual(handler.response[0], 200)
            self.assertTrue(handler.response[1]["fix"]["enabled"])
            self.assertTrue(hook.stat().st_mode & 0o100)

            handler._handle_admin_fix_update(fix, {"enabled": True, "recoil_profile": {**profile, "rom": "../other.zip"}})
            self.assertEqual(handler.response[0], 400)
            handler._handle_admin_fix_update(fix, {"enabled": True, "recoil_profile": {**profile, "preset": "unknown"}})
            self.assertEqual(handler.response[0], 400)

            handler._handle_admin_fix_update(fix, {"enabled": False})
            self.assertEqual(handler.response[1]["fix"]["recoil_profiles"], {"mame/custom/area51.zip": "single"})
            self.assertFalse(hook.exists())
            handler._handle_admin_fix_update(fix, {"enabled": False, "recoil_profile": {**profile, "preset": ""}})
            self.assertEqual(handler.response[1]["fix"]["recoil_profiles"], {})


class AdminFixUiContractTests(unittest.TestCase):
    def test_admin_fixes_route_panel_modal_and_switch_selection_are_wired(self) -> None:
        source = Path(__file__).resolve().parents[1].joinpath("app/web/static/js/drone.js").read_text(encoding="utf-8")
        self.assertIn('setHash(\'#admin/fixes\')', source)
        self.assertIn('async function renderAdminFixesPage()', source)
        self.assertIn('function showAdminFixDetails(fixId)', source)
        self.assertIn('async function repairAdminFix(fixId)', source)
        self.assertIn('value="all"', source)
        self.assertIn('class="form-check-input switch-fix-game"', source)


class ArcadeInputGuardTests(unittest.TestCase):
    """Issue #773: arcade sticks and assigned controllers are never detached."""

    def _config(self):
        return {"protected_name_patterns": [], "candidate_name_patterns": []}

    def _arcade(self, usb_id="1-1"):
        return {"usb_id": usb_id, "vendor": "0079", "product": "0006",
                "names": ["DragonRise Zero Delay Encoder"],
                "joysticks": ["js0", "js1", "js2", "js3"]}

    def _hub(self, usb_id="1-2"):
        return {"usb_id": usb_id, "vendor": "1234", "product": "5678",
                "names": ["Generic Hub"],
                "joysticks": ["js4", "js5", "js6", "js7"]}

    def test_arcade_sticks_survive_on_arcade_systems(self) -> None:
        for system in ("cave3rd", "cps1", "cps2", "cps3", "capcom1", "capcom2", "capcom3"):
            selected = lindbergh_input_guard.select_groups_to_detach(
                [self._arcade(), self._hub()], 4, self._config(), system)
            self.assertEqual([group["usb_id"] for group in selected], ["1-2"])

    def test_arcade_only_cabinet_is_left_untouched(self) -> None:
        groups = [dict(self._arcade("1-1"), joysticks=["js0", "js1"]),
                  dict(self._arcade("1-2"), joysticks=["js2", "js3"])]
        self.assertEqual(
            lindbergh_input_guard.select_groups_to_detach(groups, 4, self._config(), "cps2"), [])

    def test_guard_never_detaches_the_last_group(self) -> None:
        solo = dict(self._hub("9-9"), joysticks=[f"js{i}" for i in range(9)])
        self.assertEqual(
            lindbergh_input_guard.select_groups_to_detach([solo], 8, self._config(), "snes"), [])

    def test_assigned_controllers_are_protected(self) -> None:
        import json
        from unittest import mock as _mock
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp) / "runtime.json"
            runtime.write_text(json.dumps({
                "enabled": True, "default": [], "systems": {
                    "cave3rd": {"order": [{"kind": "device", "name": "My Stick"}]}},
                "games": {}}), encoding="utf-8")
            stick = {"usb_id": "1-1", "vendor": "1234", "product": "5678",
                     "names": ["My Stick"], "joysticks": ["js0", "js1", "js2", "js3"]}
            env = {"DRONE_INPUT_GUARD_ASSIGNMENTS_RUNTIME": str(runtime),
                   "DRONE_INPUT_GUARD_ASSIGNMENTS_CONFIG": str(Path(tmp) / "missing.json")}
            with _mock.patch.dict("os.environ", env):
                selected = lindbergh_input_guard.select_groups_to_detach(
                    [stick, self._hub()], 4, self._config(), "cave3rd")
            self.assertEqual([group["usb_id"] for group in selected], ["1-2"])
