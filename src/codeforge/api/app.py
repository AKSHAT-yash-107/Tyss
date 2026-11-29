"""FastAPI application entrypoint for CodeForge."""

from fastapi import FastAPI

from codeforge import __version__
from codeforge.config import get_settings


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()
    app = FastAPI(
        title="CodeForge API",
        version=__version__,
        description="Research-grade AI Coding Task Factory and deterministic benchmark.",
    )

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str | bool]:
        return {
            "status": "ok",
            "version": __version__,
            "env": settings.codeforge_env,
            "gemini_configured": settings.gemini_api_key is not None,
            "gemini_model": settings.gemini_model,
        }

    return app


app = create_app()
