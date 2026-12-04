# CodeForge Developer Toolchain Integration

> **Status: tooling history, not part of the benchmark.** This file records the Antigravity
> editor setup used during development. The benchmark product is the Python task factory in
> `src/codeforge/`, the five task bundles in `tasks/`, and their evidence in `docs/evidence/`.
> The React, Vite, Tailwind and shadcn/ui frontend described below is **not** present in this
> repository. Frontend and dashboard work is future scope.

This document records the Antigravity-scoped engineering environment integrated into **CodeForge** (`React + Vite + TypeScript`, `Tailwind CSS v4`, `shadcn/ui`, `FastAPI`, and `Google Gemini` via `google-genai`).

All workspace installations target **Google Antigravity** only, preserve existing project rules (`AGENTS.md` was not created or overwritten), leave backend application code untouched, and keep all credentials outside the repository.

---

## 1. Integrated Tools Summary

| Tool | Role in CodeForge | Scope | Version / Pin | Status |
| :--- | :--- | :--- | :--- | :--- |
| **GSD Core** | Spec-driven planning, execution, verification, and phase memory | Workspace (`.agents/`) + `~/.gsd/defaults.json` | `@opengsd/gsd-core@1.23.0` (`d945501a7f1930849d84a7a3315dcc32240a390f`) | Installed |
| **CodeRabbit** | Automated PR code review & static analysis configuration | Repo root (`.coderabbit.yaml`) | Schema `v2` (`schema.v2.json`) | Config ready; GitHub App pending user auth |
| **Mobbin MCP** | Real-world UI/UX screen & flow reference search | Workspace (`.agents/mcp_config.json`) | Remote Streamable HTTP (`https://api.mobbin.com/mcp`) | Configured; OAuth pending |
| **Taste Skill** | Full-page company/landing/editorial UI generation & headless browser gate | Workspace (`.agents/skills/design-taste-frontend/`) | `tasteskill 2.5.1` (`952435f63acece7d2fcb4b4d3c1786c1c43603e0`) | Installed & pinned |
| **Impeccable** | Interactive app UI steering, critique, accessibility/perf audit & anti-slop detector | Workspace (`.agent/skills/impeccable/`, `.agents/hooks.json`) + user binary cache | `impeccable@4.12.0` / engine `0.1.32` (`89dd7ea1627fa5a68fc528212293fa9e46ee8972`) | Installed |
| **Figma MCP** | Design context extraction & Code Connect mapping | Workspace (`.agents/mcp_config.json`) | Remote Streamable HTTP (`https://mcp.figma.com/mcp`) | Configured; OAuth pending |

---

## 2. Installation Paths & Inventory

### Workspace-Scoped Files (Repository)

- **GSD Core (`.agents/`)**
  - `.agents/skills/gsd-*/SKILL.md` (72 Antigravity workflow skills)
  - `.agents/agents/gsd-*.md` (65 Antigravity subagent definitions)
  - `.agents/gsd-core/` (workflows, templates, references, `VERSION`, `gsd-tools.cjs`)
  - `.agents/hooks/` and `.agents/hooks/lib/` (lifecycle & security guard hooks)
  - `.agents/settings.json` (GSD hooks + `permissions.allow` for `.agents/` paths)
  - `.agents/gsd-file-manifest.json`, `.agents/gsd-install-state.json`, `.agents/.gsd-profile`, `.agents/.gsd-staging/`
  - `.agents/scripts/changeset/`
- **Taste Skill (`.agents/skills/design-taste-frontend/` & `skills-lock.json`)**
  - `.agents/skills/design-taste-frontend/SKILL.md`
  - `.agents/skills/design-taste-frontend/scripts/` (`start.mjs`, `consistency.mjs`, `copy-lint.mjs`, `gate.mjs`, `photos.mjs`, `icons.mjs`, `effects.mjs`, `moments.mjs`, `perf.mjs`, `shoot.mjs`)
  - `.agents/skills/design-taste-frontend/assets/`, `library/`, `references/`
  - `skills-lock.json` (locks `design-taste-frontend` to commit `952435f63acece7d2fcb4b4d3c1786c1c43603e0` and SHA-256 `b10eab0a9684cd09cf34c31ef04a3bf530a5f4404422f9c520d42372d670c7fc`)
