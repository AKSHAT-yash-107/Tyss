"""CLI entrypoint for CodeForge."""

from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.console import Console

from codeforge import __version__
from codeforge.config import get_settings
from codeforge.factory import build_task
from codeforge.sandbox import redact_text, validate_all_tasks, validate_task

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
    agent_network_mode: Annotated[
        Literal["no-network", "public", "allowlist"] | None,
        typer.Option("--agent-network-mode", help="Override agent network_mode in task.toml."),
    ] = None,
    agent_allow_host: Annotated[
        list[str] | None,
        typer.Option(
            "--agent-allow-host",
            help="Allowed host for agent_network_mode=allowlist (repeatable).",
        ),
    ] = None,
) -> None:
    """Build a Harbor task bundle under tasks/<task> from specs/<task>."""
    result = build_task(
        root / "specs" / task,
        root / "tasks" / task,
        agent_network_mode=agent_network_mode,
        agent_allowed_hosts=agent_allow_host,
    )
    sha_prefix = (result.validation.reference_patch_sha256 or "")[:12]
    console.print(
        f"Built {result.spec.task_name} -> {result.output_dir} "
        f"({len(result.generated_files)} files, rules={len(result.spec.rules)}, "
        f"tests={result.validation.expected_feature_test_count}, "
        f"mutants={len(result.validation.mutant_ids)}, patch={sha_prefix})"
    )


@app.command("validate")
def validate_cmd(
    task: Annotated[
        str | None,
        typer.Argument(help="Task name under specs/<task>."),
    ] = None,
    all_specs: Annotated[
        bool,
        typer.Option("--all", help="Validate all accepted specs under specs/."),
    ] = False,
    root: Annotated[
        Path,
        typer.Option("--root", help="Project root directory."),
    ] = Path("."),
    output_dir: Annotated[
        Path | None,
        typer.Option("--output-dir", help="Directory for validation report and gate logs."),
    ] = None,
    repeat: Annotated[
        int,
        typer.Option("--repeat", min=1, help="Number of nop/oracle Harbor repetitions (>= 1)."),
    ] = 3,
) -> None:
    """Run all build, Harbor, alternative, mutant, and cheat validation gates."""
    if (task is None and not all_specs) or (task is not None and all_specs):
        console.print("[red]Validation argument error:[/red] Pass either <task> or --all.")
        raise typer.Exit(code=2)

    if all_specs:
        try:
            summary, summary_path = validate_all_tasks(
                root=root,
                output_dir=output_dir,
                repeat=repeat,
            )
        except ValueError as exc:
            console.print(f"[red]Validation argument error:[/red] {exc}")
            raise typer.Exit(code=2) from exc

        display_path = redact_text(str(summary_path), project_root=root)
        console.print(f"Batch validation status: {summary.overall_status} -> {display_path}")
        for item in summary.tasks:
            console.print(
                f"  [{item.status.upper()}] {item.task} ({item.task_name}, "
                f"time={item.duration_seconds:.2f}s)"
            )
            if item.failed_gates:
                console.print(f"    Failed gates: {', '.join(item.failed_gates)}")
            if item.errored_gates:
                console.print(f"    Errored gates: {', '.join(item.errored_gates)}")
            if item.error:
                console.print(f"    Error: {item.error}")
        if summary.error:
            console.print(f"[red]Summary error:[/red] {summary.error}")

        if summary.overall_status != "passed":
            if summary.failed_tasks:
                console.print(f"[red]Failed tasks:[/red] {', '.join(summary.failed_tasks)}")
            if summary.errored_tasks:
                console.print(f"[red]Errored tasks:[/red] {', '.join(summary.errored_tasks)}")
            exit_code = 2 if summary.overall_status == "error" else 1
            raise typer.Exit(code=exit_code)
        return

    assert task is not None
    try:
        report, report_path = validate_task(
            task,
            root=root,
            output_dir=output_dir,
            repeat=repeat,
        )
    except ValueError as exc:
        console.print(f"[red]Validation argument error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    display_path = redact_text(str(report_path), project_root=root)
    console.print(f"Validation status: {report.overall_status} -> {display_path}")
    for gate in report.gates:
        console.print(
            f"  [{gate.status.upper()}] {gate.gate} "
            f"(reward={gate.reward}, time={gate.duration_seconds:.2f}s)"
        )

    if report.overall_status != "passed":
        gate_failures = [g.gate for g in report.gates if g.status == "failed"]
        if gate_failures:
            console.print(f"[red]Failed gates:[/red] {', '.join(gate_failures)}")
        if report.errored_gates:
            console.print(f"[red]Errored gates:[/red] {', '.join(report.errored_gates)}")
        exit_code = 2 if report.overall_status == "error" else 1
        raise typer.Exit(code=exit_code)


if __name__ == "__main__":
    app()
