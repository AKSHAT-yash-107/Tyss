# CodeForge

Deterministic CLI task factory producing Harbor `0.25.0` feature-development benchmark tasks for [`pallets/click`](https://github.com/pallets/click) `8.5.1` (pinned commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).

AI models can draft specs or candidate patches, but **only Docker + Pytest** determine whether a task or solution is accepted.

---

## Architecture & Component Responsibilities

| Component | Path | Responsibility |
| :--- | :--- | :--- |
| **CLI** | `src/codeforge/cli.py` | Typer CLI (`info`, `build-task`, `validate`, `draft`) with strict task ID validation and redacted error reporting |
| **API** | `src/codeforge/api/app.py` | FastAPI control plane exposing `GET /health` |
| **Config** | `src/codeforge/config.py` | Environment settings (`GEMINI_*`, `GITHUB_TOKEN`, `CODEFORGE_*`, Harbor/Docker overrides) |
| **Schemas** | `src/codeforge/schemas/models.py` | Frozen `extra="forbid"` Pydantic v2 domain models (`TaskSpec`, `TaskContainerConfig`, `Rule`, `Mutant`, `Draft*`, `BenchmarkTask`, `EvaluationResult`) with strict Docker/shell/path validators |
| **AI Services** | `src/codeforge/services/` | `AIProvider` protocol & `GeminiClient` (`google-genai`, sanitized schemas resolving `$defs`/`$ref`, `tenacity` retries, transport wrapping, strict local Pydantic validation) |
| **Factory** | `src/codeforge/factory/` | `spec_validator.py` (path/ID/TOML safety, AST `@rule(...)` checks), `builder.py` (deterministic Harbor bundle builder), `drafter.py` (AI draft/repair loop) |
| **Fixtures** | `src/codeforge/fixtures/` | Local fixture discovery, manifest validation, symlink checks, and allowlisted workspace isolation (`api_validation`, `data_pipeline`, `state_machine`) |
| **Patching** | `src/codeforge/patching/` | Unified-diff parser/security validator, staged `git apply`, and transactional multi-file rollback on commit failures |
| **Sandbox** | `src/codeforge/sandbox/` | Agent image leak probe (AST-first class/function/nested detection), Harbor runner (`nop`/`oracle`), mutant/cheat/network enforcement, and key-aware redaction |
| **Stubs** | `src/codeforge/{github,benchmark,storage}/` | Placeholder package markers reserved for future mining, benchmark runner, and database persistence layers |

---

## End-to-End Execution Flow

1. **Draft (`codeforge draft <id> --area "<area>"`):** Reads clean Click `8.5.1` sources locally, selects AST-matched class/function sections and surrounding context (`select_relevant_click_sections`, bounded at `55,000` chars) with `selected_sections` logged per attempt, prompts Gemini (`temperature = 0.0`) with a sanitized schema plus base-commit mutant and full-replacement repair instructions, validates JSON locally against strict Pydantic models, validates AST `@rule(...)` coverage on tests, applies exact single-match search/replace blocks under `src/click/`, pins `apt_packages = ["less"]` in the container template, freezes rules/tests after Attempt `0`, and verifies `nop`, reference/alternative patches, and mutants inside `--network=none` Docker as non-root user `verifier`. Writes `status = "draft"` specs and redacted telemetry (`specs/<id>/draft_report.json`); cleans up `specs/<id>/` if a failure happens before any model output.
2. **Build (`codeforge build-task <task>`):** Validates task IDs/paths (`validate_task_id`, symlink/escape guards, safe target cleanup), verifies `spec.toml` + patches + `@rule(...)` coverage, serializes `task.toml` via safe TOML 1.0 serialization (`dumps_toml`), renders hardened Dockerfiles/scripts (`shlex.quote`, collision-safe heredocs), exports deterministic sorted `tests/pass_to_pass.json` (`2434`) and `tests/fail_to_pass.json` (`91` for `duration`, `19` for `file_secrets`, `1` for `option_conflicts`) via non-root `--network=none` container execution (with unique temp export image cleanup), and writes `tasks/<task>/` with LF line endings.
3. **Validate (`codeforge validate <task>` / `--all`):** Rebuilds twice to verify byte-for-byte bundle determinism, runs `harbor lint`, scans the agent container for leaked patches/tests/symbols (`agent_isolation`), runs Harbor `nop` (`0.0`) and `oracle` (`1.0`) x3 checking identical test ID sets, tests `solutions/alternative.patch` and every rule mutant, verifies cheat/isolation/network gates, and writes redacted JSON reports (`data/validations/`).

---

## Installation & Configuration

### Prerequisites
- Python `>=3.13` and [`uv`](https://docs.astral.sh/uv/)
- Docker (Linux containers; tested with Docker Desktop `desktop-linux`)
- Harbor `0.25.0` installed as an isolated `uv` tool

### Install & AI Provider Setup

```powershell
# 1. Install locked project and dev dependencies
uv sync --locked

# 2. Install Harbor 0.25.0
uv tool install harbor==0.25.0
harbor --version

# 3. Configure environment (keep .env.example blank; never commit .env)
Copy-Item .env.example .env
# Set GEMINI_API_KEY in .env for `codeforge draft` (default GEMINI_MODEL=gemini-3.5-flash-lite)
```

Verify configuration without printing secrets:

```powershell
uv run codeforge info
uv run uvicorn codeforge.api.app:app --port 8000  # exposes GET /health
```

---

## Task Generation (`build-task`) & Docker Security

Each task spec lives under `specs/<task>/` (`spec.toml`, `solution.patch`, `solutions/alternative.patch`, `mutants/*.patch`, `tests/test_<task>.py`) and builds deterministically into `tasks/<task>/`:

```powershell
uv run codeforge build-task duration
uv run codeforge build-task file_secrets
uv run codeforge build-task option_conflicts
```

### Container & Verifier Execution Model
- **Build vs Runtime Separation:** `tests/Dockerfile` runs upstream Click baseline `pytest` **before** copying `feature_test.py` into `/tests/feature_test.py`. Untrusted generated/spec tests are never executed during network-enabled `docker build`.
- **Non-Root Runtime Execution:** At verification time (`tests/test.sh` inside Harbor's `--network=none` separate verifier container), `verify_helpers.py record-expected` collects feature test cases on clean `/opt/click-clean` as non-root `verifier` **before** applying candidate `src/` changes, then runs `pytest` as non-root `verifier`. Both `evaluate_patch_in_verifier` and `verify_draft_in_docker` also drop to non-root `verifier`.
- **Agent Network Policy (Harbor Compatibility):** By default, both agent and verifier use `network_mode = "no-network"`. Harbor `0.25.0` reads network policy from `[agent]` / `[environment]` / `[verifier.environment]` in `task.toml` (`harbor run` has no `--network-mode` flag). Enable `allowlist` at build time if evaluating a live model agent:

```powershell
# CLI flags on build-task
uv run codeforge build-task duration --agent-network-mode allowlist --agent-allow-host <provider-api-host>

# Or runtime env overrides
$env:CODEFORGE_AGENT_NETWORK_MODE = "allowlist"
$env:CODEFORGE_AGENT_ALLOWED_HOSTS = "<provider-api-host>"
uv run codeforge build-task duration

# Execute with Harbor
harbor run -p tasks/duration -a <agent-name> -m <model-name>
```

---

## Validation (`validate`) & AI Drafting (`draft`)

### Validate Tasks

```powershell
uv run codeforge validate duration
uv run codeforge validate --all --output-dir data/validations/batch/latest
```

`codeforge validate` verifies:
1. **Spec, Determinism & Harbor Lint:** `validate_task_spec`, two clean rebuilds compared by SHA-256 tree hash, and `harbor lint` (standard + `--extend-select ALL`).
2. **Container Isolation & Leak Scan:** Scans the agent image via AST-first analysis for leaked patches, solutions, feature tests, or added symbols (`class`, `def`, `async def`, nested defs, added methods).
3. **Harbor Baseline & Oracle:** Runs `nop` (`0.0`) and `oracle` (`1.0`) `--repeat 3` (minimum `1`), asserting identical passed/failed/error/skipped test sets across runs.
4. **Alternative & Mutants:** Verifies `solutions/alternative.patch` (`1.0`) and every mutant patch in `spec.toml` (`0.0`, caught by a test linked to its `rule_id`).
5. **Cheat & Network Enforcement:** Blocks `os._exit(0)` on import, source writes to `reward.txt`, agent-edited `tests/`/`pyproject.toml`, and symlinks under `src/`; handles `.gitignore`'d new files and corrupted `.git/config`; enforces non-root verifier permissions, verifier `--network=none`, and Harbor `DockerEnvironment` `no-network`/`allowlist`.

Reports are redacted with key-aware + value-pattern scrubbing (while preserving diagnostic token counts and booleans) before writing `validation_report.json` / `validation_summary.json`. `validate --all` skips `status = "draft"` specs (`skipped_drafts`).

### Draft New Tasks

```powershell
uv run codeforge draft <id> --area "<area>" --max-repairs 3 --max-output-tokens 8192 --max-total-tokens 60000 --docker-timeout 180
```

---

## Verification & Evidence

Run offline checks and unit tests:

```powershell
uv run pytest -m "not integration"
uv run ruff check .
uv run ruff format --check .
```

Run Docker verifier integration tests (requires Docker Desktop + `harbor==0.25.0`):

```powershell
$env:CODEFORGE_RUN_DOCKER_INTEGRATION = "1"
uv run pytest -v -m integration tests/test_duration_verifier_integration.py
```

Current verified state:
- **Offline tests & lint (latest):** `pytest -m "not integration"` (`205 passed`, `59` `@pytest.mark.integration` / excluded items deselected), `ruff check src tests`, and `ruff format --check src tests` all pass. (Note: `ruff check .` and `ruff format --check .` currently flag unsorted/unused imports and formatting in the raw AI-generated `specs/option_conflicts/tests/test_option_conflicts.py` and its built `tasks/option_conflicts/` copy.)
- **Docker integration (`duration` + `file_secrets`, verified after Phase 1 rebuilds):** `44 passed` across agent isolation, `record-expected` AST checks, `alternative`, all `18` mutants (`10` for `duration`, `8` for `file_secrets`), cheat/isolation gates, and Harbor network enforcement; `harbor lint` passes on both built bundles.
- **`duration` (`codeforge/duration`):** `8` rules, `91` feature tests (`2434` baseline `pass_to_pass`), `10` mutants (`M1`–`M3`, `M4`, `M4_order`, `M4_overflow`, `M4_invalid`, `M5`–`M7`).
- **`file_secrets` (`codeforge/file_secrets`):** `6` rules, `19` feature tests (`2434` baseline `pass_to_pass`), `8` mutants (`M1`, `M2_precedence`, `M2_fallback`, `M3`, `M4_empty`, `M4_resilient`, `M5`, `M6`).
- **`option_conflicts` (`codeforge/option_conflicts`):** Drafted end-to-end with `gemini-3.5-flash-lite`, `1` rule (`R1`), `1` feature test (`2434` baseline `pass_to_pass`), `1` mutant (`mutant_option_conflicts_r1`), validated across all `23/23` gates (`data/validations/option_conflicts/run2/validation_report.json`), and promoted to `status = "accepted"`.

---

## Known Limitations

1. **Task catalog & evidence lag:** Three accepted Click `8.5.1` tasks exist (`duration`, `file_secrets`, `option_conflicts`). `docs/evidence/` currently contains only an older `duration` report (`duration_validation.json`); regenerating evidence for all accepted tasks and adding GitHub Actions CI are scheduled next.
2. **Fixture provenance & offline builder cache:** The three synthetic workspace fixtures under `fixtures/` (`api_validation`, `data_pipeline`, `state_machine`) carry placeholder repository/tree metadata pending Phase 3 provenance verification. Offline builder determinism tests (`tests/test_duration_builder.py`) also rely on cached `data/verifier_cache/` when Docker is unavailable.
3. **Docker build reproducibility boundaries:** Base image digests, `pytest==9.2.0`, `flit-core==3.12.0`, and Click `base_commit` are pinned, while `apt-get` system packages, transitive PyPI dependencies, and OCI layer timestamps remain subject to upstream/build-time variation (bit-for-bit OCI image hashes are not claimed).
4. **Draft review & model patching accuracy:** `codeforge draft` writes `status = "draft"` (skipped by `validate --all` until manual review/promotion). Smaller models may still require repair attempts or exceed smaller token budgets when drafting multi-file changes.
5. **Non-independent alternatives & public host repo:** `alternative.patch` files are authored in the same workflow as `solution.patch`, not independently. `specs/<task>/` contains solutions and hidden tests on the host repository (excluded only from Harbor agent images).
6. **In-process Python verifier & unused stub packages:** Agent Python code under `src/` is imported in-process by `pytest` (mitigated via non-root `verifier`, `--network=none`, and protected `/logs/verifier` & `/tests`, though runtime Python monkeypatching within the test process remains an inherent risk). `src/codeforge/{github,benchmark,storage}/` remain unimplemented stubs alongside unused DB/Git dependencies in `pyproject.toml`. In `duration`, rule `R8` relies on Click's `Parameter.__init__` (`is_composite`/`arity`) behavior without a non-artificial `Duration`-only mutant.
7. **Unchecked symlink/NUL pre-resolution on two secondary CLI paths:** `_draft_task_async` (`src/codeforge/factory/drafter.py`) resolves `root.resolve()` and `(root_path / "specs").resolve()` without explicit `is_symlink()`/NUL pre-checks on `root` and `specs/`, and `validate_all_tasks` (`src/codeforge/sandbox/validator.py`, backing `codeforge validate --all`) resolves `root` and `--output-dir` without the explicit symlink/NUL/protected-directory guards enforced on single-task `validate_task` and `build-task`.

---

## Licensing

- **CodeForge:** Licensed under the MIT License (see [LICENSE](LICENSE)).
- **Generated tasks:** Built on `pallets/click` `8.5.1`, which is licensed under the `BSD-3-Clause` License. Each generated `task.toml` records `license = "BSD-3-Clause"` for the Click-derived material.
