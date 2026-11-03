"""Issue #677: the movie/show Watch player must stream from the source."""

import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DRONE_JS = ROOT / "app/web/static/js/drone.js"


def _extract_function(source: str, name: str) -> str:
    token = f"function {name}("
    start = source.find(token)
    if start < 0:
        raise AssertionError(f"could not find {name} in drone.js")
    brace = source.find("{", start)
    depth = 0
    for index, char in enumerate(source[brace:], brace):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start : index + 1]
    raise AssertionError(f"unclosed function {name}")


class DetailPlayerDirectSourceUAT(unittest.TestCase):
    def test_remote_movie_and_show_watch_player_streams_from_source_address(self):
        # "When streaming an asset like a movie from batocera UI, and that movie
        # is a remote asset, it should always stream directly from the source
        # rather than proxying through the drone being used."
        # Movies and shows open the full detail Watch player (openMoviePlayerModal),
        # not media_browse.js play(). Confidence: high.
        source = DRONE_JS.read_text(encoding="utf-8", errors="replace")
        funcs = "\n".join(
            _extract_function(source, name)
            for name in (
                "escapeHtml",
                "jsAttr",
                "formatBytes",
                "remoteEntryKey",
                "remoteKeyParts",
                "remoteMediaPath",
                "movieDownloadUrl",
                "movieStreamUrl",
                "movieArtworkUrl",
                "renderMovieDetailShell",
                "openMoviePlayerModal",
            )
        )
        harness = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const funcs = fs.readFileSync(process.argv[1], "utf8");
let modal = null;
const document = {
  body: { appendChild(el) { this.child = el; } },
  getElementById(id) { return id === "moviePlayerModal" ? this.body.child || null : null; },
  createElement() {
    modal = {
      id: "", className: "", tabIndex: 0, innerHTML: "", style: {},
      setAttribute() {}, addEventListener() {}, classList: { add() {} },
    };
    return modal;
  },
};
const context = {
  API_BASE: "/v1/api",
  encodeURIComponent, JSON, String, Number, Math,
  adminEnabled: false,
  currentPlayerEntryKey: null,
  currentPlayerName: "",
  loadCastSenderSdk() {},
  updateMovieCastButton() {},
  HTMLVideoElement: { prototype: {} },
  document,
  window: { bootstrap: null },
  console,
  async peers() {
    return [{ drone_id: "source-drone", name: "Source", is_local: false,
              address: "http://source.example:8080" }];
  },
};
vm.createContext(context);
vm.runInContext(funcs, context);
assert.strictEqual(typeof context.openMoviePlayerModal, "function");
assert.strictEqual(typeof context.renderMovieDetailShell, "function");
const movie = {
  entry_key: "r~source-drone~a123",
  display_title: "Remote Movie",
  movie_name: "Remote Movie",
  address: "http://source.example:8080",
  metadata: {},
};
(async () => {
  const html = context.renderMovieDetailShell(movie);
  const raw = html.match(/onclick="(openMoviePlayerModal\([^"]+\))"/);
  assert(raw, "Watch must open the movie/show player");
  const call = raw[1].replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
  const result = vm.runInContext(call, context);
  if (result && typeof result.then === "function") await result;
  const match = modal && modal.innerHTML.match(/<video\b[^>]*\bsrc=["']([^"']+)["']/i);
  assert(match, "Watch must create a video player for a remote movie with a source address");
  const url = new URL(match[1], "http://browsing-drone.example:8080/");
  assert.notStrictEqual(url.origin, "http://browsing-drone.example:8080",
    `remote movie/show Watch still proxies through the browsing Drone: ${url.href}`);
  assert.strictEqual(url.origin, "http://source.example:8080",
    `remote movie/show Watch must stream from the source address, got ${url.href}`);
})().catch((err) => { console.error(err); process.exitCode = 1; });
'''
        with tempfile.TemporaryDirectory() as tmp:
            snippet = Path(tmp) / "funcs.js"
            snippet.write_text(funcs, encoding="utf-8")
            result = subprocess.run(
                ["node", "-e", harness, str(snippet)],
                text=True,
                capture_output=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


if __name__ == "__main__":
    unittest.main()
