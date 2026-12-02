# Agent Trials (`pallets/click` `8.5.1`)

End-to-end Harbor `0.25.0` agent evaluation runs across the five Click `8.5.1` tasks using Harbor's built-in `terminus-2` agent (`--env docker`).

## Temporary `tmux`-Copy Method

`Terminus2.setup()` runs `TmuxSession.start()` inside the task container. Because the shipped task containers enforce `network_mode = "no-network"` and only preinstall `git ca-certificates less`, running `terminus-2` directly against `tasks/<id>/` fails when `TmuxSession` attempts to install `tmux` offline.

To keep all shipped `tasks/` bundles untouched:
1. Copied `tasks/<id>` to `data/trial_tasks/<id>_tmux` (under gitignored `data/`).
2. Added `tmux` to the `apt-get install` line in `data/trial_tasks/<id>_tmux/environment/Dockerfile` only; changed nothing else.

## Model, Settings, and Secret Isolation

- **Agent:** `terminus-2` (Harbor `0.25.0`, LLM calls run on the host via `LiteLLM`)
- **Models tested:** `gemini/gemini-3.5-flash-lite` (`trial1`, `trial2`, `trial4`) and `gemini/gemini-3.5-flash` (`trial3`)
- **API key handling:** `GEMINI_API_KEY` was loaded from `.env` into the host PowerShell process only (never printed and without `--env-file`). Confirmed in Harbor `0.25.0` (`BaseAgent.extra_env`, `Trial._execute_agent`, and Docker Compose templates) that host `GEMINI_API_KEY` is not forwarded into the `no-network` task container when `--ae` is omitted.
- **Settings:** `-k 1`, `--api-key-name GEMINI_API_KEY`, `--ak max_turns=30|100`, `--ak 'llm_call_kwargs={"num_retries": 8|15}'`, `--timeout-multiplier 1|3`.

### Exact Commands Used

```powershell
# task5_trial1 (first attempt with -ak failed CLI parsing because -ak parses as -a k; rerun with --ak)
harbor run -p data/trial_tasks/task5_multiple_count_tmux -a terminus-2 -m gemini/gemini-3.5-flash-lite --api-key-name GEMINI_API_KEY -k 1 --ak max_turns=30 -o data/trials --job-name task5_trial1

# task5_trial2
harbor run -p data/trial_tasks/task5_multiple_count_tmux -a terminus-2 -m gemini/gemini-3.5-flash-lite --api-key-name GEMINI_API_KEY -k 1 --ak max_turns=100 --timeout-multiplier 3 -o data/trials --job-name task5_trial2

# task5_trial3
harbor run -p data/trial_tasks/task5_multiple_count_tmux -a terminus-2 -m gemini/gemini-3.5-flash --api-key-name GEMINI_API_KEY -k 1 --ak max_turns=100 --ak 'llm_call_kwargs={"num_retries":8}' --timeout-multiplier 3 -o data/trials --job-name task5_trial3

# task5_trial4
harbor run -p data/trial_tasks/task5_multiple_count_tmux -a terminus-2 -m gemini/gemini-3.5-flash-lite --api-key-name GEMINI_API_KEY -k 1 --ak max_turns=100 --ak 'llm_call_kwargs={"num_retries":15}' --timeout-multiplier 3 -o data/trials --job-name task5_trial4
```

## Results Summary (`task5_trial1`–`task5_trial4`)

| Trial | Model | Key Settings | Reward | Turns | Tokens (In / Cached / Out) | Cost (USD) | Wall-Clock Time | Outcome / What Ended It |
|---|---|---|---:|---:|---|---:|---:|---|
| `task5_trial1` | `gemini/gemini-3.5-flash-lite` | `max_turns=30`, default retries, `timeout_multiplier=1` | `0.0` | `30` | `558,705` / `465,421` / `17,669` (`576,374` total in+out) | `$0.0861` | `4m 30s` (`270.45s`) | Reached `max_turns=30` while exploring `src/click/core.py` (after 1 retried free-tier TPM 429); verifier ran and failed (`0/8`) |
| `task5_trial2` | `gemini/gemini-3.5-flash-lite` | `max_turns=100`, default retries, `timeout_multiplier=3` | `None` (errored) | `44` | `1,072,650` / `926,666` / `28,897` (`1,101,547` total in+out) | `$0.1438` | `6m 15s` (`375.57s`) | Stopped by `RateLimitError` (`429`, Free Tier `250k` input tokens/min TPM limit) before editing `src/click`; verifier did not run |
| `task5_trial3` | `gemini/gemini-3.5-flash` | `max_turns=100`, `num_retries=8`, `timeout_multiplier=3` | `None` (errored) | `7` | `23,660` / `0` / `649` (`24,309` total in+out) | `$0.0202` | `18m 16s` (`1096.23s`) | Stopped by `RateLimitError` (`429`, Free Tier `20` requests/day RPD limit; exhausted 8 LiteLLM retries) before editing `src/click`; verifier did not run |
| `task5_trial4` | `gemini/gemini-3.5-flash-lite` | `max_turns=100`, `num_retries=15`, `timeout_multiplier=3` | `1.0` | `57` | `1,609,323` / `1,429,102` / `32,862` (`1,642,185` total in+out) | `$0.1791` | `8m 47s` (`527.27s`) | Completed cleanly and edited `src/click/core.py`; verifier passed (`2442 passed, 24 skipped, 31000 deselected, 1 xfailed`, `8/8` feature tests) |

