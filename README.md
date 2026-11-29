# CodeForge

Research-grade AI Coding Task Factory and deterministic bug-fix benchmark built with Python, FastAPI, Google Gemini (`google-genai`), GitHub, Pytest, and Docker.

## Core Design Principles

1. **Provider-Agnostic AI Layer:** AI capabilities are abstracted behind an explicit provider interface, with Google Gemini implemented in `src/codeforge/services/gemini_client.py` using the official `google-genai` SDK.
2. **Strict Separation of Generation vs. Evaluation:** AI models analyze code, propose tasks, and generate patches, but **only** the independent Docker + Pytest evaluation harness determines whether a benchmark task is resolved.
3. **Reproducibility & Isolation:** Candidate patches are evaluated in isolated Docker containers with pinned commits, hidden grading tests, and strict resource/time limits.

## Quickstart (P0 Bootstrap)

```powershell
# 1. Create and activate virtual environment
uv venv .venv
.venv\Scripts\Activate.ps1

# 2. Install package with dev dependencies
uv pip install -e ".[dev]"

# 3. Configure environment variables
Copy-Item .env.example .env
# Edit .env and set GEMINI_API_KEY and GEMINI_MODEL

# 4. Run smoke tests and linter
pytest
ruff check src tests
```
