"""Verify native Camoucat fpgen fingerprint generation, coherence, and replay."""

import json
from unittest.mock import patch

from camoufox import coherence, utils, webgl

from camoufox_pm.core import fingerprint_store, host_device
from camoufox_pm.core.fingerprint_generator import generate_fpgen_fingerprint
from camoufox_pm.core.models import Profile


def test_native_camoucat_1920x1080_identity_is_coherent_and_has_no_chrome_webgl():
    real_host_gpu = (
        "Google Inc. (NVIDIA)",
        "ANGLE (NVIDIA, NVIDIA GeForce GTX 980 Direct3D11 vs_5_0 ps_5_0), or similar",
    )
    sample = generate_fpgen_fingerprint("windows", "1920x1080")
    assert sample["screen"]["width"] == 1920
    assert sample["screen"]["height"] == 1080
    assert "_modern_config" not in sample

    profile = Profile(name="native-1080p")
    launch_opts = profile.to_camoufox_launch_options()
    assert "firefox_user_prefs" not in launch_opts

    with (
        patch.object(utils, "launch_path", return_value="/fake/camoucat-bin"),
        patch.object(utils, "selected_launch_path", return_value="/fake/camoucat-bin"),
        patch.object(utils, "get_path", return_value="/fake"),
        patch.object(utils, "ensure_browser_profile_dir", return_value=None),
        patch.object(utils, "warn_if_package_outdated", return_value=None),
        patch.object(utils, "add_default_addons", return_value=None),
        patch.object(utils, "resolve_verstr", return_value="159.0-beta.48"),
        patch.object(utils, "warn_if_executable_predates_playwright", return_value=None),
        patch.object(utils, "validate_config", return_value=None),
        patch.object(utils, "_host_os_key", return_value="win"),
        patch.object(utils, "host_gpu", return_value=real_host_gpu),
        patch.object(
            utils,
            "get_env_vars",
            side_effect=lambda cfg, *a, **k: {"CAMOU_CONFIG_1": json.dumps(cfg)},
        ),
        patch.object(
            utils,
            "get_pref_env_vars",
            side_effect=lambda prefs: {"PREFS_JSON": json.dumps(prefs)},
        ),
    ):
        pinned = fingerprint_store.resolve(launch_opts, fpgen_fingerprint=sample)

        assert pinned["screen.width"] == 1920
        assert pinned["screen.height"] == 1080
        assert pinned["window.devicePixelRatio"] == 1
        assert "cpu:arch" in pinned and "cpu:manufacturer" in pinned
        assert coherence.validate(pinned, "win") == []
        assert not webgl.is_software_renderer(pinned["webGl:renderer"])

        # Same-OS Windows launch drops pinned GPU/CPU so Camoucat uses real host GPU
        # with zero canvas noise while keeping 1920x1080 screen and normal window.
        with (
            patch.object(host_device, "host_os", return_value="windows"),
            patch.object(host_device, "screen", return_value=(3840, 1200)),
        ):
            replay = {**launch_opts, "config": dict(pinned)}
            replay.pop("screen", None)
            host_device.keep_its_screen(replay, "windows")
            assert "webGl:renderer" not in replay["config"]
            assert "cpu:manufacturer" not in replay["config"]
            assert (replay["config"]["screen.width"], replay["config"]["screen.height"]) == (
                1920,
                1080,
            )
            assert (
                replay["config"]["window.outerWidth"],
                replay["config"]["window.outerHeight"],
            ) == (1880, 992)

            resolved = utils.launch_options(
                os="windows",
                config=replay["config"],
                fingerprint_preset=replay["fingerprint_preset"],
                headless=False,
                geoip=False,
                i_know_what_im_doing=True,
            )
            final_cfg = json.loads(resolved["env"]["CAMOU_CONFIG_1"])
            final_prefs = json.loads(resolved["env"]["PREFS_JSON"])

            assert coherence.validate(final_cfg, "win") == []
            assert final_cfg["webGl:renderer"] == real_host_gpu[1]
            assert final_prefs.get("layout.css.devPixelsPerPx") == "1"
            assert "privacy.fingerprintingProtection" not in final_prefs
            assert "privacy.baselineFingerprintingProtection.overrides" not in final_prefs
            exts = set(final_cfg.get("webGl:supportedExtensions") or []) | set(
                final_cfg.get("webGl2:supportedExtensions") or []
            )
            assert not (
                exts
                & {
                    "EXT_disjoint_timer_query",
                    "EXT_disjoint_timer_query_webgl2",
                    "KHR_parallel_shader_compile",
                }
            )
