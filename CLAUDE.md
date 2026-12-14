# CLAUDE.md

## The Mission

Memory is identity. When an AI forgets everything between conversations, it cannot build real understanding — of you, your work, your people, your life.

MemPalace exists to solve this. It is a memory system — not a search engine, not a RAG pipeline, not a vector database wrapper. It treats every word you have shared as sacred, stores it verbatim, and makes it instantly available. Your data never leaves your machine. We never summarize. We never paraphrase. We return your exact words.

100% recall is the design requirement — the target every search path is measured against. Anything less means forgetting, and forgetting means starting over.

The name comes from the ancient "method of loci" — the memory palace technique used for thousands of years to organize and recall vast amounts of information by placing it in imagined rooms of an imagined building. We were also inspired by the Zettelkasten method (created by German sociologist Niklas Luhmann) — small cross-referenced index cards that point to each other. We apply both ideas to AI memory:

- **Wings** for broad categories (people, projects, topics)
- **Rooms** for time-based groupings (days, sessions)
- **Drawers** for full verbatim content (your exact words)
- **Closets** for the index layer — compact pointer lines (`topic|entities|→drawer_ids`) that the project miner writes next to the drawers, so search knows which drawer to open
- **AAAK** (`dialect.py`) — an experimental, lossy abbreviation format (entity codes, emotion markers) that any LLM reads without a decoder. Opt-in via `mempalace compress`; not the storage default, and never a stand-in for the verbatim drawer

## Design Principles

These are non-negotiable. Every PR, every feature, every refactor must honor them.

- **Verbatim always** — Never summarize, paraphrase, or lossy-compress user data. The system searches the index and returns the original words. If a user said it, we store exactly what they said. This is the foundational promise.
- **Incremental only** — Append-only ingest after initial build. Never destroy existing data to rebuild. A crash mid-operation must leave the existing palace untouched.
- **Entity-first** — Everything is keyed by real names with disambiguation by DOB, ID, or context. People matter more than topics.
- **Local-first, zero external API by default** — All extraction, chunking, embedding, and LLM-assisted refinement happens on the user's machine by default, using locally-hosted runtimes (Ollama, LM Studio, llama.cpp, vLLM, unsloth studio, etc.). External providers (Anthropic, OpenAI, Google) are supported via BYOK but are never required and never enabled silently. The system never sends user content to a service the user has not explicitly configured. "Local LLM" is not an external API — Ollama and equivalents running on localhost are part of the user's machine. External BYOK is always a deliberate user choice, never a default and never a silent fallback.
- **Performance budgets** — Hooks under 500ms. Startup injection under 100ms. Memory should feel instant.
- **Privacy by architecture** — The system physically cannot send your data because it never leaves your machine. No telemetry, no phone-home, no external service dependencies for core operations.
- **Background everything** — Filing, indexing, timestamps, and pipeline work happen via hooks in the background. Nothing interrupts the user's conversation. Zero tokens spent on bookkeeping in the chat window.
- **Agentic first** (owner, 11 Nov 2026) — Every setup flow (Compute runner installer, orchestrator/project setup, any other setup) is one click plus ONE accept prompt. After that, agents do everything on that machine with no further approval prompts on the machine itself (no per-command OS, UAC or local confirm dialogs). Approvals appear only in the browser (app.cmmn.dev) or the cmmn app.

## Contributing

We welcome bug fixes, performance improvements, new language support, better entity disambiguation, documentation, and test coverage.

We do not accept summarization of user content, cloud storage/sync features, telemetry or analytics, features requiring API keys for core memory, or shortcuts that bypass verbatim storage.

## Testing and merging (batch merge rule)

Tests must never be the bottleneck. Agents keep building while checks run; nobody idles waiting for a check.

- **No full test suite, anywhere** (owner decision, 13 Nov): not as a merge gate, not before a release, not before a
  deploy, not nightly. Do not run, request or wait for a full-suite run per PR, per batch or per release.
- **Per PR (merge gate):** a PR into `develop` merges on a review/gate PASS plus the **affected tests** on the exact
  head: the tests that import or name the changed modules, nearest first, plus lint, plus the repo-wide guard files
  (`tests/test_eval_guards.py`, `tests/test_commonplace_public_surface.py`, `tests/test_docs_obligations.py`,
  `tests/test_docs_fragments.py`). That is the whole per-PR test bill.
