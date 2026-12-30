"""Multi-profile browser consistency tests across main realm, hidden iframes, and sandboxed frames.

Verifies that batch-generated profiles across Windows, macOS, Linux, and device
presets each launch with coherent hardware/OS Web APIs, deterministic intra-origin
and cross-frame rendering, native cross-realm prototype integrity, and distinct
per-profile canvas output.
"""

import http.server
import json
import socket
import socketserver
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from camoucat import AsyncCamoufox

from camoufox_pm.core import fingerprint_store
from camoufox_pm.core.fingerprint_generator import FingerprintGenerator
from camoufox_pm.core.models import Profile
from tests.browser.support import offline_launch

SANDBOX_FRAME_HTML = b"""<!doctype html>
<meta charset="utf-8">
<script>
(function () {
  function canvasDigest() {
    const c = document.createElement('canvas');
    c.width = 240;
    c.height = 60;
    const ctx = c.getContext('2d');
    ctx.textBaseline = 'top';
    ctx.font = '16px Arial';
    ctx.fillStyle = '#f60';
    ctx.fillRect(10, 5, 110, 28);
    ctx.fillStyle = '#069';
    ctx.fillText('consistency-probe-159', 4, 18);
    const dataUrl = c.toDataURL();
    let h1 = 2166136261;
    let h2 = 0x811c9dc5 ^ 0x9e3779b9;
    for (let i = 0; i < dataUrl.length; i++) {
      const ch = dataUrl.charCodeAt(i);
      h1 = Math.imul(h1 ^ ch, 16777619) >>> 0;
      h2 = Math.imul(h2 ^ ch, 16777619) >>> 0;
    }
    return h1.toString(16).padStart(8, '0') + h2.toString(16).padStart(8, '0');
  }

  function webglInfo() {
    const gl = document.createElement('canvas').getContext('webgl');
    if (!gl) return { vendor: null, renderer: null };
    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
    return {
      vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
      renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
    };
  }

  parent.postMessage({
    source: 'sandbox-probe',
    userAgent: navigator.userAgent,
    appVersion: navigator.appVersion,
    platform: navigator.platform,
    cores: navigator.hardwareConcurrency,
    maxTouchPoints: navigator.maxTouchPoints,
    webdriver: navigator.webdriver,
    screen: [screen.width, screen.height, screen.colorDepth],
    dpr: window.devicePixelRatio,
    canvasHash: canvasDigest(),
    webgl: webglInfo(),
  }, '*');
})();
</script>
"""

HIDDEN_FRAME_HTML = b"<!doctype html><meta charset='utf-8'><title>subframe</title>"