- **Impeccable (`.agent/skills/impeccable/` & `.agents/hooks.json`)**
  - `.agent/skills/impeccable/SKILL.md`
  - `.agent/skills/impeccable/reference/` (playbooks for all 24 commands: `init`, `document`, `shape`, `critique`, `audit`, `polish`, `bolder`, `quieter`, `distill`, `harden`, `onboard`, `animate`, `colorize`, `typeset`, `layout`, `delight`, `overdrive`, `clarify`, `adapt`, `optimize`, `live`, `generate`, `extract`, `craft`, plus `foundations.md`, `doctor.md`, `hooks.md`)
  - `.agent/skills/impeccable/scripts/` (`impeccable.cmd`, `impeccable`, `VERSION`, `engine-checksums.txt`, `live-browser*.js`)
  - `.agents/hooks.json` (`PostToolUse` & `Stop` design-detector hook for Antigravity)
- **CodeRabbit (`.coderabbit.yaml`)**
  - `.coderabbit.yaml` at repository root
- **Workspace MCP Servers (`.agents/mcp_config.json`)**
  - Configures `gsd`, `mobbin`, and `figma`

### Machine-Local Files Outside Repository

- `C:\Users\KIIT0001\.impeccable\bin\0.1.32\impeccable.exe` — Impeccable native CLI/detector binary (`0.1.32`), SHA-256-verified by the npm installer against `engine-checksums.txt`.
- `~/.gsd/defaults.json` — Written by GSD Core installer (`resolve_model_ids: "omit"`, `runtime: "antigravity"`).
- `~/.gemini/antigravity/mcp_oauth_tokens.json` — Local Antigravity OAuth token cache populated only after the user authenticates Mobbin/Figma MCP in the UI.

---

## 3. Versions, Commits & Reproduction Commands

| Tool | Exact Pin / Commit | Reproducible Command |
| :--- | :--- | :--- |
| **GSD Core** | `@opengsd/gsd-core@1.23.0`<br>Commit: `d945501a7f1930849d84a7a3315dcc32240a390f` | `npx --yes @opengsd/gsd-core@1.23.0 --antigravity --local` |
| **Taste Skill** | `Leonxlnx/taste-skill` (`tasteskill 2.5.1`)<br>Commit: `952435f63acece7d2fcb4b4d3c1786c1c43603e0` | `npx --yes skills add https://github.com/Leonxlnx/taste-skill --skill design-taste-frontend --agent antigravity --copy -y` |
| **Impeccable** | `impeccable@4.12.0` (engine `0.1.32`)<br>Commit: `89dd7ea1627fa5a68fc528212293fa9e46ee8972` | `npx --yes impeccable@4.12.0 install --providers=antigravity --scope=project -y` |
| **CodeRabbit** | Schema `https://coderabbit.ai/integrations/schema.v2.json` | Committed in `.coderabbit.yaml` |
| **Mobbin MCP** | Hosted Streamable HTTP | `https://api.mobbin.com/mcp` in `.agents/mcp_config.json` |
| **Figma MCP** | Hosted Streamable HTTP | `https://mcp.figma.com/mcp` in `.agents/mcp_config.json` |

---

## 4. Configuration & Separation of Concerns

### Avoiding Duplicate Design Rules (Taste Skill vs. Impeccable)

Both `design-taste-frontend` and `impeccable` are installed as **on-demand Antigravity Skills** (progressive disclosure), not always-on `AGENTS.md` / `.agents/rules/*.md` files. To avoid conflicting or duplicated design instructions when building CodeForge's UI:

- **Use `design-taste-frontend` (Taste Skill)** for public marketing, showcase, or editorial landing pages where full-screen layout deals (`start.mjs`, `layout/deal.mjs`), photography curation, and the headless browser finish gate (`gate.mjs` / `consistency.mjs`) apply.
  - **Runtime requirements inspected in `SKILL.md`**: Node.js 22+ (verified `v24.11.1`), Chrome/Edge/Chromium (verified installed on Windows), optional `ffmpeg` (not currently on `PATH`; only needed for WebP conversion and phone hero cropping in `photos.mjs`), no API keys.
- **Use `impeccable`** for CodeForge's React + Vite + TypeScript + Tailwind CSS v4 + shadcn/ui application UI (`Operate` mode: benchmark dashboards, task inspectors, forms, settings) via `/impeccable init`, `/impeccable document`, `/impeccable critique`, `/impeccable audit`, `/impeccable polish`, and static/rendered slop detection (`.\.agent\skills\impeccable\scripts\impeccable.cmd detect`).
  - Individual commands can optionally be pinned as standalone shortcuts via `.\.agent\skills\impeccable\scripts\impeccable.cmd pin pin <command>`.

### `.coderabbit.yaml` Configuration

- Uses official V2 schema (`# yaml-language-server: $schema=https://coderabbit.ai/integrations/schema.v2.json`).
- Enables `ruff`, `gitleaks`, and `eslint`.
- Excludes generated/agent/runtime directories (`.venv/**`, `.agents/**`, `.agent/**`, `.planning/**`, `.impeccable/**`, `.taste-skill/**`, `data/**`, `artifacts/**`, `workspaces/**`, `dist/**`, `node_modules/**`).
- Adds `path_instructions` enforcing:
  - Python 3.11+, FastAPI, Pydantic v2, async SQLAlchemy, strict generation-vs-Docker-evaluation separation, and **Google Gemini (`google-genai`) only — no Ollama**.
  - Deterministic offline unit tests unless marked `@pytest.mark.integration`.
  - React + Vite + strict TypeScript + Tailwind CSS v4 + shadcn/ui conventions for frontend files.
- **No unofficial CodeRabbit MCP** was installed.

### `.agents/mcp_config.json` Configuration

```json
{
  "mcpServers": {
    "gsd": {
      "command": "npx",
      "args": [
        "-y",
        "-p",
        "@opengsd/gsd-core@1.23.0",
        "gsd-mcp-server"
      ]
    },
    "mobbin": {
      "url": "https://api.mobbin.com/mcp"
    },
    "figma": {
      "url": "https://mcp.figma.com/mcp"
    }
  }
}
```

---

## 5. Required Authentication

| Integration | Auth Method | Account / Plan Requirements | Token Storage |
| :--- | :--- | :--- | :--- |
| **CodeRabbit** | GitHub App OAuth / Repo Installation | GitHub repository admin approval for `coderabbitai` app | Managed by GitHub App (outside repo) |
| **Mobbin MCP** | OAuth 2.0 + PKCE (`S256`) with Dynamic Client Registration (RFC 7591) | Paid Mobbin plan (Pro, Team, or Enterprise) | `~/.gemini/antigravity/mcp_oauth_tokens.json` |
| **Figma MCP** | Browser-based OAuth (`mcp:connect` scope) | Figma account with access to target design files | `~/.gemini/antigravity/mcp_oauth_tokens.json` |
| **GSD Core / Taste Skill / Impeccable** | None required | No API keys required for core usage (`impeccable login` is optional for Pro catalog sync) | N/A |

---

## 6. Remaining Manual Steps (Requires User Action / Authorization)

