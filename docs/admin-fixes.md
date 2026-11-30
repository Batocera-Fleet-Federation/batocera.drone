# Admin Fixes

The web Admin panel contains a **Fixes** page for opt-in compatibility workarounds that do not belong in Batocera's read-only system image. Each fix has a live status card, an enable/disable switch, a short summary, and a title button that opens the complete technical explanation and rollback impact.

## Input-device guard (all systems)

LinuxLoader and the SDL3 build on affected Batocera releases can crash during joystick initialization when a cabinet exposes more joystick-class devices than LinuxLoader's eight-controller model expects. The guard is installed as the supported Batocera game hook:

`/userdata/system/scripts/drone-lindbergh-input-device-guard.py`

It checks every system by default (`systems: ["*"]` in `/userdata/system/input-device-guard/config.json`). The count is `/sys/class/input/js*` minus nodes whose names match `protected_name_patterns` (light guns), because SDL, which the emulators use, does not list light guns as joysticks either. Devices are removed only for systems in `detach_systems` (default `["lindbergh"]`); on any other system an over-limit count is just logged. Batocera's `emulatorlauncher` assigns each player's joystick index before it runs `gameStart` hooks, so removing a device there would renumber every later controller, and emulators that address controllers by index (RetroArch, MAME, ...) would then listen to the wrong or missing devices, for example leaving arcade sticks dead. When the count exceeds `max_joysticks` (eight) on a `detach_systems` launch, it first stops the Wii U GameCube adapter daemon and unbinds the adapter, because its four virtual pads have no USB parent; this step is skipped for `adapter_exempt_systems` (`gamecube`, `wii`, `wiiu`, `switch`, `mame`) and for systems the Switch 2 guard manages. When even pausing the adapter plus detaching every detachable group cannot reach the limit, the guard leaves every device untouched instead of paying the cost of acting with zero benefit. If the count is still over, it groups entries by physical USB parent, protects light guns, every controller assigned for that system in Admin -> Integrations -> Controller Assignments, and arcade sticks on arcade systems (cave3rd, CPS 1/2/3 and the other arcade boards), ignores every single-controller device, never detaches the last remaining controller group, and temporarily unbinds a suitable multi-port adapter. `gameStop` binds the adapters again and restarts the adapter daemon. A detached watchdog handles abnormal `emulatorlauncher` exits, the next launch repairs stale state, and rebooting also restores normal USB binding. Nothing happens at or under the limit.

Configuration and the rotating activity log are stored under `/userdata/system/input-device-guard` and `/userdata/system/logs/input-device-guard.log`. Disabling the fix restores any active adapter before removing the Drone-owned hook.

## Sinden recoil per game

Open **Admin → Fixes → Sinden recoil per game**. Type a title or ROM filename to search the local light-gun library. Games already in the list are left out of the results. Pick a result to add it to the list, then use the dropdown on its row to save **Single Shot**, **Machine Gun**, **Gun (Delayed Repeat)**, their quiet variants where available, or **No Recoil**. Use the trash button to remove a preset and return the game to Batocera’s recoil setting. Enable the fix to apply the presets. The preset controls the recoil solenoid on compatible Sinden guns. In-game autofire comes from the game or emulator.

On Batocera v43.1 and v44 the hook matches the launching system and the original ROM path. It changes only recoil values in each running Sinden driver's temporary configuration and restarts the driver with the same virtual input device. A gun connected after the game starts uses Batocera's settings until the next launch. The hook restores the prior recoil values on game exit. A detached watchdog also restores them if the launcher dies, and the next launch retries any pending restoration. Rebooting runs Batocera's normal Sinden initialization.

Presets are stored in `/userdata/system/sinden-recoil/config.json`. The hook is `/userdata/system/scripts/drone-sinden-recoil.py` and writes to `/userdata/system/logs/sinden-recoil.log`. Disabling the fix restores active settings before removing the hook and retains saved presets.

## Switch 2 GameCube adapter guard

The Switch 2 emulators (eglantine, orchid and lichii through RGS) can abort with `stack smashing detected` while setting up controllers when a Wii U GameCube adapter (`057e:0337`) is connected. The launch returns to EmulationStation a few seconds later, and unplugging the adapter avoids it. The Lindbergh guard cannot help here: Batocera drives the adapter with the userspace `wii-u-gc-adapter` daemon, whose four ports are virtual (uinput) joysticks with no USB parent to group by. The guard is installed as:

`/userdata/system/scripts/drone-switch2-gamecube-guard.py`

It acts only on `switch2` launches (the `systems` list in its config). At `gameStart` it records the running adapter daemon's command line and the adapter's USB id, stops the daemon (SIGTERM, then SIGKILL after three seconds), which removes its virtual joysticks, and unbinds the adapter from the `usb` driver so the emulator's own libusb GameCube driver cannot open it either. Other controllers and light guns are never touched, and a host without an adapter is left alone. At `gameStop` it binds the adapter again and waits a few seconds for udev to start the daemon. If udev has not started it, the guard starts the recorded command itself. When a wrapper and the daemon it runs both match, only the outermost one is restarted. Like the Lindbergh guard, a detached watchdog handles abnormal `emulatorlauncher` exits, the next launch repairs stale state, and a reboot restores everything.

Configuration is `/userdata/system/switch2-gamecube-guard/config.json` (`systems`, `usb_ids`, `daemon_names`) and activity is logged to `/userdata/system/logs/switch2-gamecube-guard.log`, including the joystick count before and after. Disabling the fix restores an active adapter and daemon before removing the hook.

## GameCube adapter driver fix

Batocera drives a Wii U GameCube adapter (`057e:0337`) with the userspace `wii-u-gc-adapter` daemon. Its udev rule (`/etc/udev/rules.d/99-wii-u-gc-adapter.rules`) has no `ACTION` filter and matches both the USB device and its interface, so one plug-in or boot runs `/usr/bin/wii-u-gc-adapter-daemon` about six times, and each run `killall`s the previous daemon before starting another. The surviving daemon can open the adapter while an instance being killed still has its interface claimed. Its setup then fails part-way, it never retries, and it sits idle with the device open: the adapter shows in `lsusb`, but no "Wii U GameCube Adapter Port N" joystick appears, and unplugging it or rebooting can hit the same race again. A burst can also leave several daemons running at once. (The kernel's `usbfs: ... did not claim interface 0 before use` message is harmless; a healthy daemon logs it too.)

The fix installs a Batocera user service, started at boot by `S99userservices`:

`/userdata/system/services/DRONE_GC_ADAPTER`

Every two seconds it looks for bound `057e:0337` adapters. Once the adapter and the daemon set have been unchanged for five seconds and no `wii-u-gc-adapter-daemon` wrapper is running (the udev burst is over), it checks for exactly one daemon with a reader thread per adapter (a healthy daemon has its main thread, libusb's event thread and one thread per adapter). Otherwise it stops every daemon instance (SIGTERM, then SIGKILL after three seconds) and starts exactly one. It tries up to three times per plug-in (a replug gets a new USB device number and fresh attempts), then posts an EmulationStation message asking the user to replug the adapter. That message is retried for three minutes, so a failure during boot is still shown once EmulationStation is up. If the daemon binary is missing it says so instead of retrying.

It never changes USB binding or Batocera's udev rule, does nothing on a machine without an adapter, and leaves an unbound adapter alone. While the Switch 2 GameCube adapter guard has the adapter offline for a game (its state file exists), the watcher waits, and a repair holds the guard's lock so the two never restart the daemon at the same time.

Configuration is `/userdata/system/gamecube-adapter-fix/config.json` (`usb_ids`, `daemon_path`, `wrapper_names`, `interval_seconds`, `settle_seconds`, `max_repairs`) and activity is logged to `/userdata/system/logs/gamecube-adapter-fix.log`. `DRONE_GC_ADAPTER check` runs one pass immediately and prints the verdict. Enabling the fix adds the service to `system.services` and (re)starts it. Disabling stops the watcher, removes it from `system.services` and deletes the service file, and leaves Batocera's adapter daemon running. The card shows **modified** when the service file differs from the shipped version or the service is not in `system.services`; repairing reinstalls and re-enables it.

## Game crash notifier

Batocera returns silently to EmulationStation when an emulator dies at launch. This fix installs `/userdata/system/scripts/drone-game-crash-notifier.py`, which starts a detached watcher at every `gameStart` (any system) tied to the `emulatorlauncher` process. When the launcher exits, the watcher reads only the part of `es_launch_stderr.log` and `es_launch_stdout.log` written during that session and scores it:

- a crash signature (stack-smashing abort, segmentation fault, core dump, abort, illegal instruction, bus error, launcher traceback, or "Failed to load content") is enough on its own;
- a fatal signal the launcher logged in `es_launch_stdout.log` (`Emulator terminated by signal (...)` for SIGSEGV, SIGABRT, SIGILL, SIGBUS, SIGFPE or SIGSYS) counts on its own, because an emulator that faults without printing anything leaves no text in stderr; SIGTERM/SIGKILL, which is how Batocera closes a game, never count;
- a short session (under 15 seconds) only counts when `dmesg` also shows a segfault or out-of-memory kill in the same window, or when the launcher logged a non-zero `Exiting configgen with status N` (for example a Lindbergh game that dies right after starting), so quitting a game quickly is never flagged;
- a launcher traceback only counts when the launcher's own code appears in that traceback's frames; the harmless hotkeygen traceback is ignored even when a launcher log line follows it;
- the launcher's own `ERROR` log level is ignored, because it logs all emulator stderr that way even on a clean exit.

On a crash it waits for EmulationStation's loopback API and posts a toast (`POST 127.0.0.1:1234/notify`) as two toasts a few seconds apart: what happened (game, system, likely cause), then what to do for that cause (for example check the ROM/BIOS, try another core, or unplug USB controllers) plus where to read the details (Admin > Debug > Game Crashes). When more than eight joystick nodes are connected and the failure looks like memory corruption, the second toast gives the controller count and asks you to unplug some and relaunch; the connected controllers stay listed by name in the Game Crashes entry. Every toast is capped at 80 characters, and the details pointer is never cut (only the text before it is shortened). Every detected crash is also saved to `/userdata/system/game-crash-notifier/history.jsonl` (newest 50 kept) and shown in **Admin → Debug → Game Crashes**. Each entry records the game, ROM path and whether the file exists (and its size), system, emulator and core, what was detected and the suggested action, session length, connected controllers by name, free memory, Batocera version, any matching kernel log line, and the launch-log lines around the failure, with a button to open the full launch log. The page can clear the history and warns when the fix is off, since nothing new is recorded then. **Email:** each new crash is also recorded as a `game_crash` notification (Admin → Email → Email Notifications, on by default) and emailed in the next digest once the Email "Check every" interval has elapsed (no bypass), with the same details as the Game Crashes page plus the Drone's hostname and device ID. Turning that toggle off keeps the entry in the notifications bell but sends no email. Routes: `GET /v1/api/admin/crash-history` and `POST /v1/api/admin/crash-history/clear`. Configuration is `/userdata/system/game-crash-notifier/config.json` and activity is logged to `/userdata/system/logs/game-crash-notifier.log`. Disabling the fix just removes the hook. Detection depends on emulator error wording, and the toast is brief.

## Switch GUI-autoload workaround

Some Eden and Citron revisions start command-line autoboot before their asynchronous game-list worker has finished rebuilding the content provider used for updates and DLC. The managed workaround generalizes the proven Smash-only GUI load path to:

- all Switch games; or
- any set of Switch games selected from the library shown in Drone.

Drone discovers `.xci`, `.nsp`, `.nca`, and `.nro` entries under `/userdata/roms/switch` and uses `gamelist.xml` names when available. It installs a launcher and GUI automation wrapper beside the RGS Yuzu-family generator, then adds one marked dispatch block to `yuzuMainlineGenerator.py`. Eden, Eden Legacy, Eden PGO, Citron, and Citron Legacy are supported while preserving the exact AppImage selected in EmulationStation. The launcher reads `/userdata/system/switch-gui-workaround/config.json` at every launch. Unselected games immediately execute the original `-f -g` command; selected games start the GUI, wait for indexing, invoke File > Load File, and fall back to `-f -g` if GUI loading cannot be confirmed.

The first enable stores a pristine generator copy under `/userdata/system/backups/hotfixes/drone-switch-gui-workaround`. Enabling migrates the older marked Smash-only block if present. The original `hotfixes/smash-gui-autoload` bundle and its documentation remain in the repository as the independently verified reference implementation. Disabling writes `enabled: false` before removing Drone's generator block, so even a failed generator rewrite leaves the launcher on the normal path.

## API

- `GET /v1/api/admin/fixes` lists the catalog, live install state, and Switch library.
- `POST /v1/api/admin/fixes/{fix_id}` accepts `enabled`, plus optional `scope` (`all` or `selected`) and `selected_games`.
- For `sinden-recoil`, the same endpoint accepts an optional `recoil_profile` with `system`, `rom` (relative to that system folder), and `preset`. An empty preset removes the assignment.

Both endpoints require the ordinary authenticated admin session and respect `ADMIN_ENABLED`.