MAIN_PAGE_HTML = b"""<!doctype html>
<meta charset="utf-8">
<title>multi-profile consistency</title>
<pre id="report">pending</pre>
<script>
(async function () {
  function canvasDigest() {
    const c = document.createElement('canvas');
    c.width = 240;
    c.height = 60;
    const ctx = c.getContext('2d');
    ctx.textBaseline = 'top';
    ctx.font = '16px Arial';
    ctx.fillStyle = '#f60';
    ctx.fillRect(10, 5, 110, 28);
    ctx.fillStyle = '#069';
    ctx.fillText('consistency-probe-159', 4, 18);
    const dataUrl = c.toDataURL();
    let h1 = 2166136261;
    let h2 = 0x811c9dc5 ^ 0x9e3779b9;
    for (let i = 0; i < dataUrl.length; i++) {
      const ch = dataUrl.charCodeAt(i);
      h1 = Math.imul(h1 ^ ch, 16777619) >>> 0;
      h2 = Math.imul(h2 ^ ch, 16777619) >>> 0;
    }
    return h1.toString(16).padStart(8, '0') + h2.toString(16).padStart(8, '0');
  }

  function webglInfo() {
    const gl = document.createElement('canvas').getContext('webgl');
    if (!gl) return { vendor: null, renderer: null, extCount: 0 };
    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
    const exts = gl.getSupportedExtensions() || [];
    return {
      vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
      renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      extCount: exts.length,
    };
  }

  const sandboxPromise = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('sandbox timeout')), 10000);
    window.addEventListener('message', function onMsg(ev) {
      if (ev.data && ev.data.source === 'sandbox-probe') {
        clearTimeout(timer);
        window.removeEventListener('message', onMsg);
        resolve(ev.data);
      }
    });
  });

  const sb = document.createElement('iframe');
  sb.setAttribute('sandbox', 'allow-scripts');
  sb.src = '/sandboxed-frame.html';
  sb.style.display = 'none';
  document.body.appendChild(sb);

  const hidden = document.createElement('iframe');
  hidden.style.display = 'none';
  hidden.tabIndex = -1;
  const hiddenLoaded = new Promise((resolve) => {
    hidden.onload = () => resolve();
  });
  hidden.src = '/hidden-frame.html';
  document.body.appendChild(hidden);
  await hiddenLoaded;

  const iw = hidden.contentWindow;
  const fnToString = iw.Function.prototype.toString;
  const nonNative = [];

  function checkFn(label, fn) {
    if (typeof fn !== 'function') {
      nonNative.push(label + ':not-fn');
      return;
    }
    const rendered = fnToString.call(fn);
    if (rendered.indexOf('[native code]') === -1) {
      nonNative.push(label + ':' + rendered.slice(0, 60));
    }
  }

  const navProto = Object.getPrototypeOf(navigator);
  for (const prop of [
    'userAgent', 'appVersion', 'platform', 'oscpu',
    'hardwareConcurrency', 'maxTouchPoints', 'webdriver', 'languages'
  ]) {
    const desc = Object.getOwnPropertyDescriptor(navProto, prop);
    if (desc && desc.get) checkFn('Navigator.' + prop, desc.get);
  }
  const scrProto = Object.getPrototypeOf(screen);
  for (const prop of ['width', 'height', 'availWidth', 'availHeight', 'colorDepth']) {
    const desc = Object.getOwnPropertyDescriptor(scrProto, prop);
    if (desc && desc.get) checkFn('Screen.' + prop, desc.get);
  }
  checkFn('Canvas.toDataURL', HTMLCanvasElement.prototype.toDataURL);
  checkFn('Canvas2D.getImageData', CanvasRenderingContext2D.prototype.getImageData);
  checkFn('WebGL.getParameter', WebGLRenderingContext.prototype.getParameter);

  const crossRealmMatch = (
    iw.navigator.userAgent === navigator.userAgent &&
    iw.navigator.platform === navigator.platform &&
    iw.navigator.hardwareConcurrency === navigator.hardwareConcurrency &&
    iw.navigator.maxTouchPoints === navigator.maxTouchPoints &&
    iw.navigator.webdriver === false &&
    iw.screen.width === screen.width &&
    iw.screen.height === screen.height
  );

  const resourcePaths = ['/js/telemetry.js', '/api/v2/rum', '/b', '/inner.html'];
  const resourceStatuses = {};
  for (const p of resourcePaths) {
    try {
      const resp = await fetch(p);
      resourceStatuses[p] = resp.status;
    } catch (err) {
      resourceStatuses[p] = String(err);
    }
  }

  async function readVoices() {
    if (typeof speechSynthesis === 'undefined') return [];
    let list = speechSynthesis.getVoices();
    if (!list.length) {
      await new Promise((resolve) => {
        const t = setTimeout(resolve, 400);
        speechSynthesis.addEventListener('voiceschanged', () => {
          clearTimeout(t);
          resolve();
        }, { once: true });
      });
      list = speechSynthesis.getVoices();
    }
    return list.map(v => v.name);
  }
  const voices = await readVoices();

  const sandboxData = await sandboxPromise;
  const payload = {
    userAgent: navigator.userAgent,
    appVersion: navigator.appVersion,
    platform: navigator.platform,
    oscpu: navigator.oscpu,
    cores: navigator.hardwareConcurrency,
    maxTouchPoints: navigator.maxTouchPoints,
    webdriver: navigator.webdriver,
    hasUserAgentData: 'userAgentData' in navigator,
    hasDeviceMemory: 'deviceMemory' in navigator,
    hasOntouchstart: 'ontouchstart' in window,
    screen: {
      width: screen.width,
      height: screen.height,
      availWidth: screen.availWidth,
      availHeight: screen.availHeight,
      colorDepth: screen.colorDepth,
    },
    window: {
      innerWidth: window.innerWidth,
      innerHeight: window.innerHeight,
      outerWidth: window.outerWidth,
      outerHeight: window.outerHeight,
      dpr: window.devicePixelRatio,
    },
    canvasFirst: canvasDigest(),
    canvasSecond: canvasDigest(),
    webgl: webglInfo(),
    voiceCount: voices.length,
    nonNativeFunctions: nonNative,
    crossRealmMatch: crossRealmMatch,
    sandbox: sandboxData,
    resourceStatuses: resourceStatuses,
  };

  const el = document.getElementById('report');
  el.textContent = JSON.stringify(payload);
  el.dataset.ready = '1';
})();
</script>
"""


