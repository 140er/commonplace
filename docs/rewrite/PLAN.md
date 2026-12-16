# Rewrite Commonplace: plan

Status: besloten, 16 dec 2026 (keuzes van de eigenaar 17:11-17:13 CET). Hoort bij [SCOPE.md](SCOPE.md). Gebouwd in drie delen; bewijs per fase in [EVIDENCE.md](EVIDENCE.md).

## Aanpak in één zin

Een volledig nieuwe, kleine chat-eerst frontend op de bestaande backend; alle oude pagina's gaan weg, de
backend blijft en krijgt alleen wat chats nodig hebben.

Waarom de backend blijft: memory, auth, de bridge en de live-store (PR #842) werken en zijn gedeployed. Het
probleem zit in wat de bridge publiceert, in het niet-geteste verstuurpad en in een te grote, versnipperde
interface. Die interface vervangen we helemaal.

## Huidige architectuur (kort)

```
T3-server (Linux-host, Mac) ─┐                       Commonplace (gateway)            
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
bridge (per host)                         Commonplace backend            Nieuwe frontend (PWA)
 ├─ index: ALLE threads, alleen metadata   ├─ live-store: threads (alle),  ├─ Inbox (chatlijst)
 │   (id, titel, project, status, model,   │   items lui, met vervaltijd   ├─ Chat
 │   updated, archived, laatste regel,     ├─ zoekindex (SQLite FTS)       ├─ Zoeken
 │   parent/kind-relatie)                  ├─ outbox: send, fetch          └─ Hosts
 ├─ items: actieve threads + op verzoek    │   queued → delivered →
 ├─ outbox: send, fetch                    │   agent bezig → beantwoord |
 └─ Claude Code: alleen lezen              │   failed(reden)
                                           └─ push: NEEDS-JEFFREY / DONE
```

Kernwijzigingen:

1. **Index los van inhoud.** De bridge stuurt metadata van alle threads (~4.535 rijen eenmalig, daarna alleen
   wijzigingen), inclusief het eigen model van elke thread en welke thread welke andere startte. Berichten
   publiceert hij voor actieve threads; voor oude threads pas als de eigenaar ze opent (`fetch` via de outbox).
   Dit vervangt het 3-dagenvenster.
2. **Spiegel met vervaltijd.** Items van threads die alleen via `fetch` zijn opgehaald vallen na een vaste periode
   zonder openen weer uit de spiegel (voorstel: 14 dagen, instelbaar). De metadata blijft, zodat de chat in de
   lijst en zoekresultaten blijft staan. De host houdt altijd het volledige verslag.
3. **Geen modelkeuze.** Versturen gaat via `t3 thread send`; T3 gebruikt het model dat de thread al heeft.
   De frontend toont het model alleen als label. Geen startlijst, geen sleutelcontrole, geen "Choose a model".
   Het `choose_model_first`-pad uit de oude startlijst wordt niet aangeroepen door de nieuwe frontend.
4. **Orchestrator-herkenning.** Een thread telt als orchestrator als (a) de eigenaar hem pint, (b) titel of topic
   "lead" of "orchestrator" bevat (hoofdletterongevoelig, heel woord), of (c) hij andere threads heeft gestart
   (parent-relatie uit T3). Orchestrators staan bovenaan, ongeacht leeftijd. Pinnen wordt in de live-store
   bewaard per workspace.
5. **Losse Claude Code-sessies alleen lezen.** `can_send` blijft `false`; de frontend toont **Verder in T3**:
   een link die T3 op die host opent (desktop: T3-app; telefoon: T3-web als die bereikbaar is, anders de
   instructie met het sessie-id om te kopiëren).
6. **Bevestiging na 7 dagen stilte.** De frontend vraagt bevestiging als `updated_at` van de thread 7 dagen of
   ouder is. De backend controleert hetzelfde (een `live_send` zonder `confirm_stale` naar zo'n thread wordt
   geweigerd met een duidelijke reden), zodat ook MCP-aanroepen niet per ongeluk oude threads wekken.

## Backend: wat blijft en wat de nieuwe frontend gebruikt

De nieuwe frontend praat alleen met deze delen. Die blijven en worden waar nodig uitgebreid:

| Deel | Waarvoor |
|---|---|
| `commonplace/live/` (bridge, store, routes, tools, pairing, service) | Chatlijst, berichten, versturen, SSE, hosts koppelen |
| Auth en sessies (`auth.py`, `session.py`, `email_auth.py`, `oauth/`, `social/`) | Inloggen |
| Workspaces, tokens en scopes (`policy.py`, `admission.py`, connection-tokens) | Wie mag lezen en versturen |
| `phone_push/` | Pushmeldingen voor `NEEDS-JEFFREY:` en `DONE:` |
| `redact.py` | Secrets uit berichten houden |
| Transcript-sync (`sync_*.py`, `capture.py`, `capture_client.py`) | Volledige tekst van oude chats doorzoekbaar (S1) |
| Memory-kern en MCP-server | Agents gebruiken memory en `live_*` zoals nu |
| Gateway en webserver (`gateway.py`, statische bestanden) | Serveert de nieuwe frontend |

De backend van oude functies (boards, bots, compute, runners, budgets, decide, rules, projectchat, deck-data)
blijft voorlopig staan, want agents en MCP-tools kunnen er nog van afhangen. Hun pagina's verdwijnen wel. Of
die backend later weg kan, is een apart besluit na de rewrite. Dit plan verwijdert geen backend die nog door MCP
of agents wordt aangeroepen.

## Fasen

Elke fase is één of enkele PR's naar `develop`, met gate-PASS en alleen de geraakte tests plus guard-bestanden.
Deploy naar de server en het opnieuw installeren van bridges gebeurt alleen op de go van de eigenaar.

### Fase 0: basis meten en repareren

- Doel: we weten wat werkt. Versturen vanaf `#/live` is end-to-end bewezen of de fout is gevonden en gefixt.
  de transcript-sync-service draait weer.
- Werk: e2e-test van het verstuurpad (testthread op de Linux-host, zonder modelkeuze in Commonplace); oorzaak van de
  sync-failure (missende venv) oplossen; nulmeting: threads per host in T3 vs in Commonplace, laadtijden
  lijst/chat op telefoon; vastleggen waar "Choose a model" nu verschijnt.
- Verificatie: screenrecording telefoon → bericht → antwoord in Commonplace; de status van de sync-service active; nulmeting-tabel in de PR.

### Fase 1: alle chats in de backend

- Doel: 100% van de niet-verwijderde T3-threads per host staat in de live-store (tolerantie 0,5%); `/api/live`
  geeft de lijst gepagineerd in < 300 ms bij 5.000+ threads.
- Werk: bridge splitst index en items; venster weg voor metadata; parent-relatie en model meesturen; `fetch` op
  verzoek; vervaltijd voor opgehaalde items; FTS-index op titel, project, laatste tekst; archief-filter;
  orchestrator-herkenning en pinnen in de store.
- Verificatie: script vergelijkt T3 `shell`-telling met `/api/live`-telling per host; tests voor bridge (index
  zonder venster, fetch, parent-relatie), store (paginering, zoeken, vervaltijd, orchestrator-regels);
  meting publish-volume bij eerste sync (< 5 MB).

### Fase 2: met elke chat praten

- Doel: een bericht naar een thread van 30+ dagen oud komt binnen 5 s aan (host online), met het eigen T3-model,
  en het antwoord verschijnt live. Mislukte aflevering toont een reden in gewone taal.
- Werk: outbox-statussen uitbreiden (afgeleverd, agent bezig, beantwoord); wachtrij per offline host met
  annuleren; 7-dagenbevestiging in `send` en `live_send`; thread die na `send` weer actief wordt automatisch
  items laten publiceren.
- Verificatie: e2e op beide hosts (de Linux-host en Mac), oude en gearchiveerde thread; test voor Mac offline →
  bericht wacht → Mac online → afgeleverd; test dat een send zonder bevestiging naar een 7+ dagen stille thread
  wordt geweigerd.

### Fase 3: nieuwe frontend, telefoon eerst

- Doel: van inloggen tot de chatlijst nul tussenschermen; van openen tot een verstuurd bericht in een bestaande
  chat maximaal 3 tikken; lijst en recente chat < 1 s, oude chat < 3 s op een middenklasse telefoon via 4G;
  pushmelding voor `NEEDS-JEFFREY:` binnen 10 s.
- Werk: nieuwe frontend met Inbox, Chat, Zoeken, Hosts; PWA-manifest en installatie; pinnen; orchestrators
  bovenaan; archief-filter; 7-dagenbevestiging; **Verder in T3** bij losse Claude Code-sessies; push via
  `phone_push`. Visueel ontwerp via de ontwerpthread; deze rewrite levert structuur en logica.
- Verificatie: browser-walkthrough op telefoonformaat (opname); zoektest dat "Choose a model", "Pick a model" en
  "geen model" niet in de nieuwe frontend voorkomen; Lighthouse-meting; tikteller per flow uit SCOPE.md;
  De eigenaar test op de eigen telefoon.

### Fase 4: oude frontend weg

- Doel: de nieuwe frontend is de enige; geen enkele oude pagina of route is nog bereikbaar.
- Werk: alle oude statische pagina's, scripts, stijlen en hun frontendtests verwijderen (`commonplace/web/static/`
  behalve wat de nieuwe frontend gebruikt); oude hash-routes (`#/board`, `#/bots`, `#/compute`, `#/decide`,
  `#/console`, `#/rules`, `#/admin`, `#/memory`, `#/chat`, `#/start`, deck enz.) sturen door naar de Inbox.
  Fase 3 en 4 kunnen in één release live gaan, zodat de eigenaar nooit een halve oude interface ziet.
