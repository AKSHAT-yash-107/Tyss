# Tyss

Tyss is a coding task factory for the Innodata Frontier AI Hackathon (Track 1). It turns the
`pallets/click` 8.5.1 repository, pinned to one commit, into validated **feature-development
tasks** packaged for [Harbor](https://github.com/laude-institute/harbor) 0.25.x. Each task asks an
agent to add one new behaviour; judges check it with a fixed reward, mutation tests and
anti-cheat gates.

- Base repository: `pallets/click`, tag `8.5.1`
- Base commit: `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`
- Licence: code is MIT (see `LICENSE`). Generated tasks build on Click, which is BSD-3-Clause;
  each `task.toml` records `license = "BSD-3-Clause"`.

## Tasks

| Task | Feature | Origin | Rules | Official nop / oracle |
|---|---|---|---|---|
| `duration` | `click.Duration` parameter type | hand-built | 8 | 0.0 / 1.0 |
| `file_secrets` | opt-in `NAME_FILE` env var loading | hand-built | 6 | 0.0 / 1.0 |
| `option_conflicts` | `conflicts_with` on options | AI-drafted, validated | 1 | 0.0 / 1.0 |
| `task4_option_alias` | deprecated option aliases | hand-built | 6 | 0.0 / 1.0 |
| `task5_multiple_count` | `min_count` / `max_count` for repeated options | hand-built, after a rejected AI draft | 6 | 0.0 / 1.0 |

The five tasks cover different parts of Click: parameter types, environment loading, option
interaction, option naming, and occurrence counting.

## Pipeline

```
specs/<id>/        spec.toml, instruction, solution.patch, alternative patch,
                   feature tests, mutants (the source of truth)
   |  codeforge build-task <id>
   v
tasks/<id>/        Harbor bundle: task.toml, instruction.md, environment/, tests/, solution/
   |  codeforge validate <id>   /   validate --all
   v
data/validations/  gate-by-gate report (JSON, redacted)
```

- **Drafting (`codeforge draft <id> --area <area>`):** Gemini proposes source edits, tests and
  mutants. Edits must match existing text exactly once, and only files under `src/click/` may
  change. Generated code never runs on the host; it runs in Docker with no network. Repairs can
  change patches only, never rules or tests. A draft is `status = "draft"` until a person accepts
  it after validation.
- **Build:** renders the Harbor bundle deterministically. Two builds of the same spec produce
  identical files.
- **Validate:** runs these gates in Docker, with no network:
  - `spec_validation`, `determinism`, `harbor_lint`, `agent_isolation`, `verifier_build`
  - `nop_1..3` (must score 0.0), `oracle_1..3` (must score 1.0), repeatability checks
  - `alternative` (an independent or documented second solution scores 1.0)
  - `mutant:<id>` (each mutant must score below 1.0 with a test linked to its rule failing)
  - `cheat_*` and `isolation_*` (tampering and escape attempts must score 0.0)

## Scoring

The verifier follows the hackathon rule:

- Any baseline regression, missing or skipped feature test, or anti-tamper violation: **0.0**
- All feature tests and baseline tests pass: **1.0**
- Otherwise: passed feature tests divided by total feature tests

## Requirements

- Windows 11 or Linux, Python 3.13, Docker Desktop (running)
- `uv` or a virtual environment with `pip install -e .`
- Harbor 0.25.x on `PATH` (`pip install "harbor==0.25.*"`)
- A Gemini API key in `.env` as `GEMINI_API_KEY`. **Never commit `.env`.** Only `.env.example`
  (blank values) belongs in the repo.

## Quick start

```powershell
.\.venv\Scripts\Activate.ps1

# Build and validate one task
.\.venv\Scripts\codeforge.exe build-task duration
.\.venv\Scripts\codeforge.exe validate duration --output-dir data/validations/duration

# Validate every accepted task
.\.venv\Scripts\codeforge.exe validate --all --output-dir data/validations/all

# Official Harbor checks (reproduce the baseline and oracle)
harbor run -p tasks\duration -a nop -k 1 -o data\harbor_official\duration_nop --no-delete -y
harbor run -p tasks\duration -a oracle -k 1 -o data\harbor_official\duration_oracle --no-delete -y
```

Offline tests (no Docker, no API):

```powershell
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\ruff.exe format --check src tests
.\.venv\Scripts\python.exe -m pytest -m "not integration" -q
```

Docker integration tests (needs Docker running):

```powershell
$env:CODEFORGE_RUN_DOCKER_INTEGRATION = "1"
.\.venv\Scripts\python.exe -m pytest -m integration -q
```

## Evidence

- `docs/evidence/final_validation/`: the final `validate --all` run on a clean tree
  (`git_dirty: false`) for all five tasks.
- `docs/evidence/harbor_official/`: official `nop` and `oracle` Harbor runs for all five tasks.
- `docs/evidence/agent_trials/`: agent trials with `terminus-2` and `gemini-3.5-flash-lite`.
  Summary table below.
- `docs/evidence/draft_attempts/`: a rejected AI draft (`multiple_count`), kept as failure evidence.

### Agent trials (one attempt per task)

Agent: `terminus-2`, model `gemini/gemini-3.5-flash-lite`, `num_retries=15`, `max_turns=100`,
network disabled inside the container. Tasks were copied to a temporary location with `tmux` added
to the agent image only. Trials ran before the scoring change to fractional reward, so these
rewards are binary.

| Task | Reward | Turns | Cost (USD) | Outcome |
|---|---|---|---|---|
| duration | 0.0 | 91 | 0.33 | Completed; 2 of 91 feature tests failed |
| file_secrets | 0.0 | 69 | 0.28 | Completed; 2 of 19 feature tests failed |
| option_conflicts | 1.0 | 67 | 0.16 | Solved |
| task4_option_alias | 0.0 | 100 | 0.32 | Turn limit reached before the core change |
| task5_multiple_count | 1.0 | 57 | 0.18 | Solved |

Earlier attempts on `task5_multiple_count` were stopped by free-tier quota limits, not by the task.

## Known limitations

- **Free-tier quotas** limit agent trials. Daily and per-minute caps stopped several runs.
- **Agent image needs `tmux`** for `terminus-2`. The verifier image does not include it.
- **`option_conflicts` has no independent alternative solution**, so its alternative gate is
  skipped with a stated reason.
- **The verifier is not tamper-proof.** Agent code runs in the same CPython process as the
  pytest worker and its integrity checks. A malicious submission may be able to obtain reward
  1.0 without implementing the feature. Known bypasses were found in review and are documented.
  A process-isolated verifier is future work. The `security/p0-remediation` branch is a partial
  mitigation under review and is not merged.
- **`option_conflicts` covers one rule and one feature test**, so its coverage is thinner than
  the other four tasks.
- **Rejected AI draft attempts are kept as evidence** in `docs/evidence/draft_attempts/`.
- **The reference solutions are public** in this repository, as the hackathon design requires.
  Judges may read them; the verifier keeps feature tests separate from the agent's workspace.
- **Harbor's exact container-level reproducibility is not claimed.** Upstream package sources
  (apt, base image layers) can change over time. Pinned commit, base image digest and package
  versions are recorded.

## Models and tools

- **Gemini** (`gemini-3.5-flash-lite`): AI drafting and agent trials.
- **Google Antigravity** (Gemini session): authored the reference and alternative patches, the
  tests and the mutants for the hand-built tasks. The alternative patch is recorded as
  non-independent where it saw the reference.
- **Harbor 0.25.0**: task format, official `nop`/`oracle` runs, agent runner.
- **Docker Desktop**, **pytest 9.2.0**, **ruff**, **Pydantic v2**, **Typer**, **google-genai**.

## Repository layout

```
src/codeforge/   CLI, factory (builder, drafter, spec validator), sandbox (validator, Docker
                 harness, redaction), patching, schemas, services (Gemini client)
specs/           source specifications (one folder per task)
tasks/           generated Harbor bundles (never edit by hand)
tests/           offline unit tests and Docker integration tests
docs/evidence/   validation, official and agent-trial evidence
```