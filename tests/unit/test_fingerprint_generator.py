"""Tests for Camoucat's native Bayesian fpgen fingerprint generation."""

import pytest

from camoufox_pm.core import fingerprint_generator
from camoufox_pm.core.fingerprint_generator import FingerprintGenerator
from camoufox_pm.core.models import BrowserSettings

SAMPLE = {
    "os": "Windows",
    "browser": "Firefox",
    "navigator": {
        "userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:159.0) Firefox/159.0",
        "hardwareConcurrency": 12,
        "deviceMemory": 16,
        "maxTouchPoints": 0,
    },
    "screen": {"width": 2560, "height": 1440},
    "gpu": {"renderer": "GPU A"},
}


@pytest.mark.asyncio
async def test_draws_a_firefox_fingerprint_directly_from_fpgen(monkeypatch):
    calls = []

    def generate(os_name=None, screen=None):
        calls.append((os_name, screen))
        return SAMPLE

    monkeypatch.setattr(fingerprint_generator, "generate_fpgen_fingerprint", generate)
    settings = await FingerprintGenerator().generate_fingerprint({"os": "windows", "region": "us"})

    assert calls == [("windows", None)]
    assert settings.os == "windows"
    assert settings.screen == "2560x1440"
    assert settings.hardware_concurrency == 12
    assert settings.device_memory == 16
    assert settings.fingerprint_source == "fpgen"
    assert settings.fingerprint_preset_id is None
    assert settings.stable_canvas is False
    assert settings.languages[0].startswith("en")
    assert settings.timezone == "America/New_York"
    assert settings.user_agent is None


@pytest.mark.asyncio
async def test_geolocation_is_set_only_for_an_explicit_region(monkeypatch):
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: SAMPLE
    )
    settings = await FingerprintGenerator().generate_fingerprint(
        {"os": "windows", "region": "germany"}
    )

    assert settings.geolocation is not None
    assert "lat" in settings.geolocation and "lon" in settings.geolocation


@pytest.mark.asyncio
async def test_a_profile_with_no_region_has_no_geography(monkeypatch):
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: SAMPLE
    )
    settings = await FingerprintGenerator().generate_fingerprint({"os": "windows"})

    assert settings.timezone is None
    assert settings.geolocation is None
    assert settings.languages == ["en-US", "en"]
    assert settings.hardware_concurrency == 12


@pytest.mark.asyncio
async def test_non_numeric_fpgen_values_do_not_become_fake_hardware(monkeypatch):
    sample = {
        **SAMPLE,
        "navigator": {**SAMPLE["navigator"], "deviceMemory": "undefined"},
    }
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: sample
    )

    settings = await FingerprintGenerator().generate_fingerprint({"os": "windows"})

    assert settings.device_memory is None


@pytest.mark.asyncio
async def test_rotating_keeps_the_os_and_does_not_move_the_profile(monkeypatch):
    sample = {**SAMPLE, "os": "MacOS"}
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: sample
    )
    current = BrowserSettings(os="macos", timezone="Europe/Berlin")

    rotated = await FingerprintGenerator().rotate_fingerprint(current)

    assert rotated.os == "macos"
    assert rotated.timezone is None
    assert rotated.geolocation is None


@pytest.mark.asyncio
async def test_consecutive_devices_do_not_repeat_the_gpu(monkeypatch):
    samples = iter(
        (
            SAMPLE,
            {**SAMPLE, "screen": {"width": 1920, "height": 1080}},
            {**SAMPLE, "gpu": {"renderer": "GPU B"}},
        )
    )
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: next(samples)
    )
    generator = FingerprintGenerator()

    _, first = await generator.generate_device({"os": "windows"})
    _, second = await generator.generate_device({"os": "windows"})

    assert first["gpu"]["renderer"] == "GPU A"
    assert second["gpu"]["renderer"] == "GPU B"


