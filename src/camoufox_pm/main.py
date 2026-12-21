"""Camoufox Profile Manager REST API."""

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger

from camoufox_pm import __version__
from camoufox_pm.api.dependencies import (
    require_auth,
    set_profile_manager,
    set_scheduler,
    set_storage_manager,
)
from camoufox_pm.api.errors import install_error_handlers
from camoufox_pm.api.middleware.access import AccessMiddleware
from camoufox_pm.api.middleware.logging import LoggingMiddleware
from camoufox_pm.api.middleware.maintenance import MaintenanceMiddleware
from camoufox_pm.api.models.system import ErrorResponse, HealthResponse
from camoufox_pm.api.routes import (
    access,
    account_library,
    auth,
    auto_onboarding,
    automation,
    cookies,
    extensions,
    groups,
    onboarding,
    profiles,
    proxies,
    recovery,
    rpa_onboarding,
    runtime,
    saved_filters,
    schedules,
    sync,
    system,
    templates,
    workflows,
)
from camoufox_pm.config import get_settings
from camoufox_pm.core.bootstrap import apply_configured_admin
from camoufox_pm.core.database import StorageManager
from camoufox_pm.core.legacy_backups import remove_legacy_backups
from camoufox_pm.core.maintenance import MaintenanceBlocked, MaintenanceGate
from camoufox_pm.core.onboarding import OnboardingError
from camoufox_pm.core.profile_cache import trim_existing_profiles
from camoufox_pm.core.profile_manager import ProfileManager
from camoufox_pm.core.scheduler import TaskScheduler

