"""CLI entrypoint for CodeForge."""

from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.console import Console

from codeforge import __version__
from codeforge.config import get_settings
from codeforge.factory import (
    build_task,
    draft_task,
    safe_resolve_child_dir,
    validate_task_id,
)
from codeforge.factory.drafter import (
    DEFAULT_DOCKER_TIMEOUT_SEC,
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MAX_REPAIRS,
    DEFAULT_MAX_TOTAL_TOKENS,
)
from codeforge.patching import PatchError
from codeforge.sandbox import redact_text, validate_all_tasks, validate_task
from codeforge.services.ai_provider import AIProviderError
from codeforge.services.gemini_client import GeminiClient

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
    try:
        clean_task = validate_task_id(task)
        if "\x00" in str(root) or root.is_symlink():
            raise ValueError(f"Unsafe or symlinked root directory: {root}")
        spec_dir = safe_resolve_child_dir(root / "specs", clean_task)
        output_dir = safe_resolve_child_dir(root / "tasks", clean_task)
        result = build_task(
            spec_dir,
            output_dir,
            agent_network_mode=agent_network_mode,
            agent_allowed_hosts=agent_allow_host,
        )
    except (ValueError, PatchError, FileNotFoundError, RuntimeError) as exc:
        err_safe = redact_text(str(exc), project_root=root)
        console.print(f"[red]Build failed:[/red] {err_safe}")
        raise typer.Exit(code=2) from exc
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
        clean_task = validate_task_id(task)
        report, report_path = validate_task(
            clean_task,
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


@app.command("draft")
def draft_cmd(
    draft_id: Annotated[str, typer.Argument(help="New task draft ID under specs/<id>.")],
    area: Annotated[
        str,
        typer.Option("--area", help="Click feature area focus (1..80 chars [A-Za-z0-9 _-])."),
    ],
    root: Annotated[
        Path,
        typer.Option("--root", help="Project root directory."),
    ] = Path("."),
    model: Annotated[
        str | None,
        typer.Option("--model", help="Override Gemini model name."),
    ] = None,
    max_repairs: Annotated[
        int,
        typer.Option("--max-repairs", min=0, max=3, help="Maximum repair attempts (0..3)."),
    ] = DEFAULT_MAX_REPAIRS,
    max_output_tokens: Annotated[
        int,
        typer.Option("--max-output-tokens", min=256, help="Max output tokens per AI call."),
    ] = DEFAULT_MAX_OUTPUT_TOKENS,
    max_total_tokens: Annotated[
        int,
        typer.Option("--max-total-tokens", min=512, help="Max total tokens per draft."),
    ] = DEFAULT_MAX_TOTAL_TOKENS,
    docker_timeout_sec: Annotated[
        float,
        typer.Option("--docker-timeout", min=1.0, help="Timeout per Docker validation step (s)."),
    ] = DEFAULT_DOCKER_TIMEOUT_SEC,
) -> None:
    """Draft a new Click feature task under specs/<id>/ as status='draft'."""
    settings = get_settings()
    client = GeminiClient(settings=settings)
    try:
        report, report_path = draft_task(
            draft_id,
            area=area,
            provider=client,
            root=root,
            model=model,
            max_repairs=max_repairs,
            max_output_tokens_per_call=max_output_tokens,
            max_total_tokens=max_total_tokens,
            docker_timeout_sec=docker_timeout_sec,
        )
    except (ValueError, FileExistsError, RuntimeError, AIProviderError) as exc:
        err_safe = redact_text(str(exc), project_root=root)
        console.print(f"[red]Draft aborted:[/red] {err_safe}")
        raise typer.Exit(code=2) from exc

    display_path = redact_text(str(report_path), project_root=root)
    console.print(
        f"Draft {report.draft_id}: outcome={report.outcome} status={report.spec_status} "
        f"model={report.model} tokens={report.total_tokens_used} -> {display_path}"
    )
    if report.outcome != "draft_ready":
        for reason in report.rejection_reasons:
            console.print(f"  [red]Rejected:[/red] {reason}")
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
