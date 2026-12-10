from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from backend.routes.email_routes import router
from backend.routes.schedule_routes import router as schedule_router
from backend.routes.followup_routes import router as followup_router
from backend.routes.auth_routes import router as auth_router
from backend.routes.account_routes import router as account_router
from backend.routes.analytics_routes import router as analytics_router
from backend.routes.reply_routes import router as reply_router
from backend.routes.inbox_routes import router as inbox_router
from backend.routes.template_routes import router as template_router
from backend.routes.avatar_routes import router as avatar_router
from backend.routes.tracking_routes import router as tracking_router
from backend.routes.smartreach_routes import router as smartreach_router
from backend.routes.assistant_routes import router as assistant_router
from backend.routes.inbox_analysis_routes import router as inbox_analysis_router
from backend.database import init_db
from backend.admin import models as _admin_models  # noqa: F401  (register admin tables)
from backend.admin.routes_core import auth_router as admin_auth_router, router as admin_router
from backend.admin.routes_ops import router as admin_ops_router
from backend.admin import telemetry
from backend.admin.security import bootstrap_first_admin
from backend.scheduler import start_scheduler, shutdown_scheduler
from backend.sessions import SessionMiddleware
from backend.gmail_auth import ReadScopeRequiredError
from backend.tenancy import legacy_owner_email


from backend import config as _config

if _config.IS_PRODUCTION:
    _problems = _config.production_problems()
    if _problems:
        raise RuntimeError("Refusing to start in production:\n - " + "\n - ".join(_problems))

app = FastAPI(
    title="MailGenie AI",
    description="AI-powered Gmail Email Automation",
    version="1.0.0",
    # No public API docs/schema in production.
    docs_url=None if _config.IS_PRODUCTION else "/docs",
    redoc_url=None if _config.IS_PRODUCTION else "/redoc",
    openapi_url=None if _config.IS_PRODUCTION else "/openapi.json",
)

init_db()
telemetry.install_error_logging()

app.include_router(router)
app.include_router(schedule_router)
app.include_router(followup_router)
app.include_router(auth_router)
app.include_router(account_router)
app.include_router(analytics_router)
app.include_router(reply_router)
app.include_router(inbox_router)
app.include_router(template_router)
app.include_router(avatar_router)
app.include_router(tracking_router)
app.include_router(smartreach_router)
app.include_router(assistant_router)
app.include_router(inbox_analysis_router)
app.include_router(admin_auth_router)
app.include_router(admin_router)
app.include_router(admin_ops_router)


@app.on_event("startup")
def _on_startup():
    try:  # give pre-existing emails their status events (idempotent, no network)
        from backend.database import SessionLocal
        from backend import email_status
        _db = SessionLocal()
        try:
            email_status.backfill(_db, legacy_owner_email(_db))
        finally:
            _db.close()
    except Exception as exc:
        print(f"[startup] status backfill skipped: {exc}")
    try:
        from backend.database import SessionLocal as _SL
        _d = _SL()
        try:
            bootstrap_first_admin(_d)
        finally:
            _d.close()
        telemetry.backfill_users()
    except Exception as exc:
        print(f"[startup] admin setup skipped: {exc}")
    start_scheduler()


@app.on_event("shutdown")
def _on_shutdown():
    shutdown_scheduler()


@app.exception_handler(ReadScopeRequiredError)
async def _read_scope_required(request, exc):
    return JSONResponse({"detail": str(exc), "code": "read_scope_required"}, status_code=403)


@app.exception_handler(Exception)
async def _unhandled(request, exc):
    telemetry.record_error("ERROR", "unhandled", f"{type(exc).__name__}: {exc}", path=request.url.path, status_code=500, exc=exc)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


@app.middleware("http")
async def _log_server_errors(request, call_next):
    response = await call_next(request)
    if response.status_code >= 500 and not request.url.path.startswith("/static"):
        telemetry.record_error("ERROR", "http", f"{request.method} {request.url.path} -> {response.status_code}",
                               path=request.url.path, status_code=response.status_code)
    return response


@app.middleware("http")
async def _security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if _config.IS_PRODUCTION:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"  # independent of the working directory


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"status": "ok"}


app.add_middleware(SessionMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1024)   # JS/CSS/JSON shrink ~70-80%


@app.middleware("http")
async def static_cache_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/") and response.status_code == 200:
        # Versioned URLs (?v=N) change whenever the file does, so they can be cached for a week;
        # anything else is revalidated (a cheap 304 via ETag) on each use.
        response.headers.setdefault(
            "Cache-Control", "public, max-age=604800" if "v=" in request.url.query else "no-cache")
    return response


app.mount(
    "/static",
    StaticFiles(directory=str(FRONTEND_DIR)),
    name="static"
)


@app.get("/")
def home():

    return FileResponse(
        FRONTEND_DIR / "index.html"
    )


@app.get("/privacy", include_in_schema=False)
def privacy_page():
    return FileResponse(FRONTEND_DIR / "legal" / "privacy.html")


@app.get("/terms", include_in_schema=False)
def terms_page():
    return FileResponse(FRONTEND_DIR / "legal" / "terms.html")


@app.get("/admin", include_in_schema=False)
def admin_panel():
    return FileResponse(FRONTEND_DIR / "admin" / "index.html", headers={
        "Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
    })
