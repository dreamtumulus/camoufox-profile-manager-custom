"""PyInstaller entry point: double-click opens the native desktop window."""
if __name__ == "__main__":
    # PyInstaller's override routes worker/resource-tracker invocations away
    # from desktop startup. Dependencies can spawn these helpers on macOS too.
    from multiprocessing import freeze_support

    freeze_support()

    import sys

    if sys.argv[1:2] == ["--engine-host"]:
        from camoufox_pm.automation.host import host_main

        raise SystemExit(host_main(sys.argv[2:]))

    if sys.argv[1:2] == ["--engine-launch"]:
        from camoufox_pm.automation.host import launch_main

        raise SystemExit(launch_main(sys.argv[2]))

    if sys.argv[1:3] in (
        ["-m", "camoufox.host_rendering"],
        ["-m", "camoucat.host_rendering"],
        ["-m", "camoucore.camoucat.host_rendering"],
    ):
        # Camoufox probes the host GPU through one of the module names above (request on
        # stdin, answer on stdout). Frozen, sys.executable is this app: without this branch each probe opened
        # a second desktop window and the browser launch waited for the probe to time out.
        import runpy

        module = sys.argv[2]
        sys.argv = [sys.argv[0]]
        runpy.run_module(module, run_name="__main__", alter_sys=True)
        raise SystemExit(0)

    if sys.argv[1:] == ["--sync-recovery-verify"]:
        from camoufox_pm.sync.recovery import recovery_worker_main

        raise SystemExit(recovery_worker_main())

    if sys.argv[1:] == ["--smoke-browser-ready"]:
        import json
        import os
        import traceback
        from pathlib import Path

        report_path = os.environ.get("CPM_SMOKE_REPORT")
        error_path = os.environ.get("CPM_SMOKE_ERROR")
        try:
            from camoucore import geolocation
            from camoufox import multiversion, pkgman
            from camoufox.browser_pin import load_pin

            from camoufox_pm.core import browser_install
            from camoufox_pm.core.browser_install import (
                browser_resources_ready,
                ensure_browser_ready,
                geoip_lookup_works,
                installed_browser,
            )
            from camoufox_pm.core.bundled_browser import (
                configure_browser_cache,
                provision_bundled_browser,
            )

            smoke_root = os.environ.get("CPM_SMOKE_CACHE_ROOT")
            if smoke_root:
                # Mirror real per-OS caches where camoucat and camoucore/geoip live apart.
                root = Path(smoke_root).expanduser().resolve()
                browser_root = root / "camoucat"
                geoip_root = root / "camoucore" / "geoip"
                pkgman.PKGMAN.install_dir = browser_root
                pkgman.INSTALL_DIR = browser_root
                multiversion.INSTALL_DIR = browser_root
                multiversion.BROWSERS_DIR = browser_root / "browsers"
                multiversion.CONFIG_FILE = browser_root / "config.json"
                multiversion.REPO_CACHE_FILE = browser_root / "repo_cache.json"
                multiversion.COMPAT_FLAG = browser_root / ".0.5_FLAG"
                geolocation.GEOIP_DIR = geoip_root
                geolocation.MMDB_DIR = geoip_root / "mmdb"
                geolocation.GEOIP_CONFIG = geoip_root / "config.yml"
                browser_install._geoip_check = None
            else:
                configure_browser_cache()

            provision_bundled_browser()
            installed, version = installed_browser()
            pin = load_pin()
            resources = browser_resources_ready()
            geoip_ok = geoip_lookup_works()
            ensure_browser_ready()

            # Verify native Camoucat fpgen fingerprint generation + coherence (no Chrome WebGL).
            from camoufox import coherence

            from camoufox_pm.core import fingerprint_generator, fingerprint_store
            from camoufox_pm.core.models import Profile

            sample = fingerprint_generator.generate_fpgen_fingerprint("windows", "1920x1080")
            profile = Profile(name="smoke-native")
            resolved_pin = fingerprint_store.resolve(
                profile.to_camoufox_launch_options(), fpgen_fingerprint=sample
            )
            violations = [
                f"{v.rule}: {v.detail}" for v in coherence.validate(resolved_pin, "win")
            ]
            webgl_exts = set(resolved_pin.get("webGl:supportedExtensions") or []) | set(
                resolved_pin.get("webGl2:supportedExtensions") or []
            )
            chrome_only_exts = sorted(
                webgl_exts
                & {
                    "EXT_disjoint_timer_query",
                    "EXT_disjoint_timer_query_webgl2",
                    "KHR_parallel_shader_compile",
                }
            )
            payload = {
                "installed": installed,
                "version": version,
                "pinned": pin.spec if pin else None,
                "resources_ready": resources,
                "geoip_ok": geoip_ok,
                "pkgman_module": pkgman.__name__,
                "browser_dir": str(multiversion.MULTIVERSION.install_dir),
                "geoip_dir": str(geolocation.GEOIP_DIR),
                "wrong_geoip_exists": (multiversion.MULTIVERSION.install_dir / "geoip").exists(),
                "native_screen": f"{resolved_pin.get('screen.width')}x{resolved_pin.get('screen.height')}",
                "native_dpr": resolved_pin.get("window.devicePixelRatio"),
                "native_renderer": resolved_pin.get("webGl:renderer"),
                "native_coherence_violations": violations,
                "chrome_only_webgl_exts": chrome_only_exts,
            }
            if report_path:
                Path(report_path).write_text(json.dumps(payload), encoding="utf-8")
            elif sys.stdout is not None:
                print(json.dumps(payload))
            raise SystemExit(0)
        except Exception:
            if error_path:
                Path(error_path).write_text(traceback.format_exc(), encoding="utf-8")
            elif sys.stderr is not None:
                traceback.print_exc()
            raise SystemExit(1) from None

    from camoufox_pm.desktop import finish_packaged_desktop, main

    main()
    finish_packaged_desktop()
