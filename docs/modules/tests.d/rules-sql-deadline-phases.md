- **Tests:**

  - `tests/test_commonplace_rules_inject.py` separates expiry before opening SQLite from interruption during recursive SQL. A controlled monotonic clock expires through the installed progress callback; rollback and final rule-content checks use frozen time.