- Verificatie: lijst van verwijderde bestanden en routes in de PR; crawl van alle oude routes geeft de Inbox;
  geraakte tests en guard-bestanden groen.

## Risico's

| Risico | Gevolg | Maatregel |
|---|---|---|
| Eerste index-sync van ~4.535 threads belast hub of T3 | Trage bridge, 1 MiB-limiet | Metadata in batches onder `MAX_BATCH_BYTES`; items niet meesturen; meten in fase 1 |
| Bericht naar een oude thread start een dure providersessie | Onverwacht gebruik | 7-dagenbevestiging in frontend en backend; model zichtbaar als label boven het invoerveld |
| T3 kent voor een oude thread het model niet meer | Versturen faalt | Fout van T3 in gewone taal tonen met **Verder in T3**; Commonplace kiest nooit zelf een model |
| Versturen = op afstand een agent aansturen | Misbruik bij gelekte sessie | Alleen eigenaar en `agents:send` (trusted); bestaande redactie; audit van elke send in de outbox |
| T3-API verandert (protocol 2, `bounded`, `shell`) of geeft geen parent-relatie | Bridge breekt stil, orchestrators niet herkend | Versiecontrole in de bridge, Hosts-scherm toont "bridge verouderd"; zonder parent-relatie vallen we terug op titel/topic en pinnen |
| Orchestrator-regel herkent te veel ("lead" in een gewone titel) | Lijst bovenaan te vol | Heel-woord-match; losmaken met een tik; meten in fase 1 |
| Oude backend raakt zonder oude frontend in onbruik maar blijft draaien | Onderhoud, verwarring | Apart besluit na de rewrite; dit plan raakt die backend niet |
| Iets in de oude frontend bleek toch nodig (bv. host toevoegen, token maken) | De eigenaar mist een functie | Fase 0 legt vast welke oude acties de eigenaar voor chats gebruikt; die komen in het Hosts-scherm |
| Rewrite botst met lopend UI-werk (ontwerpthread) | Dubbel werk | Visueel via de ontwerpthread; wij leveren structuur en data |

## Open beslissingen

Geen. Alle beslissingen uit de eerste versie zijn door de eigenaar genomen (16 dec 17:11-17:13 CET, zie SCOPE.md).
De vervaltijd voor opgehaalde chats (voorstel 14 dagen) is een instelling, geen besluit.
