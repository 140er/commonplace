# Rewrite Commonplace: plan

Status: voorstel, 16 dec 2026. Hoort bij [SCOPE.md](SCOPE.md). Nog geen code.

## Aanpak in één zin

Geen big bang: we bouwen een nieuwe, kleine chat-eerst app bovenop de bestaande backend (live-store, bridge,
auth, memory), maken die het startscherm, en zetten de oude schermen pas uit als de nieuwe app ze overbodig maakt.

Waarom niet alles weggooien: de memory-kern, auth, de bridge en de live-store (PR #842) werken en zijn
gedeployed. Het probleem zit in wat de bridge publiceert, in het niet-geteste verstuurpad en in een te grote,
versnipperde interface. Een volledige herbouw van ~170.000 regels Python zou maanden kosten voordat Jeffrey er
iets van merkt. Zie open beslissing 1.

## Huidige architectuur (kort)

```
T3-server (t3code-home, Mac) ─┐                      Commonplace (edge2, app.cmmn.dev)
Claude Code transcripts ──────┤                      ┌──────────────────────────────┐
                              ▼                      │ live.sqlite3 per workspace   │
          commonplace live bridge (per host) ──POST /api/live/publish──► hosts, threads, │
            - poll T3 /api/orchestration/shell elke 1 s │ items (max 2.000/thread),     │
            - venster 3 dagen (THREAD_WINDOW_S)        │ outbox                        │
            - items via /threads/<id>/bounded          │                              │
          ◄── GET /api/live/outbox (long-poll) ───────│ SSE /api/live/stream ──► #/live│
            - aflevering: `t3 thread send <id> -`     │ MCP live_status/read/send     │
                                                      └──────────────────────────────┘
```

Losse Claude Code-sessies: bridge leest `~/.claude/projects` (laatste 6 uur), alleen lezen.

## Doelarchitectuur

```
bridge (per host)                         Commonplace
 ├─ index: ALLE threads, alleen metadata   ├─ live-store: threads (volledig), items (lui geladen)
 │   (id, titel, project, status, model,   ├─ zoekindex: titel/project/laatste tekst (SQLite FTS)
 │   updated, archived, laatste regel)     ├─ outbox met statussen: queued → delivered →
 ├─ items: alleen voor actieve threads     │   agent bezig → beantwoord | failed(reden)
 │   + op verzoek ("fetch") voor oude      ├─ push: NEEDS-JEFFREY / DONE → telefoon
 ├─ commando's uit outbox: send, fetch,    └─ nieuwe app-shell (PWA): Inbox · Chat · Zoeken · Hosts
 │   (later) stop/archive/new                  oude schermen onder "Meer"
 └─ Claude Code: chat via resume (S1)
```

Kernwijzigingen:

1. **Index los van inhoud.** De bridge stuurt metadata van alle threads (een paar KB per thread, ~4.535 rijen
   eenmalig, daarna alleen wijzigingen). Berichten publiceert hij alleen voor actieve threads, en voor oude
   threads pas als iemand ze opent: de app zet een `fetch`-commando in de outbox, de bridge haalt de
   `bounded`-snapshot en publiceert die. Dit vervangt het 3-dagenvenster.
2. **Outbox wordt een commandokanaal.** Naast `send` komen `fetch` en later `stop`, `archive`, `new`. Elke rij
   heeft een zichtbare status en een leesbare foutreden.
3. **Eén nieuwe app-shell.** Vier schermen, telefoon eerst, gebouwd op de bestaande `/api/live/*`-routes en SSE.
   Het visuele ontwerp komt uit de Fable-ontwerpthread (f2fc43b6); deze rewrite levert logica en structuur.
4. **Orchestrator-label.** Een thread is orchestrator als Jeffrey hem pint of als hij aan een regel voldoet
   (zie open beslissing 4). Gepinde threads staan altijd bovenaan, ongeacht leeftijd.

## Fasen

Elke fase is één of enkele PR's naar `develop`, met gate-PASS en alleen de geraakte tests plus guard-bestanden.
Deploy naar edge2 en het opnieuw installeren van bridges gebeurt alleen op Jeffreys go.

### Fase 0: basis meten en repareren

- Doel: we weten wat werkt. Versturen vanaf `#/live` is end-to-end bewezen of de fout is gevonden en gefixt.
  `commonplace-sync.service` draait weer.
- Werk: e2e-test van het verstuurpad (testthread op t3code-home); oorzaak van de sync-failure (missende venv)
  oplossen; nulmeting: threads per host in T3 vs in Commonplace, laadtijden lijst/chat op telefoon.
- Verificatie: screenrecording telefoon → bericht → antwoord in Commonplace; `systemctl --user status
  commonplace-sync` active; nulmeting-tabel in de PR.

### Fase 1: alle chats zichtbaar

- Doel: 100% van de niet-verwijderde T3-threads per host staat in Commonplace (tolerantie 0,5%); lijst laadt in
  < 1 s bij 5.000+ threads.
- Werk: bridge splitst index en items; venster weg voor metadata; `fetch` op verzoek; store en `/api/live`
  pagineren de lijst; FTS-index op titel, project, laatste tekst; archief-filter.
- Verificatie: script vergelijkt T3 `shell`-telling met `/api/live`-telling per host; tests voor bridge (index
  zonder venster, fetch) en store (paginering, zoeken); meting publish-volume bij eerste sync (< 5 MB).

### Fase 2: met elke chat praten

- Doel: een bericht naar een thread van 30+ dagen oud komt binnen 5 s aan (host online) en het antwoord
  verschijnt live. Mislukte aflevering toont een reden in gewone taal.
- Werk: outbox-statussen uitbreiden (afgeleverd, agent bezig, beantwoord); wachtrij per offline host met
  annuleren; thread die na `send` weer actief wordt automatisch items laten publiceren.
- Verificatie: e2e op beide hosts (t3code-home en Mac), oude en gearchiveerde thread; test voor Mac offline →
  bericht wacht → Mac online → afgeleverd.

### Fase 3: nieuwe app, telefoon eerst

- Doel: vanaf het openen van de app tot een verstuurd bericht in een bestaande chat: maximaal 3 tikken.
  Lijst en chat < 1 s op een middenklasse telefoon via 4G. Pushmelding voor `NEEDS-JEFFREY:` binnen 10 s.
- Werk: app-shell met Inbox, Chat, Zoeken, Hosts; PWA-manifest en installatie; pinnen; push via de bestaande
  `phone_push`-module; oude schermen achter **Meer**; `#/` opent de Inbox.
- Verificatie: browser-walkthrough op telefoonformaat (opname), Lighthouse-meting, tikteller per flow uit
  SCOPE.md, Jeffrey test op zijn eigen telefoon (dat is zijn moment om "bruikbaar" te zeggen of niet).

### Fase 4: losse Claude Code-sessies (should)

- Doel: Jeffrey kan antwoorden in een Claude Code-sessie die niet door T3 is gestart, of ziet duidelijk waarom
  niet (sessie open in een terminal).
- Werk: afhankelijk van open beslissing 3.
- Verificatie: e2e op t3code-home met een testsessie; geen dubbele schrijver op één transcript.

### Fase 5: opruimen

- Doel: elk scherm dat overblijft wordt gebruikt; de rest is weg of bewust bevroren.
- Werk: per oud scherm besluit van Jeffrey (open beslissing 2) uitvoeren; dode code en tests verwijderen.
- Verificatie: lijst van verwijderde routes en modules in de PR; geraakte tests en guard-bestanden groen.

## Risico's

| Risico | Gevolg | Maatregel |
|---|---|---|
| Eerste index-sync van ~4.535 threads belast hub of T3 | Trage bridge, 1 MiB-limiet | Metadata in batches onder `MAX_BATCH_BYTES`; items niet meesturen; meten in fase 1 |
| Bericht naar een oude thread start een dure of verkeerde providersessie | Onverwacht gebruik | Bevestiging in de UI bij threads ouder dan N dagen; model/provider zichtbaar boven het invoerveld |
| Versturen = op afstand een agent aansturen | Misbruik bij gelekte sessie | Alleen eigenaar en `agents:send` (trusted); bestaande redactie; audit van elke send in de outbox |
| T3-API verandert (protocol 2, `bounded`, `shell`) | Bridge breekt stil | Versiecontrole in de bridge, host toont "bridge verouderd" in Hosts-scherm |
| Mac vaak offline | Berichten blijven hangen | Zichtbare wachtstatus, verlopen na instelbare tijd, annuleren |
| Claude Code-resume naast een open terminal | Twee schrijvers op één sessie | Alleen resume als het transcript > N minuten stil is; anders alleen lezen |
| Rewrite botst met lopend UI-werk (Fable-thread) | Dubbel werk | Fase 3 visueel via thread f2fc43b6; wij leveren structuur en data |
| Oude schermen breken bij verplaatsen | Regressies | Fase 3 verplaatst alleen navigatie; verwijderen pas in fase 5 na besluit |

## Open beslissingen voor Jeffrey

1. **Aanpak:** nieuwe app op de bestaande backend en oude schermen geleidelijk weg (aanbevolen), of echt alles
   opnieuw bouwen vanaf nul?
2. **Oude schermen:** board, bots, compute, decide, budgets, console, rules, deck-schermen: bevriezen onder
   **Meer**, of nu al kiezen welke weg mogen?
3. **Losse Claude Code-sessies:** antwoorden via `claude --resume` op de host (snel, maar risico op een tweede
   schrijver), of zulke sessies alleen tonen en een knop "verder in T3" bieden?
4. **Wat is een orchestrator:** alleen wat jij pint, of ook automatisch (bijvoorbeeld titel/topic met "lead" of
   "orchestrator", of threads die andere threads starten)?
5. **Gearchiveerde threads:** standaard verbergen achter een filter (aanbevolen) of gewoon in de lijst?
6. **Bewaren:** oude chats alleen lui ophalen en na een tijd weer uit de mirror laten vallen (aanbevolen, host
   houdt het volledige verslag), of alles permanent spiegelen?
7. **Bevestiging bij oude threads:** vanaf hoeveel dagen stilte vraagt de app "weet je het zeker?" voor
   versturen (voorstel: 7 dagen)?
