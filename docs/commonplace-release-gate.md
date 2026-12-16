# Fresh-user release gate

Run this journey against the candidate revision before a release, and against
develop nightly. It starts empty temporary instances on random loopback ports
and deletes their accounts, tokens and workspace files on exit. It cannot target
an existing service. No administrator token, pre-created owner, production data
or database mutation is used to set up the journey.

```sh
uv sync --extra dev
uv pip install -r scripts/requirements-release.txt
uv run --no-sync playwright install chromium
uv run --no-sync python -m scripts.commonplace_release --output /tmp/commonplace-release-report
```

Use a new output directory for every run. The default deadline is five minutes;
`--timeout` changes it. A missing browser, SDK, user route or prerequisite leaves
a failure report. Exit 0 requires every required check to pass. Exit 1 includes
both failures and blocked checks. `report.json` is machine-readable;
`report.md` is the short human report and links the screenshots. Keep artifacts
private: they show synthetic accounts and may include temporary connection UI.
No browser trace, cookie jar or bearer token is intentionally saved.
The memory worker runs unchanged; prepare its configured local embedding model
before the timed gate. A model startup/download failure does not count as a pass.
The first memory write of a new workspace starts that worker and can take about
twenty seconds on a cold machine; the journey allows it forty and later calls the
normal fifteen.

The browser uses the app's sign-in form (`POST /app/auth/email`, HTTP 202)
and opens the captured `/app/auth/email/verify?t=…` message link (HTTP 200).
The user confirms with **Sign in** (`POST` to that URL, HTTP 303). Opening the link
alone must not create a session. Required check `chat_list_first`: right after
sign-in the first screen is the chat list (header "Chats", the empty state about
connecting a computer) and its text never offers a model choice.

The journey then creates a named agent connection over HTTP, connects the unmodified
Python MCP SDK, checks initialize and the prescribed startup reads, and saves and
searches exact words (Unicode, repeated spaces, a newline) through MCP.

Required check `host_pairing`: in Settings the browser adds the host `release-host`;
the install command appears, the journey fetches its public one-use install URL,
reads the bridge token from the returned script (never printed or saved) and starts
the shipped `Bridge` in-process with a fake source: one recent chat, an orchestrator
("Release lead") with a subagent, a chat 40 days old and a read-only `claude-code`
session. After one `tick()` Settings lists the host online. `live_chats_visible`: all
four chats are listed, the orchestrator filter shows the lead and search finds the old
chat. `live_send_reply`: a message typed in the recent chat is delivered once to the
source (`deliver_once`), the source's reply appears after the next tick and the pending
message reads "Afgeleverd". `old_chat_history`: opening the old chat requests its
history, which `deliver_once` answers through the source's `fetch`; sending there shows
the 7-day confirmation, which the journey accepts, and the message is delivered.
`read_only_session`: the claude-code session has no composer and shows "Verder in T3".

After agent connection/startup, required check `grant_import_no_duplicates` creates
an explicitly import-consented connection through the signed-in session. Its bearer
uploads a synthetic native Claude Code archive containing a unique marker, Unicode,
CRLF and repeated spaces. The owner lists exactly one import and reads its exact
archive bytes and readable words. An immediate identical upload with the same token
must again return HTTP 200, `completed`, `accepted: 1`, `errors: 0` (including an
`accepted` result row), as documented in [one-time import](one-time-import.md).
The owner must still see one identical stored thread ID/message count and unchanged
read-back. A cookie-free bearer request to list imports must return HTTP 404 with
`{"error": "not found"}` and no import metadata.
This API-only check records protocol assertions without a success screenshot.

Two separate browser contexts/email identities prove workspace isolation: the second
person sees an empty chat list, `/api/live/chats` returns no thread or host, and search,
direct-object and MCP reads of the first person's chats and memories fail. Signing out
from Settings and in again by email link returns to the same workspace, host and chats.
An owner-created connection with
`read_wings: ["inbox"]` must retrieve the inbox canary and exclude another wing,
including an explicitly requested forbidden wing. Missing route support is a
blocker, never replaced by a token created inside the database.

Mail delivery is captured at the mailer boundary. A synthetic GitHub provider
tests the ordinary social start/callback path with a new identity, separately
from the required email path. This does **not** test GitHub credentials, its
remote APIs, or other real social providers. Real providers are reported as
**NOT TESTED**; add a separately approved test-account check for every configured
provider before releasing with that provider enabled. Existing offline provider
protocol tests complement this journey.

Storage and voice run on separate empty instances with smaller configured free
plan budgets: zero storage bytes and one transcription second. These change
plan configuration, never usage counters. Signup uses the normal synthetic
provider flow. Storage must refuse a real memory write with HTTP 507 and an
actionable message. Voice retains the production route/usage enforcement and
replaces only speech decoding: the first one-second PCM clip succeeds, the
second must receive a quota error with its reset time, and rejected audio must
not increase usage. Missing voice metering fails this check.

The journey finds its controls by the app's own markup and visible names; when the
app renames a button or heading, update the journey in the same change.

## Local release and nightly integration

The repository supplies the runnable command, not a hosted workflow. The release
runner should install the optional dependencies and browser once, check out the
candidate revision, invoke the command above in its browser test allocation,
retain the output directory, and require exit 0 before publishing. Nightly
should invoke the same command against develop with a fresh artifact directory.
Registering that command with the external local release/nightly scheduler is
still required; this change does not modify or claim to have configured it.
No GitHub Actions are added.

Fast helper verification, without starting a browser:

```sh
uv run pytest tests/test_commonplace_release_gate.py -q
```

That checks empty non-admin signup/workspace isolation, actual HTTP storage
denial, mail-link validation and failure-report behavior. It is not evidence
that the full browser/MCP release journey passed.

## Manual release checklist

Use a disposable instance and two new email addresses. Record the revision,
date, browser and any failures. Save screenshots without secrets.

- Open `/app/login` with no `t`. Sign in is visible and no session is created.
- Request an email link with the first address. Open it and confirm: the chat
  list comes first, shows the empty state, and never asks for a model.
- Create a named agent connection. Copy its one-time token into a stock MCP
  client's HTTP configuration. Check startup rules and memory retrieval.
- Create an import-consented connection and upload a synthetic native archive. List
  and read it as the owner, repeat the exact upload, verify one unchanged thread
  and exact bytes/words, and confirm the bearer cannot list imports.
- Have the agent save a memory containing Unicode, multiple spaces and a newline.
  Search from the agent and read it back as the person; compare the exact text.
- In Settings add a host, run the shown command (or the journey's fake bridge), and
  check the host shows online and its chats appear: send a message, see the reply,
  open a chat older than a week (history appears, sending asks first) and open a
  read-only session (no composer, "Verder in T3").
- Sign out. Confirm protected requests are anonymous. Request another email
  link and confirm the same host, chats and memory survive login.
- In a separate private browser session sign up with the second address. It
  cannot list, search or directly open the first person's chats, memories or
  rules. Repeat with its own MCP client.
- Restrict another agent to one wing. Confirm an allowed canary is returned and
  another wing's canary is absent from startup, search and direct requests.
- On throwaway limited-plan accounts exhaust storage and voice budgets through
  ordinary routes. Check the storage recovery and voice reset messages. Record
  any synthetic decoder or smaller plan configuration used.
- For each enabled real social provider with an authorized test account, repeat
  signup and returning login. Record unconfigured providers as NOT TESTED.
- Keep the report and screenshots. Any failed, blocked or untested required
  step holds the release until resolved; helper-test success is insufficient.