- **Release PRs (`develop` into `main`)** follow the same rule: gate PASS, the affected tests, and the fresh-user release
  journey (`docs/commonplace-release-gate.md`) on the exact head. Never a full suite, and the owner's go still decides the merge.
- **Global changes** (dependency/lock files, `pyproject.toml`, `tests/conftest.py`, migrations) run the same: the
  affected tests plus the guard files.
- **Release:** a small smoke set on the `develop` tip, then snapshot and rollback image, health check and deploy, with
  the backup and restore proof in the background. Breaks that show up in development are fixed when found (a fix PR on
  gate PASS plus its narrow tests); bisect only when the culprit is unclear.
- **Waiting is a bug.** A wave never waits for a check: start the next independent item while one runs. A timeout or
  infrastructure error is not a verdict on the code (rerun once or report it), never a reason to stop other work.
- **Your own runs:** only the few test files your change touches,
  `uv run pytest <files> -q -p no:cacheprovider`. Never the whole suite on a shared machine.

`develop` to `main` and deploys are separate, owner-approved steps; this rule does not cover them.

## Merging pull requests (batch lane)

- A pull request into `develop` is merge-ready on its exact head when it has a gate PASS and a quick PR check subset PASS (affected or narrow tests plus smoke, about 2 minutes; never the full suite). Only a PASS result counts. SKIP, ERROR and TIMEOUT are not a pass.
- The builder that owns the PR merges it: `gh pr merge <n> -R <owner>/<repo> --squash --match-head-commit <full sha>`.
- No full-suite check per PR or per batch. If `develop` is found broken, fix forward with a PR (or revert the culprit); merges hold only while `develop` is known red.
- The coordinator never merges. `develop` to `main` needs the owner's go.

## Host and test limits

- At most 12 concurrent Claude agents/turns on the shared host across all orchestrators and their delegated children. Queue the rest; start no new child above the cap.
- No raw pytest on the shared host: run tests only through the project's test runners so the slot cap holds; full batches prefer a dedicated runner.

## Verification before a PR

- Run the verify skill (`.claude/skills/verify/SKILL.md`) before opening a PR and put its evidence in the PR body.
- Run the cheap checks (affected tests, lint) before every push.
- A failing check gets at most 3 fix rounds. Then stop and ask the maintainer for a decision, with what failed, where, and the evidence.
- Never retry a flaky test or sleep around it. Find the root cause, or delete the test and explain why in the commit.
- A PR never modifies the checks or rules that judge it. The merge gate reads `REVIEW.md` and its config from the base branch, never from the PR head.
- Review focus for this repo: see `REVIEW.md`.

## Self-improvement and suggestions

**Lessons.** After a task, a failure, or feedback from the owner, write the lesson down in one line: what happened, what to do differently, and the outcome that taught it (PR, commit, check result, or dated message). Keep it in your handoff or task notes, not in chat. When the same lesson shows up a second time, propose a small edit to the instruction file it belongs to (this file, a skill, or a prompt) as a PR or a staged diff next to the original. Never rewrite instructions silently and never edit a live instruction file directly. Keep each edit to a few lines, cite the outcomes that taught it, and do not merge your own instruction PR: it needs the owner's go.

**Suggestion cards.** When you think the current way of working is bad, see a better one, or have a feature idea that would improve the user experience (in Commonplace or in the project you are working on), you may file one suggestion card: a Commonplace card, or a GitHub issue labeled `suggestion` where there is no board. State the problem, the proposal, the expected benefit and the cost. Never act on your own suggestion. Every card goes to the coordinator first as a decision request; the coordinator reviews it and brings it to the owner, and work starts only after the owner's yes. Keep cards rare and concrete: search open cards first (no duplicates) and do not poll for an answer.

**Hard rules still win.** This loop cannot loosen them: no secrets in notes or edits, no merges without the owner, no bypassing gates, no full test suite, and lean usage (no extra long threads, no polling).

## Setup and conventions

- `uv sync --extra dev`, then run only the tests your change touches (see "Your own runs" above).
- Commits: conventional commits (`fix:`, `feat:`, `test:`, `docs:`, `ci:`).
- New MCP tools and CLI commands must be wired in both places; `tests/test_registry_contracts.py` fails otherwise.
