# Rewrite Commonplace: bewijs per fase

Hoort bij [PLAN.md](PLAN.md). Elke fase noteert wat is gemeten, hoe, en de uitkomst.

## Fase 0: basis meten en repareren (16 dec 2026)

### Verstuurpad end-to-end

`tests/test_live_e2e_t3.py` (alleen met `COMMONPLACE_LIVE_E2E_THREAD`): een echte gateway op een lokale poort,
de echte bridge-code (`Bridge`, `T3Source`) en een echte T3-testthread op de Linux-host. De eigenaar verstuurt via `POST /api/live/send`, de bridge
haalt het bericht uit de outbox, levert af met `t3 thread send` en publiceert het antwoord terug.

| Meting | Uitkomst |
|---|---|
| Afgeleverd (send → `delivered`) | 2,6 s |
| Antwoord van de thread zichtbaar in Commonplace | 12,5 s |
| Modelkeuze nodig | nee: de thread antwoordt met zijn eigen T3-model |

Nog niet gedaan: dezelfde route via de productie-gateway vanaf de telefoon van de eigenaar (vraagt diens sessie).

### Transcript-sync

Oorzaak van de failure sinds 14 dec: de service startte Python uit een venv in een werkmap die niet meer bestaat. Daarachter zaten nog twee fouten: de hub was de oude server (geeft nu 502), en de
oude config had geen transcript-only toestemming meer (`Explicit transcript-only reinstall required`).

Reparatie: een eigen venv naast de sync-configuratie (buiten elke werkmap, met de extra `commonplace`),
daarna `commonplace sync install --enable` met dezelfde drie transcriptbronnen en de productie-gateway als hub
(capture-token gecontroleerd: `GET /api/settings/capture` geeft 200, `enabled: true`). Backups van config en service-unit staan ernaast.

Uitkomst: de sync-service geeft `active`.

### Nulmeting

| Meting (de Linux-host) | Waarde |
|---|---|
| Threads in T3 (niet verwijderd) | 4.539 |
| Gearchiveerd | 0 |
| Gepubliceerd naar Commonplace (3-dagenvenster) | 302 (6,7%) |
| T3 `/api/orchestration/shell`: duur en grootte | 6,2 s, 13,8 MB per keer |
| Threads met een parent (`lineage.parentThreadId`) | beschikbaar: orchestrator-herkenning kan op kind-relatie |
| In T3 gepind (`pinnedAt`) | 1 |

De bridge vraagt die `shell` van 13,8 MB elke seconde op (`POLL_S = 1`); fase 1 moet dat begrenzen.

Waar "Choose a model" nu verschijnt: `commonplace/web/static/ready-to-start.js` (startlijst) en
`commonplace/web/static/projects.js` (projectchat, front-agent). Beide horen bij de oude frontend, die met deel 2 van de rewrite uit beeld gaat.

### Gevonden en meteen gefixt

Agents konden niet bij hun memory: de Commonplace-MCP in de agentconfiguratie wees naar
de oude, uitgezette server. Omgezet naar het MCP-adres van de productie-gateway (hetzelfde token werkt daar: 116 tools); backups staan ernaast.

## Fase 1: alle chats in de backend (16 dec 2026)

| Meting | Uitkomst |
|---|---|
| T3 levert threads aan de bridge (de Linux-host) | 4.543 van 4.543 (100%) |
| Eerste e2e-run met de echte lijst | 3.813 gepubliceerd: de backlog (20.000 rijen) gooide bij de eerste sync de oudste rijen weg, en dat waren threadrijen |
| Na de fix (backlog trimt na publiceren, items eerst) | test `test_an_overfull_backlog_drops_items_never_the_chat_list` groen; herhaling op de echte host volgt na deploy (T3 antwoordde tijdens de meting niet binnen 120 s, load 60) |
| `/api/live/chats`, 50 per pagina | lokaal 0,14 s inclusief browser-render |
| Orchestrators op de Linux-host | 324 (298 met subagents, 79 op titel) |
| Echte oude thread (31 okt, 46 dagen) openen | geschiedenis opgehaald: 64 items in 2,4 s, niets verstuurd |

Tests: `tests/test_live_chats.py` (lijst, filters, zoeken, paginering, orchestrators, pin, 7-dagen, intrekken,
geschiedenis ophalen, oude bridge, vervaltijd, volledige index in stukken, backlog, trage T3-lijst, telefoonmelding),
plus `tests/test_live.py` en `tests/test_live_bridge.py`: 351 geslaagd.

## Fase 2: met elke chat praten

| Meting | Uitkomst |
|---|---|
| Versturen naar echte T3-thread op de Linux-host → afgeleverd | 1,9 s |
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

## Fase 4: oude frontend uit beeld (deel 2)

De gateway serveert alleen nog `commonplace/web/ui/`; oude routes (`#/board`, `#/bots` …) geven de chatlijst.
Tests van oude pagina's die door de omschakeling breken (admin-UI, bundel, boot-guard, uitnodigings-UI, enkele
kaart-UI) gaan in deze stap weg; 60 gemengde tests houden alleen hun API-deel. De oude bestanden zelf staan nog in
de tree, worden niet meer geserveerd, en verdwijnen in aparte kleine pull requests (GitHub en de gate hebben
grenzen aan de grootte van een diff). Geraakte tests van deze stap: 1.761 geslaagd.

## Release-journey (deel 3)

`scripts/commonplace_release.py` doorloopt de nieuwe app als nieuwe gebruiker (18 checks: inloggen, chatlijst eerst,
MCP, import, memory, computer koppelen, chats zichtbaar, versturen en antwoord, oude chat met de
7-dagenbevestiging, alleen-lezen-sessie, uit- en inloggen, isolatie van een tweede gebruiker, wings, social sign-up,
limieten). Echte run: exit 0, alle 18 geslaagd. De oude bundler gaat weg. De opruiming van de testinstantie wacht
nu tot 180 s op een lopende memory-schrijfactie (een koude worker op een drukke machine deed er meer dan 30 s over,
waardoor de grant-import-test soms faalde).