Note: Three of the four attempts did not complete because of Free Tier API quotas and tight initial budget (`trial1` ended at `max_turns=30` after a transient free-tier TPM `429` delay, `trial2` was stopped by free-tier TPM `429` rate limits, and `trial3` was stopped by the free-tier `20` RPD daily quota). With `num_retries=15` to wait out per-minute TPM resets on `gemini/gemini-3.5-flash-lite`, `task5_trial4` completed within `8m 47s` and passed all verifier checks (`reward = 1.0`).

## All Five Tasks Summary (`terminus-2`, `gemini/gemini-3.5-flash-lite`, `num_retries=15`, `max_turns=100`, `--timeout-multiplier 3`)

```powershell
harbor run -p data/trial_tasks/<id>_tmux -a terminus-2 -m gemini/gemini-3.5-flash-lite --api-key-name GEMINI_API_KEY -k 1 --ak max_turns=100 --ak 'llm_call_kwargs={"num_retries":15}' --timeout-multiplier 3 -o data/trials --job-name <id>_trial1
```

(For `task5_multiple_count`, the matching run is `--job-name task5_trial4` on `data/trial_tasks/task5_multiple_count_tmux`.)

| Task | Trial Job | Reward | Turns | Tokens (In / Cached / Out) | Cost (USD) | Wall-Clock Time | Outcome / What Ended It |
|---|---|---:|---:|---|---:|---:|---|
| `duration` | `duration_trial1` | `0.0` | `91` | `4,142,724` / `3,852,016` / `49,112` (`4,191,836` in+out) | `$0.3256` | `18m 55s` (`1135.38s`) | Agent completed; verifier `2523 passed, 2 failed` (`+1h +30m`, `10^50s`) |
| `file_secrets` | `file_secrets_trial1` | `0.0` | `69` | `3,227,377` / `3,003,400` / `48,687` (`3,276,064` in+out) | `$0.2790` | `15m 19s` (`919.32s`) | Agent completed; verifier `2451 passed, 2 failed` (`ONE_FILE` error text, `multiple=True` redaction) |
| `option_conflicts` | `option_conflicts_trial1` | `1.0` | `67` | `1,791,150` / `1,594,274` / `22,608` (`1,813,758` in+out) | `$0.1634` | `9m 12s` (`552.42s`) | Agent completed cleanly; verifier passed (`2435 passed`, `VERIFY_PASS: feature=1`) |
| `task4_option_alias` | `task4_option_alias_trial1` | `0.0` | `100` | `4,088,590` / `3,711,103` / `40,083` (`4,128,673` in+out) | `$0.3248` | `19m 3s` (`1143.85s`) | Hit `max_turns=100` (edited `src/click/parser.py` only, before `src/click/core.py`); verifier `2434 passed, 7 failed` |
| `task5_multiple_count` | `task5_trial4` | `1.0` | `57` | `1,609,323` / `1,429,102` / `32,862` (`1,642,185` in+out) | `$0.1791` | `8m 47s` (`527.27s`) | Agent completed cleanly; verifier passed (`2442 passed`, `8/8` feature tests) |

## Saved Files

- `task5_trial1_result.json`–`task5_trial4_result.json`: Job-level `result.json` outputs for `task5_multiple_count` (no raw trajectories, panes, or recordings)
- `duration_trial1_result.json`, `file_secrets_trial1_result.json`, `option_conflicts_trial1_result.json`, `task4_option_alias_trial1_result.json`: Job-level `result.json` outputs for the other four Click `8.5.1` tasks
- `task5_trial4_reward.txt`: Verifier reward file (`1`)
- `task5_trial4_test-stdout.txt`: Verifier pytest stdout (`2442 passed`, `8/8` feature tests)
- `task5_agent_solution.patch`: Final `src/click` diff produced by `terminus-2` in `task5_trial4`
