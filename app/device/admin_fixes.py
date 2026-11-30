"""Catalog and lifecycle management for opt-in Batocera compatibility fixes."""

import hashlib
import json
import os
import subprocess
import tempfile
from threading import Lock
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

from .fix_assets import sinden_recoil

try:
    from ..common.settings import Settings
except ImportError:  # pragma: no cover - direct script execution fallback
    from common.settings import Settings  # type: ignore


LINDBERGH_INPUT_GUARD_ID = "lindbergh-input-device-guard"
SWITCH_GUI_WORKAROUND_ID = "switch-gui-autoload"
CRASH_NOTIFIER_ID = "game-crash-notifier"
CRASH_NOTIFIER_HOOK_FILENAME = "drone-game-crash-notifier.py"
SWITCH2_GAMECUBE_GUARD_ID = "switch2-gamecube-adapter-guard"
SWITCH2_GAMECUBE_GUARD_HOOK_FILENAME = "drone-switch2-gamecube-guard.py"
GAMECUBE_ADAPTER_FIX_ID = "gamecube-adapter-driver-fix"
GAMECUBE_ADAPTER_SERVICE_NAME = "DRONE_GC_ADAPTER"
SINDEN_RECOIL_ID = "sinden-recoil"
SINDEN_RECOIL_HOOK_FILENAME = "drone-sinden-recoil.py"
HOOK_FILENAME = "drone-lindbergh-input-device-guard.py"
ASSET_ROOT = Path(__file__).resolve().parent / "fix_assets"
ASSET_PATH = ASSET_ROOT / "lindbergh_input_guard.py"
CRASH_NOTIFIER_ASSET = ASSET_ROOT / "game_crash_notifier.py"
SWITCH2_GAMECUBE_GUARD_ASSET = ASSET_ROOT / "switch2_gamecube_guard.py"
SINDEN_RECOIL_ASSET = ASSET_ROOT / "sinden_recoil.py"
GAMECUBE_ADAPTER_FIX_ASSET = ASSET_ROOT / "gamecube_adapter_fix.py"
_SINDEN_CONFIG_LOCK = Lock()
SWITCH_LAUNCHER_ASSET = ASSET_ROOT / "switch_gui_launcher.py"
SWITCH_WRAPPER_ASSET = ASSET_ROOT / "switch_gui_autoload.sh"
SWITCH_GENERATOR_MARKER_START = "# >>> drone switch-gui-autoload fix"
SWITCH_GENERATOR_MARKER_END = "# <<< drone switch-gui-autoload fix"
SWITCH_EMULATOR_CONDITION = "if emulator in ('eden', 'eden-legacy', 'eden-pgo', 'citron', 'citron-legacy'):"

