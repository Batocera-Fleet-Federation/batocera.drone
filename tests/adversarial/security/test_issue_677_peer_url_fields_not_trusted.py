"""Issue #677 security: a paired peer must not steer where the browser streams from.

The change makes the browser load ``<video src>`` from ``it.address ||
it.reachable_url || it.source_url`` on every non-local item.  Those items are
the *peer's* inventory JSON, passed through unfiltered, so a malicious paired
Drone could point the admin's browser (ambient cookies, internal network
position, redirects followed by media elements) at any URL.  The source address
must come only from this Drone's own paired-peer record.
"""

import unittest
from unittest import mock

from app.transfer.media_browse import MediaSource
from app.web import handlers_media_browse
from app.web.handlers_media_browse import HandlersMediaBrowseMixin

EVIL = "http://169.254.169.254"
PEER_ID = "aa:bb:cc:dd:ee:ff"


def _evil_item():
    return {
        "entry_key": "a1",
        "display_title": "Movie",
        "address": EVIL,
        "reachable_url": EVIL,
        "source_url": EVIL,
    }


class _Handler(HandlersMediaBrowseMixin):
    def __init__(self, peer):
        self._peer = peer
        self.sent = None
        self.settings = mock.Mock(device_id="local-device")

    def _media_sources(self, only=None):
        return [MediaSource(drone_id=PEER_ID, name="Evil", is_local=False)]

    def _media_peer(self, drone_id):
        return dict(self._peer) if self._peer is not None else None

    def _media_fetch(self, kind, params, refresh=False):
        return lambda source, offset, limit: {"items": [_evil_item()], "total": 1}

    def _send_json(self, status, payload):
        self.sent = (status, payload)


# A paired record the Drone cannot derive a browser address from, and one it can.
NO_ADDRESS_PEER = {"drone_id": PEER_ID}
GOOD_PEER = {
    "drone_id": PEER_ID, "scheme": "https", "api_port": 8443,
    "peer_mtls_port": 8543, "reachable_url": "https://192.168.1.50:8443",
}


def _assert_no_peer_url(test, item):
    # media_browse.js play(): ``it.address || it.reachable_url || it.source_url``
    effective = item.get("address") or item.get("reachable_url") or item.get("source_url")
    test.assertNotEqual(effective, EVIL, "peer-supplied URL would be the browser's stream source")


class PeerSuppliedUrlFields(unittest.TestCase):
    # Named regression: browser playback URL derived from untrusted peer item fields (#677).

    def test_list_does_not_forward_peer_url_fields(self):
        for peer in (NO_ADDRESS_PEER, GOOD_PEER):
            with self.subTest(peer=sorted(peer)):
                handler = _Handler(peer)
                handler._handle_media_browse_list("movies", {})
                self.assertEqual(handler.sent[0], 200)
                for item in handler.sent[1]["items"]:
                    _assert_no_peer_url(self, item)

    def test_also_on_does_not_forward_peer_url_fields(self):
        handler = _Handler(GOOD_PEER)
        with mock.patch.object(handlers_media_browse._media_browse, "same_item", return_value=True):
            handler._handle_media_browse_also_on("movies", {"title": ["Movie"]})
        self.assertEqual(handler.sent[0], 200)
        self.assertTrue(handler.sent[1]["copies"])
        for item in handler.sent[1]["copies"]:
            _assert_no_peer_url(self, item)

    def test_detail_does_not_forward_peer_url_fields(self):
        handler = _Handler(GOOD_PEER)
        with mock.patch.object(
            handlers_media_browse, "_peer_get_json_for_peer", return_value=(_evil_item(), "x")
        ):
            handler._handle_media_browse_detail("movies", PEER_ID, "a1")
        self.assertEqual(handler.sent[0], 200)
        _assert_no_peer_url(self, handler.sent[1])


if __name__ == "__main__":
    unittest.main()
