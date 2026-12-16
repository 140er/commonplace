# Rewrite Commonplace: bewijs per fase

Hoort bij [PLAN.md](PLAN.md). Elke fase noteert wat is gemeten, hoe, en de uitkomst.

## Fase 0: basis meten en repareren (16 dec 2026)

### Verstuurpad end-to-end

`tests/test_live_e2e_t3.py` (alleen met `COMMONPLACE_LIVE_E2E_THREAD`): een echte gateway op een lokale poort,
de echte bridge-code (`Bridge`, `T3Source`) en een echte T3-thread op t3code-home
(`mcp:20601adc-…`, "commonplace e2e testthread"). De eigenaar verstuurt via `POST /api/live/send`, de bridge
haalt het bericht uit de outbox, levert af met `t3 thread send` en publiceert het antwoord terug.

| Meting | Uitkomst |
|---|---|
| Afgeleverd (send → `delivered`) | 2,6 s |
| Antwoord van de thread zichtbaar in Commonplace | 12,5 s |
| Modelkeuze nodig | nee: de thread antwoordt met zijn eigen T3-model |

Nog niet gedaan: dezelfde route via app.cmmn.dev vanaf Jeffreys telefoon (vraagt zijn sessie).

### Transcript-sync

Oorzaak van de failure sinds 14 dec: de service startte Python uit `~/work/commonplace-sync/.venv`, en die map
bestaat niet meer. Daarachter zaten nog twee fouten: de hub was `edge1.tail6cee8c.ts.net` (geeft nu 502), en de
oude config had geen transcript-only toestemming meer (`Explicit transcript-only reinstall required`).

Reparatie: een eigen venv in `~/.commonplace/sync/venv` (buiten elke worktree, met de extra `commonplace`),
daarna `commonplace sync install --enable` met dezelfde drie transcriptbronnen en hub `https://app.cmmn.dev`
(capture-token gecontroleerd: `GET /api/settings/capture` geeft 200, `enabled: true`). Backups:
`config.json.bak-20261216` en `commonplace-sync.service.bak-20261216`.

Uitkomst: `systemctl --user is-active commonplace-sync` geeft `active`.

### Nulmeting

| Meting (t3code-home) | Waarde |
|---|---|
| Threads in T3 (niet verwijderd) | 4.539 |
| Gearchiveerd | 0 |
| Gepubliceerd naar Commonplace (3-dagenvenster) | 302 (6,7%) |
| T3 `/api/orchestration/shell`: duur en grootte | 6,2 s, 13,8 MB per keer |
| Threads met een parent (`lineage.parentThreadId`) | beschikbaar: orchestrator-herkenning kan op kind-relatie |
| In T3 gepind (`pinnedAt`) | 1 |

De bridge vraagt die `shell` van 13,8 MB elke seconde op (`POLL_S = 1`); fase 1 moet dat begrenzen.

Waar "Choose a model" nu verschijnt: `commonplace/web/static/ready-to-start.js` (startlijst) en
`commonplace/web/static/projects.js` (projectchat, front-agent). Beide zijn met de oude frontend verwijderd (fase 4 gedaan).

### Gevonden en meteen gefixt

Agents konden niet bij hun memory: de Commonplace-MCP in `~/.claude.json` en `~/.codex/config.toml` wees naar
het dode edge1. Omgezet naar `https://cmmn.dev/mcp` (hetzelfde token geeft daar 200 en 116 tools); backups met
achtervoegsel `.bak-20261216-edge1`.