FIX_CATALOG = (
    {
        "id": SINDEN_RECOIL_ID,
        "name": "Sinden recoil per game",
        "summary": "Choose a recoil preset for individual games and return to Batocera’s settings when the game closes.",
        "applies_to": "Sinden recoil light guns on Batocera v43.1 and v44",
        "details": [
            "Assign a preset below. Games without a preset inherit the current Batocera recoil setting.",
            "The launch hook applies recoil to the Sinden drivers while keeping their virtual input devices active. A watchdog restores the saved recoil after an unexpected launcher exit.",
        ],
        "changes": [
            f"Installs /userdata/system/scripts/{SINDEN_RECOIL_HOOK_FILENAME}",
            "Stores presets in /userdata/system/sinden-recoil/config.json",
            "Writes activity to /userdata/system/logs/sinden-recoil.log",
        ],
        "caution": "This controls physical recoil. A configured launch can pause briefly while the Sinden driver restarts.",
    },
    {
        "id": LINDBERGH_INPUT_GUARD_ID,
        "name": "Input-device guard (all systems)",
        "summary": "Checks the controller count at every game start and, for Lindbergh, pauses spare adapters so LinuxLoader does not crash when too many controllers are connected.",
        "applies_to": "Checks all systems; pauses adapters only for Sega Lindbergh (LinuxLoader)",
        "details": [
            "RetroArch, LinuxLoader and other emulators initialize joystick support before a game starts. On affected Batocera builds, that initialization can abort (\"stack smashing detected\") when more than eight joystick devices are connected.",
            "At every gameStart event, this guard counts /sys/class/input/js*, leaving out light guns (SDL does not list them as joysticks). If the total exceeds eight on a system in detach_systems (Lindbergh by default), it first stops the Wii U GameCube adapter daemon and unbinds the adapter (its four virtual pads have no USB parent), unless the game is a GameCube, Wii, Wii U or Switch title or the Switch 2 guard manages it. If still over, it temporarily unbinds multi-port USB controller adapters and protects light guns. Controllers assigned for that system in Admin -> Integrations -> Controller Assignments are never detached, and arcade sticks stay attached on arcade systems. Single controllers are never selected automatically.",
            "Other systems are only logged. Batocera assigns each player's joystick index before gameStart hooks run, so removing a device then would renumber every later controller and leave emulators such as RetroArch and MAME listening to the wrong devices (arcade sticks stop responding).",
            "At gameStop it binds the adapters again and restarts the GameCube adapter daemon. A detached watchdog also restores it if emulatorlauncher exits without delivering gameStop, and stale state is repaired at the next launch. A reboot restores USB binding naturally as an additional safety net.",
        ],
        "changes": [
            f"Installs /userdata/system/scripts/{HOOK_FILENAME}",
            "Stores configuration in /userdata/system/input-device-guard/config.json",
            "Writes activity to /userdata/system/logs/input-device-guard.log",
            "Does not modify Batocera's read-only system image or emulator files",
        ],
        "caution": "Only for Lindbergh games with more than eight joysticks connected: a selected adapter (usually the GameCube adapter) is unavailable while the game runs and is restored when it exits.",
    },
    {
        "id": SWITCH2_GAMECUBE_GUARD_ID,
        "name": "Switch 2 GameCube adapter guard",
        "summary": "Takes a Wii U GameCube adapter offline while a Switch 2 game runs, so the emulator does not crash at startup.",
        "applies_to": "Nintendo Switch 2 (eglantine, orchid and lichii through RGS)",
        "details": [
            "The Switch 2 emulators can abort with \"stack smashing detected\" while setting up controllers when a Wii U GameCube adapter is connected, returning to EmulationStation a few seconds after launch. Unplugging the adapter avoids it.",
            "Batocera drives the adapter with the wii-u-gc-adapter daemon, which presents its four ports as virtual joysticks. At a Switch 2 gameStart this hook stops that daemon, which removes those joysticks, and unbinds the adapter's USB device so the emulator cannot open it directly either. That is the same as unplugging it. Other controllers and light guns are not touched.",
            "At gameStop it binds the adapter again and restarts the daemon with the command line it had, unless udev has already started it. A detached watchdog also restores it if emulatorlauncher exits without delivering gameStop, stale state is repaired at the next launch, and a reboot restores everything as an additional safety net.",
        ],
        "changes": [
            f"Installs /userdata/system/scripts/{SWITCH2_GAMECUBE_GUARD_HOOK_FILENAME}",
            "Stores configuration in /userdata/system/switch2-gamecube-guard/config.json",
            "Writes activity to /userdata/system/logs/switch2-gamecube-guard.log",
            "Does not modify Batocera's read-only system image or emulator files",
        ],
        "caution": "GameCube controllers on the adapter cannot be used in Switch 2 games. They come back when the game exits.",
    },
    {
        "id": GAMECUBE_ADAPTER_FIX_ID,
        "name": "GameCube adapter driver fix",
        "summary": "Restarts the Wii U GameCube adapter driver when it gets stuck at boot or plug-in, so the controllers show up.",
        "applies_to": "Wii U / GameCube controller adapters (057e:0337), all systems",
        "details": [
            "Batocera starts its wii-u-gc-adapter driver from a udev rule that fires about six times for one plug-in, and each run stops the previous driver and starts another. The last one can open the adapter while another instance is still holding it, fail part-way and then sit idle: the adapter shows up in lsusb, but no \"Wii U GameCube Adapter Port\" controllers appear, and unplugging it or rebooting can hit the same race again.",
            "This fix runs a small Batocera service that waits a few seconds after the adapter appears, until the plug-in burst is over, then checks that exactly one driver is running and that it is reading the adapter. If not, it stops every driver instance and starts exactly one. It tries up to three times per plug-in, then shows an EmulationStation message asking you to replug the adapter.",
            "It leaves the adapter alone while the Switch 2 GameCube adapter guard has taken it offline for a game, never changes USB binding, and does nothing on a machine without an adapter.",
        ],
        "changes": [
            f"Installs the Batocera service /userdata/system/services/{GAMECUBE_ADAPTER_SERVICE_NAME} and adds it to system.services in batocera.conf",
            "Stores configuration in /userdata/system/gamecube-adapter-fix/config.json",
            "Writes activity to /userdata/system/logs/gamecube-adapter-fix.log",
            "Does not modify Batocera's udev rule, read-only system image or emulator files",
        ],
        "caution": "Controllers on the adapter disconnect for about a second when the driver is restarted. A repair only happens when the driver is not working anyway.",
    },
    {
        "id": CRASH_NOTIFIER_ID,
        "name": "Game crash notifier",
        "summary": "Shows an EmulationStation message when a game crashes on startup instead of silently returning to the menu.",
        "applies_to": "All systems and emulators",
        "details": [
            "At every gameStart this hook starts a small detached watcher tied to the emulatorlauncher process. When the launcher exits, the watcher reads only the part of es_launch_stderr.log written during that session and looks for crash text such as a stack-smashing abort, segmentation fault, core dump, illegal instruction, a launcher traceback, or a game file that could not be loaded.",
            "A short session alone is never treated as a crash. It only counts when the kernel log also shows a fault, such as a segfault or out-of-memory kill, during the same window, so quitting a game right away does not raise an alert.",
            "When a crash is detected, the watcher waits for EmulationStation to answer on its loopback API and posts a toast naming the game, the system and the likely cause. If many controllers are connected and the failure looks like memory corruption, the message suggests unplugging a USB adapter.",
        ],
        "changes": [
            f"Installs /userdata/system/scripts/{CRASH_NOTIFIER_HOOK_FILENAME}",
            "Stores configuration in /userdata/system/game-crash-notifier/config.json",
            "Writes activity to /userdata/system/logs/game-crash-notifier.log",
            "Only reads Batocera's launch log and kernel log; does not modify emulators or Batocera's system image",
        ],
        "caution": "Detection relies on the wording of emulator error output, so an unusual or silent crash may not be reported. The toast is brief and only appears if EmulationStation is back on screen.",
    },
    {
        "id": SWITCH_GUI_WORKAROUND_ID,
        "name": "Switch GUI-autoload workaround",
        "summary": "Loads selected or all Switch games through Eden/Citron's GUI after content indexing has settled.",
        "applies_to": "Nintendo Switch (Eden and Citron through RGS)",
        "details": [
            "Affected Eden and Citron builds can start a game from RGS command-line autoboot before their asynchronous game-list scan has finished rebuilding the update and DLC content provider. The result can be a permanent Launching screen, the wrong game version, missing DLC, or stalled gameplay.",
            "For games selected below, the managed RGS generator route starts the emulator without -g, waits for its GUI and game-list scan, then uses File > Load File to load the requested ROM. Games outside the selected scope keep the original -f -g command unchanged.",
            "The launcher hides most of the delay behind a temporary black cover, preserves EmulationStation's exit behavior, and falls back to normal command-line autoboot if GUI loading cannot be confirmed. The selection is read at every launch, so UI changes take effect immediately.",
        ],
        "changes": [
            "Installs a Drone-managed launcher and GUI automation wrapper beside the RGS Switch generator",
            "Adds a marked, reversible dispatch block to yuzuMainlineGenerator.py",
            "Stores all-games or selected-games scope in /userdata/system/switch-gui-workaround/config.json",
            "Keeps a pristine generator backup before the first managed patch",
        ],
        "caution": "GUI-autoload is slower than normal autoboot and depends on xdotool/wmctrl plus Eden/Citron's current keyboard shortcuts. Use it only for games that need it unless the whole library is affected.",
        "configurable": True,
    },
)


