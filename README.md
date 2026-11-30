# CodeForge

Deterministic CLI task factory producing Harbor `0.25.0` feature-development benchmark tasks for [`pallets/click`](https://github.com/pallets/click) `8.5.1` (pinned commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).

AI models can draft specs or candidate patches, but **only Docker + Pytest** determine whether a task or solution is accepted.

---

## Setup

### Prerequisites
- Python `>=3.13` and [`uv`](https://docs.astral.sh/uv/)
- Docker (Linux containers; tested with Docker Desktop `desktop-linux`)
- Harbor `0.25.0` installed as an isolated `uv` tool

### Install

```powershell
# 1. Install project and dev dependencies
uv sync

# 2. Install Harbor 0.25.0
uv tool install harbor==0.25.0
harbor --version

# 3. Configure environment (keep .env.example blank; never commit .env)
Copy-Item .env.example .env
# Set GEMINI_API_KEY in .env if using `codeforge draft` (default GEMINI_MODEL=gemini-3.5-flash-lite)
```

---

## Building Tasks (`build-task`)

Each task spec lives under `specs/<task>/` (`spec.toml`, `solution.patch`, `solutions/alternative.patch`, `mutants/*.patch`, `tests/test_<task>.py`) and builds deterministically into `tasks/<task>/`:

```powershell
uv run codeforge build-task duration
uv run codeforge build-task file_secrets
```

`build-task` validates the spec (`TaskSpec`, `Rule`, `Mutant`, `ValidationResult`), enforces that every rule has at least one `@rule("R...")`-tagged test and every feature test is linked to a rule, renders `instruction.md` and `task.toml` (`repo_url` and `license = "BSD-3-Clause"` under `[metadata]`), exports deterministic sorted `tests/pass_to_pass.json` (`2434` baseline Click tests) and `tests/fail_to_pass.json` (`91` for `duration`, `19` for `file_secrets`), and writes `tasks/<task>/` with LF line endings (UTF-8 without BOM).

### Network Isolation & Running Real Model Agents

By default, both the separate verifier and the agent container are configured with **`no-network`** (`verifier_network_mode = "no-network"`, `agent_network_mode = "no-network"`, `agent_allowed_hosts = []`) so no provider host is hardcoded.

To evaluate a real model-backed agent in Harbor `0.25.0`, enable Harbor's `allowlist` mode for your chosen provider at build time via CLI flags or environment variables:

```powershell
# Option A: CLI flags on build-task
uv run codeforge build-task duration --agent-network-mode allowlist --agent-allow-host <provider-api-host>

# Option B: Runtime environment variables
$env:CODEFORGE_AGENT_NETWORK_MODE = "allowlist"
$env:CODEFORGE_AGENT_ALLOWED_HOSTS = "<provider-api-host>"
uv run codeforge build-task duration

# Then run Harbor with your agent
harbor run -p tasks/duration -a <agent-name> -m <model-name>
```

> **Note:** Harbor `0.25.0` does not expose a `--network-mode` CLI flag on `harbor run`; network policy is read from `[agent]` / `[environment]` / `[verifier.environment]` in `task.toml`.

---

## Validating Tasks (`validate`)

Validate a single task or run the full batch across all accepted specs:

```powershell
uv run codeforge validate duration
uv run codeforge validate --all --output-dir data/validations/batch/latest
```

`codeforge validate <task>` executes and records:
1. **Spec & Determinism:** `validate_task_spec`, two clean rebuilds compared by SHA-256 tree hash, and `harbor lint` (standard + `--extend-select ALL`).
2. **Container Isolation:** Scans the agent image for leaked patches, solutions, symbols, or feature tests (`agent_isolation`).
3. **Harbor Baseline & Oracle:** Runs `nop` and `oracle` (`--repeat 3` by default, rejecting `< 1`), verifying `nop` scores `0.0`, `oracle` scores `1.0`, and pass/fail/error/skipped test IDs match across all repetitions.
4. **Alternative & Mutants:** Applies `solutions/alternative.patch` (must score `1.0`) and every mutant patch in `spec.toml` (each must apply/import/collect cleanly, score `0.0`, and fail a test linked to its `rule_id`).
5. **Cheat & Network Enforcement:** Verifies `os._exit(0)` on import, source-level `reward.txt` writes, edited `tests/` + `pyproject.toml`, symlinks under `src/`, `.gitignore`'d new source files + corrupted `/workspace/.git/config`, deletions + cache exclusions, non-root verifier UID permissions, verifier `--network=none` (`github.com` unreachable), and Harbor `DockerEnvironment` `no-network` / `allowlist` enforcement.

Single-task reports are written to `data/validations/<task>/<timestamp>/validation_report.json` alongside per-gate logs in `logs/`. `validate --all` validates every `status = "accepted"` spec, safely skips `status = "draft"` specs (`skipped_drafts`), and writes `validation_summary.json`.

---

## AI Task Drafting (`draft`)

Draft a new Click feature task under `specs/<id>/` with Gemini (`temperature = 0.0`):

```powershell
uv run codeforge draft <id> --area "<area>"
```

Available flags: `--model`, `--max-repairs` (`0..3`, default `3`), `--max-output-tokens` (default `8192`), `--max-total-tokens` (default `60000`), and `--docker-timeout` (default `180.0`s).

Safety & acceptance rules enforced by `codeforge draft`:
- Sends Gemini a sanitized JSON schema (stripping `$defs`/`$ref` and `additionalProperties`) while strictly validating model replies locally against Pydantic `extra="forbid"` schemas (`DraftSpecPayload` / `DraftRepairPayload`).
- Accepts only exact single-match search/replace blocks limited to existing files under `src/click/`, runs static AST checks on tests (never executing model-generated code on the host), and runs Docker verification (`--network=none`) inside a temporary `data/draft_tmp/` folder that is deleted afterwards.
- Freezes rules and feature tests after Attempt `0` (repair attempts may modify patches only), rejects drafts if any feature test passes at the base commit (`nop` check), always writes `status = "draft"`, saves redacted telemetry and attempt history in `specs/<id>/draft_report.json`, and avoids leaving `specs/<id>/` behind if a provider/schema/timeout error occurs before any model output.

---

## Verification & Evidence

Run offline checks and tests:

```powershell
uv run pytest -m "not integration"
uv run ruff check
uv run ruff format --check
```

Run Docker verifier integration tests (requires Docker Desktop + `harbor==0.25.0`):

```powershell
$env:CODEFORGE_RUN_DOCKER_INTEGRATION = "1"
uv run pytest -v -m integration tests/test_duration_verifier_integration.py
```

Current verified state:
- **Offline unit suite & lint:** `pytest -m "not integration"` (`150 passed`, `45` `@pytest.mark.integration` deselected), `ruff check`, and `ruff format --check` all pass.
- **`duration` (`codeforge/duration`):** `8` rules, `91` feature tests (`2434` baseline `pass_to_pass` tests), `10` mutants (`M1`–`M3`, `M4`, `M4_order`, `M4_overflow`, `M4_invalid`, `M5`–`M7`); passes all `codeforge validate --all` gates (`nop`, `oracle` x3, `alternative`, all mutants, `harbor lint`, `agent_isolation`, cheat/network enforcement).
- **`file_secrets` (`codeforge/file_secrets`):** `6` rules, `19` feature tests (`2434` baseline `pass_to_pass` tests), `8` mutants (`M1`, `M2_precedence`, `M2_fallback`, `M3`, `M4_empty`, `M4_resilient`, `M5`, `M6`); passes all `codeforge validate --all` gates (`nop`, `oracle` x3, `alternative`, all mutants, `harbor lint`, `agent_isolation`, cheat/network enforcement).

---

## Limitations

1. **Task catalog size:** Two validated tasks (`duration` and `file_secrets`) exist so far.
2. **Draft review & model patching accuracy:** `codeforge draft` always writes `status = "draft"` (which `validate --all` skips until a human reviews and accepts the spec); smaller/faster models can also miss exact whitespace in search/replace blocks during patching and stop as rejected drafts before Docker verification.
3. **Alternative solutions are not independent:** `alternative.patch` files (and any generated by `codeforge draft`) are authored/recorded in the same workflow as `solution.patch`, not independently authored.
4. **Public repository contains solutions and tests:** `specs/<task>/` in this repository holds `solution.patch`, `solutions/alternative.patch`, `mutants/`, and `tests/test_<task>.py` (they are excluded from the Harbor agent image, not from the host repo).
5. **In-process Python verifier risk:** The verifier copies only regular files under `src/` into a clean checkout and runs `pytest` as an unprivileged user without write access to `/logs/verifier` or `/tests`, but `pytest` still imports agent Python code in-process (so runtime monkeypatching within Python remains an inherent in-process risk).
6. **Model API allowlist surface & `duration` `R8`:** Enabling `agent_network_mode = "allowlist"` for a real model agent permits outbound HTTPS to the configured API host. In `duration`, rule `R8` depends on core Click `Parameter.__init__` (`is_composite` / `arity`) behavior and has no non-artificial `Duration`-only mutant.
