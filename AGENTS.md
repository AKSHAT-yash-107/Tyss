# CodeForge rules

- Goal: Harbor 0.25.0 feature-development tasks for pallets/click 8.5.1 (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).
- Only Docker + pytest decide acceptance. AI output never marks itself valid.
- Never edit files in `tasks/` by hand; change `specs/` or the builder and rebuild.
- Never weaken, skip or delete a test to make a gate pass. Report the failure.
- Unit tests run offline; Docker or Gemini tests use `@pytest.mark.integration`.
- Never print or commit `.env` or API keys.
- Shell scripts and Dockerfiles use LF line endings, UTF-8 without BOM.
- Check Harbor behaviour against its docs or CLI help; do not guess fields.
- Done means: `pytest`, `ruff check` and `ruff format --check` pass. Show the output.
