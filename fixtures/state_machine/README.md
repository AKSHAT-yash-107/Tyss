# State Machine Fixture

## Problem Statement

`WorkflowMachine` in `src/state_machine/workflow.py` models a deterministic job execution lifecycle across `PENDING`, `RUNNING`, `FAILED`, `SUCCEEDED`, `CANCELLED`, and `DEAD_LETTER` states, supporting up to `max_retries` retries after the initial attempt (total attempts = `1 + max_retries`).

Observed defects:

1. **Terminal state violation:** `cancel()` allows `SUCCEEDED` and `DEAD_LETTER` jobs to transition to `CANCELLED`. Terminal states (`SUCCEEDED`, `CANCELLED`, `DEAD_LETTER`) must never transition to another state.
2. **Off-by-one retry limit & pre-validation mutation:** `retry()` uses `< max_retries` instead of `<= max_retries` (dropping the last retry) and increments `attempt` before validating state/idempotency.
3. **Operation-blind idempotency:** Reusing an `idempotency_key` across two different operations (e.g., `start("k1")` followed by `succeed("k1")`) treats the second operation as an idempotent no-op instead of executing or rejecting it.

## Running Tests

```bash
pytest -q tests
```