def _paths(settings: Settings) -> Dict[str, Path]:
    system_root = settings.userdata_root / "system"
    return {
        "hook": system_root / "scripts" / HOOK_FILENAME,
        "config": system_root / "input-device-guard" / "config.json",
        "log": system_root / "logs" / "input-device-guard.log",
        "crash_hook": system_root / "scripts" / CRASH_NOTIFIER_HOOK_FILENAME,
        "crash_config": system_root / "game-crash-notifier" / "config.json",
        "crash_log": system_root / "logs" / "game-crash-notifier.log",
        "gc_hook": system_root / "scripts" / SWITCH2_GAMECUBE_GUARD_HOOK_FILENAME,
        "gc_config": system_root / "switch2-gamecube-guard" / "config.json",
        "gc_log": system_root / "logs" / "switch2-gamecube-guard.log",
        "gcfix_service": system_root / "services" / GAMECUBE_ADAPTER_SERVICE_NAME,
        "gcfix_config": system_root / "gamecube-adapter-fix" / "config.json",
        "gcfix_log": system_root / "logs" / "gamecube-adapter-fix.log",
        "batocera_conf": system_root / "batocera.conf",
        "sinden_hook": system_root / "scripts" / SINDEN_RECOIL_HOOK_FILENAME,
        "sinden_config": system_root / "sinden-recoil" / "config.json",
        "sinden_log": system_root / "logs" / "sinden-recoil.log",
        "switch_config": system_root / "switch-gui-workaround" / "config.json",
        "switch_backup": system_root / "backups" / "hotfixes" / "drone-switch-gui-workaround",
        "switch_generator": system_root / "rgs" / "generators" / "yuzu" / "yuzuMainlineGenerator.py",
        "switch_launcher": system_root / "rgs" / "generators" / "yuzu" / "drone-switch-gui-launcher.py",
        "switch_wrapper": system_root / "rgs" / "generators" / "yuzu" / "drone-switch-gui-autoload.sh",
    }


