import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# Load environment variables before any service imports
load_dotenv()

from services.cache import cache  # noqa: E402
from core.compas_core import run_compas_scan  # noqa: E402
from utils.db import save_scan_results  # noqa: E402
from models.models import HealthCheckResponse, ScanResponse  # noqa: E402
from services.observability import (  # noqa: E402
    add_breadcrumb,
    capture_exception,
    init_sentry,
    setup_observability,
    track_scan_event,
)

# Detect environment for security-sensitive behavior
IS_PRODUCTION = os.environ.get("VERCEL_ENV") == "production"

# Initialize Sentry BEFORE creating the FastAPI app (required for auto-detection)
init_sentry()


# --- Lifespan (replaces deprecated on_event) ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage startup and shutdown of application services."""
    await cache.connect()
    yield
    await cache.close()


# --- App Initialization ---
app = FastAPI(
    title="CompasScan API",
    description="AI-first competitive intelligence tool powered by Gemini and Brave Search",
    version="2.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    redirect_slashes=False,
    lifespan=lifespan,
)

# API router — Vercel routes /api/* here but strips the /api prefix,
# so we re-add it so internal paths match external URLs.
api_router = APIRouter(prefix="/api")

# --- CORS ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Observability ---
observability_status = setup_observability(app)


# --- Middleware: restore root_path for OpenAPI schema in Vercel ---
@app.middleware("http")
async def set_root_path_for_vercel(request, call_next):
    """Ensure OpenAPI schema URLs are correct when served behind /api/* on Vercel."""
    if request.url.path.startswith("/api/"):
        request.scope["root_path"] = "/api"
    return await call_next(request)


# --- Exception Handlers ---

@app.exception_handler(HTTPException)
async def http_exception_handler(request, exc):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "status": "error",
            "message": exc.detail,
            "debug": str(exc) if not IS_PRODUCTION else None,
        },
    )


@app.exception_handler(Exception)
async def general_exception_handler(request, exc):
    return JSONResponse(
        status_code=500,
        content={
            "status": "error",
            "message": "Internal server error processing request.",
            "debug": str(exc) if not IS_PRODUCTION else None,
        },
    )


# --- Core scan service function (single source of truth) ---

async def _execute_scan(brand: str) -> ScanResponse:
    """
    Execute a full competitor scan for the given brand.

    Strategy (AI-First with fallback):
    1. Query Gemini 2.0 Flash for structured competitor candidates.
    2. Validate and classify candidates (HDA / LDA / discard).
    3. Persist results to Supabase (non-critical — failures produce warnings only).

    Args:
        brand: Brand name (e.g. 'Hulu') or domain (e.g. 'hulu.com').

    Returns:
        ScanResponse with HDA/LDA competitors, discarded candidates, and optional warnings.
    """
    warnings: list[str] = []

    try:
        add_breadcrumb(
            f"Starting competitor scan for: {brand}", category="scan", level="info"
        )

        scan_report, brand_context = await run_compas_scan(brand)

        total_competitors = len(scan_report.HDA_Competitors) + len(
            scan_report.LDA_Competitors
        )

        add_breadcrumb(
            f"Scan completed: {total_competitors} competitors found",
            category="scan",
            level="info",
            data={
                "hda_count": len(scan_report.HDA_Competitors),
                "lda_count": len(scan_report.LDA_Competitors),
                "discarded": len(scan_report.Discarded_Candidates),
            },
        )

        # Persist to database (optional — does not block the response)
        if os.environ.get("SUPABASE_URL"):
            try:
                save_scan_results(brand, scan_report.model_dump())
                add_breadcrumb(
                    "Results saved to database", category="database", level="info"
                )
            except Exception as db_error:
                print(f"⚠️ Database persistence failed (non-critical): {db_error}")
                warnings.append("Could not save to database (continuing with scan)")
                add_breadcrumb(
                    "Database save failed",
                    category="database",
                    level="warning",
                    data={"error": str(db_error)},
                )
        else:
            print("ℹ️ Supabase not configured. Skipping persistence.")

        track_scan_event(
            brand=brand,
            competitors_found=total_competitors,
            strategy="ai_first",
            success=True,
        )

        return ScanResponse(
            status="success",
            target=brand,
            data=scan_report,
            message="Scan completed successfully.",
            warnings=warnings if warnings else None,
            brand_context=brand_context,
        )

    except Exception as e:
        print(f"❌ Critical error in scan: {e}")
        capture_exception(
            e, brand=brand, endpoint="_execute_scan", error_type=type(e).__name__
        )
        track_scan_event(
            brand=brand, competitors_found=0, strategy="unknown", success=False
        )
        raise HTTPException(status_code=500, detail="Error processing competitor scan.")


# --- Endpoints ---

@api_router.get(
    "/scan",
    response_model=ScanResponse,
    summary="Scan competitors for a brand",
)
async def scan_competitors(
    brand: str = Query(
        ...,
        description="Brand name or URL to scan (e.g. 'Hulu' or 'hulu.com')",
        min_length=2,
        example="Hulu",
    ),
):
    """
    Scan and identify competitors for a given brand.

    **AI-First strategy:**
    1. Queries Gemini 2.0 Flash to get structured competitor candidates (HDA/LDA).
    2. Falls back to Brave Search API with signal-based classification if AI fails.

    **Response fields:**
    - `HDA_Competitors`: High-authority competitors (market leaders).
    - `LDA_Competitors`: Niche or emerging competitors.
    - `Discarded_Candidates`: Rejected candidates with reasons.
    - `warnings`: Non-critical warnings (e.g. database persistence failure).
    """
    return await _execute_scan(brand)


@api_router.get(
    "/health",
    response_model=HealthCheckResponse,
    summary="Health check",
)
async def health_check():
    """Return service health status and observability configuration."""
    return HealthCheckResponse(
        status="healthy",
        service="CompasScan API",
        version="2.0.0",
        environment=os.environ.get("VERCEL_ENV", "local"),
        observability=observability_status,
    )


# Register the API router
app.include_router(api_router)


# --- Local development fallback routes (no /api prefix) ---
# These allow running the backend directly with uvicorn without a Next.js proxy.

@app.get("/", response_model=ScanResponse, include_in_schema=False)
async def scan_competitors_local(brand: str = Query(..., min_length=2)):
    """Local dev fallback for scan (mirrors /api/scan)."""
    return await _execute_scan(brand)


@app.get("/health", response_model=HealthCheckResponse, include_in_schema=False)
async def health_check_local():
    """Local dev fallback for health check (mirrors /api/health)."""
    return HealthCheckResponse(
        status="healthy",
        service="CompasScan API",
        version="2.0.0",
        environment=os.environ.get("VERCEL_ENV", "local"),
        observability=observability_status,
    )


# Vercel auto-detects the `app` variable as the ASGI application entry point.
