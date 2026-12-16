# Rewrite Commonplace: scope

Status: besloten, 16 dec 2026 (keuzes van de eigenaar 17:11-17:13 CET). Gebouwd in drie delen; bewijs per fase in [EVIDENCE.md](EVIDENCE.md).

## Waarom

De eigenaar, 16 dec 16:52: "Commonplace is alles behalve bruikbaar op het moment ik wil alle chats erin zien en
direct met de chats en orchestrators praten".

Commonplace heeft nu meer dan twintig schermen (board, bots, compute, decide, console, budgets, rules, admin,
memory, chat, live, deck en meer), 175 frontendbestanden en ongeveer 170.000 regels Python. Het ene dat de eigenaar
elke dag nodig heeft, met zijn agents praten, zit verstopt op `#/live` en ziet alleen een deel van zijn chats.

**Hoofddoel van de rewrite: makkelijk in gebruik.** Commonplace wordt de plek waar je al je agentchats ziet en
er direct in praat, op telefoon net zo goed als op de laptop.

## Besluiten van de eigenaar (16 dec)

| # | Besluit |
|---|---|
| 1 | Nieuwe chat-app op de bestaande backend. |
| 2 | Volledig nieuwe frontend; **alle** oude pagina's mogen weg. Geen "Meer" met oude schermen. (17:13) |
| 3 | Losse Claude Code-sessies: alleen tonen, met een knop **Verder in T3**. Niet via `claude --resume`. |
| 4 | Orchestrator: automatisch herkend (titel of topic met "lead" of "orchestrator", of een thread die andere threads start) en vast te pinnen. |
| 5 | Gearchiveerde threads standaard verborgen achter een filter. |
| 6 | Oude chats pas ophalen bij openen en later weer uit de spiegel laten vallen. |
| 7 | Bevestiging bij versturen naar een thread die 7 dagen of langer stil is. |
| 8 | Nooit "geen model geselecteerd" tonen of een modelkeuze eisen; T3-chats hebben hun eigen model en komen gewoon mee. (17:11) |

## Wat er nu mis is (gemeten in code en docs)

| Probleem | Oorzaak |
|---|---|
| De meeste chats ontbreken | De bridge publiceert alleen threads die de laatste 3 dagen zijn aangeraakt of nu draaien (`THREAD_WINDOW_S`). Op de Linux-host zijn dat ~300 van ~4.535 threads. |
| Oudere orchestrators ontbreken | Zelfde venster; een orchestrator die 4 dagen stil was, verdwijnt uit Live. |
| "Choose a model" staat in de weg | De oude frontend toont modelkeuzes en een startlijst (`ready-to-start.js`: "Choose a model", "Add the model key"; projectchat in `projects.js`: "Pick a model"). Dat hoort bij het oude product (bots, projectchat, runners), niet bij T3-chats. |
| Versturen is onbewezen | Het pad Live-pagina → outbox → bridge → `t3 thread send` is nooit end-to-end getest. |
| Zoeken in oude chats werkt niet | Transcript-sync (de transcript-sync-service op de Linux-host) staat sinds 14 dec op failed door een missende venv. |
| Te veel schermen | Chats concurreren met boards, bots, compute en deck-schermen; op telefoon is de weg naar een chat lang. |

## Gebruikersflows (wat de eigenaar moet kunnen)

1. **Alles zien.** Na inloggen staat direct de chatlijst er, zonder startlijst, modelkeuze of instelstap.
   Eén lijst met al je chats van de Linux-host en de Mac, nieuwste bovenaan. Bovenaan wat jou nodig heeft
   (`NEEDS-JEFFREY:`), dan gepinde en herkende orchestrators, dan wat draait, dan de rest. Gearchiveerde chats
   zitten achter het filter **Archief**.
2. **Vinden.** Typ in het zoekveld een woord uit de titel, het project of de laatste tekst; ook een chat van
   maanden geleden komt boven.
3. **Lezen.** Tik op een chat: de berichten staan er snel, ook bij een oude chat (die wordt dan opgehaald, met een
   korte laadindicator). Nieuwe berichten komen live binnen. Het model van de chat staat er alleen ter info.
4. **Praten.** Typ onderaan en verstuur. De chat gebruikt het model dat hij in T3 al heeft; Commonplace vraagt
   nooit om een model. Je ziet: verzonden, afgeleverd op de host, agent is bezig, antwoord. Is de chat 7 dagen of
   langer stil, dan vraagt de app één keer "Deze chat is X dagen stil. Toch versturen?".
5. **Losse Claude Code-sessie.** Die staat in de lijst met het label "alleen lezen" en een knop **Verder in T3**.
   Er is geen invoerveld.
6. **Melding.** Vraagt een agent iets (`NEEDS-JEFFREY:`) of meldt hij `DONE:`, dan krijg je een pushmelding op je
   telefoon; tik erop en je staat in die chat met het toetsenbord open.
7. **Host offline.** Staat de Mac uit, dan zie je dat bij elke Mac-chat; je bericht wacht en gaat vanzelf
   weg zodra de Mac terug is (of je annuleert het).

## Must / should / won't

### Must (rewrite is pas klaar als dit werkt)

- M1. Alle T3-threads van de Linux-host en de Mac zichtbaar, ook oude; gearchiveerde standaard verborgen achter een
  filter.
