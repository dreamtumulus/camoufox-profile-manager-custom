"""Tests for the multi-layer anti-fraud fingerprint gatekeeper & anti-collision pipeline."""

import json

import pytest

from camoufox_pm.core import fingerprint_store
from camoufox_pm.core.fingerprint_generator import FingerprintGenerator
from camoufox_pm.core.models import Profile


def test_validate_pin_catches_desktop_touch_and_incoherent_apple_silicon():
    base = {
        "navigator.userAgent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:159.0) Gecko/20100101 Firefox/159.0",
        "navigator.appVersion": "5.0 (Macintosh)",
        "navigator.platform": "MacIntel",
        "navigator.oscpu": "Intel Mac OS X 10.15",
        "navigator.hardwareConcurrency": 6,  # Impossible on Apple Silicon (starts at 8)
        "navigator.maxTouchPoints": 5,  # Impossible on macOS desktop (triggers Sift tamperedOS_ & Claude iPad)
        "screen.width": 2560,
        "screen.height": 1440,
        "screen.availWidth": 2560,
        "screen.availHeight": 1415,
        "window.outerWidth": 2560,
        "window.outerHeight": 1415,
        "window.devicePixelRatio": 2,
        "screen.colorDepth": 30,
        "webGl:vendor": "Apple",
        "webGl:renderer": "Apple M1, or similar",
        "webGl:supportedExtensions": ["EXT_color_buffer_half_float"],
        "voices:blockIfNotDefined": True,
        "voices": [{"name": "Samantha"}],
        "mediaDevices:enabled": True,
        "fonts": [f"Font{i}" for i in range(15)],
    }
    issues = fingerprint_store.validate_pin(base, target_os="macos")
    assert any("coherence:apple-silicon-cores" in item for item in issues)
    assert any("desktop_nonzero_touch" in item for item in issues)


def test_validate_pin_rejects_ancient_2core_and_over_host_cap():
    pin = {
        "navigator.userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:159.0) Gecko/20100101 Firefox/159.0",
        "navigator.appVersion": "5.0 (Windows)",
        "navigator.platform": "Win32",
        "navigator.oscpu": "Windows NT 10.0; Win64; x64",
        "navigator.hardwareConcurrency": 2,
        "navigator.maxTouchPoints": 0,
        "screen.width": 1920,
        "screen.height": 1080,
        "screen.availWidth": 1920,
        "screen.availHeight": 1032,
        "window.outerWidth": 1920,
        "window.outerHeight": 1032,
        "window.devicePixelRatio": 1,
        "screen.colorDepth": 24,
        "webGl:vendor": "Google Inc. (NVIDIA)",
        "webGl:renderer": "ANGLE (NVIDIA, NVIDIA GeForce GTX 980 Direct3D11 vs_5_0 ps_5_0), or similar",
        "webGl:supportedExtensions": ["ANGLE_instanced_arrays"],
        "voices:blockIfNotDefined": True,
        "voices": [{"name": "Microsoft David"}],
        "mediaDevices:enabled": True,
        "fonts": [f"Font{i}" for i in range(20)],
    }
    assert any(
        item.startswith("cores_out_of_bounds:")
        for item in fingerprint_store.validate_pin(pin, target_os="windows", host_cores=8)
    )
    pin["navigator.hardwareConcurrency"] = 16
    assert any(
        item.startswith("cores_out_of_bounds:")
        for item in fingerprint_store.validate_pin(pin, target_os="windows", host_cores=8)
    )
    pin["navigator.hardwareConcurrency"] = 8
    assert fingerprint_store.validate_pin(pin, target_os="windows", host_cores=8) == []


def test_resolve_resamples_past_bad_or_colliding_draws(monkeypatch):
    from camoucat import utils

    bad_touch = {
        "navigator.userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:159.0) Gecko/20100101 Firefox/159.0",
        "navigator.appVersion": "5.0 (Windows)",
        "navigator.platform": "Win32",
        "navigator.oscpu": "Windows NT 10.0; Win64; x64",
        "navigator.hardwareConcurrency": 8,
        "navigator.maxTouchPoints": 5,
        "screen.width": 1920,
        "screen.height": 1080,
        "screen.availWidth": 1920,
        "screen.availHeight": 1032,
        "window.outerWidth": 1920,
        "window.outerHeight": 1032,
        "window.devicePixelRatio": 1,
        "screen.colorDepth": 24,
        "webGl:vendor": "Google Inc. (NVIDIA)",
        "webGl:renderer": "ANGLE (NVIDIA, NVIDIA GeForce GTX 980 Direct3D11 vs_5_0 ps_5_0), or similar",
        "webGl:supportedExtensions": ["ANGLE_instanced_arrays"],
        "voices:blockIfNotDefined": True,
        "voices": [{"name": "Microsoft David"}],
        "mediaDevices:enabled": True,
        "fonts": [f"Font{i}" for i in range(20)],
    }
    good_a = {**bad_touch, "navigator.maxTouchPoints": 0, "navigator.hardwareConcurrency": 8}
    good_b = {
        **good_a,
        "navigator.hardwareConcurrency": 12,
        "screen.width": 2560,
        "screen.availWidth": 2560,
        "window.outerWidth": 2560,
    }
    queue = [bad_touch, good_a, good_b]

    def fake_launch_options(**_kwargs):
        item = queue.pop(0)
        return {"env": {"CAMOU_CONFIG_1": json.dumps(item)}}

    monkeypatch.setattr(utils, "launch_options", fake_launch_options)
    sig_a = fingerprint_store.pin_signature(good_a)
    assert sig_a is not None

    with fingerprint_store.avoid_signatures({sig_a}):
        chosen = fingerprint_store.resolve({"os": "windows", "config": {}})
    assert chosen["navigator.hardwareConcurrency"] == 12
    assert chosen["navigator.maxTouchPoints"] == 0


@pytest.mark.asyncio
async def test_batch_50_generated_profiles_all_pass_gatekeeper_with_zero_collisions():
    if not fingerprint_store.can_resolve():
        pytest.skip("Paired Camoucat binary is required for real 50-draw audit")

    gen = FingerprintGenerator()
    seen_signatures: set[str] = set()

    for idx in range(50):
        os_choice = ("windows", "windows", "macos", "linux")[idx % 4]
        bs = await gen.generate_fingerprint({"os": os_choice})
        profile = Profile(name=f"batch-{idx}", browser_settings=bs)
        opts = profile.to_camoufox_launch_options()
        with fingerprint_store.avoid_signatures(seen_signatures):
            pin = fingerprint_store.resolve(opts)

        assert pin, f"Profile #{idx} ({os_choice}) failed to resolve a pin"
        issues = fingerprint_store.validate_pin(pin, target_os=os_choice)
        assert issues == [], f"Profile #{idx} ({os_choice}) failed gatekeeper: {issues}"
        assert pin["navigator.maxTouchPoints"] == 0
        assert pin.get("webGl:renderer"), f"Profile #{idx} ({os_choice}) missing WebGL renderer"

        sig = fingerprint_store.pin_signature(pin)
        assert sig is not None
        assert sig not in seen_signatures, f"Profile #{idx} collided with an earlier profile"
        seen_signatures.add(sig)
