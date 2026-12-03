"""Offline unit tests for Phase 4.3 `codeforge draft <id> --area <area>`."""

from __future__ import annotations

import json
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from codeforge.cli import app as cli_app
from codeforge.factory import (
    DockerDraftCheckResult,
    apply_search_replace_blocks,
    draft_task,
    load_task_spec,
    select_relevant_click_sections,
    select_relevant_click_sources,
    validate_draft_area,
    validate_draft_id,
    verify_draft_in_docker,
)
from codeforge.sandbox import validate_all_tasks
from codeforge.schemas import (
    DraftAttemptRecord,
    DraftMutantSpec,
    DraftRepairPayload,
    DraftReport,
    DraftSpecPayload,
    Rule,
    SourceEditBlock,
)
from codeforge.services.ai_provider import (
    AIProviderError,
    AIRequestOptions,
    AIResponse,
    AITimeoutError,
    TokenUsage,
)
from codeforge.services.gemini_client import GeminiClient, build_gemini_response_schema


def _setup_base_click_tree(root: Path) -> Path:
    base = root / "click_src"
    pkg = base / "src" / "click"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "from .core import Command as Command\nfrom .types import STRING as STRING\n",
        encoding="utf-8",
    )
    (pkg / "types.py").write_text(
        "# Click types module\n"
        + "\n".join(f"CONST_{i} = {i}" for i in range(20))
        + "\n\nclass ParamType:\n    name = 'param'\n",
        encoding="utf-8",
    )
    (pkg / "formatting.py").write_text(
        "# Formatting helpers\ndef wrap_text(t: str) -> str:\n    return t\n",
        encoding="utf-8",
    )
    (pkg / "core.py").write_text(
        "# Core module\nclass Option:\n    allow = False\n",
        encoding="utf-8",
    )
    return base


class _FakeAIProvider:
    provider_name = "fake-gemini"
    default_model = "fake-gemini-model"

    def __init__(self, handler: Callable[[int, str, type[Any], AIRequestOptions], Any]) -> None:
        self._handler = handler
        self.calls: list[tuple[str, type[Any], AIRequestOptions]] = []
        self._usage = TokenUsage()

    async def generate_text(
        self, prompt: str, *, options: AIRequestOptions | None = None
    ) -> AIResponse[None]:
        raise NotImplementedError

    async def generate_structured(
        self,
        prompt: str,
        response_schema: type[Any],
        *,
        options: AIRequestOptions | None = None,
    ) -> AIResponse[Any]:
        opts = options or AIRequestOptions()
        idx = len(self.calls)
        self.calls.append((prompt, response_schema, opts))
        res = self._handler(idx, prompt, response_schema, opts)
        if isinstance(res, Exception):
            raise res
        parsed, raw_text, usage = res
        self._usage = self._usage.add(usage)
        return AIResponse(
            text=raw_text,
            parsed=parsed,
            model=opts.model or self.default_model,
            provider=self.provider_name,
            usage=usage,
            latency_ms=1.0,
        )

    def get_usage_totals(self) -> TokenUsage:
        return self._usage.model_copy()


def _valid_initial_payload() -> DraftSpecPayload:
    return DraftSpecPayload(
        title='Add feature "X"\n[container]\nmalicious = true',
        intro="Implement custom ParamType.\nSupports trimming.",
        rules=[
            Rule(rule_id="R1", order=1, title="Export helper", details=['Handle "quotes"']),
        ],
        source_edits=[
            SourceEditBlock(
                path="src/click/types.py",
                search="class ParamType:\n    name = 'param'",
                replace="class ParamType:\n    name = 'param'\n    extra = True",
            )
        ],
        alternative_edits=[
            SourceEditBlock(
                path="src/click/types.py",
                search="class ParamType:\n    name = 'param'",
                replace="class ParamType:\n    name = 'param'\n    extra = bool(1)",
            )
        ],
        feature_test_code=(
            "def rule(*rule_ids):\n"
            "    def _d(fn):\n"
            "        fn._rule_ids = rule_ids\n"
            "        return fn\n"
            "    return _d\n\n"
            '@rule("R1")\n'
            "def test_extra_attr():\n"
            "    assert True is True\n"
        ),
        mutants=[
            {
                "mutant_id": "M1",
                "rule_id": "R1",
                "description": "Omit extra attribute",
                "edits": [
                    {
                        "path": "src/click/types.py",
                        "search": "class ParamType:\n    name = 'param'",
                        "replace": "class ParamType:\n    name = 'param'\n    extra = False",
                    }
                ],
            }
        ],
    )


