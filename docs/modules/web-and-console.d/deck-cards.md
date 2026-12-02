- **Owns:**

  - The Deck cards pieces in `web/static/deck-cards.js` and `web/static/deck-cards.css`: the card (status mark, title, a counting time, a dot-grid progress field in a phase colour, one monospace log line), the header strip, the stack of the nearest three strips behind the front card, the summary card, and the slim progress strip. The phase colours are blue, violet, pink, teal, green and gold, with red for an error. They are used by the Pipeline (`deck-pipeline.js`), a card's Runs list (`cardruns.js`, Deck look only) and the board card (`deck-board.js`). Duration and Amsterdam-time formatting live here and `deck-pipeline.js` re-exports them. The rules are written once in `docs/system/deck-cards.md`.

- **Promises:**

  - Only data the client already has is drawn: step states, times and details from `GET /api/pipeline/prs`, jobs and run ledger rows from `GET /api/card-starts`, and the card's own state. Nothing new is requested from the server, and no stored value changes. The Classic look is unchanged.
  - The Pipeline shows each pull request as a deck with the step it is on as the front card (even before that step has an event), the nearest three finished steps as strips, older steps opening in place under "N earlier steps", and a summary card alone for a deployed pull request. A failed step turns its own card red with the reason in place.
  - A card's Runs list in the Deck look shows the live runs first, then failures and finished runs as strips. Only a started run on a reachable machine sweeps; a waiting or unclear run has no field, and a run on a machine that cannot be reached is "Not clear" (queued stays "Queued"). Open strips stay open when the list is redrawn.
  - The board shows its state word in the phase colour and a slim strip only on a card whose need is working or checks and whose holder is a bot, and none behind an open card (by click or by hash change). The drawer has no strip of its own.
  - Motion is one thing per card and per view. With `prefers-reduced-motion` fields rest as still dots, strips do not slide and transitions are off. The style sheet applies to the Deck look only.

- **Tests:**

  - `tests/deck_cards.mjs` (run by `tests/test_deck_cards.py`) covers the pieces, the Pipeline deck, the Runs list in both looks, the board and its strip rule, the motion rules and the style sheet's scope. `tests/test_deck_pipeline_browser.py`, `tests/test_deck_cards_browser.py` and `tests/test_deck_board_browser.py` check the screens in a browser and read the canvases to check what is drawn. `tests/test_web_bundle.py` pins the stylesheet count, which includes `deck-cards.css`.

- **How it fails:**

  - A progress field that cannot draw (no canvas, a hidden box) stays empty and the card still shows its words, time and log line. A step with no recorded reason still says which step failed and after how long. A start with no reported end is shown as running only while its card is being worked on; otherwise it is a still card saying no end was reported.
