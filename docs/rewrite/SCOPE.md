# Rewrite Commonplace: scope

Status: voorstel, 16 dec 2026. Nog geen besluit en nog geen code.

## Waarom

Jeffrey, 16 dec 16:52: "Commonplace is alles behalve bruikbaar op het moment ik wil alle chats erin zien en
direct met de chats en orchestrators praten".

Commonplace heeft nu meer dan twintig schermen (board, bots, compute, decide, console, budgets, rules, admin,
memory, chat, live en meer), 175 frontendbestanden en ongeveer 170.000 regels Python. Het ene dat Jeffrey elke dag
nodig heeft, met zijn agents praten, zit verstopt op `#/live` en ziet alleen een deel van zijn chats.

**Hoofddoel van de rewrite: makkelijk in gebruik.** Commonplace wordt de plek waar je al je agentchats ziet en
er direct in praat, op telefoon net zo goed als op de laptop. De rest van het product komt daarna.

## Wat er nu mis is (gemeten in code en docs)

| Probleem | Oorzaak |
|---|---|
| De meeste chats ontbreken | De bridge publiceert alleen threads die de laatste 3 dagen zijn aangeraakt of nu draaien (`THREAD_WINDOW_S`). Op t3code-home zijn dat ~300 van ~4.535 threads. |
| Oudere orchestrators ontbreken | Zelfde venster; een orchestrator die 4 dagen stil was, verdwijnt uit Live. |
| Losse Claude Code-sessies: alleen kijken | De bridge leest transcripts (laatste 6 uur) met `can_send: false`. |
| Versturen is onbewezen | Het pad Live-pagina → outbox → bridge → `t3 thread send` is nooit end-to-end getest. |
| Zoeken in oude chats werkt niet | Transcript-sync (`commonplace-sync.service` op t3code-home) staat sinds 14 dec op failed door een missende venv. |
| Te veel schermen | Chats concurreren met boards, bots, compute en deck-schermen; op telefoon is de weg naar een chat lang. |

## Gebruikersflows (wat Jeffrey moet kunnen)

1. **Alles zien.** Open de app (telefoon of laptop). Eerste scherm: één lijst met al je chats van t3code-home en de
   Mac, nieuwste bovenaan. Bovenaan staat wat jou nodig heeft (`NEEDS-JEFFREY:`), dan wat draait, dan de rest.
   Orchestrators zijn herkenbaar en vast te pinnen.
2. **Vinden.** Typ in het zoekveld een woord uit de titel, het project of de chat zelf; ook een chat van maanden
   geleden komt boven.
3. **Lezen.** Tik op een chat: de berichten staan er binnen een seconde, nieuwe berichten komen live binnen.
   Oudere berichten laden bij scrollen.
4. **Praten.** Typ onderaan en verstuur. Je ziet: verzonden, afgeleverd op de host, agent is bezig, antwoord.
   Dat werkt voor actieve, stille, oude en gearchiveerde T3-chats.
5. **Melding.** Vraagt een agent iets (`NEEDS-JEFFREY:`) of meldt hij `DONE:`, dan krijg je een pushmelding op je
   telefoon; tik erop en je staat in die chat met het toetsenbord open.
6. **Host offline.** Staat de Mac uit, dan zie je dat bij elke Mac-chat; je bericht wacht en gaat vanzelf
   weg zodra de Mac terug is (of je annuleert het).

## Must / should / won't

### Must (rewrite is pas klaar als dit werkt)

- M1. Alle T3-threads van t3code-home en de Mac zichtbaar, ook oude en gearchiveerde (archief achter een filter).
- M2. Orchestrators herkenbaar en vast te pinnen bovenaan.
- M3. Versturen naar elke T3-thread, met zichtbare afleverstatus en een duidelijke fout als het mislukt.
- M4. Live bijwerken van status en berichten zonder verversen (bestaande SSE-stroom).
- M5. Telefoon eerst: één kolom, grote tikvlakken, chat open in één tik, werkt als geïnstalleerde PWA.
- M6. Snel: lijst zichtbaar binnen 1 s na openen, een chat binnen 1 s, bericht afgeleverd binnen 5 s als de host
  online is.
- M7. Zoeken op titel, project en laatste tekst over alle chats.
- M8. Pushmelding voor `NEEDS-JEFFREY:` en `DONE:`.
- M9. Alleen de eigenaar (en tokens met de juiste scope) ziet en stuurt; secrets blijven geredigeerd zoals nu.
- M10. Geen verlies: niets in de rewrite verwijdert of overschrijft bestaande memory, transcripts of threads.

### Should

- S1. Chatten in losse Claude Code-sessies (niet door T3 gestart), zie open beslissing 3 in het plan.
- S2. Zoeken in de volledige tekst van oude chats via de herstelde transcript-sync.
- S3. Een nieuwe chat starten vanuit Commonplace (project + host kiezen, eerste bericht typen).
- S4. Snelle acties op een chat: stop, archiveer, pin, open in T3.
- S5. Spraak-naar-tekst in het invoerveld (via het toetsenbord van de telefoon; geen eigen spraakdienst).
- S6. Hosts-scherm: welke bridges online zijn, versie, laatste contact, herinstalleren met één klik.

### Won't (niet in deze rewrite)

- Nieuwe board-, bots-, compute-, budget- of deck-functies. Deze schermen blijven bevroren onder **Meer** tot
  Jeffrey besluit wat ermee gebeurt (open beslissing 2).
- Een eigen agent-runtime: T3 blijft de plek waar agents draaien; Commonplace kijkt en stuurt.
- Samenvattingen van chats. Commonplace toont de exacte woorden (verbatim-principe).
- Cloud-sync van transcripts naar een andere dienst dan de eigen gateway.
- Andere agents dan T3 en Claude Code (Codex los, Cursor) als chatbare bron.
- Een nieuwe native iOS-app. De PWA is het telefoonantwoord; de bestaande cmmn-app krijgt dezelfde webweergave.
- Wijzigingen aan de memory-kern (`mempalace/`), zoekmachine of opslagbackend.

## Wat blijft zoals het is

- Login, workspaces, tokens en scopes.
- De memory-kern, MCP-tools (`memory_*`, `live_*`) en de transcript-sync.
- De bridge als uitgaande-only dienst per host; er komt geen inkomende poort op t3code-home of de Mac.
- Deploy op edge2 via de bestaande route, met Jeffreys go.

## Acceptatie (de lijst die de reviewer ook krijgt)

1. Aantal threads per host in Commonplace = aantal niet-verwijderde threads in T3 op die host (tolerantie 0,5%).
2. Een bericht vanaf de telefoon naar een thread die 30 dagen stil was, komt aan en het antwoord verschijnt in
   Commonplace, met screenrecording als bewijs.
3. Op een middenklasse telefoon via 4G: lijst < 1 s, chat < 1 s (gemeten, niet geschat).
4. Pushmelding voor een `NEEDS-JEFFREY:`-regel binnen 10 s, tik opent de chat.
5. Bestaande memory-, sync- en live-tests blijven groen (alleen de geraakte tests plus de guard-bestanden).