def test_draft_success_writes_fixed_escaped_lf_files_and_skips_validate_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEMO_API_KEY", "secret-val-99999")
    click_dir = _setup_base_click_tree(tmp_path)
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()

    def _handler(idx: int, prompt: str, schema: type[Any], opts: AIRequestOptions):
        assert idx == 0
        assert schema is DraftSpecPayload
        assert opts.temperature == 0.0
        assert opts.max_output_tokens == 4096
        # Relevant source selection: types.py sent, formatting.py excluded by budget/relevance
        assert "src/click/types.py" in prompt
        payload = _valid_initial_payload()
        raw_text = f"raw secret-val-99999 home={Path.home()} " + payload.model_dump_json()
        return (
            payload,
            raw_text,
            TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
        )

    provider = _FakeAIProvider(_handler)
    docker_calls: list[dict[str, Any]] = []

    def _fake_docker(**kwargs: Any) -> DockerDraftCheckResult:
        docker_calls.append(kwargs)
        assert (tmp_path / "data" / "draft_tmp").exists()
        assert not (tmp_path / "tasks" / "my_feat").exists()
        return DockerDraftCheckResult(
            passed=True, nop_passed_tests=[], test_broken=False, reasons=[], logs="OK"
        )

    report, report_path = draft_task(
        "my_feat",
        area="types param",
        provider=provider,
        root=tmp_path,
        max_output_tokens_per_call=4096,
        max_total_tokens=1000,
        docker_timeout_sec=90.0,
        click_source_dir=click_dir,
        docker_verifier=_fake_docker,
    )

    assert report.outcome == "draft_ready"
    assert report.spec_status == "draft"
    assert report.temperature == 0.0
    assert report.total_tokens_used == 150
    assert len(docker_calls) == 1
    # Temp folder under data/ cleaned up, tasks/my_feat never created
    assert not (tmp_path / "data" / "draft_tmp").exists() or not list(
        (tmp_path / "data" / "draft_tmp").iterdir()
    )
    assert not (tmp_path / "tasks" / "my_feat").exists()

    spec_dir = tmp_path / "specs" / "my_feat"
    loaded = load_task_spec(spec_dir)
    assert loaded.status == "draft"
    assert loaded.feature_test_path == "tests/test_my_feat.py"
    assert loaded.feature_test_dest == "tests/test_my_feat.py"
    assert loaded.container.verifier_network_mode == "no-network"
    assert loaded.container.agent_network_mode == "no-network"
    assert loaded.container.agent_allowed_hosts == []
    assert loaded.container.apt_packages == ["less"]
    assert loaded.alternative_author and "non-independent" in loaded.alternative_author

    # Escaping prevented TOML injection
    raw_toml = tomllib.loads((spec_dir / "spec.toml").read_text(encoding="utf-8"))
    assert "malicious" not in raw_toml["container"]

    # All files use LF without BOM
    for f in spec_dir.rglob("*"):
        if f.is_file():
            raw = f.read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf")
            assert b"\r" not in raw

    # Redacted raw reply and report
    raw_reply = (spec_dir / "raw_replies" / "attempt_0.json").read_text(encoding="utf-8")
    assert "secret-val-99999" not in raw_reply
    assert str(Path.home()) not in raw_reply
    assert "<REDACTED>" in raw_reply
    assert report_path.is_file()

    # validate --all skips draft specs (0 accepted specs -> error exit)
    monkeypatch.setattr("codeforge.sandbox.validator.collect_tool_versions", lambda: {"py": "3.13"})
    summary, _ = validate_all_tasks(root=tmp_path, output_dir=tmp_path / "batch_check", repeat=1)
    assert summary.skipped_drafts == ["my_feat"]
    assert summary.overall_status == "error"


