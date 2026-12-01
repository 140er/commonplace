- **Owns:**

  - The Deck cards pieces in `web/static/deck-cards.js` and `web/static/deck-cards.css`: the card (status mark, title, a duration that keeps counting, a progress field of dots in a phase colour, one monospace log line), the header strip, the stack that holds the nearest three strips behind the front card, the summary card, and the slim progress strip. The phase colours are blue, violet, pink, gold and green, with red for an error. They are used by the Pipeline (`deck-pipeline.js`), a card's Runs list (`cardruns.js`, Deck look only) and the board card and card drawer state line (`deck-board.js`, `details.js`). Duration and Amsterdam-time formatting live here and `deck-pipeline.js` re-exports them.

- **Promises:**

  - Only data the client already has is drawn: step states, times and details from `GET /api/pipeline/prs`, jobs and run ledger rows from `GET /api/card-starts`, and the card's own state. Nothing new is requested from the server, and no stored value changes.
  - The Pipeline shows each pull request as a deck: the active, or last, step as a large card, earlier steps as strips behind it (the nearest three show, older ones fade), a summary card with every step's duration and the total for a deployed pull request, and a failed step turning its own card red with the reason in the log line (no dialog). The earlier step blocks, links and waits stay under "All steps and waits".
  - A card's Runs list in the Deck look shows a running run as the active card (a start that is waiting or unclear shows a still field with its Cancel or choice) and finished runs as strips (a clean finish is only a strip; a failure or a start with no reported end is the card in front, still, with its reason; failed strips show the reason on a second line); the nearest three stack, older ones fold into "earlier runs", and every control and word stays. The Classic look is unchanged.
  - A board card shows its state word in the phase colour, and while work moves (Building, Checking) a slim progress strip; the card drawer state line does the same. "Move to…" and every other control are untouched.
  - The progress field moves only for a started run or a step that is running. With `prefers-reduced-motion` it is drawn once as still dots, the running mark does not pulse and transitions are off. The style sheet applies to the Deck look only.

- **Tests:**

  - `tests/deck_cards.mjs` (run by `tests/test_deck_cards.py`) covers the pieces, the deck of a deployed, running and failed pull request, the Runs list in both looks, the board and drawer state, the motion rules and the style sheet's scope; `tests/test_deck_pipeline_browser.py` checks the deck at desktop and phone size, the red failed card, the summary card, reduced motion and the contrast of every strip depth in a browser; `tests/test_web_bundle.py` pins the stylesheet count (now including `deck-cards.css`); `tests/test_deck_cards_browser.py` and `tests/test_deck_board_browser.py` read the canvases to check what is drawn (an empty field for a waiting run, a moving field only for a live one).

- **How it fails:**

  - A progress field that cannot draw (no canvas, a hidden box) stays empty and the card still shows its words, time and log line. A step with no recorded reason still says which step failed and after how long. A start with no reported end is shown as running only while its card is being worked on; otherwise it is a still card saying no end was reported.