@pytest.mark.asyncio
async def test_a_caller_may_take_whichever_card_is_drawn(monkeypatch):
    asked = 0

    def draw(*_args, **_kw):
        nonlocal asked
        asked += 1
        return {**SAMPLE, "os": "MacOS", "screen": {"width": 1440 + asked, "height": 900}}

    monkeypatch.setattr(fingerprint_generator, "generate_fpgen_fingerprint", draw)
    generator = FingerprintGenerator()

    _, first = await generator.generate_device({"os": "macos"}, any_gpu=True)
    _, second = await generator.generate_device({"os": "macos"}, any_gpu=True)

    # One draw each, the same card both times.
    assert (first["gpu"], second["gpu"], asked) == ({"renderer": "GPU A"},) * 2 + (2,)
    # And the card is not held against the next caller that does want another.
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: SAMPLE
    )
    _, third = await generator.generate_device({"os": "windows"})
    assert third["gpu"] == {"renderer": "GPU A"}


@pytest.mark.asyncio
async def test_an_exact_duplicate_full_sample_is_drawn_again(monkeypatch):
    different = {**SAMPLE, "screen": {"width": 1920, "height": 1080}}
    third = {**SAMPLE, "screen": {"width": 3440, "height": 1440}}
    samples = iter((SAMPLE, different, SAMPLE, third))
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: next(samples)
    )
    generator = FingerprintGenerator()

    _, first = await generator.generate_device({"os": "windows"}, any_gpu=True)
    _, second = await generator.generate_device({"os": "windows"}, any_gpu=True)
    _, last = await generator.generate_device({"os": "windows"}, any_gpu=True)

    assert first == SAMPLE
    assert second == different
    assert last == third


@pytest.mark.asyncio
async def test_windows_touchscreen_samples_are_drawn_again(monkeypatch):
    touch = {**SAMPLE, "navigator": {**SAMPLE["navigator"], "maxTouchPoints": 10}}
    samples = iter((touch, SAMPLE))
    calls = []

    def draw(*args):
        calls.append(args)
        return next(samples)

    monkeypatch.setattr(fingerprint_generator, "generate_fpgen_fingerprint", draw)

    settings, sample = await FingerprintGenerator().generate_device({"os": "windows"})

    assert len(calls) == 2
    assert sample == SAMPLE
    assert settings.max_touch_points == 0


@pytest.mark.asyncio
async def test_non_windows_generation_keeps_canvas_privacy_default(monkeypatch):
    sample = {**SAMPLE, "os": "MacOS"}
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: sample
    )

    settings = await FingerprintGenerator().generate_fingerprint({"os": "macos"})

    assert settings.stable_canvas is False


@pytest.mark.asyncio
async def test_windows_canvas_privacy_choice_is_explicitly_preserved(monkeypatch):
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: SAMPLE
    )

    settings = await FingerprintGenerator().generate_fingerprint(
        {"os": "windows", "stable_canvas": False}
    )

    assert settings.stable_canvas is False


@pytest.mark.asyncio
async def test_windows_generation_rejects_software_gpus_and_fractional_zoom_screens(monkeypatch):
    bad_software = {
        **SAMPLE,
        "gpu": {
            "renderer": "ANGLE (Microsoft, Microsoft Basic Render Driver Direct3D11 vs_5_0 ps_5_0), or similar"
        },
    }
    bad_fractional = {
        **SAMPLE,
        "screen": {"width": 1707, "height": 960},
        "window": {"devicePixelRatio": 1.5, "outerWidth": 1707, "outerHeight": 960},
    }
    good_scaled = {
        **SAMPLE,
        "screen": {"width": 1536, "height": 864},
        "window": {"devicePixelRatio": 1.25, "outerWidth": 1440, "outerHeight": 816},
        "gpu": {
            "renderer": "ANGLE (Intel, Intel(R) Arc(TM) A750 Graphics Direct3D11 vs_5_0 ps_5_0), or similar"
        },
    }
    draws = iter((bad_software, bad_fractional, good_scaled))
    monkeypatch.setattr(
        fingerprint_generator, "generate_fpgen_fingerprint", lambda *_args, **_kw: next(draws)
    )

    settings, sample = await FingerprintGenerator().generate_device({"os": "windows"})

    assert sample == good_scaled
    assert settings.screen == "1536x864"
    assert (settings.window_width, settings.window_height) == (1440, 816)
