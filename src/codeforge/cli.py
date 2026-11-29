"""CLI entrypoint for CodeForge."""

import typer
from rich.console import Console

from codeforge import __version__
from codeforge.config import get_settings

app = typer.Typer(name="codeforge", help="CodeForge AI Coding Task Factory CLI")
console = Console()


@app.command()
def info() -> None:
    """Display current CodeForge configuration status (without secrets)."""
    settings = get_settings()
    console.print(f"[bold]CodeForge[/bold] v{__version__}")
    console.print(f"Environment: {settings.codeforge_env}")
    console.print(f"Gemini Model: {settings.gemini_model}")
    console.print(f"Gemini API Key Configured: {settings.gemini_api_key is not None}")
    console.print(f"GitHub Token Configured: {settings.github_token is not None}")
    console.print(f"Docker Eval Image: {settings.codeforge_docker_image}")


if __name__ == "__main__":
    app()
