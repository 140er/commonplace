"""Run the clean-user browser + stock MCP release gate on throwaway instances.

    python -m scripts.commonplace_release --output /tmp/commonplace-release-report

Install scripts/requirements-release.txt and Playwright Chromium first. Never
point this journey at an existing service: it creates its own empty instances.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import secrets
import subprocess
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from commonplace.live.bridge import Bridge
from commonplace.redact import redact
from scripts.commonplace_release_support import (
    Blocked,
    Report,
    checked_json,
    require,
    throwaway_instance,
)

CHECKS = (
    "email_signup",
    "chat_list_first",
    "agent_connection",
    "mcp_startup",
    "grant_import_no_duplicates",
    "memory_save_search",
    "host_pairing",
    "live_chats_visible",
    "live_send_reply",
    "old_chat_history",
    "read_only_session",
    "missing_login_token",
    "logout_login",
    "second_user_isolation",
    "wing_scope",
    "synthetic_social_signup",
    "storage_limit",
    "voice_limit",
)
NO_SCREENSHOT_CHECKS = {
    "agent_connection",
    "mcp_startup",
    "grant_import_no_duplicates",
    "memory_save_search",
    "wing_scope",
    "storage_limit",
    "voice_limit",
}
MODEL_CHOICE = re.compile(
    r"choose a model|pick a model|geen model|kies een model|model kiezen", re.IGNORECASE
)
HOST = "release-host"
BASELINE_RULE = "Keep the release journey's exact words intact."
BASELINE_MEMORY = "Workspace decisions preferences current work: release recall canary."


def iso(age_s=0):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age_s))


class ReleaseHost:
    """The agent host behind the bridge: four chats, a subagent, and what reaches it."""

    def __init__(self):
        self.sent = []
        self.pending = [
            {
                "thread": "recent",
                "id": "r0",
                "ordinal": 1,
                "kind": "assistant",
                "text": "Earlier release note.",
                "state": "completed",
            },
            {
                "thread": "cc",
                "id": "c1",
                "ordinal": 1,
                "kind": "assistant",
                "text": "Session output",
                "state": "completed",
            },
        ]
        self.threads = [
            self.row("recent", "Release recent chat", 600),
            self.row("lead", "Release lead", 900, status="running"),
            self.row("sub", "Release subagent", 800, parent="lead"),
            self.row("old", "Release old chat", 40 * 86400),
            self.row("cc", "Release terminal", 300, source="claude-code", can_send=False),
        ]

    @staticmethod
    def row(tid, title, age_s, **extra):
        return {
            "id": tid,
            "title": title,
            "project": "release",
            "model": "claude-sonnet-5-5",
            "status": "idle",
            "can_send": True,
            "updated_at": iso(age_s),
            **extra,
        }

    def reply(self, thread, text):
        self.pending.append(
            {
                "thread": thread,
                "id": "reply-" + secrets.token_hex(3),
                "ordinal": 50,
                "kind": "assistant",
                "text": text,
                "state": "completed",
                "at": iso(),
            }
        )

    def poll(self, now):
        items, self.pending = self.pending, []
        return list(self.threads), items

    def fetch(self, native_id):
        return [
            {
                "thread": native_id,
                "id": "h1",
                "ordinal": 1,
                "kind": "assistant",
                "text": "History from long ago",
                "state": "completed",
            }
        ]

    def send(self, native_id, text):
        self.sent.append((native_id, text))


def describe(exc):
    """Name the leaf errors: the SDK reports failures inside anyio task groups."""
    parts = getattr(exc, "exceptions", None)  # ExceptionGroup, without needing Python 3.11
    if parts:
        return "; ".join(describe(part) for part in parts)
    return f"{type(exc).__name__}: {exc}"


async def api(page, path, method="GET", body=None, expected=200, timeout=15000):
    response = await page.context.request.fetch(
        page.url.split("/app", 1)[0] + path,
        method=method,
        data=json.dumps(body) if body is not None else None,
        headers={"Content-Type": "application/json"},
        timeout=timeout,
    )
    # Inspect status before JSON: missing routes can be plain HTML.
    checked_json(response.status, None, method, path, expected)
    return await response.json()


async def email_login(page, instance, email, *, signup=False):
    await page.goto(instance.origin + "/app/")
    await page.wait_for_load_state("networkidle")
    field = page.locator("form[data-email] input[name=email]")
    await field.wait_for()
    await field.fill(email)
    mail_position = len(instance.mail.messages)
    async with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/app/auth/email")
    ) as sent:
        await page.get_by_role("button", name="Stuur me een inloglink", exact=True).click()
    response = await sent.value
    checked_json(response.status, None, "POST", "/app/auth/email", 202)
    require(
        (await page.context.request.get(instance.origin + "/api/me")).status == 401,
        "Requesting an email link must not create a session before verification",
    )
    # Captured mail is immediate transport; allow a bounded asynchronous FIFO wait.
    link = await asyncio.to_thread(
        instance.mail.login_link, email, instance.origin, timeout=15, after=mail_position
    )
    async with page.expect_response(lambda r: r.url == link) as verified:
        await page.goto(link)
    require((await verified.value).status == 200, "Email link must open a read-only confirmation")
    require(
        (await page.context.request.get(instance.origin + "/api/me")).status == 401,
        "Opening an email link must not sign in before confirmation",
    )
    async with page.expect_response(
        lambda r: (
            r.request.method == "POST" and r.url.split("?", 1)[0].endswith("/app/auth/email/verify")
        )
    ) as confirmed:
        await page.get_by_role("button", name="Sign in", exact=True).click()
    require((await confirmed.value).status == 303, "Explicit email confirmation must sign in")
    await page.wait_for_url(instance.origin + "/app/**")
    me = await api(page, "/api/me")
    require(me["email"] == email, "Email link signed in the wrong person")
    # A fresh signup, rather than a privileged owner fixture, establishes authority.
    require(bool(me.get("workspace")), "Fresh signup did not create a personal workspace")
    if signup:
        require(me.get("actor") == "user:" + me["user"], "Signup did not create a person session")
    # Signed in, the app opens on the chat list with nothing in between.
    await page.get_by_role("heading", name="Chats", exact=True).wait_for()
    return me


async def social_login(page, instance, email):
    await page.goto(instance.origin + "/app/auth/github")
    await page.get_by_role("textbox", name="Email", exact=True).fill(email)
    await page.get_by_role("button", name="Continue", exact=True).click()
    await page.wait_for_url(instance.origin + "/app/**")
    me = await api(page, "/api/me")
    require(me["email"] == email, "Synthetic provider signup did not establish the new user")
    await page.get_by_role("heading", name="Chats", exact=True).wait_for()
    return me


@asynccontextmanager
async def stock_client(origin, token):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with (
        streamablehttp_client(
            origin + "/mcp",
            headers={"Authorization": "Bearer " + token},
            timeout=15,
            sse_read_timeout=15,
        ) as (
            read,
            write,
            _session_id,
        ),
        ClientSession(read, write, read_timeout_seconds=timedelta(seconds=15)) as session,
    ):
        initialized = await session.initialize()
        yield session, initialized


async def tool(session, name, arguments=None, *, error=False):
    result = await session.call_tool(name, arguments or {})
    text = "\n".join(part.text for part in result.content if part.type == "text")
    require(result.isError is error, f"MCP {name}: expected isError={error}: {text[:300]}")
    # Commonplace returns both plain text and JSON-encoded text tool content.
    try:
        value = json.loads(text)
    except ValueError:
        return text
    return value if isinstance(value, str) else json.dumps(value)


class Journey:
    def __init__(self, browser, instance, output, report):
        self.browser, self.instance, self.output, self.report = browser, instance, output, report
        self.page = None
        self.values = {}
        self.source = self.bridge = None
        self.state_dir = None
        self.dialogs = []
        self.email = "release-" + secrets.token_hex(6) + "@example.test"

    def need(self, *keys):
        if any(key not in self.values for key in keys):
            raise Blocked("Requires successful " + ", ".join(keys))
        return [self.values[key] for key in keys]

    async def screenshot(self, name):
        filename = name + ".png"
        await self.page.screenshot(
            path=str(self.output / filename),
            full_page=True,
            mask=[self.page.locator('input[name="token"], [data-agent-secret], pre.cmd')],
            timeout=10000,
        )
        return filename

    async def check(self, name, action):
        row = self.report.results[name]
        if name in {"mcp_startup", "wing_scope", "grant_import_no_duplicates"}:
            row.evidence_kind = "protocol assertions"
        try:
            detail = await asyncio.wait_for(action(), timeout=45)
            row.status, row.detail = "PASS", detail or "Verified"
        except Blocked as exc:
            row.status, row.detail = "BLOCKED", str(exc)
        except AssertionError as exc:
            row.status, row.detail = "FAIL", str(exc)
        except Exception as exc:
            # SDK/browser exceptions can contain bearer headers and login URLs.
            row.status, row.detail = "FAIL", describe(exc)
        row.detail = redact(row.detail)[0]
        if (
            self.page is not None
            and not row.screenshot
            and (name not in NO_SCREENSHOT_CHECKS or row.status != "PASS")
        ):
            try:
                row.screenshot = await self.screenshot(name)
            except Exception:
                row.status = "FAIL"
                row.detail += "; screenshot unavailable"

    async def signup(self):
        self.values["signup"] = await email_login(self.page, self.instance, self.email, signup=True)
        return "New email identity and personal workspace created through a captured email link"

    async def chat_list_first(self):
        self.need("signup")
        require(
            "#/chat/" not in self.page.url and "#/instellingen" not in self.page.url,
            "A fresh sign-in must open the chat list",
        )
        await self.page.get_by_text("Nog geen computers gekoppeld").wait_for()
        text = await self.page.inner_text("body")
        require(not MODEL_CHOICE.search(text), "The first screen asks for a model")
        require(
            await self.page.locator("input[name=q]").count() == 1
            and await self.page.locator("[data-view]").count() == 3,
            "The chat list lacks its search box or filter chips",
        )
        return "Sign-in lands on the chat list with its empty state and never offers a model choice"

    async def agent_connection(self):
        self.need("signup")
        result = await api(
            self.page,
            "/api/connections",
            "POST",
            {"name": "release-agent", "client": "generic"},
            201,
        )
        token = result.get("token", "")
        require(token.startswith("cmmn_"), "Connection creation must return its one-time token")
        self.values["token"] = token
        self.values["connection"] = result["connection"]
        listed = await api(self.page, "/api/connections")
        require(token not in json.dumps(listed), "Connection listing leaked the one-time secret")
        named = [row["name"] for row in listed["connections"]]
        require("release-agent" in named, "Connection listing omitted the created agent name")
        return "Ordinary person session created a named agent token; listing hides the secret"

    async def mcp_startup(self):
        (token,) = self.need("token")
        await api(
            self.page,
            "/api/rules",
            "POST",
            {"agent": "*", "text": BASELINE_RULE, "kind": "instruction"},
            201,
        )
        # The first memory write starts the worker and loads its local embedding model.
        await api(
            self.page,
            "/api/memory",
            "POST",
            {"text": BASELINE_MEMORY, "theme": "inbox"},
            201,
            timeout=40000,
        )
        async with stock_client(self.instance.origin, token) as (session, initialized):
            require(
                BASELINE_RULE in (initialized.instructions or ""),
                "Initialize omitted effective rules",
            )
            startup = await tool(session, "session_start", {"query": "release recall canary"})
            require(BASELINE_RULE in startup, "Startup read omitted effective rules")
            require(BASELINE_MEMORY in startup, "Startup read omitted exact saved memory")
            await tool(session, "rules_get", {"effective": True})
        self.values["startup"] = True
        return "Stock MCP SDK initialize returns rules; prescribed startup read fetches rules and exact memory"

    async def grant_import_no_duplicates(self):
        import httpx

        self.need("signup")
        connection = await api(
            self.page,
            "/api/connections",
            "POST",
            {"name": "release-import", "client": "generic", "import": True},
            201,
        )
        token = connection.get("token", "")
        require(token.startswith("cmmn_"), "Import connection omitted its one-time token")
        identity = "release-import-" + secrets.token_hex(12)
        words = "  café 🦉 " + identity + "\r\nKeep  every word.\t"
        archive = (
            json.dumps(
                {
                    "type": "user",
                    "timestamp": "2026-01-01T12:00:00Z",
                    "message": {"role": "user", "content": words},
                },
                ensure_ascii=False,
            )
            + "\r\n"
        )
        body = {
            "source": "claude-code",
            "threads": [{"thread_id": identity, "format": "claude-code", "transcript": archive}],
        }
        # Independent client: bearer requests must never inherit the person's cookies.
        async with httpx.AsyncClient(trust_env=False, timeout=15) as bearer:
            before = None
            for attempt in range(2):
                response = await bearer.post(
                    self.instance.origin + "/api/import",
                    json=body,
                    headers={"Authorization": "Bearer " + token},
                )
                checked_json(response.status_code, None, "POST", "/api/import")
                require(
                    response.json()
                    == {
                        "source": "claude-code",
                        "status": "completed",
                        "processed": 1,
                        "total": 1,
                        "accepted": 1,
                        "errors": 0,
                        "facts": 0,
                        "results": [
                            {
                                "index": 0,
                                "thread_id": identity,
                                "status": "accepted",
                                "messages": 1,
                                "source_bytes": len(archive.encode("utf-8")),
                            }
                        ],
                    },
                    "First import and exact own retry must return the documented accepted response",
                )
                listing = await api(self.page, "/api/imports")
                rows = listing["imports"]
                require(
                    listing["next"] is None and len(rows) == 1,
                    "Import or exact retry created an unexpected thread",
                )
                row = rows[0]
                require(
                    row["thread_id"] == identity
                    and row["source"] == "claude-code"
                    and row["stored_messages"] == 1,
                    "Owner import metadata differs",
                )
                messages = await api(
                    self.page,
                    "/api/threads/"
                    + quote(row["stored_thread_id"], safe="")
                    + "/messages?start=0&end=199",
                )
                require(
                    len(messages) == 2
                    and messages[0]["raw"].encode("utf-8") == archive.encode("utf-8")
                    and messages[1]["text"] == words,
                    "Owner read-back changed the archive bytes or readable words",
                )
                snapshot = (row["stored_thread_id"], row["stored_messages"], messages)
                if attempt:
                    require(snapshot == before, "Exact retry changed stored identity or read-back")
                before = snapshot
            denied = await bearer.get(
                self.instance.origin + "/api/imports", headers={"Authorization": "Bearer " + token}
            )
            checked_json(denied.status_code, None, "GET", "/api/imports", 404)
            require(
                denied.json() == {"error": "not found"}, "Bearer listing exposed import metadata"
            )
        return (
            "First import and immediate exact retry: HTTP 200, completed, accepted=1, "
            "errors=0; one unchanged owner-listed thread, exact UTF-8 archive and words; "
            "bearer listing HTTP 404"
        )

    async def memory_save_search(self):
        (token,) = self.need("token")
        text = "Release memory: café, two  spaces, and\na second line — exact words."
        async with stock_client(self.instance.origin, token) as (session, _initialized):
            await tool(session, "rules_get", {"effective": True})
            await tool(session, "memory_save", {"text": text})
            found = await tool(session, "memory_search", {"query": "café release memory"})
            require(
                json.dumps(text, ensure_ascii=False) in found,
                "Memory search did not preserve exact words",
            )
        matches = (await api(self.page, "/api/memory/search?q=release%20memory"))["results"]
        memory = next((row for row in matches if row["text"] == text), None)
        require(memory is not None, "Person cannot retrieve the agent's saved memory")
        self.values["memory"] = memory
        return (
            "The agent saves and searches exact Unicode and whitespace through MCP; the "
            "signed-in search route returns the same words"
        )

    async def host_pairing(self):
        import httpx

        self.need("signup")
        page = self.page
        await page.goto(self.instance.origin + "/app/#/instellingen")
        await page.locator("form[data-addhost] input[name=host]").fill(HOST)
        async with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/api/live/hosts")
        ) as paired:
            await page.get_by_role("button", name="Koppel", exact=True).click()
        checked_json((await paired.value).status, None, "POST", "/api/live/hosts", 201)
        command = await page.locator("pre.cmd").inner_text()
        found = re.search(r"https?://[^\s']+/api/live/install\?code=[^\s']+", command)
        require(found is not None, "The install command has no /api/live/install?code= URL")
        # The install URL is public and works once; the code is the only credential.
        async with httpx.AsyncClient(trust_env=False, timeout=15) as anonymous:
            script = await anonymous.get(found.group(0))
            checked_json(script.status_code, None, "GET", "/api/live/install")
            token = re.search(r"COMMONPLACE_LIVE_TOKEN='([^']+)'", script.text)
            require(token is not None, "The install script has no bridge token")
            spent = await anonymous.get(found.group(0))
        require(spent.status_code != 200, "An install code worked twice")
        self.source = ReleaseHost()
        self.bridge = Bridge(
            self.instance.origin,
            token.group(1),
            HOST,
            HOST,
            t3=self.source,
            state_dir=self.state_dir,
        )
        await asyncio.to_thread(self.bridge.tick)
        await page.reload()
        entry = page.locator(".hosts li", has_text=HOST)
        await entry.wait_for()
        await entry.get_by_text("Online", exact=True).wait_for()
        self.values["host_bridge"] = True
        return "Settings produced a one-time install command; its bridge published and shows online"

    async def open_list(self):
        await self.page.goto(self.instance.origin + "/app/#/")
        await self.page.reload()
        await self.page.get_by_role("heading", name="Chats", exact=True).wait_for()

    def row(self, title):
        return self.page.locator("a.row", has_text=title).first

    async def live_chats_visible(self):
        self.need("host_bridge")
        await self.open_list()
        titles = ("Release recent chat", "Release lead", "Release old chat", "Release terminal")
        for title in titles:
            await self.row(title).wait_for()
        await self.page.locator('[data-view="orchestrators"]').click()
        await self.row("Release lead").wait_for()
        await self.page.locator('[data-view="all"]').click()
        search = self.page.locator("input[name=q]")
        await search.fill("old chat")
        await self.row("Release old chat").wait_for()
        # Search replaces the list: the chats that do not match go away.
        await self.row("Release recent chat").wait_for(state="detached")
        await search.fill("")
        await self.row("Release recent chat").wait_for()
        require(
            not MODEL_CHOICE.search(await self.page.inner_text("body")),
            "The chat list asks for a model",
        )
        return "All four chats are listed; the orchestrator filter shows the lead; search finds the old chat"

    async def live_send_reply(self):
        self.need("host_bridge")
        page = self.page
        await self.row("Release recent chat").click()
        text = "Release question: café, exact words."
        await page.locator("textarea[name=text]").fill(text)
        await page.locator(".composer button").click()
        await page.locator(".msg.pending", has_text="In de wachtrij").wait_for()
        delivered = await asyncio.to_thread(self.bridge.deliver_once, 0)
        require(delivered == 1, "The bridge was offered no message")
        require(self.source.sent == [("recent", text)], "The host did not receive the exact words")
        self.source.reply("recent", "Release reply: all done.")
        await asyncio.to_thread(self.bridge.tick)
        await page.locator(".msg.agent", has_text="Release reply: all done.").wait_for()
        await page.locator(".msg.pending", has_text="Afgeleverd").wait_for()
        return (
            "A message typed in the browser reached the host once; its reply and 'Afgeleverd' show"
        )

    async def old_chat_history(self):
        self.need("host_bridge")
        page = self.page
        await self.open_list()
        await self.row("Release old chat").click()
        await page.get_by_text("Geschiedenis ophalen").wait_for()
        require(await asyncio.to_thread(self.bridge.deliver_once, 0) == 1, "No history request")
        await asyncio.to_thread(self.bridge.tick)
        await page.locator(".msg.agent", has_text="History from long ago").wait_for()
        text = "Is this still relevant?"
        await page.locator("textarea[name=text]").fill(text)
        await page.locator(".composer button").click()
        await page.locator(".msg.pending", has_text="In de wachtrij").wait_for()
        require(
            any("40 dagen stil" in message for message in self.dialogs),
            "A chat silent for 40 days must ask before sending",
        )
        require(await asyncio.to_thread(self.bridge.deliver_once, 0) == 1, "Message not offered")
        await page.locator(".msg.pending", has_text="Afgeleverd").wait_for()
        require(("old", text) in self.source.sent, "The host did not receive the old-chat message")
        return "Opening the old chat fetched its history; sending asked once, then delivered"

    async def read_only_session(self):
        self.need("host_bridge")
        page = self.page
        await page.goto(self.instance.origin + "/app/#/chat/" + quote(HOST + "/cc", safe=""))
        await page.locator(".msg.agent", has_text="Session output").wait_for()
        require(await page.locator("textarea").count() == 0, "A read-only session has a composer")
        require(
            await page.get_by_text("Verder in T3").count() == 1,
            "A read-only session lacks the way on to T3",
        )
        return "The claude-code session shows its messages, no composer, and 'Verder in T3'"

    async def missing_login_token(self):
        async with await self.browser.new_context() as context:
            page = await context.new_page()
            response = await page.goto(self.instance.origin + "/app/login")
            require(response.status == 200, "GET /app/login without t must end on the sign-in page")
            await page.locator("main.signin form[data-email]").wait_for()
            require(
                (await context.request.get(self.instance.origin + "/api/me")).status == 401,
                "Missing t created a session",
            )
            name = "missing_login_token.png"
            await page.screenshot(path=str(self.output / name), full_page=True)
            self.report.results["missing_login_token"].screenshot = name
        return "No-token login opens the sign-in form and stays anonymous"

    async def logout_login(self):
        (original,) = self.need("signup")
        await self.page.goto(self.instance.origin + "/app/#/instellingen")
        async with self.page.expect_response(lambda r: r.url.endswith("/app/logout")):
            await self.page.locator("[data-logout]").click()
        require(
            (await self.page.context.request.get(self.instance.origin + "/api/me")).status == 401,
            "Logout left the person authenticated",
        )
        again = await email_login(self.page, self.instance, self.email)
        require(
            (again["user"], again["workspace"]) == (original["user"], original["workspace"]),
            "Login did not return to the same workspace",
        )
        chats = await api(self.page, "/api/live/chats")
        require(
            HOST in {h["host"] for h in chats["hosts"]} and chats["total"] >= 4,
            "The paired computer and its chats did not survive logout and login",
        )
        return (
            "Logout invalidates session; new email link restores the same identity, host and chats"
        )

    async def second_user_isolation(self):
        original, memory, _bridge = self.need("signup", "memory", "host_bridge")
        async with await self.browser.new_context() as context:
            other = await context.new_page()
            identity = await email_login(other, self.instance, "second-" + self.email, signup=True)
            require(
                identity["workspace"] != original["workspace"],
                "Second user shares the first workspace",
            )
            await other.get_by_text("Nog geen computers gekoppeld").wait_for()
            require(
                await other.locator("a.row").count() == 0, "Second user sees the first user's chats"
            )
            chats = await api(other, "/api/live/chats")
            require(
                chats["threads"] == [] and chats["attention"] == [] and chats["hosts"] == [],
                "Second user's live list is not empty",
            )
            require(
                (await api(other, "/api/memory/search?q=caf%C3%A9%20release%20memory"))["results"]
                == [],
                "Second user sees the first user's memories",
            )
            require(
                BASELINE_RULE not in json.dumps(await api(other, "/api/rules")),
                "Second user sees the first user's rule",
            )
            for path in (
                "/api/live/thread?id=" + quote(HOST + "/recent", safe=""),
                f"/api/memory/{quote(memory['id'], safe='')}",
            ):
                response = await context.request.get(self.instance.origin + path)
                require(
                    response.status == 404,
                    f"Second user direct access must hide {path.split('?')[0].split('/')[2]} object",
                )
            second_token = (
                await api(other, "/api/connections", "POST", {"name": "second-agent"}, 201)
            )["token"]
            async with stock_client(self.instance.origin, second_token) as (session, initialized):
                require(
                    BASELINE_RULE not in (initialized.instructions or ""),
                    "MCP initialize crossed user boundary",
                )
                require(
                    "café"
                    not in await tool(session, "memory_search", {"query": "café release memory"}),
                    "MCP search crossed user boundary",
                )
                await tool(session, "memory_get", {"id": memory["id"]}, error=True)
            name = "second_user_isolation.png"
            await other.screenshot(path=str(self.output / name), full_page=True)
            self.report.results["second_user_isolation"].screenshot = name
        return "Independent email user sees no chats or host, and cannot search or read first-user data"

    async def wing_scope(self):
        self.need("signup")
        memories = {}
        for theme in ("inbox", "outside"):
            memories[theme] = await api(
                self.page,
                "/api/memory",
                "POST",
                {"theme": theme, "text": f"Wing release canary {theme}"},
                201,
            )
        result = await api(
            self.page,
            "/api/connections",
            "POST",
            {"name": "wing-agent", "read_wings": ["inbox"]},
            201,
        )
        async with stock_client(self.instance.origin, result["token"]) as (session, initialized):
            require(
                "canary outside" not in (initialized.instructions or ""),
                "Startup crossed wing boundary",
            )
            found = await tool(session, "memory_search", {"query": "Wing release canary"})
            require(
                "canary inbox" in found and "canary outside" not in found,
                "Wing search did not include only allowed content",
            )
            require(
                "canary inbox"
                in await tool(session, "memory_get", {"id": memories["inbox"]["id"]}),
                "Allowed direct memory read failed",
            )
            await tool(session, "memory_get", {"id": memories["outside"]["id"]}, error=True)
            await tool(
                session,
                "memory_search",
                {"query": "Wing release canary", "theme": "outside"},
                error=True,
            )
        return "Owner-selected read_wings restricts stock MCP initialize, search and explicit wing access"

    async def synthetic_social_signup(self):
        async with await self.browser.new_context() as context:
            page = await context.new_page()
            await social_login(page, self.instance, "social-" + self.email)
            name = "synthetic_social_signup.png"
            await page.screenshot(path=str(self.output / name), full_page=True)
            self.report.results["synthetic_social_signup"].screenshot = name
        return "New synthetic GitHub identity signed up through normal start/callback routes; real provider NOT TESTED"

    async def core(self):
        with tempfile.TemporaryDirectory(prefix="release-bridge-") as state_dir:
            self.state_dir = state_dir
            async with await self.browser.new_context(
                viewport={"width": 390, "height": 844}, is_mobile=True
            ) as context:
                self.page = await context.new_page()
                self.page.set_default_timeout(10000)

                def answer(dialog):
                    self.dialogs.append(dialog.message)
                    asyncio.ensure_future(dialog.accept())

                self.page.on("dialog", answer)
                for name in CHECKS[:-2]:
                    await self.check(
                        name, getattr(self, name if name != "email_signup" else "signup")
                    )


async def quota_journey(browser, output, report, name):
    # Separate empty instances prevent a storage denial from masking voice usage.
    limits = {"storage_limit": 0} if name == "storage_limit" else {"voice_limit": 1}
    with throwaway_instance(**limits) as instance:
        journey = Journey(browser, instance, output, report)
        async with await browser.new_context() as context:
            journey.page = await context.new_page()
            journey.page.set_default_timeout(10000)

            async def check():
                await social_login(journey.page, instance, name + "@example.test")
                plan = await api(journey.page, "/api/plan")
                require(
                    plan["enabled"] and plan["plan"] == "free", "New signup lacks the free plan"
                )
                if name == "storage_limit":
                    require(plan["storage"]["limit"] == 0, "Storage fixture budget was not applied")
                    response = await context.request.post(
                        instance.origin + "/api/memory", data={"text": "Quota canary"}
                    )
                    require(response.status == 507, "Exhausted storage must return HTTP 507")
                    payload = await response.json()
                    require(
                        payload.get("limit") == "storage"
                        and "storage is full" in payload.get("error", ""),
                        "Storage limit needs an actionable message",
                    )
                else:
                    require(
                        plan["transcription"]["limit"] == 1, "Voice fixture budget was not applied"
                    )
                    await api(journey.page, "/api/voice", "PATCH", {"enabled": True})
                    endpoint = instance.origin + "/api/voice/transcribe?lang=en"
                    kwargs = {
                        "data": b"\0\0" * 16000,
                        "headers": {"Content-Type": "application/octet-stream"},
                    }
                    require(
                        (await context.request.post(endpoint, **kwargs)).status == 200,
                        "First in-budget voice request failed",
                    )
                    response = await context.request.post(endpoint, **kwargs)
                    require(
                        response.status in (402, 429),
                        "Exhausted voice budget must reject the second one-second clip",
                    )
                    payload = await response.json()
                    require(
                        "voice transcription" in payload.get("error", "")
                        and "UTC" in payload["error"],
                        "Voice cap needs a clear reset message",
                    )
                    require(
                        (await api(journey.page, "/api/plan"))["transcription"]["used_today"] == 1,
                        "Rejected voice clip changed usage",
                    )
                return payload["error"]

            await journey.check(name, check)


async def run(output, report):
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            with throwaway_instance() as instance:
                await Journey(browser, instance, output, report).core()
            for name in CHECKS[-2:]:
                await quota_journey(browser, output, report, name)
        finally:
            await browser.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="Private report/screenshot directory"
    )
    parser.add_argument("--timeout", type=int, default=300, help="Overall deadline in seconds")
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    report = Report(CHECKS, revision=revision)
    try:
        asyncio.run(asyncio.wait_for(run(args.output, report), timeout=args.timeout))
    except Exception as exc:
        # Report remains incomplete/non-passing, including missing dependencies.
        report.runner_error = f"Runner did not complete: {type(exc).__name__}"
    finally:
        (args.output / "report.json").write_text(json.dumps(report.payload(), indent=2) + "\n")
        (args.output / "report.md").write_text(report.markdown())
    print(f"{'PASS' if report.passed else 'FAIL'}: {args.output / 'report.md'}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
