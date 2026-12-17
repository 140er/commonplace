## project-docs

- **Paths:** `.claude/`, `AGENTS.md`, `CHANGELOG.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `HUB-DESIGN.md`, `INSPIRATION-REPOS.md`, `LICENSE`, `MISSION.md`, `PRODUCT-DESIGN.md`, `README.md`, `REPORT.md`, `REVIEW.md`, `ROADMAP.md`, `SECURITY.md`, `openarena-claim.txt`, `design/`, `docs/`
- **Owns:**

  - `docs/rewrite/dark-mode/`: screenshots of every app screen in light and dark at phone size (16 Dec 2026).

  - `docs/commonplace-release-gate.md` describes the fresh-user release journey for the chats-first app (16 Dec 2026).

  - The Commonplace rewrite plan, scope and per-phase evidence in `docs/rewrite/` (Dutch).
  - `docs/compute/execution-contract.md` documents default-denied script self-approval, task-required scope storage, durable denial and outcome auditing and held-handle sealed execution snapshots.
  - The read-only instance console operator and API guide in `docs/instance-admin.md`.

  - The instance console guide distinguishes workspace filters, path-bound targets, list pagination and the query-free operator settings endpoint.
  - Compute control narrows and migrates permission UPDATE guards, releases closed helper tunnels and confirmed non-run reservations, and settles permit-bound discovery independently of publication. In-flight _fresh checks cover current authority and custody rather than the global claim epoch; stage 4 commits before exec. `compute/operator.py` requires existing guards before attaching and provides fenced controller execution/discovery and helper tunnel/passive recovery with private audit notes; no HTTP route. Regression and safety coverage: `tests/test_compute_control_regressions.py` and `tests/test_compute_control_settlement.py`.
  - The coworker vertical-slice API/store/runtime contract, concurrent implementation ownership and three-adviser design decision record and isolated transport/custody and authenticated control/UI and durable execution/runner handoff and remaining fence/passive-inventory and authenticated admission-channel component ownership boundaries and isolated local-running instructions in `docs/compute/`.
  - The coworker contract specifies local-only board-less model turns and actor-based message authorship, including human rows addressed by `bot_id`.

  - The batch merge rule in `CLAUDE.md` (`AGENTS.md` links to it): affected tests and the repo-wide guard files per PR, no full test suite anywhere (owner decision, 13 Nov), a smoke set for a release, breaks fixed when found. A release PR into `main` follows the same rule (affected tests plus the fresh-user release journey, never a full suite).

  - The verification rule in `CLAUDE.md` (`AGENTS.md` links to it), the verify skill `.claude/skills/verify/SKILL.md` and the merge-gate review guide `REVIEW.md`: the skill says to run `python -m commonplace.verify` and paste the output, a failing check gets at most three fix rounds, and a PR never edits the checks or rules that judge it.

  - The self-improvement rule in `CLAUDE.md` (`AGENTS.md` links to it): agents note lessons with the outcome that taught them, propose small instruction edits when a lesson repeats (never a silent rewrite or self-merge), and file suggestion cards (problem, proposal, benefit, cost) that go to the coordinator and the owner, with no work before the owner's yes.

  - The agent guide states the batch merge lane: builders merge on a gate PASS plus a quick PR check subset PASS on the exact head; no full suite runs per PR, per batch or per release.
  - The project connection guide describes persistent conflict reasons and retry choices after consent dialogs close.
  - Memory sync documentation states the restricted-search refill bound, suppressed candidate counters and the restricted CLI-compatible route.
  - The project and orchestrator guides state that a role without a model raises one owner Needs me item and that Agent models are picked from the workspace's model list.
  - `docs/design/RULES.md` places the Rules entry in the account menu rather than the sidebar and phone tabs.
  - `docs/design/chat-platform-bots.md` is the design note for chat-platform bots (Slack first, then Teams and Discord, behind one adapter interface): data model, permission and privacy rules, threats, replay behaviour and the slice plan. Nothing in it is built yet.

  - The OAuth contract records the displayed callback origin, numeric-host tightening, the required pre-deploy registration inventory and the one exact native redirect `cmmn://auth/callback`.

  - The rules write-check documentation lists the goals writes as checked (`docs/design/RULES.md`).

  - The operational Admin API and opt-in backup receipts, with operator provisioning and unknown-history limits.

  - `docs/chat.md` and `docs/bots.md` state that bots are the main way to talk to a project, what the project tools do for the person, the your-words rule, which actions wait for a tap, and that a post a bot forwards gets no front receipt or fallback card.

  - The card API reference documents the after-Done routes (archive, restore, carry on, Pocket), their person-only authorization and what archiving hides.

  - The Admin runtime/limits/stuck API, independent owner queue and project/runner guide links.

  - The Admin machine requester list, its addable agents and the owner-only edit, in the Admin and runner guides.


  - `docs/admin.md` is the authoritative current Admin API and partial-rollout contract, linked from the existing board API and agent connection guide.

  - `docs/admin.md` also describes the owner runner block, which manages machines through `/api/runners`, not the GET-only Admin dispatcher.

  - `docs/admin.md` describes the Admin invite block; `docs/invites.md` (module `invites`) is the contract it links to.

  - `docs/projects.md` names the split-start role: `main`, or the `[runner]` role when the config has no `main` role.

  - `docs/chat.md` lists the live delivery states of a chat message, their reasons and timing, and who sees the agent's read time.

  - `docs/design/RULES.md` describes the reviewer rules block and its verdict line, the session hook's missing-rules notice, and a table that maps each rule enforcement point to the tests that fail when it is skipped.


  - Live-sync instructions describe transcript-only reinstall, explicit destination and retained disabled memory history.

  - Live-sync and capture instructions document the generic `agent-log` source for agents without a native transcript.
  - Public Space endpoint and error documentation alongside legacy board routes.
  - `docs/spaces.md` and the API and contract tables document the Space routes, space-named tools and what is deferred.
  - `docs/design/RULES.md` documents the `rules_feedback` tool, its limits and its evidence routes.

  - `docs/boards/API.md` describes structured decision blocks: the `{label, detail, preview}` option shape, its bounds, and the `ask_blocks` card field; `docs/boards/schema.sql` lists the column.

  - Contributor and agent instructions, the mission and design notes, user and operator documentation, release history, the licence and the security policy.

  - `docs/transcript-capture.md` documents the capture hook's offline spool: bounds, drop log, backoff and the `hook_spool` status and drain commands.

  - `CONTRIBUTING.md` documents the hook install, the pre-push quick check and its budget, and the per-worktree environment.

  - `docs/projects.md` and `docs/orchestrator.md` state who may hold a lease on a board without `[runner]`: its own trusted project seat.

  - `docs/project-panels.md` documents the project panel file format, limits and routes.

  - `docs/recovery/encrypted-workspace.md` is the recovery runbook for encrypted workspaces (keyslot check, restore on a new host, lost server credential, credential replacement, cases without recovery); `docs/workspace-encryption.md` lists the open keyslot decisions and `docs/backups.md` links the runbook.

  - Fact-first ranking and union-where RFCs: a restricted caller's fact counts and seed ranking, and the vector-disabled Chroma fallback's candidate window, come from readable content only; the cost of exact readable statistics is a known limit.

  - Phase 4 of the rewrite (16 Dec 2026): `docs/live.md` and `docs/rewrite/EVIDENCE.md` no longer describe the old Live page or the old frontend's model picker as current; the Capy art generator `scripts/capy_art.py` and its test left with the Deck (the source sprites in `design/capy-art/` stay).