class _ConsistencyHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/" or self.path.startswith("/?"):
            body = MAIN_PAGE_HTML
            ctype = "text/html; charset=utf-8"
        elif self.path.startswith("/sandboxed-frame.html"):
            body = SANDBOX_FRAME_HTML
            ctype = "text/html; charset=utf-8"
        elif self.path.startswith("/hidden-frame.html"):
            body = HIDDEN_FRAME_HTML
            ctype = "text/html; charset=utf-8"
        elif self.path.endswith(".js"):
            body = b"window.__probeLoaded = true;"
            ctype = "application/javascript; charset=utf-8"
        else:
            body = b"ok"
            ctype = "text/plain; charset=utf-8"

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


class _ThreadedServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


@contextmanager
def _serve_probe() -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    server = _ThreadedServer(("127.0.0.1", port), _ConsistencyHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{port}/"
    finally:
        server.shutdown()
        server.server_close()


async def _observe_profile(profile: Profile, user_data_dir, url: str) -> dict:
    options = profile.to_camoufox_launch_options()
    if profile.fingerprint:
        options["config"] = {**profile.fingerprint, **options["config"]}
    launch = offline_launch(options)
    launch["headless"] = True
    launch["user_data_dir"] = str(user_data_dir)
    async with AsyncCamoufox(**launch) as browser:
        page = await browser.new_page()
        await page.goto(url, wait_until="load")
        await page.wait_for_selector("#report[data-ready='1']", timeout=15000)
        raw = await page.locator("#report").text_content()
        assert raw is not None
        return json.loads(raw)


@pytest.mark.browser
@pytest.mark.asyncio
async def test_multi_profile_main_realm_and_cross_frame_consistency(tmp_path):
    """Launch 8 diverse generated/preset profiles and verify full Web API coherence."""
    gen = FingerprintGenerator()
    seen_signatures: set[str] = set()
    os_plan = [
        "windows",
        "windows",
        "windows",
        "macos",
        "macos",
        "linux",
        "linux",
    ]
    profiles: list[tuple[str, Profile]] = []

    for idx, os_name in enumerate(os_plan):
        bs = await gen.generate_fingerprint({"os": os_name})
        prof = Profile(name=f"synth-{os_name}-{idx}", browser_settings=bs)
        with fingerprint_store.avoid_signatures(seen_signatures):
            pin = fingerprint_store.resolve(prof.to_camoufox_launch_options())
        assert pin, f"Failed to resolve pin for {prof.name}"
        assert fingerprint_store.validate_pin(pin, target_os=os_name) == []
        sig = fingerprint_store.pin_signature(pin)
        assert sig is not None and sig not in seen_signatures
        seen_signatures.add(sig)
        prof.fingerprint = pin
        profiles.append((os_name, prof))

    # Add one non-touch desktop real-device preset profile as well.
    presets = fingerprint_store.list_presets("windows")
    assert presets, "Expected bundled Windows presets"
    preset_data = None
    for entry in presets:
        candidate = fingerprint_store.get_preset(entry["id"])
        if (
            candidate
            and (candidate.get("navigator", {}).get("maxTouchPoints") or 0) == 0
            and (candidate.get("navigator", {}).get("hardwareConcurrency") or 0) >= 4
        ):
            preset_data = candidate
            break
    assert preset_data is not None, "Expected a non-touch >=4-core Windows preset"
    preset_bs = await gen.generate_fingerprint({"os": "windows"})
    preset_prof = Profile(name="preset-win-0", browser_settings=preset_bs)
    preset_prof.fingerprint = fingerprint_store.resolve(
        preset_prof.to_camoufox_launch_options(), preset=preset_data
    )
    assert preset_prof.fingerprint
    profiles.append(("windows", preset_prof))

    canvas_hashes: list[str] = []
    first_observation: dict | None = None

    with _serve_probe() as probe_url:
        for idx, (expected_os, prof) in enumerate(profiles):
            obs = await _observe_profile(prof, tmp_path / f"prof-{idx}", probe_url)
            if idx == 0:
                first_observation = obs

            # 1. Core automation & Firefox Web API surface invariants
            assert obs["webdriver"] is False, f"{prof.name}: webdriver leaked"
            assert obs["hasUserAgentData"] is False, f"{prof.name}: unexpected UA-CH on Firefox"
            assert obs["hasDeviceMemory"] is False, (
                f"{prof.name}: unexpected deviceMemory on Firefox"
            )
            assert obs["maxTouchPoints"] == 0, f"{prof.name}: desktop maxTouchPoints != 0"
            assert obs["hasOntouchstart"] is False, f"{prof.name}: desktop ontouchstart present"
            assert obs["cores"] >= 4, f"{prof.name}: cores below modern floor: {obs['cores']}"

            # 2. OS & platform alignment
            expected_platform = {
                "windows": "Win32",
                "macos": "MacIntel",
                "linux": "Linux x86_64",
            }[expected_os]
            assert obs["platform"] == expected_platform, f"{prof.name}: {obs['platform']}"
            assert "Firefox/159." in obs["userAgent"]

            # 3. Hardware WebGL presence across ALL OSes (including Linux)
            assert obs["webgl"]["vendor"], f"{prof.name}: missing WebGL vendor"
            assert obs["webgl"]["renderer"], f"{prof.name}: missing WebGL renderer"
            assert "llvmpipe" not in obs["webgl"]["renderer"].lower()
            assert obs["webgl"]["extCount"] > 0

            # 4. Intra-page & sandboxed-iframe Canvas + hardware agreement
            assert obs["canvasFirst"] == obs["canvasSecond"], (
                f"{prof.name}: intra-page canvas drift"
            )
            sb = obs["sandbox"]
            assert sb["webdriver"] is False
            assert sb["userAgent"] == obs["userAgent"]
            assert sb["platform"] == obs["platform"]
            assert sb["cores"] == obs["cores"]
            assert sb["maxTouchPoints"] == 0
            assert sb["canvasHash"] == obs["canvasFirst"], (
                f"{prof.name}: sandboxed iframe canvas mismatch"
            )
            assert sb["webgl"]["renderer"] == obs["webgl"]["renderer"], (
                f"{prof.name}: sandboxed iframe WebGL mismatch"
            )
            canvas_hashes.append(obs["canvasFirst"])

            # 5. Cross-realm hidden iframe native prototype integrity
            assert obs["nonNativeFunctions"] == [], (
                f"{prof.name}: non-native functions detected: {obs['nonNativeFunctions']}"
            )
            assert obs["crossRealmMatch"] is True, f"{prof.name}: hidden iframe mismatch"

            # 6. Speech synthesis voice guard: Windows/macOS must never leak Linux speechd's ~13k table
            if expected_os in ("windows", "macos"):
                assert 0 <= obs["voiceCount"] < 500, (
                    f"{prof.name}: Windows/macOS profile leaked {obs['voiceCount']} voices"
                )
            else:
                assert obs["voiceCount"] >= 0

            # 7. Sub-resource requests unblocked
            assert all(code == 200 for code in obs["resourceStatuses"].values()), (
                f"{prof.name}: subresource blocked: {obs['resourceStatuses']}"
            )

        # 8. Every distinct profile produced a unique Canvas digest
        assert len(set(canvas_hashes)) == len(profiles), (
            f"Expected {len(profiles)} distinct canvas digests, got {canvas_hashes}"
        )

        # 9. Relaunch profile #0 in a fresh session and confirm identity + canvas stability
        assert first_observation is not None
        relaunch_obs = await _observe_profile(profiles[0][1], tmp_path / "prof-0", probe_url)
        for key in ("userAgent", "appVersion", "platform", "cores", "screen", "webgl"):
            assert relaunch_obs[key] == first_observation[key], (
                f"Profile #0 drifted across sessions on {key}"
            )
