"""PyInstaller entry point: double-click opens the native desktop window."""
if __name__ == "__main__":
    # PyInstaller's override routes worker/resource-tracker invocations away
    # from desktop startup. Dependencies can spawn these helpers on macOS too.
    from multiprocessing import freeze_support

    freeze_support()

    import sys

    if sys.argv[1:] == ["--sync-recovery-verify"]:
        from camoufox_pm.sync.recovery import recovery_worker_main

        raise SystemExit(recovery_worker_main())

    # The SDK re-enters sys.executable with its host_rendering module and exchanges
    # JSON over pipes. A frozen executable otherwise opens another desktop.
    if sys.argv[1:2] == ["-m"] and sys.argv[2:3] in (
        ["camoucore.camoucat.host_rendering"],
        ["camoucore.camoufox.host_rendering"],
        ["camoucat.host_rendering"],
    ):
        import runpy

        module = sys.argv[2]
        sys.argv = [sys.argv[0]]
        runpy.run_module(module, run_name="__main__", alter_sys=True)
        raise SystemExit(0)

    from camoufox_pm.desktop import finish_packaged_desktop, main

    main()
    finish_packaged_desktop()
