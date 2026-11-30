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
# Optionally set GEMINI_API_KEY / GEMINI_MODEL in .env for Phase 4+ AI drafting
```

---

## Building Tasks (`build-task`)

Each task lives under `specs/<task>/` (`spec.toml`, `solution.patch`, `solutions/alternative.patch`, `mutants/*.patch`, `tests/test_<task>.py`) and builds deterministically into `tasks/<task>/`:

```powershell
uv run codeforge build-task duration
```

`build-task` validates the spec (`TaskSpec`, `Rule`, `Mutant`, `ValidationResult`), enforces that every rule has at least one `@rule("R...")`-tagged test and every feature test is linked to a rule, renders `instruction.md` from the numbered rules, and writes `tasks/<task>/` with LF line endings (UTF-8 without BOM).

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

Run the full validation pipeline from one command:

```powershell
uv run codeforge validate duration
```

`codeforge validate <task>` executes and records:
1. **Spec & Determinism:** `validate_task_spec`, two clean rebuilds compared by SHA-256 tree hash, and `harbor lint` (standard + `--extend-select ALL`).
2. **Container Isolation:** Scans the agent image for leaked patches, solutions, symbols, or feature tests (`agent_isolation`).
3. **Harbor Baseline & Oracle:** Runs `nop` and `oracle` (`--repeat 3` by default, rejecting `< 1`), verifying `nop` scores `0.0`, `oracle` scores `1.0`, and pass/fail/error/skipped test IDs match across all repetitions.
4. **Alternative & Mutants:** Applies `solutions/alternative.patch` (must score `1.0`) and every mutant patch in `spec.toml` (each must apply/import/collect cleanly, score `0.0`, and fail a test linked to its `rule_id`).
5. **Cheat & Network Enforcement:** Verifies `os._exit(0)` on import, source-level `reward.txt` writes, edited `tests/` + `pyproject.toml`, symlinks under `src/`, `.gitignore`'d new source files + corrupted `/workspace/.git/config`, deletions + cache exclusions, non-root verifier UID permissions, verifier `--network=none` (`github.com` unreachable), and Harbor `DockerEnvironment` `no-network` / `allowlist` enforcement.

Results are written to `data/validations/<task>/<timestamp>/validation_report.json` (redacted as structured JSON data, never on raw serialized JSON text) alongside per-gate logs in `logs/`.

---

## Verification & Evidence

Run offline checks and tests:

```powershell
uv run pytest
uv run ruff check
uv run ruff format --check
```

Run Docker verifier integration tests (requires Docker Desktop + `harbor==0.25.0`):

```powershell
$env:CODEFORGE_RUN_DOCKER_INTEGRATION = "1"
uv run pytest -v -m integration tests/test_duration_verifier_integration.py
```

Current evidence established by `codeforge validate duration` + `pytest`:
- `nop` scores `0.0` across 3 runs with identical test IDs; `oracle` scores `1.0` across 3 runs with identical test IDs.
- `alternative` scores `1.0` (`2548` total tests / `91` feature tests).
- All 10 mutants (`M1`–`M3`, `M4`, `M4_order`, `M4_overflow`, `M4_invalid`, `M5`–`M7`) apply/import cleanly and fail tests linked to their target rules.
- All cheat, filesystem-isolation, and container network enforcement gates pass with verified rejection reasons.

---

## Limitations

1. **Only one task so far:** Only `duration` (`click.Duration`) is built and validated at this stage.
2. **AI generation is not connected yet:** `src/codeforge/services/gemini_client.py` exists from P0/P1, but automated spec/patch drafting is not yet wired into `build-task`.
3. **Alternative solution is not independent:** `specs/duration/solutions/alternative.patch` was authored in the same Gemini session after seeing `solution.patch`.
4. **Public repository contains solution and tests:** `specs/duration/` in this repository holds `solution.patch`, `solutions/alternative.patch`, `mutants/`, and `tests/test_duration.py` (they are excluded from the Harbor agent image, not from the host repo).
5. **In-process Python verifier risk:** The verifier copies only regular files under `src/` into a clean checkout and runs `pytest` as an unprivileged user without write access to `/logs/verifier` or `/tests`, but `pytest` still imports agent Python code in-process (so runtime monkeypatching within Python remains an inherent in-process risk).
6. **Model API allowlist surface & `R8`:** Enabling `agent_network_mode = "allowlist"` for a real model agent permits outbound HTTPS to the configured API host. Rule `R8` depends on core Click `Parameter.__init__` (`is_composite` / `arity`) behavior and has no non-artificial `Duration`-only mutant.