1. **GitHub Remote & CodeRabbit (optional):**
   - The repository is hosted at `https://github.com/AKSHAT-yash-107/Tyss` and `origin` is configured. Nothing is needed to push or fetch.
   - To use CodeRabbit reviews, install and authorize the official [CodeRabbit GitHub App](https://github.com/apps/coderabbitai) on that repository. This step is optional.
2. **Authenticate Mobbin MCP:**
   - In Antigravity (**Customizations / MCP Servers > Manage MCP Servers**), select `mobbin` and click **Authenticate** to complete the browser OAuth flow with your Mobbin account.
   - *(Optional alternative)*: Antigravity Marketplace also offers the official partner plugin `antigravity-plugins-partners/plugin/mobbin` if you prefer its bundled redesign workflow skill.
3. **Authenticate Figma MCP:**
   - In Antigravity (**Customizations / MCP Servers > Manage MCP Servers**), select `figma` and click **Authenticate** to complete the Figma OAuth flow.
   - **Important Figma OAuth Note**: Figma restricts direct OAuth client registration on `https://mcp.figma.com/mcp` to approved clients in the Figma MCP Catalog. If Antigravity's workspace `mcp_config.json` client encounters an OAuth client allowlist error from Figma, install Antigravity's official partner plugin **`antigravity-plugins-partners/plugin/figma`** from the Agent Marketplace instead, then sign in through the plugin's account flow.
4. **Initialize Project Artifacts in Agent Chat (When Ready):**
   - Run `/gsd-onboard` (to map CodeForge and initialize `.planning/`) and `/impeccable init` (when starting the React + Vite frontend) inside Antigravity chat.
5. **Optional `ffmpeg` Installation (Taste Skill):**
   - Install `ffmpeg` on `PATH` if you plan to use `photos.mjs` for automated WebP conversion and mobile hero cropping.

---

## 7. Security Considerations

- **Script & Source Inspection Before Execution:** Upstream repositories (`open-gsd/gsd-core`, `Leonxlnx/taste-skill`, `pbakaus/impeccable`) were shallow-cloned and their installers/manifests (`bin/install.js`, `capabilities/antigravity/capability.json`, `SKILL.md`, `scripts/gate.mjs`, `crates/skills/src/*.rs`, `crates/context/src/hook_wiring.rs`) were inspected prior to installation.
- **No Unreviewed Multi-Target Installs:** Installers were explicitly scoped to Antigravity (`--antigravity --local`, `--agent antigravity`, `--providers=antigravity --scope=project`), avoiding the 79-agent/multi-harness sprawl.
- **Zero Repo Secrets:** No API keys, PATs, or OAuth tokens are stored in `.agents/mcp_config.json` or anywhere in the repository.
- **Supply-Chain & Static Risk Notes:**
  - `skills add` reported `skills.sh` automated scan badges for `design-taste-frontend` (`Gen: Critical Risk`, `Socket: 0 alerts`, `Snyk: Med Risk`), which reflects its headless-browser automation and shell hook scripts in `SKILL.md` / `scripts/`. Inspected `SKILL.md` and `scripts/gate.mjs` locally; all checks execute locally against `127.0.0.1` / `localhost` URLs with no credential harvesting.
  - `impeccable@4.12.0` verifies the downloaded Windows binary (`impeccable.exe` v0.1.32) against `engine-checksums.txt` (SHA-256) before caching it in `C:\Users\KIIT0001\.impeccable\bin\0.1.32\`.
- **Windows Sandbox Behavior for Impeccable Engine:** In Antigravity's Standard Sandbox Mode, terminal commands cannot read `C:\Users\KIIT0001\.impeccable\bin\0.1.32\` (outside the workspace). Running `.\.agent\skills\impeccable\scripts\impeccable.cmd` works outside the sandbox or when `IMPECCABLE_BIN` / `IMPECCABLE_HOME` points to a readable directory.
- **Impeccable Telemetry:** Impeccable sends anonymous direction-roll telemetry by default (`impeccable.style`). To disable it for this project, run `npx impeccable telemetry off` or set `"telemetry": false` in `.impeccable/config.json` (or `DO_NOT_TRACK=1`).
- **GSD Core Safety Hooks:** GSD Core registered workspace hooks in `.agents/settings.json` including `gsd-prompt-guard.js`, `gsd-read-injection-scanner.js`, `gsd-read-guard.js`, `gsd-secret-read-guard.js` (protecting `.env` / `.secrets`), and `gsd-write-guard.js`.