def test_draft_id_area_overwrite_and_search_replace_guards(tmp_path: Path) -> None:
    click_dir = _setup_base_click_tree(tmp_path)
    base_files = {
        "src/click/types.py": (click_dir / "src" / "click" / "types.py").read_text("utf-8"),
    }

    for bad_id in ("../evil", "a/b", "Upper", "all", "x", "bad id"):
        with pytest.raises(ValueError):
            validate_draft_id(bad_id)

    for bad_area in ("", "bad;rm", "a\nb", "a" * 81, "a/b"):
        with pytest.raises(ValueError):
            validate_draft_area(bad_area)

    # Path outside src/click/*.py rejected at schema level
    with pytest.raises(ValidationError):
        SourceEditBlock(path="src/other/foo.py", search="a", replace="b")
    with pytest.raises(ValidationError):
        SourceEditBlock(path="src/click/../evil.py", search="a", replace="b")

    # Non-existent file under src/click/*.py rejected
    with pytest.raises(ValueError, match="does not exist"):
        apply_search_replace_blocks(
            base_files,
            [SourceEditBlock(path="src/click/missing.py", search="x", replace="y")],
        )

    # Whole-file rewrite rejected
    with pytest.raises(ValueError, match="Whole-file rewrite"):
        apply_search_replace_blocks(
            base_files,
            [
                SourceEditBlock(
                    path="src/click/types.py",
                    search=base_files["src/click/types.py"],
                    replace="replaced",
                )
            ],
        )

    # Non-unique search match rejected (0 and >1)
    with pytest.raises(ValueError, match="matched 0 times"):
        apply_search_replace_blocks(
            base_files,
            [SourceEditBlock(path="src/click/types.py", search="NOT_PRESENT", replace="x")],
        )
    with pytest.raises(ValueError, match="matched 20 times"):
        apply_search_replace_blocks(
            base_files,
            [SourceEditBlock(path="src/click/types.py", search="CONST_", replace="X_")],
        )

    # Existing specs/<id>/ is never overwritten
    existing = tmp_path / "specs" / "taken_id"
    existing.mkdir(parents=True)
    provider = _FakeAIProvider(lambda *a: _valid_initial_payload())
    with pytest.raises(FileExistsError):
        draft_task(
            "taken_id",
            area="types",
            provider=provider,
            root=tmp_path,
            click_source_dir=click_dir,
        )
    assert provider.calls == []


def test_draft_repair_freezes_rules_and_tests_and_stops_at_max_3(tmp_path: Path) -> None:
    click_dir = _setup_base_click_tree(tmp_path)

    def _always_bad_patch_handler(idx: int, prompt: str, schema: type[Any], opts: AIRequestOptions):
        del prompt, opts
        if idx == 0:
            assert schema is DraftSpecPayload
            return (
                _valid_initial_payload(),
                "init",
                TokenUsage(total_tokens=10),
            )
        assert schema is DraftRepairPayload
        # Notice DraftRepairPayload strictly forbids rules or feature_test_code
        assert "rules" not in schema.model_fields
        assert "feature_test_code" not in schema.model_fields
        return (
            DraftRepairPayload(
                source_edits=_valid_initial_payload().source_edits,
                alternative_edits=[],
                mutants=_valid_initial_payload().mutants,
            ),
            f"repair-{idx}",
            TokenUsage(total_tokens=10),
        )

    provider = _FakeAIProvider(_always_bad_patch_handler)
    report, report_path = draft_task(
        "repair_cap",
        area="types",
        provider=provider,
        root=tmp_path,
        max_repairs=3,
        click_source_dir=click_dir,
        docker_verifier=lambda **k: DockerDraftCheckResult(
            passed=False,
            nop_passed_tests=[],
            test_broken=False,
            reasons=["Mutant M1 survived"],
            logs="log",
        ),
    )

    assert report.outcome == "rejected"
    assert len(provider.calls) == 4  # 1 initial + 3 repairs max
    assert len(report.attempts) == 4
    assert report_path.is_file()
    # Rejected draft leaves NO broken .py files in specs/<id>/tests/
    assert not (tmp_path / "specs" / "repair_cap" / "tests").exists()
    # Yet load_task_spec sees status="draft" and validate_all_tasks skips it cleanly
    assert load_task_spec(tmp_path / "specs" / "repair_cap").status == "draft"


