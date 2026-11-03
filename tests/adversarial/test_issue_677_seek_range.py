"""Issue #677: seeking a media stream returns the requested byte range."""

import io
import tempfile
import unittest
from pathlib import Path

from app.web import handlers_movies, handlers_music


class _RangeHandler:
    def __init__(self, header):
        self.headers = {"Range": header}
        self.wfile = io.BytesIO()
        self.status = None
        self.response_headers = {}

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.response_headers[name] = value

    def end_headers(self):
        pass

    def _send_security_headers(self, cache_control="no-store"):
        self.response_headers["Cache-Control"] = cache_control


class SeekRangeUAT(unittest.TestCase):
    def test_movie_seek_returns_requested_bytes(self):
        # "Also, there is a bug with streaming movies and shows no matter where
        # the source is. The media starts immediately, which is perfect, but if
        # you fast forward / move the playback then the show or movie doesn't
        # seem to load anymore." Confidence: high.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "movie.mp4"
            path.write_bytes(b"0123456789")
            handler = _RangeHandler("bytes=2-5")
            handlers_movies.HandlersMoviesMixin._stream_movie_range(handler, path, "video/mp4")
            self.assertEqual(handler.status, 206)
            self.assertEqual(handler.response_headers["Content-Range"], "bytes 2-5/10")
            self.assertEqual(handler.wfile.getvalue(), b"2345")

    def test_music_seek_returns_requested_bytes(self):
        # "Also, there is a bug with streaming movies and shows no matter where
        # the source is. The media starts immediately, which is perfect, but if
        # you fast forward / move the playback then the show or movie doesn't
        # seem to load anymore." Confidence: high.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "episode.mp3"
            path.write_bytes(b"abcdefghij")
            handler = _RangeHandler("bytes=6-9")
            handlers_music.HandlersMusicMixin._stream_music_range(handler, path, "audio/mpeg")
            self.assertEqual(handler.status, 206)
            self.assertEqual(handler.response_headers["Content-Range"], "bytes 6-9/10")
            self.assertEqual(handler.wfile.getvalue(), b"ghij")


if __name__ == "__main__":
    unittest.main()
