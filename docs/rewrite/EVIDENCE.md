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

## Fase 1: alle chats in de backend (16 dec 2026)

| Meting | Uitkomst |
|---|---|
| T3 levert threads aan de bridge (t3code-home) | 4.543 van 4.543 (100%) |
| Eerste e2e-run met de echte lijst | 3.813 gepubliceerd: de backlog (20.000 rijen) gooide bij de eerste sync de oudste rijen weg, en dat waren threadrijen |
| Na de fix (backlog trimt na publiceren, items eerst) | test `test_an_overfull_backlog_drops_items_never_the_chat_list` groen; herhaling op de echte host volgt na deploy (T3 antwoordde tijdens de meting niet binnen 120 s, load 60) |
| `/api/live/chats`, 50 per pagina | lokaal 0,14 s inclusief browser-render |
| Orchestrators op t3code-home | 324 (298 met subagents, 79 op titel) |
| Echte oude thread (31 okt, 46 dagen) openen | geschiedenis opgehaald: 64 items in 2,4 s, niets verstuurd |

Tests: `tests/test_live_chats.py` (lijst, filters, zoeken, paginering, orchestrators, pin, 7-dagen, intrekken,
geschiedenis ophalen, oude bridge, vervaltijd, volledige index in stukken, backlog, trage T3-lijst, telefoonmelding),
plus `tests/test_live.py` en `tests/test_live_bridge.py`: 351 geslaagd.

## Fase 2: met elke chat praten

| Meting | Uitkomst |
|---|---|
| Versturen naar echte T3-thread op t3code-home → afgeleverd | 1,9 s |
| Antwoord van de thread zichtbaar | 11,7 s, met het eigen model van de thread |
| 7 dagen stil | API 409 `stale` zonder `confirm_stale`; app vraagt één keer bevestiging |
| Host offline | bericht wacht tot 24 u en kan worden ingetrokken |

Niet gedaan: dezelfde test op de Mac. De Mac draait bridge versie 1 en die moet na de deploy opnieuw gekoppeld worden.

## Fase 3: nieuwe app, telefoon eerst

`tests/test_chat_app_browser.py` (390×844, echte gateway, nep-host): na inloggen meteen de lijst, nergens een
modelkeuze, volgende pagina, filter Orchestrators, zoeken, oude chat opent en haalt geschiedenis op,
7-dagenbevestiging, versturen tot "Afgeleverd", vastpinnen, Claude Code-sessie alleen lezen met "Verder in T3",
instellingen. Gemeten: lijst 0,14 s, oude chat 0,08–0,10 s (lokaal). Van lijst naar verstuurd bericht:
3 tikken (chat, typen, Stuur).

## Fase 4: oude frontend weg

176 bestanden onder `commonplace/web/static/` verwijderd. Ook weg: de bundler (`scripts/web-build/`), de
node-stage in de Dockerfile, en 363 testbestanden van de oude frontend; 60 gemengde tests zijn ingekort.
Drie bestanden die server-pagina's nog laden (`join.js`, `skill-deck.js`, `skill-deck.css`) staan nu in `web/ui/`.
Oude routes (`#/board`, `#/bots` …) geven de chatlijst. Geraakte tests na fase 4: 728 geslaagd; de
walkthrough vond nog een race (een laat POST-antwoord overschreef "Afgeleverd") en die is gefixt.

Open: `scripts/commonplace_release.py` (de fresh-user release journey) bestuurt nog de oude interface en moet
herschreven worden voordat `develop` → `main` kan.