def test_draft_rejects_nop_passing_feature_test_immediately(tmp_path: Path) -> None:
    click_dir = _setup_base_click_tree(tmp_path)
    provider = _FakeAIProvider(
        lambda idx, p, s, o: (_valid_initial_payload(), "init", TokenUsage(total_tokens=10))
    )

    report, _ = draft_task(
        "nop_fail",
        area="types",
        provider=provider,
        root=tmp_path,
        max_repairs=3,
        click_source_dir=click_dir,
        docker_verifier=lambda **k: DockerDraftCheckResult(
            passed=False,
            nop_passed_tests=["tests.test_nop_fail::test_extra_attr"],
            test_broken=True,
            reasons=[
                "nop check failed: 1 feature test(s) already pass at base commit: "
                "['tests.test_nop_fail::test_extra_attr']"
            ],
            logs="nop passed unexpectedly",
        ),
    )

    assert report.outcome == "rejected"
    # Test is wrong -> stops immediately without running repair attempts
    assert len(provider.calls) == 1
    assert any("already pass at base commit" in r for r in report.rejection_reasons)


def test_draft_token_budget_limit_and_cli_with_fake_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    click_dir = _setup_base_click_tree(tmp_path)
    (tmp_path / "data").mkdir()
    # Pre-populate data/click_base so CLI invocation doesn't need Docker to read base sources
    import shutil

    shutil.copytree(click_dir / "src", tmp_path / "data" / "click_base" / "src")

    fake = _FakeAIProvider(
        lambda idx, p, s, o: (
            _valid_initial_payload(),
            "init",
            TokenUsage(prompt_tokens=600, completion_tokens=50, total_tokens=650),
        )
    )
    monkeypatch.setattr("codeforge.cli.GeminiClient", lambda settings=None: fake)

    res = CliRunner().invoke(
        cli_app,
        [
            "draft",
            "budget_hit",
            "--area",
            "types",
            "--root",
            str(tmp_path),
            "--max-total-tokens",
            "600",
        ],
    )
    assert res.exit_code == 1
    report = json.loads(
        (tmp_path / "specs" / "budget_hit" / "draft_report.json").read_text(encoding="utf-8")
    )
    assert report["outcome"] == "rejected"
    assert any("Total token budget exceeded" in r for r in report["rejection_reasons"])

    # Pre-output failures (AIProviderError / AITimeoutError) must NOT leave specs/<id>/ behind
    # so the same draft_id can be retried cleanly.
    err_provider = _FakeAIProvider(lambda *a: AITimeoutError("request timed out"))
    with pytest.raises(AITimeoutError, match="AI initial generation failed"):
        draft_task(
            "err_draft",
            area="types",
            provider=err_provider,
            root=tmp_path,
            click_source_dir=click_dir,
        )
    assert not (tmp_path / "specs" / "err_draft").exists()

    # Same draft_id can now be retried cleanly without FileExistsError.
    retry_provider = _FakeAIProvider(
        lambda idx, p, s, o: (_valid_initial_payload(), "init", TokenUsage(total_tokens=10))
    )
    rep_retry, rep_retry_path = draft_task(
        "err_draft",
        area="types",
        provider=retry_provider,
        root=tmp_path,
        click_source_dir=click_dir,
        docker_verifier=lambda **k: DockerDraftCheckResult(
            passed=True,
            nop_passed_tests=[],
            test_broken=False,
            reasons=[],
            logs="ok",
        ),
    )
    assert rep_retry.outcome == "draft_ready"
    assert rep_retry_path.is_file()

    # CLI also cleans up on pre-output error and allows retry
    monkeypatch.setattr(
        "codeforge.cli.GeminiClient",
        lambda settings=None: _FakeAIProvider(lambda *a: AIProviderError("400 schema rejected")),
    )
    cli_fail = CliRunner().invoke(
        cli_app,
        ["draft", "cli_retry", "--area", "types", "--root", str(tmp_path)],
    )
    assert cli_fail.exit_code == 2
    assert "Draft aborted" in cli_fail.output
    assert not (tmp_path / "specs" / "cli_retry").exists()


