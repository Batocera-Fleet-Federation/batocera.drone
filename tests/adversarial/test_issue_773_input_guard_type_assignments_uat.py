"""Adversarial UAT for issue #773: assigned controller *types* must protect.

Issue #773: "Controller assignments should be used as the controllers to
not disable if configured."

The guard's ``_selector_protects`` matches a ``{"kind": "type", ...}``
selector by searching for the literal type word in the sysfs device name.
The Controller Assignments integration itself defines family membership in
``app/integrations/controller_assignments/launch_order.py``: ``classify()``
checks exact USB identities first, then the integration's own name patterns
(``_NAME_PATTERNS``), then vendor-only identities -- and ``selector_matches``
compares the selector against that classified family. The guard's
word-substring check is strictly narrower, so controllers the integration
classifies into the assigned family are still detached:

- ``playstation`` does not protect "Sony DualShock 4" (054c:05c4 -- Sony's
  vendor identity is in the integration's playstation set; "dualshock" and
  "sony" are in its playstation name pattern; the word "playstation" appears
  in neither).
- ``xbox`` does not protect "XInput Controller" (045e -- Microsoft's vendor
  identity; "xinput" is in the integration's xbox name pattern).
- ``snes`` does not protect "SNES30 Gamepad" ("snes30" is an explicit
  alternate in the integration's snes name pattern).
- ``nintendo`` does not protect "Switch Pro Controller" ("switch" and "pro
  controller" are in the integration's nintendo name pattern).

Each test below cross-checks the integration's own ``classify()`` oracle
before asserting the guard's decision, so the expectation comes from the
issue plus the integration's ground truth -- not from the guard's code.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

from app.device.fix_assets import lindbergh_input_guard
from app.integrations.controller_assignments.launch_order import classify


def _group(usb_id, vendor, product, names, count=4, offset=0):
    return {
        "usb_id": usb_id,
        "vendor": vendor,
        "product": product,
        "names": list(names),
        "joysticks": [f"js{offset + i}" for i in range(count)],
    }


def _hub(usb_id="1-9", offset=4):
    return _group(usb_id, "1234", "5678", ["Generic Hub"], offset=offset)


def _config():
    return {"protected_name_patterns": [], "candidate_name_patterns": []}


class Issue773AssignedTypeProtectionTests(unittest.TestCase):
    """Assigned families must be spared, per the integration's membership."""

    def _selected_with_assignment(self, system, type_id, group):
        """Detach decision for [assigned group, plain hub] with overflow 4."""
        with tempfile.TemporaryDirectory() as tmp:
            runtime = os.path.join(tmp, "runtime.json")
            with open(runtime, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "enabled": True,
                        "default": [],
                        "systems": {
                            system: {"order": [{"kind": "type", "type": type_id}]}
                        },
                        "games": {},
                    },
                    handle,
                )
            env = {
                "DRONE_INPUT_GUARD_ASSIGNMENTS_RUNTIME": runtime,
                "DRONE_INPUT_GUARD_ASSIGNMENTS_CONFIG": os.path.join(
                    tmp, "missing.json"
                ),
            }
            with mock.patch.dict("os.environ", env):
                selected = lindbergh_input_guard.select_groups_to_detach(
                    [group, _hub()], 4, _config(), system
                )
                detachable = lindbergh_input_guard.detachable_count(
                    [group, _hub()], _config(), system
                )
        return selected, detachable

    def test_assigned_playstation_type_protects_dualshock_by_usb_id(self) -> None:
        pad = _group("1-1", "054c", "05c4", ["Sony DualShock 4"])
        self.assertEqual(classify("Sony DualShock 4", "054c", "05c4"), "playstation")
        selected, detachable = self._selected_with_assignment("psx", "playstation", pad)
        self.assertNotIn("1-1", [group["usb_id"] for group in selected])
        self.assertEqual([group["usb_id"] for group in selected], ["1-9"])
        self.assertEqual(detachable, 4)

    def test_assigned_xbox_type_protects_xinput_controller(self) -> None:
        pad = _group("1-1", "045e", "028e", ["XInput Controller"])
        self.assertEqual(classify("XInput Controller", "045e", "028e"), "xbox")
        selected, detachable = self._selected_with_assignment("xbox", "xbox", pad)
        self.assertNotIn("1-1", [group["usb_id"] for group in selected])
        self.assertEqual([group["usb_id"] for group in selected], ["1-9"])
        self.assertEqual(detachable, 4)

    def test_assigned_snes_type_protects_snes30_pad(self) -> None:
        pad = _group("1-1", "0000", "0000", ["SNES30 Gamepad"])
        self.assertEqual(classify("SNES30 Gamepad", "", ""), "snes")
        selected, detachable = self._selected_with_assignment("snes", "snes", pad)
        self.assertNotIn("1-1", [group["usb_id"] for group in selected])
        self.assertEqual([group["usb_id"] for group in selected], ["1-9"])
        self.assertEqual(detachable, 4)

    def test_assigned_nintendo_type_protects_switch_pro_controller(self) -> None:
        pad = _group("1-1", "057e", "2009", ["Switch Pro Controller"])
        self.assertEqual(classify("Switch Pro Controller", "057e", "2009"), "nintendo")
        selected, detachable = self._selected_with_assignment(
            "switch", "nintendo", pad
        )
        self.assertNotIn("1-1", [group["usb_id"] for group in selected])
        self.assertEqual([group["usb_id"] for group in selected], ["1-9"])
        self.assertEqual(detachable, 4)

    def test_assigned_arcade_type_protects_encoder_on_plain_system(self) -> None:
        """Control: the arcade-type path already works via USB identity."""
        pad = _group("1-1", "0079", "0006", ["DragonRise Zero Delay Encoder"])
        self.assertEqual(
            classify("DragonRise Zero Delay Encoder", "0079", "0006"), "arcade"
        )
        selected, detachable = self._selected_with_assignment("snes", "arcade", pad)
        self.assertNotIn("1-1", [group["usb_id"] for group in selected])
        self.assertEqual([group["usb_id"] for group in selected], ["1-9"])
        self.assertEqual(detachable, 4)


if __name__ == "__main__":
    unittest.main()
