### Deck cards: work in motion as a stack of cards

Decision record. Code: `web/static/deck-cards.js` and `deck-cards.css` (shared pieces), used by `deck-pipeline.js`, `cardruns.js`, `deck-board.js` and `details.js`; tests: `tests/deck_cards.mjs`, `tests/test_deck_pipeline_browser.py`.

**What it is.** One small set of pieces for anything that runs and finishes: a large card for the active item, a header strip for each finished item stacked behind it (nearest three visible, older ones fade or fold), a summary card that lists every step with its duration and the total, and a slim progress strip. A colour per phase (blue, violet, pink, gold, green; red for an error) extends the Deck tokens. Sans is for the interface, monospace for logs, timestamps, ids and durations. Borders are thin and translucent; motion is a spring of 300 to 400 ms.

**Where it shows.** The Pipeline (`#/pipeline`): a pull request's active or last step is the card, a deployed pull request ends in the summary, a failed step turns its card red with the reason in the log line. A card's Runs list: the running run is the card, finished runs are strips. The board: the state word takes its phase colour and, while work moves, a slim strip appears; the card drawer's state line does the same.

**Rules.** Only data the client already has is drawn; there is no backend or schema change. A field moves only for a started run or a running step; with reduced motion it is drawn once as still dots and every transition and pulse is off. A run that was started but never reported on is a finished strip, not a running card, so a forgotten start cannot animate for ever. The Classic look keeps its own Runs list and board; the style sheet is scoped to the Deck look.