def test_select_relevant_click_sources_and_docker_nop_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    click_dir = _setup_base_click_tree(tmp_path)
    base_files = {
        p.relative_to(click_dir).as_posix(): p.read_text(encoding="utf-8")
        for p in (click_dir / "src" / "click").rglob("*.py")
    }
    selected = select_relevant_click_sources(base_files, "formatting", max_chars=200)
    assert "src/click/formatting.py" in selected
    assert "src/click/types.py" not in selected

    # Verify verify_draft_in_docker invokes --network=none, explicit timeout, and catches nop pass
    captured_cmds: list[list[str]] = []

    def _fake_subproc(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        captured_cmds.append(cmd)
        assert "--network=none" in cmd
        assert kwargs.get("timeout") == 42.0
        junit = (
            '<?xml version="1.0"?>'
            '<testsuite><testcase classname="tests.test_x" name="test_passes"/></testsuite>'
        )
        return SimpleNamespace(
            returncode=0,
            stdout=f"__NOP_RC__=0\n__NOP_XML__\n{junit}\n__NOP_LOG__\nok\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_subproc)
    dres = verify_draft_in_docker(
        tmp_work_dir=tmp_path / "data" / "draft_tmp" / "x",
        feature_test_rel="tests/test_x.py",
        feature_test_code="def test_passes():\n    assert True\n",
        ref_patch_text="",
        alt_patch_text=None,
        mutant_patches=[],
        rule_to_tests={"R1": ["test_passes"]},
        expected_feature_count=1,
        timeout_sec=42.0,
    )
    assert not dres.passed
    assert dres.test_broken
    assert dres.nop_passed_tests == ["tests.test_x::test_passes"]
    assert captured_cmds
    assert all("su -s /bin/sh verifier" in cmd[-1] for cmd in captured_cmds)

    # Also verify non-root --network=none execution on reference + mutant stages
    stage_cmds: list[list[str]] = []

    def _passing_subproc(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        del kwargs
        stage_cmds.append(cmd)
        script = cmd[-1]
        if "__NOP_RC__" in script:
            junit = (
                '<?xml version="1.0"?><testsuite>'
                '<testcase classname="t" name="test_x"><failure/></testcase></testsuite>'
            )
            return SimpleNamespace(
                returncode=0,
                stdout=f"__NOP_RC__=1\n__NOP_XML__\n{junit}\n__NOP_LOG__\nfail\n",
                stderr="",
            )
        if "__RC__" in script:
            junit = (
                '<?xml version="1.0"?><testsuite>'
                '<testcase classname="t" name="test_x"/></testsuite>'
            )
            return SimpleNamespace(
                returncode=0,
                stdout=f"__RC__=0\n__XML__\n{junit}\n__LOG__\nok\n",
                stderr="",
            )
        junit = (
            '<?xml version="1.0"?><testsuite>'
            '<testcase classname="t" name="test_x"><failure/></testcase></testsuite>'
        )
        return SimpleNamespace(
            returncode=0,
            stdout=f"__XML__\n{junit}\n__LOG__\ncaught\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _passing_subproc)
    full_dres = verify_draft_in_docker(
        tmp_work_dir=tmp_path / "data" / "draft_tmp" / "y",
        feature_test_rel="tests/test_y.py",
        feature_test_code="def test_x():\n    assert False\n",
        ref_patch_text="diff",
        alt_patch_text="alt",
        mutant_patches=[("M1", "R1", "mpatch")],
        rule_to_tests={"R1": ["test_x"]},
        expected_feature_count=1,
        timeout_sec=30.0,
    )
    assert full_dres.passed
    assert len(stage_cmds) == 4  # nop + reference + alternative + 1 mutant
    for cmd in stage_cmds:
        assert "--network=none" in cmd
        assert "su -s /bin/sh verifier" in cmd[-1]


def _walk_schema_keys(node: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            keys.add(str(k))
            keys.update(_walk_schema_keys(v))
    elif isinstance(node, list):
        for item in node:
            keys.update(_walk_schema_keys(item))
    return keys


async def test_gemini_draft_schemas_strip_unsupported_keywords_and_keep_strict_validation() -> None:
    from google.genai import _transformers as genai_transformers

    forbidden_keys = {
        "additionalProperties",
        "additional_properties",
        "$ref",
        "$defs",
        "$schema",
        "$id",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "const",
        "allOf",
        "oneOf",
        "not",
    }
    draft_models = (
        DraftSpecPayload,
        DraftRepairPayload,
        DraftMutantSpec,
        DraftAttemptRecord,
        DraftReport,
        SourceEditBlock,
        Rule,
    )
    for model_cls in draft_models:
        sanitized = build_gemini_response_schema(model_cls)
        raw_keys = _walk_schema_keys(sanitized)
        assert not (raw_keys & forbidden_keys), (
            f"{model_cls.__name__} sanitized schema leaked forbidden keys: "
            f"{sorted(raw_keys & forbidden_keys)}"
        )

        sdk_schema = genai_transformers.t_schema(None, sanitized).model_dump(
            by_alias=True, exclude_none=True
        )
        sdk_keys = _walk_schema_keys(sdk_schema)
        assert not (sdk_keys & forbidden_keys), (
            f"{model_cls.__name__} SDK Schema leaked forbidden keys: "
            f"{sorted(sdk_keys & forbidden_keys)}"
        )

    # Verify GeminiClient sends the sanitized schema while enforcing strict extra="forbid" locally
    sent_configs: list[Any] = []
    valid_json = _valid_initial_payload().model_dump_json()

    class _FakeModels:
        def __init__(self, reply_text: str) -> None:
            self._reply_text = reply_text

        async def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            sent_configs.append(config)
            return SimpleNamespace(
                text=self._reply_text,
                parsed=None,
                usage_metadata=SimpleNamespace(
                    prompt_token_count=10,
                    candidates_token_count=20,
                    total_token_count=30,
                ),
            )

    fake_genai_valid = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels(valid_json)))
    client_ok = GeminiClient(client=fake_genai_valid)  # type: ignore[arg-type]
    resp = await client_ok.generate_structured("prompt", DraftSpecPayload)
    assert isinstance(resp.parsed, DraftSpecPayload)
    assert len(sent_configs) == 1
    assert isinstance(sent_configs[0].response_schema, dict)
    assert not (_walk_schema_keys(sent_configs[0].response_schema) & forbidden_keys)

    bad_payload = json.loads(valid_json)
    bad_payload["unexpected_extra"] = "should be rejected locally"
    fake_genai_extra = SimpleNamespace(
        aio=SimpleNamespace(models=_FakeModels(json.dumps(bad_payload)))
    )
    client_bad = GeminiClient(client=fake_genai_extra)  # type: ignore[arg-type]
    with pytest.raises(AIProviderError, match="Extra inputs are not permitted"):
        await client_bad.generate_structured("prompt", DraftSpecPayload)

    # Verify httpx2 transport errors wrap cleanly into AIProviderError
    import httpx2  # type: ignore[import-not-found]

    from codeforge.config import get_settings

    class _ConnectErrorModels:
        async def generate_content(self, **kwargs: Any) -> Any:
            raise httpx2.ConnectError("[Errno 11001] getaddrinfo failed")

    no_retry_settings = get_settings().model_copy(update={"gemini_max_retries": 0})
    client_net_err = GeminiClient(
        settings=no_retry_settings,
        client=SimpleNamespace(aio=SimpleNamespace(models=_ConnectErrorModels())),  # type: ignore[arg-type]
    )
    with pytest.raises(AIProviderError, match="getaddrinfo failed"):
        await client_net_err.generate_structured("prompt", DraftSpecPayload)


def test_select_relevant_click_sources_extracts_matching_sections_not_prefix(
    tmp_path: Path,
) -> None:
    padding_block = "\n".join(
        f"def unrelated_helper_{i}(x: int) -> int:\n"
        f'    """Padding routine number {i} unrelated to parameters."""\n'
        f"    return x + {i}\n"
        for i in range(420)
    )
    assert len(padding_block) > 50_000

    option_block = (
        "class Option(Parameter):\n"
        '    """Command-line Option definition placed past 50k chars."""\n\n'
        "    def __init__(self, param_decls=None, **attrs):\n"
        "        super().__init__(param_decls, **attrs)\n"
        "        self.extra_flag = False\n\n"
        "    def handle_parse_result(self, ctx, opts, args):\n"
        "        return super().handle_parse_result(ctx, opts, args)\n"
    )
    core_text = f"import typing as t\n\n{padding_block}\n\n{option_block}"
    click_dir = tmp_path / "large_click"
    pkg = click_dir / "src" / "click"
    pkg.mkdir(parents=True)
    (pkg / "core.py").write_text(core_text, encoding="utf-8")
    (pkg / "formatting.py").write_text(
        "# Formatting module\ndef wrap_text(s: str) -> str:\n    return s\n",
        encoding="utf-8",
    )

    base_files = {
        "src/click/core.py": core_text,
        "src/click/formatting.py": (pkg / "formatting.py").read_text(encoding="utf-8"),
    }

    selected = select_relevant_click_sources(base_files, "Option")
    assert "src/click/core.py" in selected
    assert "class Option(Parameter):" in selected["src/click/core.py"]
    assert "def handle_parse_result" in selected["src/click/core.py"]
    assert "def unrelated_helper_0(" not in selected["src/click/core.py"]

    sections_map, section_labels = select_relevant_click_sections(base_files, "Option")
    assert sections_map == selected
    assert "src/click/core.py:class Option" in section_labels

    # Verify initial + repair prompts explain base-commit mutants and attempts log sections
    mutant_rule = (
        "Each mutant's search block must match the file as it exists in the base commit, "
        "before any of your source_edits are applied. Do not write a mutant that assumes your "
        "own new code already exists."
    )

    def _handler(idx: int, prompt: str, schema: type[Any], opts: AIRequestOptions):
        del opts
        assert mutant_rule in prompt
        edit = SourceEditBlock(
            path="src/click/core.py",
            search="        self.extra_flag = False",
            replace="        self.extra_flag = True",
        )
        mutant_edit = SourceEditBlock(
            path="src/click/core.py",
            search="        self.extra_flag = False",
            replace="        self.extra_flag = None",
        )
        if idx == 0:
            assert schema is DraftSpecPayload
            payload = DraftSpecPayload(
                title="Option extra flag",
                intro="Add extra_flag option handling.",
                rules=[Rule(rule_id="R1", order=1, title="Flag rule", details=["Set extra_flag"])],
                source_edits=[edit],
                alternative_edits=[],
                feature_test_code=(
                    "def rule(*rule_ids):\n"
                    "    def _d(fn):\n"
                    "        fn._rule_ids = rule_ids\n"
                    "        return fn\n"
                    "    return _d\n\n"
                    '@rule("R1")\n'
                    "def test_flag():\n"
                    "    assert True\n"
                ),
                mutants=[
                    DraftMutantSpec(
                        mutant_id="M1",
                        rule_id="R1",
                        description="Mutate extra_flag",
                        edits=[mutant_edit],
                    )
                ],
            )
            return payload, "init", TokenUsage(total_tokens=20)
        assert schema is DraftRepairPayload
        return (
            DraftRepairPayload(
                source_edits=[edit],
                alternative_edits=[],
                mutants=[
                    DraftMutantSpec(
                        mutant_id="M1",
                        rule_id="R1",
                        description="Mutate extra_flag",
                        edits=[mutant_edit],
                    )
                ],
            ),
            "repair",
            TokenUsage(total_tokens=20),
        )

    provider = _FakeAIProvider(_handler)
    calls = {"n": 0}

    def _fail_then_pass(**kwargs: Any) -> DockerDraftCheckResult:
        del kwargs
        calls["n"] += 1
        if calls["n"] == 1:
            return DockerDraftCheckResult(
                passed=False,
                nop_passed_tests=[],
                test_broken=False,
                reasons=["Mutant M1 survived"],
                logs="mutant survived",
            )
        return DockerDraftCheckResult(
            passed=True, nop_passed_tests=[], test_broken=False, reasons=[], logs="ok"
        )

    report, report_path = draft_task(
        "opt_section_test",
        area="Option",
        provider=provider,
        root=tmp_path,
        max_repairs=1,
        click_source_dir=click_dir,
        docker_verifier=_fail_then_pass,
    )
    assert report.outcome == "draft_ready"
    assert len(provider.calls) == 2
    assert len(report.attempts) == 2
    assert all("src/click/core.py:class Option" in a.selected_sections for a in report.attempts)
    raw_report = json.loads(report_path.read_text(encoding="utf-8"))
    assert all(
        "src/click/core.py:class Option" in att["selected_sections"]
        for att in raw_report["attempts"]
    )


def test_render_draft_spec_toml_always_pins_apt_packages_less() -> None:
    from codeforge.factory.drafter import _render_draft_spec_toml

    rendered = _render_draft_spec_toml(
        draft_id="demo_feat",
        title='Demo\napt_packages = []\n[container]\napt_packages = ["curl"]',
        intro="Ignore apt_packages = [] in model text.",
        rules=[Rule(rule_id="R1", order=1, title="Rule", details=["detail"])],
        allowed_files=["src/click/core.py"],
        has_alternative=False,
        alternative_author=None,
        mutants=[],
    )
    parsed = tomllib.loads(rendered)
    assert parsed["container"]["apt_packages"] == ["less"]
    assert parsed["container"]["agent_apt_packages"] == ["tmux"]
    assert parsed["container"]["timeout_sec"] == 600.0
    assert parsed["container"]["agent_timeout_sec"] == 1800.0


def test_verify_draft_in_docker_uses_env_vars_and_generic_default_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from codeforge.factory.drafter import DEFAULT_CLICK_VERIFIER_IMAGE

    assert "duration" not in DEFAULT_CLICK_VERIFIER_IMAGE

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        del kwargs
        captured_cmds.append(cmd)
        script = cmd[-1]
        if "__NOP_RC__" in script:
            junit = (
                '<?xml version="1.0"?><testsuite>'
                '<testcase classname="t" name="test_x"><failure/></testcase></testsuite>'
            )
            return SimpleNamespace(
                returncode=0,
                stdout=f"__NOP_RC__=1\n__NOP_XML__\n{junit}\n__NOP_LOG__\nfail\n",
                stderr="",
            )
        junit = (
            '<?xml version="1.0"?><testsuite><testcase classname="t" name="test_x"/></testsuite>'
        )
        return SimpleNamespace(
            returncode=0,
            stdout=f"__RC__=0\n__XML__\n{junit}\n__LOG__\nok\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    res = verify_draft_in_docker(
        tmp_work_dir=tmp_path / "draft_env",
        feature_test_rel="tests/test_feat_h1.py",
        feature_test_code="def test_x():\n    assert False\n",
        ref_patch_text="diff",
        alt_patch_text=None,
        mutant_patches=[],
        rule_to_tests={"R1": ["test_x"]},
        expected_feature_count=1,
    )
    assert res.passed
    assert len(captured_cmds) == 2
    for cmd in captured_cmds:
        assert DEFAULT_CLICK_VERIFIER_IMAGE in cmd
        assert "CODEFORGE_FEATURE_DEST=/tmp/draft_repo/tests/test_feat_h1.py" in cmd
        assert any(arg.startswith("CODEFORGE_FEATURE_B64=") for arg in cmd)
        script = cmd[-1]
        assert 'os.environ["CODEFORGE_FEATURE_DEST"]' in script
        assert 'os.environ["CODEFORGE_FEATURE_B64"]' in script
        assert "tests/test_feat_h1.py" not in script.split("python -c", 1)[1].split("\n", 1)[0]
        assert '"$DEST"' not in script


@pytest.mark.parametrize(
    "bad_rel",
    [
        "tests/x' + '.py",
        'tests/x" + __import__("os").system("id") + ".py',
        "../evil.py",
        "tests\\evil.py",
        "tests/$(id).py",
        "tests/a;id.py",
        "tests/a\nb.py",
        "tests/evil space.py",
        "tests/not_python.txt",
    ],
)
def test_verify_draft_in_docker_rejects_injection_feature_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_rel: str
) -> None:
    called = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: called.append(a))

    with pytest.raises(ValueError):
        verify_draft_in_docker(
            tmp_work_dir=tmp_path / "bad_rel",
            feature_test_rel=bad_rel,
            feature_test_code="def test_x():\n    assert False\n",
            ref_patch_text="diff",
            alt_patch_text=None,
            mutant_patches=[],
            rule_to_tests={"R1": ["test_x"]},
            expected_feature_count=1,
        )
    assert called == []


@pytest.mark.parametrize("bad_image", ["bad;id", "-e", "--privileged", "repo/img\nRUN id"])
def test_verify_draft_in_docker_and_loader_reject_bad_image_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_image: str
) -> None:
    from codeforge.factory.drafter import load_base_click_sources

    called = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: called.append(a))

    with pytest.raises(ValueError, match="image"):
        verify_draft_in_docker(
            tmp_work_dir=tmp_path / "bad_img",
            feature_test_rel="tests/test_ok.py",
            feature_test_code="def test_x():\n    assert False\n",
            ref_patch_text="diff",
            alt_patch_text=None,
            mutant_patches=[],
            rule_to_tests={"R1": ["test_x"]},
            expected_feature_count=1,
            verifier_image=bad_image,
        )
    with pytest.raises(ValueError, match="image"):
        load_base_click_sources(tmp_path, verifier_image=bad_image)
    assert called == []