settings = get_settings()
maintenance_gate = MaintenanceGate(
    Path(settings.db_path).parent / "update-control" / "maintenance.sqlite3"
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize shared resources on startup and clean up on shutdown."""
    logger.info("Starting Camoufox Profile Manager API...")

    if maintenance_gate.blocked:
        raise MaintenanceBlocked(
            "An interrupted update requires recovery before opening application data"
        )
    storage_manager = StorageManager(settings.db_path)
    profile_manager = None
    scheduler = None
    sync_task = None
    cache_task = None
    monitor_task = None
    try:
        with maintenance_gate.operation():
            maintenance_gate.register_manager()
            await storage_manager.initialize()
            # The deployment's environment, when it names an administrator, wins
            # over whatever password the database happens to hold. This is the
            # server-side recovery path for a forgotten local password.
            await apply_configured_admin(storage_manager, settings)
            try:
                from camoufox_pm.automation import config_files

                config_files.ensure_defaults()
            except Exception as exc:  # noqa: BLE001 - defaults never block startup
                logger.warning(f"Automation defaults were not written: {exc}")
            data_dir = str(Path(settings.db_path).parent)
            profile_manager = ProfileManager(storage_manager, data_dir)
            await profile_manager.initialize()
            set_storage_manager(storage_manager)
            set_profile_manager(profile_manager)
            # The casual browser of the RPA onboarding page keeps nothing: what an
            # unclean exit left of it is removed before one can be opened again.
            from camoufox_pm.core.rpa_onboarding import firefox as casual_browser

            casual_browser.of(profile_manager.data_dir).sweep()
            # What happens after Onboard is pressed is written to a file of its own.
            from camoufox_pm.core.rpa_onboarding import trail as onboarding_trail

            onboarding_trail.open_in(Path(settings.db_path).parent)
            # Each onboarding's log is handed to the RPA platform once it is over.
            # Begun before the queue goes on, so that no run of this start is
            # taken for one a forced quit cut short.
            from camoufox_pm.core.rpa_onboarding import log_upload

            await log_upload.start(profile_manager, Path(settings.db_path).parent)
            sync.set_sync_directory(
                Path(settings.db_path).expanduser().resolve().parent / "sync-control"
            )

            def sync_runtime():
                from camoufox_pm.sync.runtime import SyncRuntime

                return SyncRuntime(profile_manager, maintenance_gate)

            sync.set_sync_runtime_factory(sync_runtime)

            # Profile backups were retired: nothing makes, lists or prunes them
            # any more, so the archives an earlier version left are removed here.
            removed, freed = await asyncio.to_thread(remove_legacy_backups, Path(data_dir))
            if removed:
                logger.info(
                    f"Removed {removed} profile backups left by an earlier version "
                    f"({freed / 1024 / 1024:.0f} MB freed)"
                )

            from camoufox_pm.core.onboarding_queue import of as onboarding_queue_of

            await onboarding_queue_of(profile_manager).recover()
            scheduler = TaskScheduler(storage_manager, profile_manager)
            scheduler.maintenance_gate = maintenance_gate
            await scheduler.start()
            set_scheduler(scheduler)
            from camoufox_pm.core.sync_background import sync_queue_worker

            sync_task = asyncio.create_task(
                sync_queue_worker(profile_manager, maintenance_gate), name="profile-sync"
            )

            async def trim_profile_caches():
                # Profiles filled before the browser had a cache limit stay large
                # until something trims them: a closed browser evicts nothing.
                try:
                    result = await trim_existing_profiles(
                        profile_manager, settings.browser_cache_mb, maintenance_gate
                    )
                except Exception as exc:
                    logger.warning(f"Trimming profile caches failed: {exc}")
                    return
                if result and result[0]:
                    logger.info(
                        f"Trimmed the browser caches of {result[0]} profiles "
                        f"({result[1] / 1024 / 1024:.0f} MB freed)"
                    )

            cache_task = asyncio.create_task(trim_profile_caches(), name="profile-cache-trim")
            from camoufox_pm.automation.background import monitor_loop

            monitor_task = asyncio.create_task(monitor_loop(storage_manager), name="platform-monitor")
        logger.info("API ready")
        yield
    finally:
        # This also runs when startup fails, so a failed desktop launch leaves
        # neither a heartbeat nor a recovery task holding the database open.
        logger.info("Shutting down API...")
        try:
            if cache_task is not None:
                cache_task.cancel()
                with suppress(asyncio.CancelledError):
                    await cache_task
            if monitor_task is not None:
                monitor_task.cancel()
                with suppress(asyncio.CancelledError):
                    await monitor_task
            if sync_task is not None:
                sync_task.cancel()
                with suppress(asyncio.CancelledError):
                    await sync_task
            if scheduler is not None:
                await scheduler.stop()
            if profile_manager is not None:
                from camoufox_pm.core.rpa_onboarding import firefox as casual_browser

                await casual_browser.shutdown()
                from camoufox_pm.core.rpa_onboarding import watch as onboarding_watch

                await onboarding_watch.shutdown()
                from camoufox_pm.core.onboarding_queue import of as onboarding_queue_of

                await onboarding_queue_of(profile_manager).shutdown()
                # After the two above, whose last lines belong to the runs: every
                # run not packed yet is kept to be sent at the next start.
                from camoufox_pm.core.rpa_onboarding import log_upload

                await log_upload.stop()
                # Stop renewal before releasing any of this instance's leases.
                await profile_manager.browser_sessions.stop_heartbeat()
                try:
                    await profile_manager.browser_sessions.close_all()
                except Exception as exc:
                    logger.warning(f"Failed to close browsers on shutdown: {exc}")
                await profile_manager.release_all_leases()
        finally:
            try:
                from camoufox_pm.automation.engine import engine

                engine.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"Automation engine did not stop cleanly: {exc}")
            sync.set_sync_runtime_factory(None)
            sync.set_sync_directory(None)
            await storage_manager.close()
            maintenance_gate.unregister_manager()


app = FastAPI(
    title="Camoufox Profile Manager API",
    description=(
        "Self-hosted, open-source antidetect browser profile manager built on "
        "Camoufox. Manage profiles and groups, generate fingerprints, launch the "
        "browser, and drive everything over a REST API.\n\n"
        "Endpoints live under `/api/v1`. The unversioned `/api/...` paths from "
        "before 0.2 keep working as aliases but are left out of this schema; "
        "see the stability contract in `docs/api.md`."
    ),
    version=__version__,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
    responses={"4XX": {"model": ErrorResponse}, "5XX": {"model": ErrorResponse}},
)
install_error_handlers(app)


@app.exception_handler(OnboardingError)
async def _onboarding_error(_request, exc: OnboardingError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {"code": exc.code, "message": str(exc), "details": None},
            "detail": str(exc),
        },
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    # Auth is via the X-API-Key header, not cookies; credentialed CORS would also
    # be rejected by browsers when combined with the wildcard method/header lists.
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(LoggingMiddleware)
app.add_middleware(AccessMiddleware)
app.add_middleware(MaintenanceMiddleware, gate=maintenance_gate)

# Session-or-API-key guard; a no-op when neither users nor CPM_API_KEY exist.
protected = [Depends(require_auth)]
# /api/v1 is the canonical prefix. The same routers are also served under the
# pre-0.2 unversioned /api so existing scripts keep working; those copies are
# left out of the schema so a generated client sees each operation once.
for _prefix, _in_schema in (("/api/v1", True), ("/api", False)):
    # Unguarded on purpose: login has to work logged out, and /auth/session is
    # how the UI decides whether to show the login screen.
    app.include_router(
        auth.router,
        prefix=_prefix,
        tags=["Auth"],
        include_in_schema=_in_schema,
    )
    app.include_router(
        sync.router,
        prefix=_prefix,
        tags=["Sync"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    app.include_router(
        access.router,
        prefix=_prefix,
        tags=["Access"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    app.include_router(
        onboarding.router,
        prefix=_prefix,
        tags=["Claude Team"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    app.include_router(
        auto_onboarding.router,
        prefix=_prefix,
        tags=["Auto onboarding"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    app.include_router(
        rpa_onboarding.router,
        prefix=_prefix,
        tags=["RPA onboarding"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    app.include_router(
        automation.router,
        prefix=_prefix,
        tags=["Automation"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    app.include_router(
        profiles.router,
        prefix=_prefix,
        tags=["Profiles"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    app.include_router(
        groups.router,
        prefix=_prefix,
        tags=["Groups"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    app.include_router(
        schedules.router,
        prefix=_prefix,
        tags=["Schedules"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    app.include_router(
        system.router,
        prefix=_prefix,
        tags=["System"],
        dependencies=protected,
        include_in_schema=_in_schema,
    )
    for _router in (recovery.router, runtime.router, proxies.router, workflows.router):
        app.include_router(
            _router,
            prefix=_prefix,
            tags=["System"],
            dependencies=protected,
            include_in_schema=_in_schema,
        )
    for _router, _tag in (
        (account_library.router, "Account library"),
        (cookies.router, "Cookies"),
        (extensions.router, "Extensions"),
        (templates.router, "Templates"),
        (saved_filters.router, "Saved views"),
    ):
        app.include_router(
            _router,
            prefix=_prefix,
            tags=[_tag],
            dependencies=protected,
            include_in_schema=_in_schema,
        )


@app.get(
    "/health",
    tags=["System"],
    response_model=HealthResponse,
    operation_id="health_check",
    summary="Report API and database health.",
)
async def health_check():
    """Report API and database health. Unversioned so probes survive API versions."""
    from camoufox_pm.api.dependencies import get_profile_manager

    try:
        profile_mgr = get_profile_manager()
        profiles_list = await profile_mgr.list_profiles()
        return HealthResponse(
            status="healthy",
            api_version=__version__,
            database="connected",
            profiles_count=None
            if await profile_mgr.storage.count_users() or get_settings().api_key
            else len(profiles_list),
        )
    except Exception:
        # 503 rather than a healthy-looking 200, so load balancers and container
        # healthchecks see the failure without parsing the body.
        return JSONResponse(
            status_code=503,
            content=HealthResponse(
                status="unhealthy",
                api_version=__version__,
                database="disconnected",
                profiles_count=0,
            ).model_dump(),
        )


def _webui_dir() -> Path | None:
    """Locate the bundled static web UI, if present.

    Looks at ``CPM_WEBUI_DIR``, then the package's ``webui/`` directory (populated
    by ``scripts/build_webui.py``), then ``web/out`` for running from source.
    """
    candidates = [
        settings.webui_dir,
        str(Path(__file__).parent / "webui"),
        "web/out",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_dir():
            return Path(candidate)
    return None


# Serve the web UI on the same origin as the API when a build is available;
# otherwise redirect the root to the API docs. Mounted last so /api and /health
# and /docs take precedence over the catch-all static mount.
_webui = _webui_dir()
if _webui is not None:
    app.mount("/", StaticFiles(directory=str(_webui), html=True), name="webui")
    logger.info(f"Serving web UI from {_webui}")
else:

    @app.get("/", include_in_schema=False)
    async def root():
        """Redirect to the API documentation when no web UI is bundled."""
        return RedirectResponse(url="/docs")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "camoufox_pm.main:app",
        host=settings.host,
        port=settings.port,
        reload=True,
        log_level="info",
    )
