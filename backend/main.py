"""Main FastAPI Application for CreditRisk-X.

Integrates all risk prediction, cost optimization, explainability, analytics,
and FAQ chatbot endpoints while serving the dashboard frontend.
"""
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

import config
import database
from model import load_artifacts
import observability
from routes import router
import security

app = FastAPI(
    title="CreditRisk-X — Cost-Sensitive Intelligence Platform API",
    description="Backend API for credit default risk prediction, cost optimization, explainability, and analytics.",
    version="1.0.0",
)

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
_ASSET_EXTENSIONS = {
    ".js", ".css", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif",
    ".ico", ".json", ".map", ".woff", ".woff2", ".ttf", ".txt", ".xml",
}


@app.middleware("http")
async def api_rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    if (path == "/api" or path.startswith("/api/")) and path != "/api/health":
        try:
            security.rate_limit_api(request)
        except HTTPException as exc:
            return JSONResponse(
                status_code=exc.status_code,
                content={
                    "detail": exc.detail,
                    "error_code": "RATE_LIMITED",
                    "error_id": None,
                },
                headers=exc.headers or {},
            )
        response = await call_next(request)
        limit = getattr(request.state, "rate_limit_limit", None)
        remaining = getattr(request.state, "rate_limit_remaining", None)
        if limit is not None and "X-RateLimit-Limit" not in response.headers:
            response.headers["X-RateLimit-Limit"] = str(limit)
        if remaining is not None and "X-RateLimit-Remaining" not in response.headers:
            response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response
    return await call_next(request)


# CORS middleware restricted to explicit allowlisted origins (outermost layer)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Employee-Key"],
)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    path = request.url.path
    if exc.status_code == 404:
        suffix = Path(path).suffix.lower()
        is_api_or_health = path.startswith("/api/") or path == "/api" or path == "/health"
        is_asset = suffix in _ASSET_EXTENSIONS
        if not is_api_or_health and not is_asset:
            not_found_file = FRONTEND_DIR / "404.html"
            if not_found_file.is_file():
                return FileResponse(not_found_file, status_code=404, media_type="text/html")
            return HTMLResponse(
                "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'><title>404 — Page Not Found</title></head>"
                "<body><h1>404 — Page Not Found</h1><p>The requested page could not be found.</p>"
                "<a href='/'>Return to Abhaya</a></body></html>",
                status_code=404,
            )

    error_code = "RATE_LIMITED" if exc.status_code == 429 else f"HTTP_{exc.status_code}"
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": exc.detail,
            "error_code": error_code,
            "error_id": None,
        },
        headers=exc.headers or None,
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    clean_errors = []
    messages = []
    for err in exc.errors():
        loc_parts = [str(p) for p in err.get("loc", []) if p != "body"]
        field_name = ".".join(loc_parts) if loc_parts else "request"
        msg = str(err.get("msg", "Invalid value"))
        clean_errors.append({
            "field": field_name,
            "message": msg,
            "type": str(err.get("type", "value_error")),
        })
        messages.append(f"{field_name}: {msg}")
    detail_text = "; ".join(messages[:3]) if messages else "Request validation failed."
    return JSONResponse(
        status_code=422,
        content={
            "detail": detail_text,
            "errors": clean_errors,
            "error_code": "VALIDATION_ERROR",
            "error_id": None,
        },
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    error_id = observability.capture_exception(
        exc,
        path=request.url.path,
        method=request.method,
        status_code=500,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "An unexpected internal error occurred. Please try again later.",
            "error_code": "INTERNAL_SERVER_ERROR",
            "error_id": error_id,
        },
    )

# Mount core API routes
app.include_router(router)


@app.on_event("startup")
def startup_event():
    """Load model artifacts and initialize database connection on startup."""
    try:
        load_artifacts()
    except Exception as e:
        print(f"[WARNING] Could not load model artifacts on startup: {e}")

    try:
        database.get_client()
    except Exception as e:
        print(f"[WARNING] MySQL connection skipped or failed: {e}")


# Root check
@app.get("/health")
def root_health():
    """Top-level health check."""
    return {"status": "ok", "app": "CreditRisk-X", "port": config.PORT}


@app.api_route(
    "/api",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    include_in_schema=False,
)
@app.api_route(
    "/api/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    include_in_schema=False,
)
async def api_not_found(path: str = ""):
    """Ensure unknown /api and /api/* routes always return JSON 404 rather than falling through to StaticFiles."""
    raise StarletteHTTPException(status_code=404, detail="API endpoint not found.")


class _FrontendStaticFiles(StaticFiles):
    """Serve SPA/static assets while returning JSON 404 for missing asset files."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 404 and Path(path).suffix.lower() in _ASSET_EXTENSIONS:
            raise StarletteHTTPException(status_code=404, detail="Asset not found.")
        return response


# Static Frontend Mounting
if FRONTEND_DIR.exists():
    app.mount("/", _FrontendStaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=config.HOST, port=config.PORT, reload=True)