def _sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _atomic_write(path: Path, content: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _fix_status(settings: Settings, metadata: Dict[str, Any]) -> Dict[str, Any]:
    paths = _paths(settings)
    if metadata["id"] == SWITCH_GUI_WORKAROUND_ID:
        return _switch_fix_status(settings, metadata)
    hook_key, asset, log_key = "hook", ASSET_PATH, "log"
    if metadata["id"] == CRASH_NOTIFIER_ID:
        hook_key, asset, log_key = "crash_hook", CRASH_NOTIFIER_ASSET, "crash_log"
    elif metadata["id"] == SWITCH2_GAMECUBE_GUARD_ID:
        hook_key, asset, log_key = "gc_hook", SWITCH2_GAMECUBE_GUARD_ASSET, "gc_log"
    elif metadata["id"] == SINDEN_RECOIL_ID:
        hook_key, asset, log_key = "sinden_hook", SINDEN_RECOIL_ASSET, "sinden_log"
    elif metadata["id"] == GAMECUBE_ADAPTER_FIX_ID:
        hook_key, asset, log_key = "gcfix_service", GAMECUBE_ADAPTER_FIX_ASSET, "gcfix_log"
    installed = paths[hook_key].is_file()
    managed = installed and _sha256(paths[hook_key]) == _sha256(asset)
    if metadata["id"] == GAMECUBE_ADAPTER_FIX_ID:
        # A service that Batocera will not start at boot is not really enabled.
        managed = managed and GAMECUBE_ADAPTER_SERVICE_NAME in _enabled_batocera_services(paths["batocera_conf"])
    payload = dict(metadata)
    payload.update(
        {
            "enabled": installed,
            "managed": managed,
            "status": "enabled" if managed else ("modified" if installed else "disabled"),
            "installed_path": str(paths[hook_key]),
            "log_path": str(paths[log_key]),
        }
    )
    if metadata["id"] == SINDEN_RECOIL_ID:
        try:
            config = _read_sinden_config(paths["sinden_config"])
        except (OSError, ValueError):
            config = {}
        enabled = installed and config.get("enabled") is True
        payload.update(
            enabled=enabled, managed=managed,
            status="enabled" if enabled and managed else ("modified" if installed else "disabled"),
            recoil_profiles=config.get("profiles", {}),
            recoil_presets=[{"id": key, "name": preset[0]} for key, preset in sinden_recoil.PRESETS.items()],
        )
    return payload


def _read_sinden_config(path: Path) -> Dict[str, Any]:
    data = sinden_recoil.read_json(path, {})
    if not isinstance(data, dict) or not isinstance(data.get("profiles", {}), dict):
        raise ValueError("Invalid Sinden recoil configuration")
    return data


def _configure_sinden_recoil(settings: Settings, enabled: bool, profile: Optional[Dict[str, Any]]) -> None:
    paths = _paths(settings)
    config_path, hook = paths["sinden_config"], paths["sinden_hook"]
    with _SINDEN_CONFIG_LOCK:
        config = _read_sinden_config(config_path)
        profiles = config.get("profiles", {})
        if profile is not None:
            if not isinstance(profile, dict):
                raise ValueError("recoil_profile must contain system, rom and preset")
            key = sinden_recoil.game_key(profile.get("system"), profile.get("rom"))
            preset = profile.get("preset")
            if preset == "":
                profiles.pop(key, None)
            elif not isinstance(preset, str) or preset not in sinden_recoil.PRESETS:
                raise ValueError("Unknown Sinden recoil preset")
            else:
                profiles[key] = preset
        if enabled and (not hook.is_file() or _sha256(hook) != _sha256(SINDEN_RECOIL_ASSET)):
            _atomic_write(hook, SINDEN_RECOIL_ASSET.read_bytes(), 0o755)
        data = {"enabled": enabled, "roms_root": str(settings.roms_root), "profiles": profiles}
        _atomic_write(config_path, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode(), 0o644)
        if not enabled and hook.is_file():
            if settings.userdata_root.resolve() == Path("/userdata"):
                try:
                    subprocess.run([str(hook), "restore"], timeout=60, check=True)
                except subprocess.SubprocessError as error:
                    raise OSError("Sinden recoil restoration is pending. The recovery hook is still installed.") from error
            hook.unlink(missing_ok=True)


def _read_switch_config(settings: Settings) -> Dict[str, Any]:
    path = _paths(settings)["switch_config"]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    scope = str(raw.get("scope") or "selected")
    if scope not in {"all", "selected"}:
        scope = "selected"
    selected = raw.get("selected_games")
    return {
        "enabled": bool(raw.get("enabled", False)),
        "scope": scope,
        "selected_games": [str(value) for value in selected] if isinstance(selected, list) else [],
    }


def _switch_game_name_map(settings: Settings) -> Dict[str, str]:
    switch_root = settings.roms_root / "switch"
    names: Dict[str, str] = {}
    gamelist = switch_root / "gamelist.xml"
    try:
        root = ET.parse(gamelist).getroot()
        for game in root.findall("game"):
            raw_path = (game.findtext("path") or "").strip().replace("\\", "/")
            if raw_path.startswith("./"):
                raw_path = raw_path[2:]
            name = (game.findtext("name") or "").strip()
            if raw_path and name:
                names[raw_path] = name
    except (OSError, ET.ParseError):
        pass
    return names


def list_switch_games(settings: Settings) -> List[Dict[str, str]]:
    switch_root = settings.roms_root / "switch"
    names = _switch_game_name_map(settings)
    extensions = {".xci", ".nsp", ".nca", ".nro"}
    games_by_path: Dict[str, Dict[str, str]] = {}
    if switch_root.is_dir():
        # Start with EmulationStation's own library so displayed names match
        # what the player sees. Reject traversal and hidden maintenance trees
        # such as .updates even if a stale gamelist entry mentions one.
        for relative, name in names.items():
            relative_path = Path(relative)
            if relative_path.is_absolute() or ".." in relative_path.parts or any(part.startswith(".") for part in relative_path.parts):
                continue
            candidate = switch_root / relative_path
            if candidate.exists() and candidate.suffix.lower() in extensions:
                games_by_path[relative_path.as_posix()] = {
                    "id": relative_path.as_posix(),
                    "path": relative_path.as_posix(),
                    "name": name,
                }
        # Include newly copied games that ES has not written to gamelist.xml
        # yet, but never expose hidden update/DLC stores as launchable games.
        for path in sorted(switch_root.rglob("*"), key=lambda candidate: str(candidate).lower()):
            if not path.is_file() or path.suffix.lower() not in extensions:
                continue
            relative = path.relative_to(switch_root).as_posix()
            if any(part.startswith(".") for part in Path(relative).parts):
                continue
            games_by_path.setdefault(relative, {"id": relative, "path": relative, "name": names.get(relative) or path.stem})
    return sorted(games_by_path.values(), key=lambda game: (game["name"].casefold(), game["path"].casefold()))


def _generator_has_marker(path: Path, marker: str) -> bool:
    try:
        return marker in path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _switch_fix_status(settings: Settings, metadata: Dict[str, Any]) -> Dict[str, Any]:
    paths = _paths(settings)
    config = _read_switch_config(settings)
    patched = _generator_has_marker(paths["switch_generator"], SWITCH_GENERATOR_MARKER_START)
    dispatch_current = _generator_has_marker(paths["switch_generator"], SWITCH_EMULATOR_CONDITION)
    legacy_patched = _generator_has_marker(paths["switch_generator"], "# >>> gui-autoload hotfix")
    games = list_switch_games(settings)
    if legacy_patched and not config["selected_games"]:
        config["scope"] = "selected"
        config["selected_games"] = [game["id"] for game in games if "01006A800016E000" in game["id"].upper()]
    assets_current = (
        _sha256(paths["switch_launcher"]) == _sha256(SWITCH_LAUNCHER_ASSET)
        and _sha256(paths["switch_wrapper"]) == _sha256(SWITCH_WRAPPER_ASSET)
        and dispatch_current
    )
    enabled = bool((config["enabled"] and patched) or legacy_patched)
    payload = dict(metadata)
    payload.update(
        {
            "enabled": enabled,
            "managed": enabled and patched and assets_current,
            "status": "enabled" if enabled and patched and assets_current else ("modified" if patched or legacy_patched else "disabled"),
            "scope": config["scope"],
            "selected_games": config["selected_games"],
            "games": games,
            "legacy_detected": legacy_patched,
            "installed_path": str(paths["switch_generator"]),
            "log_path": str(settings.userdata_root / "system" / "configs" / "yuzu" / "log"),
        }
    )
    return payload


def list_fixes(settings: Settings) -> List[Dict[str, Any]]:
    return [_fix_status(settings, fix) for fix in FIX_CATALOG]


def get_fix(settings: Settings, fix_id: str) -> Dict[str, Any]:
    for fix in FIX_CATALOG:
        if fix["id"] == fix_id:
            return _fix_status(settings, fix)
    raise KeyError(fix_id)


def _enable_lindbergh_input_guard(settings: Settings) -> None:
    paths = _paths(settings)
    source = ASSET_PATH.read_bytes()
    config = {
        "max_joysticks": 8,
        "protected_name_patterns": ["sinden", "light[ -]?gun"],
        "candidate_name_patterns": ["gamecube", "wup-028", "mayflash", "nintendo.*adapter"],
        "detach_systems": ["lindbergh"],
    }
    _atomic_write(paths["config"], (json.dumps(config, indent=2, sort_keys=True) + "\n").encode("utf-8"), 0o644)
    _atomic_write(paths["hook"], source, 0o755)


def _enable_crash_notifier(settings: Settings) -> None:
    paths = _paths(settings)
    config = {"short_session_seconds": 15, "joystick_hint_threshold": 8}
    _atomic_write(paths["crash_config"], (json.dumps(config, indent=2, sort_keys=True) + "\n").encode("utf-8"), 0o644)
    _atomic_write(paths["crash_hook"], CRASH_NOTIFIER_ASSET.read_bytes(), 0o755)


def _disable_crash_notifier(settings: Settings) -> None:
    # A running watcher finishes harmlessly: it only reads logs and posts a toast.
    try:
        _paths(settings)["crash_hook"].unlink()
    except FileNotFoundError:
        pass


def _enable_switch2_gamecube_guard(settings: Settings) -> None:
    paths = _paths(settings)
    config = {
        "systems": ["switch2"],
        "usb_ids": ["057e:0337"],
        "daemon_names": ["wii-u-gc-adapter", "wii-u-gc-adapter-daemon"],
    }
    _atomic_write(paths["gc_config"], (json.dumps(config, indent=2, sort_keys=True) + "\n").encode("utf-8"), 0o644)
    _atomic_write(paths["gc_hook"], SWITCH2_GAMECUBE_GUARD_ASSET.read_bytes(), 0o755)


def _disable_switch2_gamecube_guard(settings: Settings) -> None:
    _restore_and_remove_hook(settings, _paths(settings)["gc_hook"])


def _enabled_batocera_services(conf: Path) -> List[str]:
    try:
        lines = conf.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    services: List[str] = []
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() == "system.services":
            services = value.split()  # the last assignment wins, as in batocera-settings-get
    return services


def _on_real_batocera(settings: Settings) -> bool:
    # Tests and desktop development roots must never touch host services.
    return settings.userdata_root.resolve() == Path("/userdata")


def _batocera_services(action: str) -> None:
    try:
        result = subprocess.run(
            ["batocera-services", action, GAMECUBE_ADAPTER_SERVICE_NAME],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except subprocess.SubprocessError as error:
        raise OSError(f"batocera-services {action} {GAMECUBE_ADAPTER_SERVICE_NAME} did not finish: {error}") from error
    if result.returncode != 0:
        raise OSError(f"batocera-services {action} {GAMECUBE_ADAPTER_SERVICE_NAME} failed: {(result.stderr or result.stdout).strip()}")


def _enable_gamecube_adapter_fix(settings: Settings) -> None:
    paths = _paths(settings)
    config = {
        "usb_ids": ["057e:0337"],
        "daemon_path": "/usr/bin/wii-u-gc-adapter",
        "wrapper_names": ["wii-u-gc-adapter-daemon"],
        "interval_seconds": 2.0,
        "settle_seconds": 5.0,
        "max_repairs": 3,
    }
    _atomic_write(paths["gcfix_config"], (json.dumps(config, indent=2, sort_keys=True) + "\n").encode("utf-8"), 0o644)
    _atomic_write(paths["gcfix_service"], GAMECUBE_ADAPTER_FIX_ASSET.read_bytes(), 0o755)
    if _on_real_batocera(settings):
        _batocera_services("enable")
        # Restart so an updated watcher replaces a running older one.
        _batocera_services("restart")


def _disable_gamecube_adapter_fix(settings: Settings) -> None:
    service = _paths(settings)["gcfix_service"]
    if _on_real_batocera(settings):
        if service.is_file():
            try:
                subprocess.run([str(service), "stop"], timeout=15, check=False)
            except (OSError, subprocess.SubprocessError):
                pass
        _batocera_services("disable")
    # The adapter driver itself is left running: it is Batocera's, not ours.
    try:
        service.unlink()
    except FileNotFoundError:
        pass


def _disable_lindbergh_input_guard(settings: Settings) -> None:
    _restore_and_remove_hook(settings, _paths(settings)["hook"])


def _restore_and_remove_hook(settings: Settings, hook: Path) -> None:
    # Only execute the recovery action on the real Batocera userdata tree;
    # tests and desktop development roots must never manipulate host USB.
    if hook.is_file() and settings.userdata_root.resolve() == Path("/userdata"):
        try:
            subprocess.run([str(hook), "restore"], timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        hook.unlink()
    except FileNotFoundError:
        pass


def _remove_marked_block(source: str, start_marker: str, end_marker: str) -> str:
    start = source.find(start_marker)
    if start < 0:
        return source
    line_start = source.rfind("\n", 0, start) + 1
    end = source.find(end_marker, start)
    if end < 0:
        raise OSError("managed Switch fix marker is incomplete; generator was not changed")
    line_end = source.find("\n", end)
    return source[:line_start] + source[(len(source) if line_end < 0 else line_end + 1) :]


def _remove_legacy_smash_block(source: str) -> str:
    legacy_start = source.find("# >>> gui-autoload hotfix")
    if legacy_start < 0:
        return source
    line_start = source.rfind("\n", 0, legacy_start) + 1
    legacy_end = source.find("# <<< gui-autoload hotfix", legacy_start)
    if legacy_end < 0:
        raise OSError("legacy Smash GUI-autoload marker is incomplete; generator was not changed")
    line_end = source.find("\n", legacy_end)
    return source[:line_start] + source[(len(source) if line_end < 0 else line_end + 1) :]


def _write_validated_generator(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".py", dir=str(path.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(source)
            handle.flush()
            os.fsync(handle.fileno())
        compile(source, str(path), "exec")
        if path.exists():
            os.chmod(temporary, path.stat().st_mode & 0o777)
        else:
            os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _patch_switch_generator(settings: Settings) -> None:
    paths = _paths(settings)
    generator = paths["switch_generator"]
    try:
        original = generator.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise OSError(f"RGS Switch generator was not found at {generator}") from error
    source = _remove_marked_block(original, SWITCH_GENERATOR_MARKER_START, SWITCH_GENERATOR_MARKER_END)
    source = _remove_legacy_smash_block(source)
    import re

    pattern = re.compile(
        r'^(?P<indent>[ \t]*)commandArray = \["\./"\+emulator\+"\.AppImage", "-f",\s+"-g", rom \][ \t]*$',
        re.MULTILINE,
    )
    matches = list(pattern.finditer(source))
    if len(matches) != 1:
        raise OSError("RGS Switch generator layout is not recognized; no files were changed")
    match = matches[0]
    indent = match.group("indent")
    block = (
        "\n"
        + indent
        + SWITCH_GENERATOR_MARKER_START
        + ": scope is read dynamically by the managed launcher\n"
        + indent
        + SWITCH_EMULATOR_CONDITION
        + "\n"
        + indent
        + "    commandArray = [\"python3\", \"/userdata/system/rgs/generators/yuzu/drone-switch-gui-launcher.py\", emulator, str(rom)]\n"
        + indent
        + SWITCH_GENERATOR_MARKER_END
    )
    patched = source[: match.end()] + block + source[match.end() :]

    backup_dir = paths["switch_backup"]
    backup_dir.mkdir(parents=True, exist_ok=True)
    # `source` has both Drone's marker and the legacy Smash-only marker
    # removed, making this a genuinely pristine rollback copy even during a
    # migration from the older bundle.
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]
    backup = backup_dir / f"pristine-{digest}.py"
    if not backup.exists():
        _atomic_write(backup, source.encode("utf-8"), generator.stat().st_mode & 0o777)
    _write_validated_generator(generator, patched)


def _unpatch_switch_generator(settings: Settings) -> None:
    generator = _paths(settings)["switch_generator"]
    if not generator.is_file():
        return
    original = generator.read_text(encoding="utf-8")
    updated = _remove_marked_block(original, SWITCH_GENERATOR_MARKER_START, SWITCH_GENERATOR_MARKER_END)
    updated = _remove_legacy_smash_block(updated)
    if updated != original:
        _write_validated_generator(generator, updated)


def _save_switch_config(settings: Settings, *, enabled: bool, scope: str, selected_games: List[str]) -> None:
    games = list_switch_games(settings)
    allowed = {game["id"] for game in games}
    selected = sorted({str(value) for value in selected_games if str(value) in allowed})
    names = {game["id"]: game["name"] for game in games}
    payload = {
        "enabled": bool(enabled),
        "scope": scope,
        "selected_games": selected,
        "game_names": names,
    }
    _atomic_write(
        _paths(settings)["switch_config"],
        (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        0o644,
    )


def _enable_switch_gui_workaround(settings: Settings, scope: str, selected_games: List[str]) -> None:
    paths = _paths(settings)
    current = _read_switch_config(settings)
    marker_complete = (
        _generator_has_marker(paths["switch_generator"], SWITCH_GENERATOR_MARKER_START)
        and _generator_has_marker(paths["switch_generator"], SWITCH_GENERATOR_MARKER_END)
    )
    dispatch_current = _generator_has_marker(paths["switch_generator"], SWITCH_EMULATOR_CONDITION)
    # Assets land first and config remains disabled until the generator has
    # compiled successfully, so a partial failure cannot redirect launches.
    _atomic_write(paths["switch_launcher"], SWITCH_LAUNCHER_ASSET.read_bytes(), 0o755)
    _atomic_write(paths["switch_wrapper"], SWITCH_WRAPPER_ASSET.read_bytes(), 0o755)
    _save_switch_config(settings, enabled=False, scope=scope, selected_games=selected_games)
    # Selection-only changes are config writes. Re-patch only on first enable,
    # migration, repair, or re-enable after a clean disable.
    if not (current["enabled"] and marker_complete and dispatch_current):
        _patch_switch_generator(settings)
    _save_switch_config(settings, enabled=True, scope=scope, selected_games=selected_games)


def _disable_switch_gui_workaround(settings: Settings, scope: str, selected_games: List[str]) -> None:
    # Disable dispatch before editing the generator. If generator validation
    # fails, launches still fall through to ordinary -f -g behavior.
    _save_switch_config(
        settings,
        enabled=False,
        scope=scope,
        selected_games=selected_games,
    )
    _unpatch_switch_generator(settings)


def set_fix_enabled(
    settings: Settings,
    fix_id: str,
    enabled: bool,
    *,
    scope: str = "selected",
    selected_games: Optional[List[str]] = None,
    recoil_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    selected_games = selected_games if isinstance(selected_games, list) else []
    if scope not in {"all", "selected"}:
        raise ValueError("scope must be 'all' or 'selected'")
    if fix_id == LINDBERGH_INPUT_GUARD_ID:
        if enabled:
            _enable_lindbergh_input_guard(settings)
        else:
            _disable_lindbergh_input_guard(settings)
    elif fix_id == CRASH_NOTIFIER_ID:
        if enabled:
            _enable_crash_notifier(settings)
        else:
            _disable_crash_notifier(settings)
    elif fix_id == SWITCH2_GAMECUBE_GUARD_ID:
        if enabled:
            _enable_switch2_gamecube_guard(settings)
        else:
            _disable_switch2_gamecube_guard(settings)
    elif fix_id == GAMECUBE_ADAPTER_FIX_ID:
        if enabled:
            _enable_gamecube_adapter_fix(settings)
        else:
            _disable_gamecube_adapter_fix(settings)
    elif fix_id == SINDEN_RECOIL_ID:
        _configure_sinden_recoil(settings, enabled, recoil_profile)
    elif fix_id == SWITCH_GUI_WORKAROUND_ID:
        if enabled:
            _enable_switch_gui_workaround(settings, scope, selected_games)
        else:
            _disable_switch_gui_workaround(settings, scope, selected_games)
    else:
        raise KeyError(fix_id)
    return get_fix(settings, fix_id)