- **Promises:**
  - Project documentation and the project routes table describe the four model roles and the owner-only escalation rule.

  - The handoff guide counts rooms and diary topics naming a thread through a link, mcp: form, embedded or fullwidth ID, or a resolving T3 source ID as that thread's room.

  - The handoff guide uses generic agent, provider and model placeholders and names the T3 home directory rather than a host-specific variable.

  - Documents delivered GETs, exact authority, effective existing limits and future target-membership boundaries.

  - `docs/agent-connections.md` explains granting, using and withdrawing `cards:decide` for an owner's own app.

  - The project guide describes independently loading settings sections, a usable
    orchestrator card during pending reads and the bounded connection-wing fallback.
  - `docs/mvp/CONTRACT.md` documents the instance index figures contract and its unknown-reason codes.

  - `docs/agent-connections.md` also explains granting and withdrawing `bots:chat` and `bots:confirm` for a member's own app.

  - Admin documentation covers all seven sections, bootstrap capability fallback, canonical receipt timestamps and parent/mode refresh ordering.

  - The Admin API guide documents legacy-column defaults and enabled, unrevoked grant eligibility.
  - Unreleased notes record KG argument compatibility, wing aliases and intentional search response changes.
  - One Unreleased Changed section records KG argument compatibility, wing aliases and intentional search response changes.
  - One consistently spaced Unreleased Changed section records KG argument compatibility, wing aliases and intentional search response changes.

  - Admin docs pin current-member connection listing, matching inventory counts, exact-route card navigation and cursor-preserving Retry.

  - Documents accepted-only accounting, current subscription eligibility, machine/worker contact and per-list opaque cursors.

  - Admin docs describe active-workspace-only personal data, false instance capability, typed metadata and explicit unknown/error/empty distinctions without implying future sections are shipped.


  - Live-sync setup makes no active memory-upload or completed-coverage claim.
  - The three canonical endpoints retain the existing authority and verbatim chat contracts.

  - Imported-history consent: Imported-history documentation distinguishes write-only import from the independent reader scope and explains exclusions and revocation.
  - Project setup documentation also explains the recommended card-move webhook and explicit updates for existing subscriptions.

  - Documents enabled blockers, waiting payloads, stable split keys and bounded runner retry delivery.

  - The board API guide describes the app's Blocked by section and the plain refusal sentences for blocker edits.

  - The board API guide lists every waiting reason in precedence order, which of them refuse a claim, and the board `waiting_notes` sentences.

  - Documentation describes shipped behaviour; design notes are marked as proposals.

  - Project documentation explains opt-in start authority, shared admission, seat consent and the card-webhook delivery residual.

  - Public text uses synthetic names only and carries no secrets or private hosts.

  - Board design also documents coordinator release of restricted-origin cards.

  - Project documentation explains the coordinator status block, the owner-only End lease and what ending a lease leaves in place.

  - Board API and design documentation state default coordinator routing, audited person reasons, owner recovery and coordinator-only withdrawal of its own asks; existing asks retain their stored data.

  - Contributor test instructions state that the default run excludes the `timing` lane and that timing results are informational, never a merge gate.

  - Board API and design prose describe deliberate origin release, fail-closed provenance and signed-in owner recovery separately from proposal/plan review. They also describe creator-only reservation cancellation without activation authority.
  - Board API and design prose describe releases that outlive appointment changes, the owner's explicit Release, reservation takeover and the orchestrator and pool handoff aliases.

- **How it fails:**

  - Missing stores remain unknown; source/audit failures and ongoing audit capacity are explicit.

  - Safe errors and missing optional sources remain distinct from measured zeros; missing operational records remain unknown.


  - Operational sections use the exact server admin predicate; public docs contain no operator configuration or credential material.


  - Updating installed files alone leaves an old running process unaffected.
  - Rename, archive, retries, deleted queries and desktop synchronization are deferred.

  - Text drifts from code silently; nothing executes most of it.

  - Broken commands in docs surface only when someone follows them.

- **Tests:**

  - Metadata console API and documentation obligation checks.

  - Admin API and lifecycle suites plus docs-check against the development merge base.


  - Admin API/UI contracts and `tests/test_docs_obligations.py` keep the documented boundary aligned with the shipped foundation.


  - Live-sync behavior and privacy claims are exercised by `tests/test_card199_safety.py`.
  - Space contract and retained board/project/chat regression tests.

  - `tests/test_commonplace_public_surface.py`, `tests/test_commonplace_legal_pages.py` and the documentation checks in `tests/test_commonplace_release_gate.py`.