- M2. Orchestrators automatisch herkend (titel/topic met "lead" of "orchestrator", of thread die andere threads
  start) en vast te pinnen; gepinde en herkende orchestrators bovenaan.
- M3. Versturen naar elke T3-thread met het eigen model van die thread, met zichtbare afleverstatus en een
  duidelijke fout als het mislukt.
- M4. Nergens "geen model geselecteerd", "Choose a model" of een andere modelkeuze vóór zien of praten. Geen
  startlijst of instelstap tussen inloggen en de chatlijst.
- M5. Bevestiging vóór versturen naar een thread die 7 dagen of langer stil is.
- M6. Live bijwerken van status en berichten zonder verversen (bestaande SSE-stroom).
- M7. Telefoon eerst: één kolom, grote tikvlakken, chat open in één tik, werkt als geïnstalleerde PWA.
- M8. Snel: lijst zichtbaar binnen 1 s na openen, een recente chat binnen 1 s, een oude chat (ophalen bij de host)
  binnen 3 s, bericht afgeleverd binnen 5 s als de host online is.
- M9. Zoeken op titel, project en laatste tekst over alle chats.
- M10. Pushmelding voor `NEEDS-JEFFREY:` en `DONE:`.
- M11. Losse Claude Code-sessies zichtbaar, alleen lezen, met knop **Verder in T3**.
- M12. Alleen de eigenaar (en tokens met de juiste scope) ziet en stuurt; secrets blijven geredigeerd zoals nu.
- M13. Geen verlies: niets in de rewrite verwijdert of overschrijft bestaande memory, transcripts of T3-threads.
  Oude chats uit de spiegel laten vallen raakt alleen de kopie in Commonplace, nooit de host.
- M14. Alle oude frontendpagina's weg; de nieuwe frontend is de enige.

### Should

- S1. Zoeken in de volledige tekst van oude chats via de herstelde transcript-sync.
- S2. Een nieuwe chat starten vanuit Commonplace (project + host kiezen, eerste bericht typen); het model komt uit
  de standaardinstelling van T3, niet uit Commonplace.
- S3. Snelle acties op een chat: stop, archiveer, pin, open in T3.
- S4. Spraak-naar-tekst in het invoerveld (via het toetsenbord van de telefoon; geen eigen spraakdienst).
- S5. Hosts-scherm: welke bridges online zijn, versie, laatste contact, host toevoegen of opnieuw installeren met
  één klik.

### Won't (niet in deze rewrite)

- Oude pagina's behouden of verbergen onder **Meer**: board, bots, compute, decide, budgets, console, rules,
  deck, admin, memory, projectchat en de rest gaan weg.
- Modelkeuze, modelsleutels of providers in Commonplace voor chats.
- Chatten in losse Claude Code-sessies (`claude --resume`): alleen tonen met **Verder in T3**.
- Een eigen agent-runtime: T3 blijft de plek waar agents draaien; Commonplace kijkt en stuurt.
- Samenvattingen van chats. Commonplace toont de exacte woorden (verbatim-principe).
- Alle chats permanent spiegelen: oude chats worden bij openen opgehaald en vallen later weer uit de spiegel.
- Cloud-sync van transcripts naar een andere dienst dan de eigen gateway.
- Andere agents dan T3 en Claude Code (Codex los, Cursor) als bron.
- Een nieuwe native iOS-app. De PWA is het telefoonantwoord; de bestaande app toont dezelfde webweergave.
- Wijzigingen aan de memory-kern (`mempalace/`), zoekmachine of opslagbackend.

## Wat blijft zoals het is

- Login, sessies, workspaces, tokens en scopes.
- De memory-kern, MCP-tools (`memory_*`, `live_*`) en de transcript-sync.
- De bridge als uitgaande-only dienst per host; er komt geen inkomende poort op de Linux-host of de Mac.
- De backend van oude functies blijft voorlopig staan (zie PLAN.md, "Backend"); alleen hun pagina's verdwijnen.
- Deploy op de server via de bestaande route, met de go van de eigenaar.

## Acceptatie (de lijst die de reviewer ook krijgt)

1. Aantal threads per host in Commonplace = aantal niet-verwijderde threads in T3 op die host (tolerantie 0,5%),
   gearchiveerde meegeteld via het filter.
2. Van inloggen tot de chatlijst: geen enkel scherm met een modelkeuze, startlijst of "geen model geselecteerd"
   (browser-walkthrough plus zoektest op die teksten in de nieuwe frontend).
3. Een bericht vanaf de telefoon naar een thread die 30 dagen stil was: bevestigingsvraag verschijnt, bericht komt
   aan met het eigen T3-model, het antwoord verschijnt in Commonplace (screenrecording als bewijs).
4. Een orchestrator die 10 dagen stil was, staat bovenaan zonder dat hij gepind is.
5. Op een middenklasse telefoon via 4G: lijst < 1 s, recente chat < 1 s, oude chat < 3 s (gemeten).
6. Pushmelding voor een `NEEDS-JEFFREY:`-regel binnen 10 s, tik opent de chat.
7. Een losse Claude Code-sessie toont geen invoerveld en de knop **Verder in T3** opent T3.
8. Bestaande memory-, sync- en live-tests blijven groen (alleen de geraakte tests plus de guard-bestanden).
