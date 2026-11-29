# API Validation Fixture

## Problem Statement

`OrderRequestValidator` in `src/api_validation/validator.py` validates incoming JSON-like order request payloads and returns immutable domain dataclasses or raises `PayloadValidationError` containing structured `ValidationIssue(field, code, message)` entries.

Observed defects:

1. **Boolean-as-integer coercion:** Python's `isinstance(True, int)` causes `bool` values passed for `quantity`, `unit_price_cents`, or `discount_percent` to pass type checks.
2. **Malformed nested structures raise unhandled exceptions:** Explicit `null` (`None`) or non-dict values for `customer`, `customer.address`, or `items[i]` trigger `AttributeError`/`TypeError` instead of raising `PayloadValidationError` with structured field paths.
3. **Off-by-one boundary rules:** `quantity=1` is rejected (`<= 1` instead of `< 1`) and `discount_percent=50` on `"free"` tier is rejected (`>= 50` instead of `> 50`).
4. **Non-finite floats:** `NaN` / `inf` values in `discount_percent` are not rejected.

## Running Tests

```bash
pytest -q tests
```
