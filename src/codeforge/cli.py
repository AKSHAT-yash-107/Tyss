"""CLI entrypoint for CodeForge."""

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from codeforge import __version__
from codeforge.config import get_settings
from codeforge.factory import build_task

app = typer.Typer(name="codeforge", help="CodeForge AI Coding Task Factory CLI")
console = Console()


@app.callback()
def main() -> None:
    """CodeForge AI Coding Task Factory CLI."""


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


@app.command("build-task")
def build_task_cmd(
    task: str = typer.Argument(..., help="Task name under specs/<task>."),
    root: Annotated[
        Path,
        typer.Option("--root", help="Project root directory."),
    ] = Path("."),
) -> None:
    """Build a Harbor task bundle under tasks/<task> from specs/<task>."""
    result = build_task(root / "specs" / task, root / "tasks" / task)
    sha_prefix = (result.validation.reference_patch_sha256 or "")[:12]
    console.print(
        f"Built {result.spec.task_name} -> {result.output_dir} "
        f"({len(result.generated_files)} files, rules={len(result.spec.rules)}, "
        f"tests={result.validation.expected_feature_test_count}, "
        f"mutants={len(result.validation.mutant_ids)}, patch={sha_prefix})"
    )


if __name__ == "__main__":
    app()
