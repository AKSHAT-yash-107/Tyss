# Task 5: `min_count` / `max_count` for `click.Option` (`multiple=True`)

Hand-authored specification and reference patches implementing `min_count` and `max_count` occurrence bounds on `multiple=True` options in `pallets/click` `8.5.1`.

- **Status:** `draft` (awaiting human review before acceptance)
- **Rules (`R1`–`R6`):** Opt-in/constructor order validation (`TypeError` before `ValueError`), occurrence counting & exact inclusive bounds (`BadParameter`), value source semantics & absent optional handling, execution order (`type_cast_value` → count bounds → `callback`), resilient parsing (`R5` has no standalone mutant because `Parameter.handle_parse_result` already suppresses `process_value` exceptions when `ctx.resilient_parsing=True`), and zero leakage into `to_info_dict()`, `--help`, or `show_default`.
- **Files:** `spec.toml`, `instruction.md`, `solution.patch`, `solutions/alternative.patch`, `tests/test_task5_multiple_count.py`, and 8 targeted mutants under `mutants/`.
