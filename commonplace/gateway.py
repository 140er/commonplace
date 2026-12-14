"""The gateway: the only way into a workspace's palace.

``POST /mcp`` authenticates the bearer, resolves its connection and policy,
and then, for every JSON-RPC request:

* ``tools/list`` returns only the tools the policy lets this token call;
* ``tools/call`` refuses a hidden tool exactly as an unknown one, checks the
  call's wings against the policy, pins or forces wing arguments where the
  rule says so, and forwards to the workspace's worker with the worker's own
  token and the verified identity, which the worker stamps on every write;
* results that could carry another wing's drawers are checked once more on
  the way out, and anything outside the token's wings is dropped.

Every write and every refusal goes to the audit log (ids only, never text).
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import http.client
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import monotonic, sleep
from typing import Callable, Optional
from urllib.parse import unquote, urlparse

from mempalace import provenance, storage_guard
from mempalace.config import normalize_wing_name
from mempalace.deadline import BUSY_INDEXING
from mempalace.knowledge_graph import strictest
from mempalace.tool_capabilities import classify_tool

from . import (
    backfill_allowance,
    db_busy,
    events,
    extensions,
    foreground_load,
    plans,
    privacy,
    ratelimit,
    sessions,
    tool_policy,
    urls,
)
from .auth import PersonalTokenAuthenticator, bearer_from_header
from .bounded_map import BoundedMap
from .control_db import ControlDB, ControlError, Principal
from .http_util import log_failure
from .policy import (
    FEED_SCOPES,
    PIPELINE_SCOPE,
    PR_REVIEW_SCOPE,
    TOOL_RULES,
    Policy,
    canonical_wing,
    is_private_wing,
)
from .vector_diagnostics import public_vector_diagnostics, sees_raw_vector_reason
from .workers import (
    DEFAULT_REQUEST_WAIT_S,
    SupervisorClosed,
    Worker,
    WorkersPaused,
    WorkersStarting,
    WorkerSupervisor,
    current_wait,
    memory_wait,
)

logger = logging.getLogger("commonplace.gateway")

MAX_REQUEST_BYTES = 8 * 1024 * 1024
# A whole agent transcript (context handoff); the handoff API checks it again.
HANDOFF_REQUEST_BYTES = 64 * 1024 * 1024
WORKER_TIMEOUT_S = 660.0
# A worker call needs at least this long on its caller's deadline to be sent at all.
MIN_WORKER_WINDOW_S = 0.25
# Seconds of a person's request left; the worker bounds its palace-lock wait by it.
LOCK_WAIT_HEADER = "X-Mempalace-Lock-Wait"
STARTUP_TIMEOUT_S = 0.08
MAX_FANOUT_WINGS = 64
# The public worker schema caps each ranked prefix at 100 hits. Doubling
# from a minimum limit of one takes at most eight searches per request.
MAX_SEARCH_CANDIDATES = 100
_FORWARDED_METHODS = ("initialize", "ping")
_DROP = object()
# A feeder token's one scope maps to the routes it may call and the refusal it gets elsewhere.
_FEED_ROUTES = {
    PIPELINE_SCOPE: (
        {("POST", "/api/pipeline/events")},
        "this connection can only record pipeline events",
    ),
    PR_REVIEW_SCOPE: (
        {("POST", "/api/pr-review/comments"), ("GET", "/api/pr-review/watch")},
        "this connection can only post review comments and read the watch list",
    ),
}


def _public_worker_response(response, raw_reason=False):
    """Strip global vector reasons from tool payloads and protocol error data.

    ``raw_reason`` (workspace owners) keeps the reason behind a true disabled flag.

    Only diagnostic envelopes are inspected; stored drawer/fact text stays verbatim.
    This boundary also covers internal tool calls and search fan-out.
    """
    if not isinstance(response, dict):
        return response
    out = response
    error = response.get("error")
    if isinstance(error, dict):
        data = error.get("data")
        cleaned = public_vector_diagnostics(data, raw_reason)
        if cleaned is not data:
            out = {**out, "error": {**error, "data": cleaned}}
    result = response.get("result")
    if isinstance(result, dict) and isinstance(result.get("content"), list):
        content = []
        changed = False
        for block in result["content"]:
            replacement = block
            if isinstance(block, dict) and block.get("type") == "text":
                try:
                    payload = json.loads(block["text"])
                except (KeyError, TypeError, ValueError):
                    pass
                else:
                    cleaned = public_vector_diagnostics(payload, raw_reason)
                    if cleaned is not payload:
                        replacement = {
                            **block,
                            "text": json.dumps(cleaned, indent=2, ensure_ascii=False),
                        }
                        changed = True
            content.append(replacement)
        if changed:
            out = {**out, "result": {**result, "content": content}}
    return out


def _with_search_facts(result, facts):
    from mempalace.fact_render import format_facts

    if result.get("error"):
        return result
    if not facts and not any(key in result for key in ("facts", "results", "cli_output")):
        return result
    out = {k: v for k, v in result.items() if k != "facts"}
    if facts or "cli_output" not in out:
        out = {"facts": facts, **out}
    if isinstance(out.get("cli_output"), str):
        out["cli_output"] = format_facts(facts) + out["cli_output"]
    return out


def _scoped_cli_search_error(args):
    """Retain the CLI argument contract when acquiring structured drawer hits."""
    from mempalace.query_sanitizer import sanitize_query

    if args.get("include_media") or args.get("query_task", "search") != "search":
        return "cli_compatible cannot be combined with media/code task search"
    if args.get("source_file") is not None:
        return "cli-compatible search does not support source_file"
    unsupported = [
        key for key in ("min_similarity", "max_distance", "context") if args.get(key) is not None
    ]
    if unsupported:
        return "cli-compatible search does not support " + ", ".join(unsupported)
    query = args.get("query")
    if isinstance(query, str):
        sanitized = sanitize_query(query)
        if sanitized["clean_query"] != query or sanitized["was_sanitized"]:
            return "cli-compatible search requires an unchanged query"
    return None


def _render_scoped_cli_search(result, args):
    """Render only structured hits and facts that passed the final drawer gate."""
    from mempalace.searcher import render_cli_search

    out = {
        "query": result.get("query", args.get("query", "")),
        "cli_output": render_cli_search(
            result.get("query", args.get("query", "")),
            result.get("results", []),
            wing=args.get("wing"),
            room=args.get("room"),
            since=args.get("since"),
            before=args.get("before"),
            metric=result.get("distance_metric", "cosine"),
            facts=result.get("facts", []),
            vector_disabled=bool(result.get("vector_disabled")),
            flat=True,
        ),
        "results": [],
    }
    if "wings_searched" in result:
        out["wings_searched"] = result["wings_searched"]
    if result.get("facts"):
        out["facts"] = result["facts"]
    return out


def _rpc_error(req_id, code: int, message: str, data: Optional[dict] = None) -> dict:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": error}


# JSON-RPC server-error range: a busy database is retryable, unlike -32603.
BUSY_RPC_CODE = -32001
STORAGE_FULL_RPC_CODE = storage_guard.RPC_CODE


def _storage_full_data(retry_after_s: int) -> dict:
    return {
        "error_class": storage_guard.ERROR_CLASS,
        "reason": "storage_full",
        "retryable": True,
        "retry_after_s": retry_after_s,
    }


_LABEL = re.compile(r"[A-Za-z0-9_.\-/]{1,64}")


def _call_label(request) -> str:
    """The tool (or method) name for a log line; never arguments or other user content."""
    params = request.get("params") if isinstance(request, dict) else None
    method = request.get("method") if isinstance(request, dict) else None
    name = params.get("name") if isinstance(params, dict) and method == "tools/call" else method
    return f"call={name}" if isinstance(name, str) and _LABEL.fullmatch(name) else "call=?"


def _kg_argument_error(req_id, name, args):
    if name in (
        "mempalace_kg_query",
        "mempalace_kg_timeline",
        "mempalace_kg_stats",
        "mempalace_kg_list_wings",
    ):
        from mempalace import mcp_server as mcp

        properties = mcp.TOOLS[name]["input_schema"]["properties"]
        unknown = [key for key in args if key not in properties and key != "wait_for_previous"]
        if unknown:
            quoted = ", ".join(f"'{key}'" for key in unknown)
            word = "parameter" if len(unknown) == 1 else "parameters"
            return _rpc_error(req_id, -32602, f"Unknown {word} {quoted} for tool {name}")
    return None


def _tool_response(req_id, result: dict, *, is_error: bool = False) -> dict:
    body = {"content": [{"type": "text", "text": json.dumps(result, indent=2, ensure_ascii=False)}]}
    if is_error:
        body["isError"] = True
    return {"jsonrpc": "2.0", "id": req_id, "result": body}


def _tool_result(response: dict):
    """The parsed JSON result inside a tools/call response, or ``None``."""
    try:
        text = response["result"]["content"][0]["text"]
        return json.loads(text)
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _replace_result(response: dict, result) -> dict:
    out = copy.copy(response)
    body = dict(out["result"])
    body["content"] = [{"type": "text", "text": json.dumps(result, indent=2, ensure_ascii=False)}]
    out["result"] = body
    return out


class Denied(Exception):
    """A call the policy refuses; the message goes back to the client."""


class Hidden(Exception):
    """A call on something the token can't see; answered as if it didn't exist."""

    def __init__(self, result: dict):
        super().__init__(result.get("error", ""))
        self.result = result


# Write-side room checks share one reader per gateway call.
_WRITE_ACCESS = contextvars.ContextVar("commonplace_write_access", default=None)
_CLAIM_SESSION = contextvars.ContextVar("commonplace_claim_session", default="")
# Same bound as drawer batches.
CHECKPOINT_MAX_ITEMS = 500


# How often a page that is about to search may ask for the memory worker to start.
_WARM_MEMORY_EVERY_S = 30.0
# Once the warm-up table holds this many workspaces, entries older than the interval are
# dropped (they no longer throttle anything), so it only holds what the last interval asked.
_WARM_TABLE_PRUNE_AT = 256
# Workspaces whose last tools list the mediator keeps for a backup pause.
TOOLS_CACHE_MAX_WORKSPACES = 128


class WorkerUnavailable(Exception):
    pass


class WorkerStarting(WorkerUnavailable):
    """The workspace's worker is still starting and the request's wait budget ran out."""

    def __init__(self, retry_after_s: int = 5):
        super().__init__("memory is starting")
        self.retry_after_s = retry_after_s


def _busy_answer(response) -> bool:
    error = response.get("error") if isinstance(response, dict) else None
    return isinstance(error, dict) and error.get("code") == BUSY_RPC_CODE


def _retry_after(error, default: int = storage_guard.RETRY_AFTER_S) -> int:
    data = error.get("data") if isinstance(error, dict) else None
    wait = data.get("retry_after_s") if isinstance(data, dict) else None
    return wait if isinstance(wait, int) and 0 < wait <= 300 else default


def _request_wait_s() -> float:
    """What one person's request may wait for a pause or a worker start, in all (seconds)."""
    try:
        value = float(os.environ.get("COMMONPLACE_MEMORY_WAIT_S", DEFAULT_REQUEST_WAIT_S))
    except (TypeError, ValueError):
        return DEFAULT_REQUEST_WAIT_S
    return min(max(value, 0.0), 60.0)


class WorkerBusy(WorkerUnavailable):
    """The worker could not take a palace call within its bound (an index write held it)."""

    def __init__(self, retry_after_s: int = 2):
        super().__init__("memory is busy indexing")
        self.retry_after_s = retry_after_s


class WorkerStorageFull(WorkerUnavailable):
    """The worker refused a write because its data disk is full; nothing was changed."""

    def __init__(self, retry_after_s: int = storage_guard.RETRY_AFTER_S):
        super().__init__("storage is full")
        self.retry_after_s = retry_after_s


class ProvenRecycling(WorkerUnavailable):
    """The authenticated generation explicitly declined dispatch."""


class WorkerPaused(WorkerUnavailable):
    """Memory is paused for an online backup; the caller may retry later."""

    def __init__(self, retry_after_s: int):
        super().__init__("memory is paused for a backup")
        self.retry_after_s = retry_after_s


def _startup_pointer(principal):
    """Keep a small canonical follow-up even when optional context is unavailable."""
    policy = principal.policy
    if policy.tool_visible("session_start"):
        followup = "Automatically call session_start for full context."
    else:
        tools = [name for name in ("rules_get", "memory_search") if policy.tool_visible(name)]
        followup = (
            "Automatically call " + " and ".join(tools) + " for full context."
            if tools
            else "This connection has no context read tools."
        )
    return "Commonplace is the single source for rules and memory. " + followup


class WorkerClient:
    """Posts JSON-RPC to a worker as the gateway, on behalf of a principal."""

    def __init__(self, supervisor: WorkerSupervisor):
        self.supervisor = supervisor

    def post(self, principal: Principal, request: dict) -> Optional[dict]:
        # Background index writes wait for people's requests and rest after each
        # write; a person's request never waits for them (foreground_load).
        if isinstance(request, dict) and request.get("method") == "internal/write_mirror_units":
            # Index work never waits for a backup pause: it is refused at once and tries again.
            return foreground_load.background_call(
                lambda: self._post_to_worker(principal, request, pause_wait_s=0.0)
            )
        budget = current_wait()
        if budget is not None and budget.busy:
            # The worker already answered busy to this request: asking again only waits again.
            raise WorkerBusy(2)
        started = monotonic()
        with foreground_load.request():
            result = self._post_to_worker(principal, request)
        took = monotonic() - started
        if took >= 1.0:
            logger.info("worker call took %.1fs: %s", took, _call_label(request))
        if budget is not None and _busy_answer(result):
            budget.busy = True
        return result

    def _post_to_worker(
        self, principal: Principal, request: dict, pause_wait_s: Optional[float] = None
    ) -> Optional[dict]:
        # One in-flight slot covers the worker start and the whole call, so
        # an online backup's pause drains it and never cuts it.
        from .rules.checks import remaining

        if remaining(WORKER_TIMEOUT_S) < MIN_WORKER_WINDOW_S:
            # A caller on a short deadline (the startup context has 80 ms) gives up before the
            # worker could answer, and the worker would run the call to the end regardless.
            raise TimeoutError("not enough time left to ask the worker")
        slot = getattr(self.supervisor, "call", None)
        try:
            if slot is None:
                held = contextlib.nullcontext()
            else:
                held = slot() if pause_wait_s is None else slot(wait_s=pause_wait_s)
            with held:
                try:
                    worker = self.supervisor.get(principal.workspace_id)
                except (WorkersPaused, WorkersStarting, SupervisorClosed):
                    raise
                except Exception as exc:
                    log_failure(logger, "worker start failed", exc)
                    raise WorkerUnavailable() from exc
                for attempt in range(2):
                    pin = getattr(self.supervisor, "pin", None)
                    try:
                        with pin(worker) if pin is not None else contextlib.nullcontext():
                            result = _public_worker_response(
                                self._post(worker, principal, request),
                                sees_raw_vector_reason(principal),
                            )
                    except ProvenRecycling:
                        self.supervisor.retire(worker)
                        if attempt:
                            raise WorkerUnavailable() from None
                        try:
                            worker = self.supervisor.replace(worker, timeout_s=30)
                        except (WorkersPaused, WorkersStarting, SupervisorClosed):
                            raise
                        except Exception as exc:
                            raise WorkerUnavailable() from exc
                    else:
                        if worker.retiring:
                            self.supervisor.retire(worker)
                        return result
        except WorkersPaused as exc:
            raise WorkerPaused(exc.retry_after_s) from None
        except WorkersStarting as exc:
            raise WorkerStarting(exc.retry_after_s) from None
        except SupervisorClosed as exc:
            raise WorkerUnavailable() from exc

    def _post(self, worker: Worker, principal: Principal, request: dict) -> Optional[dict]:
        from .rules.checks import remaining

        body = json.dumps(request).encode("utf-8")
        conn = None
        resp = None
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {worker.token}",
            "Host": worker.host_header,
            provenance.IDENTITY_HEADER: provenance.encode_identity(
                provenance.request_identity(principal.identity())
            ),
        }
        budget = current_wait()
        if budget is not None:
            # What this request has left: the worker waits for its palace lock no longer.
            headers[LOCK_WAIT_HEADER] = f"{max(0.0, budget.ends - monotonic()):.2f}"
        try:
            conn = http.client.HTTPConnection(
                worker.host, worker.port, timeout=remaining(WORKER_TIMEOUT_S)
            )
            conn.request("POST", "/mcp", body, headers=headers)
            # Header and body reads share the caller's deadline with connect/send.
            # Keep the socket: getresponse may detach it for Connection: close.
            sock = conn.sock
            if sock is not None:
                sock.settimeout(remaining(WORKER_TIMEOUT_S))
            resp = conn.getresponse()
            chunks = []
            while not resp.isclosed():
                if sock is not None:
                    sock.settimeout(remaining(WORKER_TIMEOUT_S))
                chunk = resp.read1(64 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
            raw = b"".join(chunks)
        except (OSError, http.client.HTTPException) as exc:
            raise WorkerUnavailable() from exc
        finally:
            if resp is not None:
                resp.close()
            if conn is not None:
                conn.close()
        if resp.status == 202:
            return None
        from mempalace.worker_lifecycle import (
            ADMITTED_HEADER,
            GENERATION_HEADER,
            STATE_HEADER,
            proven_refusal,
        )

        getheader = getattr(resp, "getheader", lambda *args: None)
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, UnicodeError) as exc:
            raise WorkerUnavailable() from exc
        if (
            worker.token
            and isinstance(payload, dict)
            and payload.get("jsonrpc") == "2.0"
            and "id" in payload
            and payload.get("id") in (None, request.get("id"))
            and proven_refusal(resp.status, getheader, payload, worker.generation) == "recycling"
        ):
            raise ProvenRecycling()
        if getheader(GENERATION_HEADER) == worker.generation:
            try:
                admitted = int(getheader(ADMITTED_HEADER))
                if 0 <= admitted < 2**63:
                    worker.admitted = admitted
            except (TypeError, ValueError):
                pass
            if resp.status == 200 and getheader(STATE_HEADER) == "DRAINING":
                worker.retiring = True
            if resp.status == 200 and isinstance(payload, dict) and "error" not in payload:
                if request.get("method") in {
                    "tools/call",
                    "internal/write_mirror_units",
                    "internal/read_associations",
                }:
                    worker.completed = (worker.completed or 0) + 1
        if resp.status != 200:
            logger.error("worker answered HTTP %s for %s", resp.status, principal.workspace_id)
            raise WorkerUnavailable()
        return payload

    def call_tool(self, principal: Principal, name: str, arguments: dict):
        """Run one tool internally and return its parsed result."""
        arguments = dict(arguments)
        params = {"name": name, "arguments": arguments}
        method = "tools/call"
        if name in {"write_mirror_units", "read_associations"}:
            method, params = "internal/" + name, arguments
        response = self.post(
            principal,
            {
                "jsonrpc": "2.0",
                "id": "commonplace-internal",
                "method": method,
                "params": params,
            },
        )
        error = response.get("error") if isinstance(response, dict) else None
        if (
            name == "write_mirror_units"
            and isinstance(error, dict)
            and error.get("code") not in (BUSY_RPC_CODE, STORAGE_FULL_RPC_CODE)
        ):
            # Why the index job made no progress: the worker's own refusal (a preflight
            # gate such as a diverged index or a read-only palace), never user content.
            logger.warning(
                "worker refused an index write: code=%s message=%.160s",
                error.get("code"),
                str(error.get("message")),
            )
        if isinstance(error, dict) and error.get("code") == BUSY_RPC_CODE:
            data = error.get("data")
            wait = data.get("retry_after_s") if isinstance(data, dict) else None
            raise WorkerBusy(wait if isinstance(wait, int) and 0 < wait <= 60 else 2)
        if isinstance(error, dict) and error.get("code") == STORAGE_FULL_RPC_CODE:
            raise WorkerStorageFull(_retry_after(error))
        if not isinstance(response, dict) or "error" in response:
            raise WorkerUnavailable()
        return _tool_result(response)


def _observe_console(mediator, principal, request, response, started):
    try:
        from commonplace.console import recorder

        recorder.observe(mediator, principal, request, response, started)
    except Exception as exc:
        log_failure(logger, "console recorder failed", exc)


class Mediator:
    """Applies a principal's policy to one JSON-RPC request."""

    gateway = None  # Direct worker helpers may be constructed without __init__.

    def __init__(self, db: ControlDB, workers: WorkerClient):
        self.db = db
        self.workers = workers
        # The last tools list per workspace, only for a backup pause: bounded so a long-lived
        # gateway does not keep one full list for every workspace it ever served.
        self._tools_cache = BoundedMap(TOOLS_CACHE_MAX_WORKSPACES)
        self.gateway = None  # set by Gateway; local tools get it in their context

    # ── entry point ──
    def handle(self, principal: Principal, request) -> Optional[dict]:
        # One budget for every pause and worker-start wait this request makes.
        with memory_wait(_request_wait_s()):
            return self._handle(principal, request)

    def _handle(self, principal: Principal, request) -> Optional[dict]:
        if not isinstance(request, dict):
            return _rpc_error(None, -32600, "Batch requests are not supported")
        req_id = request.get("id")
        method = request.get("method")
        if not isinstance(method, str):
            return _rpc_error(req_id, -32600, "Invalid request")
        try:
            if method in _FORWARDED_METHODS or method.startswith("notifications/"):
                response = self.workers.post(principal, request)
                if (
                    method == "initialize"
                    and isinstance(response, dict)
                    and isinstance(response.get("result"), dict)
                ):
                    response = self._initialize_context(principal, response)
                return response
            if method == "tools/list":
                return self._tools_list(principal, request)
            if method == "tools/call":
                started, response = monotonic(), None
                try:
                    response = self._tools_call(principal, request)
                    return response
                finally:
                    _observe_console(self, principal, request, response, started)
        except WorkerPaused as exc:
            return _rpc_error(
                req_id,
                -32603,
                "This workspace's memory is unavailable right now",
                {"retry_after_s": exc.retry_after_s},
            )
        except WorkerBusy as exc:
            return _rpc_error(
                req_id,
                BUSY_RPC_CODE,
                f"{BUSY_INDEXING}; try again in a moment",
                {"retryable": True, "retry_after_s": exc.retry_after_s},
            )
        except WorkerStarting as exc:
            return _rpc_error(
                req_id,
                BUSY_RPC_CODE,
                "This workspace's memory is starting; try again in a moment",
                {"retryable": True, "retry_after_s": exc.retry_after_s, "warming_up": True},
            )
        except WorkerStorageFull as exc:
            return _rpc_error(
                req_id,
                STORAGE_FULL_RPC_CODE,
                storage_guard.MESSAGE,
                _storage_full_data(exc.retry_after_s),
            )
        except WorkerUnavailable:
            return _rpc_error(req_id, -32603, "This workspace's memory is unavailable right now")
        if req_id is None:
            return None
        return _rpc_error(req_id, -32601, f"Unknown method: {method}")

    def _initialize_context(self, principal, response):
        from .rules import checks, render
        from .rules.service import instructions_for

        previous = response["result"].get("instructions", "")
        if principal.person or not isinstance(previous, str):
            return response
        budget = render.INSTRUCTIONS_BUDGET - (render.length(previous) + 2 if previous else 0)
        pointer = _startup_pointer(principal)
        if budget < render.length(pointer):
            return response
        ctx = extensions.ToolContext(principal, self.gateway)
        rules, context = "", pointer
        try:
            with checks.deadline(STARTUP_TIMEOUT_S):
                # Whole rules have priority; reserve only the mandatory pointer.
                rules = instructions_for(
                    ctx, budget=budget - render.length(pointer) - (2 if pointer else 0)
                )
                context_budget = budget - render.length(rules) - (2 if rules else 0)
                checks.remaining(STARTUP_TIMEOUT_S)
                from .session import initialize_context

                candidate = initialize_context(ctx, budget=context_budget)
                checks.remaining(STARTUP_TIMEOUT_S)
                if (
                    isinstance(candidate, str)
                    and candidate
                    and render.length(candidate) <= context_budget
                ):
                    context = candidate
        except Exception as exc:
            log_failure(logger, "startup context unavailable", exc)
        instructions = "\n\n".join(part for part in (rules, context, previous) if part)
        if instructions:
            response = copy.copy(response)
            response["result"] = dict(response["result"])
            response["result"]["instructions"] = instructions
        return response

    # ── tools/list ──
    def _tools_list(self, principal: Principal, request: dict) -> dict:
        try:
            response = self.workers.post(principal, request)
        except WorkerPaused:
            # In a backup pause: the last list this workspace's worker gave,
            # else the paused error (handle() adds the retry hint), never [].
            cached = self._tools_cache.get(principal.workspace_id)
            if cached is None:
                raise
            response = {
                "jsonrpc": "2.0",
                "id": request.get("id"),
                "result": {"tools": copy.deepcopy(cached)},
            }
        except WorkerUnavailable:
            response = {"jsonrpc": "2.0", "id": request.get("id"), "result": {"tools": []}}
        else:
            tools = (
                (response.get("result") or {}).get("tools") if isinstance(response, dict) else None
            )
            if isinstance(tools, list):
                self._tools_cache[principal.workspace_id] = copy.deepcopy(tools)
        policy = principal.policy
        try:
            tools = response["result"]["tools"]
        except (KeyError, TypeError):
            return response
        response = copy.copy(response)
        response["result"] = dict(response["result"])
        local_names = extensions.names()
        # The gateway's own tools win over a worker tool of the same name, so a
        # gated extension tool can't slip through as a worker tool.
        visible = [
            t
            for t in tools
            if t.get("name") not in local_names and policy.tool_visible(t.get("name"))
        ]
        visible = copy.deepcopy(visible)
        # Worker authorization descriptors are never part of client discovery.
        for tool in visible:
            for key in ("inputSchema", "input_schema"):
                tool.get(key, {}).get("properties", {}).pop("thread_scope", None)
        for name in sorted(local_names):
            tool = extensions.get(name)
            if policy.tool_visible(name) and tool.usable_by(principal, self.gateway):
                visible.append(tool.schema(principal, self.gateway))
        from commonplace.rules import checks, enforce

        mode = "off" if principal.person else checks.mode(self.gateway, principal)
        visible = [enforce.schema(tool, mode) for tool in visible]
        response["result"]["tools"] = visible
        return response

    def _local_call(self, principal: Principal, tool, req_id, args: dict, rule_check) -> dict:
        if not tool.usable_by(principal, self.gateway):
            self._audit(principal, tool.name, "deny", "owner only" if tool.owner_only else "off")
            return _rpc_error(req_id, -32601, f"Unknown tool: {tool.name}")
        ctx = extensions.ToolContext(
            principal=principal,
            gateway=self.gateway,
            extra={"claim_session": _CLAIM_SESSION.get()},
        )
        try:
            result = tool.handler(ctx, args)
        except extensions.ToolError as exc:
            if tool.kind == "write":
                self._audit(principal, tool.name, "deny", rule_check.reason or str(exc)[:200])
            text = str(exc)
            if not text.startswith("no:"):
                text = f"no: {text}"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": True},
            }
        if tool.kind == "write":
            self._audit(principal, tool.name, "ok", rule_check.reason)
        if isinstance(result, str):
            text = result
        else:
            text = json.dumps(result, indent=2, ensure_ascii=False)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": text}]},
        }

    def _admit(self, principal: Principal, req_id, name: str, args: dict, local):
        """The response that refuses this call before it is looked at further, or ``None``."""
        refusal = principal.policy.refusal(name)
        # Visibility and owner gates precede freshness, so hidden tools
        # keep the same refusal regardless of the supplied rules version.
        if (
            local is not None
            and (local.available is not None or refusal is None)
            and not local.usable_by(principal, self.gateway)
        ):
            refusal = "unknown tool" if local.available is not None else "owner only"
        if refusal is not None:
            self._audit(principal, name, "deny", refusal)
            # A hidden tool looks exactly like a tool that doesn't exist.
            return _rpc_error(req_id, -32601, f"Unknown tool: {name}")
        # The owner's per-action policy, after the connection's own: it only narrows.
        return tool_policy.check_call(self, principal, req_id, name, args)

    # ── tools/call ──
    def _tools_call(self, principal: Principal, request: dict) -> dict:
        # One room-check reader per call, shared by every write-side check.
        token = _WRITE_ACCESS.set({})
        try:
            return self._tools_call_scoped(principal, request)
        finally:
            _WRITE_ACCESS.reset(token)

    def _tools_call_scoped(self, principal: Principal, request: dict) -> dict:
        req_id = request.get("id")
        params = request.get("params")
        params = params if isinstance(params, dict) else {}
        name = params.get("name")
        args = params.get("arguments")
        from mempalace.stored_text import user_tool_arguments

        from .handoff.drawer_pages import PageArgumentError

        args = user_tool_arguments(dict(args), tool_name=name) if isinstance(args, dict) else {}
        supplied_rules_seq = args.pop("rules_seq", None)
        if not isinstance(name, str):
            return _rpc_error(req_id, -32602, "Invalid params: tool name must be a string")

        local = extensions.get(name)
        held = self._admit(principal, req_id, name, args, local)
        if held is not None:
            return held

        from commonplace.rules import enforce

        rule_check = enforce.Check()
        if name in enforce.CHECKED_WRITES:
            ctx = extensions.ToolContext(principal=principal, gateway=self.gateway)
            rule_check = enforce.check(ctx, name, supplied_rules_seq)
            if rule_check.denied:
                self._audit(principal, name, "deny", rule_check.reason)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": rule_check.notice}],
                        "isError": True,
                    },
                }

        if local is not None:
            response = self._local_call(principal, local, req_id, args, rule_check)
            if rule_check.notice and "result" in response:
                response["result"]["content"].append({"type": "text", "text": rule_check.notice})
            return response

        # Discard client descriptors before every route, including KG search
        # pass-through. Only the authenticated mediator can issue probe/allow.
        args.pop("thread_scope", None)
        argument_error = _kg_argument_error(req_id, name, args)
        if argument_error is not None:
            return argument_error
        rule = TOOL_RULES[name][1]
        import_filters = dict(args)
        notes: list = []
        before_options = self._kg_access_options(principal, name)
        try:
            _check_argument_types(args, name=name)
            plan = getattr(self, f"_before_{rule}")(principal, name, args, notes, **before_options)
        except PageArgumentError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": exc.error}
        except Hidden as exc:
            self._audit(
                principal, name, "deny", "hidden drawer", target_ids=_target_ids(args, None)
            )
            return _tool_response(req_id, exc.result)
        except Denied as exc:
            self._audit(principal, name, "deny", str(exc), wing=_wing_of(args))
            return _tool_response(req_id, {"error": str(exc), "denied": True}, is_error=True)

        if isinstance(plan, dict) and ("respond" in plan or "rpc_error" in plan):
            response = (
                _rpc_error(req_id, -32602, plan["rpc_error"])
                if "rpc_error" in plan
                else _tool_response(req_id, plan["respond"])
            )
        else:
            forwarded = dict(request)
            forwarded["params"] = {"name": name, "arguments": args}
            response = self.workers.post(principal, forwarded)
            response = self._refill_search_response(principal, name, args, response, plan)
            response = self._after(principal, name, rule, args, response)
            if isinstance(plan, dict) and "facts" in plan:
                result = _tool_result(response)
                if isinstance(result, dict):
                    response = _replace_result(response, _with_search_facts(result, plan["facts"]))
            if isinstance(plan, dict) and plan.get("unhide"):
                unhide = plan["unhide"]
                response = _unhide(response, unhide)
                if "drawer_ids" in args:
                    args["drawer_ids"] = [unhide.get(i, i) for i in args["drawer_ids"]]
                else:
                    args["drawer_id"] = unhide.get(args.get("drawer_id"), args.get("drawer_id"))
                notes.append(f"{len(unhide)} hidden drawer(s) answered as missing")

        if rule == "search":
            try:
                recall = self._reader_recall(principal)
                from .policy import canonical_wing

                wing = import_filters.get("wing")
                wings = import_filters.get("wings")
                selected = (not wing or canonical_wing(wing) == "private_chats") and (
                    wings is None or any(canonical_wing(w) == "private_chats" for w in wings)
                )
                if selected and recall is not None and recall.import_reader(principal):
                    result = _tool_result(response)
                    if isinstance(result, dict) and not result.get("error"):
                        candidates = recall.import_candidates(
                            principal,
                            import_filters.get("query", ""),
                            limit=max(1, min(int(import_filters.get("limit", 5)), 100)),
                        )
                        if import_filters.get("room"):
                            candidates = [
                                row for row in candidates if row["room"] == import_filters["room"]
                            ]
                        if any(
                            import_filters.get(key) for key in ("since", "before", "source_file")
                        ):
                            candidates = []  # No unproved date/source metadata may widen an explicit filter.
                        result = dict(result)
                        result["results"] = [*result.get("results", []), *candidates]
                        result.pop("total", None)
                        response = _replace_result(response, result)
            except Exception as exc:
                # Optional import search fails closed; preserve ordinary results.
                logger.error("Imported-history search failed (%s)", type(exc).__name__)
        # Authorized count-map labels must not be interpreted as provenance fields.
        if (
            name in ("mempalace_list_rooms", "mempalace_status")
            and isinstance(plan, dict)
            and "respond" in plan
        ):
            committed_result = _tool_result(response)
        else:
            response, committed_result = self._gate_response(
                principal,
                name,
                rule,
                req_id,
                response,
                access=before_options.get("access"),
                # CLI text is rendered only from gated rows, for every principal:
                # a see-all reader may still lack a thread that a room names.
                cli_args=(
                    import_filters
                    if name == "mempalace_search" and import_filters.get("cli_compatible")
                    else None
                ),
            )

        if classify_tool(name) != "read":
            result = committed_result
            ok = isinstance(result, dict) and not result.get("error") and "error" not in response
            self._audit(
                principal,
                name,
                "ok" if ok else "error",
                "; ".join(notes),
                wing=_wing_of(args),
                target_ids=_target_ids(args, result),
            )
        return response

    def _kg_access_options(self, principal, name):
        if name not in (
            "mempalace_kg_query",
            "mempalace_kg_timeline",
            "mempalace_kg_stats",
            "mempalace_kg_list_wings",
        ):
            return {}
        from .handoff.mirror_access import reader

        return {"access": reader(self.gateway, principal)}

    def _gate_response(
        self, principal, name, rule, req_id, response, *, access=None, cli_args=None
    ):
        """Apply the final read boundary while retaining the committed result for audit."""
        from .handoff.mirror_access import gate

        committed_result = None
        if isinstance(response, dict) and "result" in response:
            result = committed_result = _tool_result(response)
            options = {} if access is None else {"access": access}
            cleaned = gate(self.gateway, principal, rule, result, **options)
            if cli_args is not None and isinstance(cleaned, dict) and not cleaned.get("error"):
                cleaned = _render_scoped_cli_search(cleaned, cli_args)
            if name == "mempalace_list_drawers":
                from .handoff.drawer_pages import finish_page

                cleaned = finish_page(result, cleaned)
            if cleaned is not result:
                response = (
                    _replace_result(response, cleaned)
                    if isinstance(response.get("result"), dict)
                    else _tool_response(req_id, cleaned)
                )

        return response, committed_result

    def _audit(self, principal, tool, decision, reason="", wing=None, target_ids=()):
        from commonplace.rules.enforce import audit

        audit(
            self.db,
            principal,
            tool,
            decision,
            reason,
            wing=wing,
            target_ids=target_ids,
        )

    # ── per-rule checks before the call ──
    def _before_none(self, principal, name, args, notes):
        return None

    def _before_all_wings(self, principal, name, args, notes, *, access=None):
        if name in ("mempalace_traverse", "mempalace_find_tunnels", "mempalace_graph_stats"):
            from .handoff.graph import GraphArgumentError, empty_result, project, validate_arguments
            from .rules import checks

            with checks.deadline(660.0):
                try:
                    listing = self._tools_list(
                        principal, {"jsonrpc": "2.0", "id": "graph-schema", "method": "tools/list"}
                    )
                    schema = next(
                        (
                            tool.get("inputSchema")
                            for tool in listing.get("result", {}).get("tools", [])
                            if tool.get("name") == name
                        ),
                        None,
                    )
                    if schema is None:
                        return {"respond": empty_result(name, args)}
                    args = validate_arguments(name, args, schema)
                except GraphArgumentError as exc:
                    return {"rpc_error": str(exc)}
                except Exception:
                    return {"respond": empty_result(name, args)}
                return {"respond": project(self.gateway, principal, self.workers, name, args)}
        if name in ("mempalace_list_tunnels", "mempalace_follow_tunnels"):
            from .handoff.tunnels import project

            return {"respond": project(self.gateway, principal, self.workers, name, args)}
        if name == "mempalace_list_hallways":
            from .handoff.hallway_reads import project

            return {"respond": project(self.gateway, principal, self.workers, args)}

        if name in ("mempalace_kg_stats", "mempalace_kg_list_wings"):
            from .handoff.kg_projection import project

            return {
                "respond": project(self.gateway, principal, self.workers, name, args, access=access)
            }

        if name == "mempalace_status":
            from .web.admin import ReadContext, instance_authorized

            try:
                authorized = instance_authorized(
                    self.gateway, principal, ReadContext(self.gateway.admin_clock)
                )
            except Exception:
                logger.warning(
                    "index figure authority check failed; omitting index_stats", exc_info=True
                )
                authorized = False
            from .handoff.overview import summary

            result = summary(self.gateway, principal, self.workers, name)
            if authorized:
                from .index_stats import scoped, workspace

                figures = workspace(
                    self.gateway, principal.workspace_id, deadline=time.monotonic() + 2.0
                )
                if not principal.policy.has_scope("private:read"):
                    figures = scoped(figures)
                result = {
                    **result,
                    "index_stats": {"workspace_id": principal.workspace_id, **figures},
                }
            return {"respond": result}
        if name == "mempalace_delete_by_source":
            return self._scope_delete_by_source(principal, name, args)
        if name == "mempalace_delete_tunnel":
            return self._scope_delete_tunnel(principal, args)
        if name == "mempalace_delete_hallway":
            return self._scope_delete_hallway(principal, name, args)
        if name == "mempalace_checkpoint":
            items = args.get("items")
            if isinstance(items, list) and len(items) > CHECKPOINT_MAX_ITEMS:
                raise Denied(f"checkpoint takes at most {CHECKPOINT_MAX_ITEMS} items")
            for item in items if isinstance(items, list) else ():
                if isinstance(item, dict):
                    self._check_thread_room(principal, item.get("wing"), item.get("room"))
            diary = args.get("diary")
            if isinstance(diary, dict):
                self._check_thread_room(principal, None, diary.get("topic"))
        return None  # Policy.refusal already required every wing.

    def _before_wing_list(self, principal, name, args, notes):
        from .handoff.overview import project

        return {"respond": project(self.gateway, principal, self.workers, name)}

    def _reader_recall(self, principal):
        """Startup reuses only an already opened store and preserves live eligibility."""
        if not principal.policy.has_scope("memory:import:read"):
            return None
        from .handoff.recall import Recall
        from .rules import checks

        ctx = getattr(self.gateway, "handoff", None)
        if ctx is None:
            return None
        recall = ctx.recall
        if checks._deadline.get() is not None:
            checks.remaining(0)
            store = ctx._stores.get(principal.workspace_id)
            if store is None:
                return None
            recall = Recall(
                lambda _: store, private=recall._private, import_eligible=recall._import_eligible
            )
        return recall

    def _before_read_wing(self, principal, name, args, notes):
        policy = principal.policy
        if (
            canonical_wing(args.get("wing") or "") == "private_chats"
            and policy.has_scope("memory:import:read")
            and name in ("mempalace_list_drawers", "mempalace_list_rooms")
        ):
            return self._before_import_listing(principal, name, args)
        if name == "mempalace_list_drawers":
            # The existing projection filters physical identities before paging,
            # so wildcard shared readers do not need private read authority.
            if not policy.sees_all_wings:
                wing = args.get("wing") or _only_literal_wing(policy)
                if not wing and "*" not in policy.read_wings:
                    raise Denied(f"pass a wing: this connection reads {_wings_text(policy)}")
                if wing and not policy.can_read_wing(wing):
                    raise Denied(f"this connection can't read wing {wing!r}")
                args["wing"] = wing
            from .handoff.drawer_pages import finish_page, project

            result = project(self.gateway, principal, self.workers, args)
            response = self._after(principal, name, "read_wing", args, _tool_response(None, result))
            return {"respond": finish_page(result, _tool_result(response))}
        if not policy.sees_all_wings:
            wing = args.get("wing")
            if not wing:
                wing = _only_literal_wing(policy)
                if not wing and "*" not in policy.read_wings:
                    raise Denied(f"pass a wing: this connection reads {_wings_text(policy)}")
                args["wing"] = wing
            if wing and not policy.can_read_wing(wing):
                raise Denied(f"this connection can't read wing {wing!r}")
        if name == "mempalace_list_rooms":
            from .handoff.overview import summary

            return {
                "respond": summary(self.gateway, principal, self.workers, name, args.get("wing"))
            }
        return None

    def _before_import_listing(self, principal, name, args):
        from .handoff.drawer_pages import PageArgumentError, _prepare_page
        from .rules import checks

        empty = (
            {"wing": "private_chats", "rooms": {}}
            if name == "mempalace_list_rooms"
            else {"drawers": [], "count": 0}
        )
        timeout = WORKER_TIMEOUT_S
        try:
            with checks.deadline(timeout):
                prepared = _prepare_page(
                    principal,
                    self.workers,
                    {**args, "wing": "private_chats"},
                    checks.remaining(timeout),
                )
                if (
                    isinstance(prepared, dict)
                    and set(prepared) == {"error"}
                    and isinstance(prepared["error"], str)
                ):
                    return {"respond": prepared}
                if (
                    not isinstance(prepared, dict)
                    or set(prepared) != {"drawers", "total", "count", "offset", "limit"}
                    or prepared.get("drawers") != []
                    or prepared.get("total") != 0
                    or prepared.get("count") != 0
                    or type(prepared.get("limit")) is not int
                    or not 1 <= prepared["limit"] <= 100
                    or type(prepared.get("offset")) is not int
                    or prepared["offset"] < 0
                ):
                    return {"respond": empty}
                context = getattr(self.gateway, "handoff", None)
                if context is not None:
                    context.store_for(principal.workspace_id)
                recall = self._reader_recall(principal)
                drawers = (
                    []
                    if recall is None
                    else recall.import_listing(
                        principal,
                        limit=prepared["limit"],
                        offset=prepared["offset"],
                        room=args.get("room"),
                    )
                )
                if args.get("since") or args.get("before"):
                    drawers = []  # Valid windows still require a proved import date.
                checks.remaining(0)
                if name == "mempalace_list_rooms":
                    return {
                        "respond": {
                            "wing": "private_chats",
                            "rooms": {d["room"]: 1 for d in drawers},
                        }
                    }
                return {"respond": {"drawers": drawers, "count": len(drawers)}}
        except PageArgumentError:
            raise
        except WorkerPaused:
            raise
        except Exception:
            return {"respond": empty}

    def _before_search(self, principal, name, args, notes):
        requested = args.get("wings")
        if requested is not None and (
            not isinstance(requested, list)
            or len(requested) > 64
            or any(not isinstance(w, str) or not w for w in requested)
        ):
            raise Denied("wings must be a list of at most 64 wing names")
        from .handoff.models import MIRROR_WING

        cli = bool(args.get("cli_compatible"))
        if cli and canonical_wing(args.get("wing") or "") == MIRROR_WING:
            return {"respond": {"query": args.get("query", ""), "results": [], "facts": []}}
        policy = principal.policy
        if requested is not None:
            requested = [w for w in requested if policy.can_read_wing(w)]
            args["wings"] = requested
        wing = args.get("wing")
        if (
            wing
            and canonical_wing(wing) == "private_chats"
            and principal.policy.has_scope("memory:import:read")
        ):
            return {"respond": {"query": args.get("query", ""), "results": [], "facts": []}}
        if wing and not policy.sees_all_wings and not policy.can_read_wing(wing):
            raise Denied(f"this connection can't read wing {wing!r}")
        if cli:
            error = _scoped_cli_search_error(args)
            if error:
                return {"respond": {"error": error}}
        fact_result = (
            self._search_facts(principal, args)
            if args.get("include_facts", True)
            else {"facts": []}
        )
        # A worker has workspace authority. Always suppress its unscoped fact
        # search, including captured CLI output, and attach the scoped read.
        args["include_facts"] = False
        if wing or (policy.sees_all_wings and requested is None and not cli):
            if requested is not None and not any(
                canonical_wing(wing) == canonical_wing(w) for w in requested
            ):
                return {"respond": {"query": args.get("query", ""), "results": [], "facts": []}}
            if cli:
                args["cli_compatible"] = False
            if (
                getattr(self.gateway, "handoff", None) is not None
                and not policy.sees_all_wings
                and not args.get("cli_compatible")
            ):
                return {**fact_result, "search_deadline": monotonic() + WORKER_TIMEOUT_S}
            return fact_result
        return {
            "respond": _with_search_facts(
                self._fan_out_search(principal, name, args),
                fact_result["facts"],
            )
        }

    def _search_facts(self, principal, args):
        try:
            if not principal.policy.tool_visible("mempalace_kg_query"):
                return {"facts": []}
            limit = max(1, min(int(args.get("limit", 5)), 100))
            call = {"entity": args.get("query", ""), "search": True, "limit": min(limit * 4, 100)}
            if args.get("wing"):
                call["wings"] = [args["wing"]]
            elif args.get("wings") is not None:
                call["wings"] = args["wings"]
            plan = self._before_kg_read(principal, "mempalace_kg_query", call, [])
            result = plan["respond"]
            if (
                not isinstance(result, dict)
                or result.get("error")
                or not isinstance(result.get("facts"), list)
            ):
                raise ValueError("Invalid fact search response")
            from .handoff.mirror_access import gate

            # Scrub before _with_search_facts can render facts into CLI text.
            result = gate(self.gateway, principal, "kg_read", result)
            return {
                "facts": gate(self.gateway, principal, "kg_read", result.get("facts", [])[:limit]),
            }
        except Exception:
            logger.warning("Fact search unavailable; preserving drawer search", exc_info=True)
            return {"facts": []}

    def _before_drawer_read(self, principal, name, args, notes):
        ids = _drawer_ids(args)
        if ids and any(i.startswith("imported:") for i in ids):
            recall = self._reader_recall(principal)
            items = []
            for drawer_id in ids:
                try:
                    if drawer_id.startswith("imported:"):
                        if recall is None:
                            raise LookupError()
                        item = recall.import_drawer(principal, drawer_id)
                    else:
                        response = self.workers.post(
                            principal,
                            {
                                "jsonrpc": "2.0",
                                "id": 1,
                                "method": "tools/call",
                                "params": {
                                    "name": "mempalace_get_drawer",
                                    "arguments": {"drawer_id": drawer_id},
                                },
                            },
                        )
                        item = _tool_result(
                            self._after(
                                principal,
                                "mempalace_get_drawer",
                                "drawer_read",
                                {"drawer_id": drawer_id},
                                response,
                            )
                        )
                except Exception:
                    item = {"drawer_id": drawer_id, "error": f"Drawer not found: {drawer_id}"}
                items.append(item)
            return {
                "respond": (
                    {
                        "results": items,
                        "count": len(items),
                        "errors": sum(bool(i.get("error")) for i in items),
                    }
                    if "drawer_ids" in args
                    else items[0]
                )
            }
        return None  # Checked on the way out, so a hidden drawer reads as missing.

    def _before_drawer_write(self, principal, name, args, notes):
        policy = principal.policy
        ids = _drawer_ids(args)
        if ids is None:
            raise Denied("drawer_id or drawer_ids (1 to 500 ids) is required")
        wings = self._drawer_wings(principal, ids)
        unhide = {}
        for drawer_id in ids:
            wing = wings.get(drawer_id)
            if wing is None:
                continue  # Missing: the worker answers "not found".
            if not policy.can_read_wing(wing):
                # Send an id that can't exist, so the worker answers in the
                # tool's own not-found shape; the real id goes back on the way out.
                unhide[f"cmmn-hidden-{secrets.token_hex(12)}"] = drawer_id
                continue
            if not policy.can_write_wing(wing):
                raise Denied(f"this connection can't change memories in wing {wing!r}")
        self._check_thread_room(principal, args.get("wing"), args.get("room"))
        new_wing = args.get("wing")
        if new_wing and not policy.can_write_wing(new_wing):
            raise Denied(f"this connection can't write to wing {new_wing!r}")
        if unhide:
            by_real = {real: fake for fake, real in unhide.items()}
            if "drawer_ids" in args:
                args["drawer_ids"] = [by_real.get(i, i) for i in args["drawer_ids"]]
            else:
                args["drawer_id"] = by_real[args["drawer_id"]]
            return {"unhide": unhide}
        return None

    def _before_add_drawer(self, principal, name, args, notes):
        self._check_thread_room(principal, args.get("wing"), args.get("room"))
        self._pin_write_wing(principal.policy, args, args.get("wing"), notes)
        return None

    def _before_diary_write(self, principal, name, args, notes):
        self._check_thread_room(principal, None, args.get("topic"))
        wing = args.get("wing") or _agent_wing(args.get("agent_name"))
        self._pin_write_wing(principal.policy, args, wing, notes)
        return None

    def _before_diary_read(self, principal, name, args, notes):
        policy = principal.policy
        if not policy.sees_all_wings:
            wing = args.get("wing") or _agent_wing(args.get("agent_name"))
            if not wing or not policy.can_read_wing(wing):
                raise Denied(f"this connection can't read wing {wing!r}")
            args["wing"] = wing
        return self._scope_diary_topics(principal, name, args)

    def _scope_diary_topics(self, principal, name, args):
        """Exclude entries whose topic names an unreadable thread before the
        worker counts or windows them, so totals describe only visible entries.

        The probe names the store that served it, and the read is pinned to
        that store so the excluded topics and the counted rows agree. A read
        never falls back to an unscoped count.
        """
        from .handoff.mirror_access import private_thread_reference, reader

        # Server-only: a client value was already dropped; never forward one.
        args.pop("thread_scope", None)
        try:
            probe = self.workers.call_tool(
                principal, name, {**args, "thread_scope": {"probe": True}}
            )
        except WorkerUnavailable:
            raise  # Paused or unavailable memory is reported as such, never as empty.
        except Exception as exc:
            return self._diary_probe_fault(type(exc).__name__)
        if isinstance(probe, dict) and set(probe) == {"error"}:
            return {"respond": probe}  # The same answer an unscoped read gives.
        if (
            isinstance(probe, dict)
            and set(probe) == {"error", "probe_fault", "topic_limit"}
            and type(probe["topic_limit"]) is int
        ):
            # Fails closed until the agent's diary has fewer distinct topics.
            limit = probe["topic_limit"]
            return {
                "respond": {
                    "error": f"This agent has too many diary topics to check (more than {limit});"
                    " diary entries are not shown"
                }
            }
        topics = probe.get("topics") if isinstance(probe, dict) else None
        if (
            not isinstance(probe, dict)
            or set(probe) != {"topics", "source"}
            or not isinstance(topics, list)
            or probe["source"] not in ("sqlite", "collection")
        ):
            return self._diary_probe_fault("malformed probe reply")
        access = reader(self.gateway, principal)
        hidden = [topic for topic in topics if private_thread_reference(access, topic)]
        args["thread_scope"] = {"exclude_topics": hidden, "source": probe["source"]}
        return None

    def _diary_probe_fault(self, kind):
        """Log the fault class only and answer with an explicit error: never an
        unscoped read whose totals could count hidden entries, never an empty
        diary that hides the fault."""
        logger.warning("Diary topic probe failed (%s)", kind)
        return {"respond": {"error": "Diary entries could not be checked; retry later"}}

    def _before_tunnel_write(self, principal, name, args, notes):
        policy = principal.policy
        for key in ("source_wing", "target_wing"):
            wing = args.get(key)
            if (
                not wing
                or not policy.can_write_wing(wing)
                or not policy.sees_all_wings
                and not policy.can_read_wing(wing)
            ):
                raise Denied(f"this connection can't link wing {wing!r}")
        for prefix in ("source", "target"):
            self._check_thread_room(
                principal, args.get(prefix + "_wing"), args.get(prefix + "_room")
            )
        ids = [args[k] for k in ("source_drawer_id", "target_drawer_id") if args.get(k)]
        wings = self._drawer_wings(principal, ids) if ids else {}
        for drawer_id in ids:
            wing = wings.get(drawer_id)
            if wing is None or not policy.can_read_wing(wing):
                raise Hidden({"success": False, "error": f"Drawer not found: {drawer_id}"})
            if not policy.can_write_wing(wing):
                raise Denied(f"this connection can't link drawers in wing {wing!r}")
        return None

    def _before_kg_read(self, principal, name, args, notes, *, access=None):
        policy = principal.policy
        assert name in ("mempalace_kg_query", "mempalace_kg_timeline")
        from .handoff.kg_projection import project

        asked = args.get("wings")
        if asked is not None:
            for wing in asked:
                if policy.sees_all_wings and isinstance(wing, str):
                    # The worker validates names; per-fact can_read_wing and
                    # the final allow-list still enforce visibility.
                    continue
                if not policy.can_read_wing(wing):
                    raise Denied(f"this connection can't read wing {wing!r}")
        if not policy.sees_all_wings:
            asked = None if asked is None else {canonical_wing(wing) for wing in asked}
            result = self.workers.call_tool(principal, "mempalace_kg_list_wings", {})
            known = result.get("wings") if isinstance(result, dict) else None
            if not isinstance(known, list):
                raise Denied("could not check which wings the facts are in")
            args["wings"] = [
                wing
                for wing in known
                if isinstance(wing, str)
                and policy.can_read_wing(wing)
                and (asked is None or canonical_wing(wing) in asked)
            ]
        return {
            "respond": project(self.gateway, principal, self.workers, name, args, access=access)
        }

    def _before_kg_write(self, principal, name, args, notes):
        policy = principal.policy
        wing = args.get("wing")
        if wing or not (policy.sees_all_wings and policy.writes_all_wings):
            # Only a token that sees every wing may file a fact with no wing:
            # only such a token can read one back.
            self._pin_write_wing(policy, args, wing, notes)
        if not policy.sees_all_wings:
            # A fact write answers about what is stored (merged, replaced,
            # closed), so it needs the wing to be readable as well.
            if not policy.can_read_wing(args["wing"]):
                raise Denied(f"this connection can't read facts in wing {args['wing']!r}")
            # Only facts this token could read count as the same fact or can
            # be changed, so a write never reveals or touches a hidden one.
            args["sensitivities"] = policy.fact_sensitivities()
        if name != "mempalace_kg_invalidate":
            floor = _fact_floor(args)
            try:
                raised = strictest(args.get("sensitivity"), floor)
            except ValueError as exc:
                raise Denied(str(exc)) from None
            if args.get("sensitivity") not in (None, "", raised):
                notes.append(f"sensitivity raised to {raised!r}")
            args["sensitivity"] = raised
        self._check_provenance(principal, name, args)
        checked = self._scope_kg_write(principal, name, args)
        if checked is not None:
            return checked
        return None

    def _check_provenance(self, principal, name, args):
        from .handoff.mirror_access import reader, unreadable_room
        from .handoff.provenance_refs import PROVENANCE_FIELDS, REFUSE, ReferenceLimitError, refs

        access = reader(self.gateway, principal)
        for field in sorted(PROVENANCE_FIELDS):
            raw = args.get(field)
            if raw is None:
                continue
            error = {
                "success": False,
                "error": f"Drawer not found: {raw}"
                if field == "source_drawer_id"
                else "Source not found",
            }
            try:
                parsed = refs(raw, raise_on_limit=True)
            except ReferenceLimitError as exc:
                raise Hidden({"success": False, "error": f"{field}: {exc}"}) from None
            if parsed is REFUSE or not all(access.reference(t) for t in parsed.tokens):
                raise Hidden(error)
            if field == "source_drawer_id":
                try:
                    wing = self._drawer_wings(principal, [parsed.text]).get(parsed.text)
                except Hidden:
                    raise Hidden(error) from None
                if wing is None or not principal.policy.can_read_wing(wing):
                    raise Hidden(error)
            if field == "source_closet":
                reply = self.workers.call_tool(
                    principal,
                    name,
                    {**args, "thread_scope": {"probe": True, "closet": parsed.text}},
                )
                pair = reply.get("cited", {}).get("closet") if isinstance(reply, dict) else None
                if (
                    not isinstance(pair, list)
                    or len(pair) != 2
                    or not all(isinstance(v, str) for v in pair)
                    or not principal.policy.can_read_wing(pair[0])
                    or unreadable_room(access, *pair)
                ):
                    raise Hidden(error)

    def _scope_kg_write(self, principal, name, args):
        from .handoff.mirror_access import fact_visible, reader, valid_fact_page

        access, after, allowed = reader(self.gateway, principal), None, []
        while True:
            result = self.workers.call_tool(
                principal, name, {**args, "thread_scope": {"probe": True, "after": after}}
            )
            if (
                isinstance(result, dict)
                and result.get("success") is False
                and isinstance(result.get("error"), str)
            ):
                return {"respond": result}
            page = result.get("probe") if isinstance(result, dict) else None
            if not valid_fact_page(page, after):
                raise Denied("could not check what this changes")
            allowed.extend(f for f in page["facts"] if fact_visible(f, access))
            after = page["next"]
            if after is None:
                break
        args["thread_scope"] = {"allow": allowed}
        return None

    def _scope_delete_by_source(self, principal, name, args):
        from .handoff.mirror_access import reader, unreadable_room

        access = reader(self.gateway, principal)
        result = self.workers.call_tool(principal, name, {**args, "thread_scope": {"probe": True}})
        if (
            isinstance(result, dict)
            and result.get("success") is False
            and isinstance(result.get("error"), str)
        ):
            return {"respond": result}
        probe = result.get("probe") if isinstance(result, dict) else None
        if (
            not isinstance(probe, dict)
            or not isinstance(probe.get("pairs"), list)
            or not isinstance(probe.get("roomless"), list)
            or not all(
                isinstance(p, list) and len(p) == 2 and all(isinstance(v, str) for v in p)
                for p in probe["pairs"]
            )
        ):
            raise Denied("could not check what this changes")

        def visible(pair):
            return principal.policy.can_read_wing(pair[0]) and not unreadable_room(access, *pair)

        pairs = [p for p in probe["pairs"] if visible(p)]
        ids, expected = [], {}
        for row in probe["roomless"]:
            if (
                not isinstance(row, dict)
                or row.get("kind") not in {"revision", "closet", "aaak"}
                or not isinstance(row.get("id"), str)
                or not isinstance(row.get("expect"), str)
                or not isinstance(row.get("tokens"), list)
                or not all(isinstance(t, str) for t in row["tokens"])
                or type(row.get("refused")) is not bool
                or "drawer_id" not in row
                or row["drawer_id"] is not None
                and not isinstance(row["drawer_id"], str)
            ):
                raise Denied("could not check what this changes")
            drawer = row.get("drawer")
            if (
                isinstance(drawer, list)
                and len(drawer) == 2
                and all(isinstance(v, str) for v in drawer)
            ):
                allowed = visible(drawer)
            elif drawer == "missing":
                allowed = (
                    not row["refused"]
                    and bool(row["tokens"])
                    and all(access.reference(t) for t in row["tokens"])
                )
            elif drawer == "error":
                allowed = False
            else:
                raise Denied("could not check what this changes")
            if allowed:
                key = row["kind"] + ":" + row["id"]
                ids.append(key)
                expected[key] = row["expect"]
        args["thread_scope"] = {"allow": {"pairs": pairs, "roomless_ids": ids, "expect": expected}}
        return None

    def _scope_delete_tunnel(self, principal, args):
        from .handoff.mirror_access import reader, unreadable_room

        missing = {"deleted": args.get("tunnel_id")}
        rows = self.workers.call_tool(principal, "mempalace_list_tunnels", {})
        if not isinstance(rows, list):
            raise Denied("could not check what this changes")
        target = next(
            (r for r in rows if isinstance(r, dict) and r.get("id") == args.get("tunnel_id")), None
        )
        if target is None:
            raise Hidden(missing)
        access = reader(self.gateway, principal)
        for key in ("source", "target"):
            endpoint = target.get(key)
            if not isinstance(endpoint, dict) or not all(
                isinstance(endpoint.get(k), str) for k in ("wing", "room")
            ):
                raise Hidden(missing)
            if not principal.policy.can_read_wing(endpoint["wing"]) or unreadable_room(
                access, endpoint["wing"], endpoint["room"]
            ):
                raise Hidden(missing)
            if endpoint.get("drawer_id"):
                try:
                    wing = self._drawer_wings(principal, [endpoint["drawer_id"]]).get(
                        endpoint["drawer_id"]
                    )
                except (Hidden, Denied):
                    raise Hidden(missing) from None
                if wing is None or not principal.policy.can_read_wing(wing):
                    raise Hidden(missing)
        args["thread_scope"] = {"allow": {key: target[key] for key in ("source", "target")}}
        return None

    def _scope_delete_hallway(self, principal, name, args):
        from .handoff.mirror_access import reader, unreadable_room

        result = self.workers.call_tool(principal, name, {**args, "thread_scope": {"probe": True}})
        if isinstance(result, dict) and isinstance(result.get("error"), str):
            return {"respond": result}
        if not isinstance(result, dict) or "probe" not in result:
            raise Denied("could not check what this changes")
        record = result["probe"]
        if record is None:
            raise Hidden({"deleted": False})
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("wing"), str)
            or not isinstance(record.get("rooms"), list)
            or not all(isinstance(r, str) for r in record["rooms"])
        ):
            raise Denied("could not check what this changes")
        access = reader(self.gateway, principal)
        pairs = [[record["wing"], r] for r in record["rooms"] or [""]]
        if any(
            not principal.policy.can_read_wing(w) or unreadable_room(access, w, r) for w, r in pairs
        ):
            raise Hidden({"deleted": False})
        args["thread_scope"] = {"allow": {"pairs": pairs}}
        return None

    def _pin_write_wing(self, policy: Policy, args: dict, wing, notes: list) -> None:
        if policy.trust == "untrusted":
            # Untrusted writes always land in the token's write wing (the inbox).
            if not policy.can_write_wing(policy.write_wing):
                raise Denied("this connection can't write")
            if wing and wing != policy.write_wing:
                notes.append(f"wing {wing!r} forced to {policy.write_wing!r}")
            args["wing"] = policy.write_wing
            return
        if not wing:
            wing = policy.write_wing
        if not wing or not policy.can_write_wing(wing):
            raise Denied(f"this connection can't write to wing {wing!r}")
        args["wing"] = wing

    # ── checks on the way out ──
    def _after(self, principal, name, rule, args, response):
        policy = principal.policy
        if not isinstance(response, dict) or "result" not in response or policy.sees_all_wings:
            return response
        if rule == "drawer_write":
            result = _tool_result(response)

            def remove_count(node):
                if isinstance(node, dict):
                    return {k: remove_count(v) for k, v in node.items() if k != "closets_deleted"}
                if isinstance(node, list):
                    return [remove_count(v) for v in node]
                return node

            return _replace_result(response, remove_count(result))
        if rule == "add_drawer" and not policy.can_read_wing(args.get("wing") or ""):
            # A retry into a wing the caller can't read must not show whose
            # chat the first copy came from.
            result = _tool_result(response)
            if isinstance(result, dict):
                result = {k: v for k, v in result.items() if k not in {"source_kept", "reason"}}
                return _replace_result(response, result)
            return response
        if rule not in (
            "wing_list",
            "read_wing",
            "search",
            "drawer_read",
            "diary_read",
            "kg_read",
            "tunnel_write",
        ):
            return response
        result = _tool_result(response)
        if result is None:
            return response
        import_allowed = None
        recall = self._reader_recall(principal)
        if recall is not None:
            # Every caller reaches _gate_response after this wing-policy pass.
            # Keep raw provenance here: the final gate proves it before display.
            def import_allowed(node):
                try:
                    return recall.import_record_allowed(principal, node)
                except Exception:
                    return False

        if rule == "wing_list":
            cleaned = _filter_wing_keys(result, policy)
        elif name == "mempalace_get_drawers":
            cleaned = _filter_drawer_batch(result, policy, import_allowed)
        else:
            cleaned = _scrub(result, policy.can_read_wing, import_allowed)
            if cleaned is _DROP:
                missing = args.get("drawer_id") if rule == "drawer_read" else None
                cleaned = (
                    {"error": f"Drawer not found: {missing}"}
                    if missing
                    else {"error": "not found", "denied": True}
                )
        return _replace_result(response, cleaned)

    # ── helpers that ask the worker ──
    def _check_thread_room(self, principal, wing, room):
        from .handoff.mirror_access import reader, unreadable_room

        scope = _WRITE_ACCESS.get()
        access = None if scope is None else scope.get(id(principal))
        if access is None:
            access = reader(self.gateway, principal)
            if scope is not None:
                scope[id(principal)] = access
        if unreadable_room(access, wing, room):
            raise Hidden({"success": False, "error": "Room not found"})

    def _drawer_wings(self, principal, ids: list) -> dict:
        if not ids:
            return {}
        result = self.workers.call_tool(principal, "mempalace_get_drawers", {"drawer_ids": ids})
        items = result.get("results") if isinstance(result, dict) else None
        if not isinstance(items, list) or len(items) != len(ids):
            raise Denied("could not check which wings these drawers are in")
        # Results come back in input order. Match by position: a chunk id
        # resolves to a payload whose drawer_id is its group's.
        wings = {}
        for drawer_id, item in zip(ids, items):
            if isinstance(item, dict) and not item.get("error"):
                try:
                    self._check_thread_room(principal, item.get("wing"), item.get("room"))
                except Hidden:
                    raise Hidden(
                        {"success": False, "error": f"Drawer not found: {drawer_id}"}
                    ) from None
                wings[drawer_id] = item.get("wing") or ""
        return wings

    def _fan_out_search(self, principal, name, args) -> dict:
        """Keep acquisition, authorization and the worker search on one deadline."""
        from .rules import checks

        try:
            with checks.deadline(WORKER_TIMEOUT_S):
                return self._scoped_fan_out_search(principal, name, args)
        except TimeoutError:
            return {"query": args.get("query", ""), "results": [], "wings_searched": []}

    def _refill_search_response(self, principal, name, args, response, plan):
        """Preserve the first worker reply unless it carries structured search hits."""
        deadline = plan.get("search_deadline") if isinstance(plan, dict) else None
        if deadline is None:
            return response
        result = _tool_result(response)
        if (
            not isinstance(result, dict)
            or result.get("error")
            or not isinstance(result.get("results"), list)
        ):
            return response
        return _replace_result(
            response,
            self._readable_search(principal, name, args, initial=result, deadline=deadline),
        )

    def _readable_search(self, principal, name, args, *, initial=None, deadline=None) -> dict:
        """Fill from gated ranked prefixes, bounded by 100 candidates and one deadline."""
        from .handoff.mirror_access import gate
        from .rules import checks

        end = deadline if deadline is not None else monotonic() + WORKER_TIMEOUT_S
        # Deadline-bound drawer checks reuse only open stores, as in overview
        # projection. Pinned-wing searches do not pass through that projection.
        context = getattr(self.gateway, "handoff", None)
        if context is not None:
            with contextlib.suppress(Exception):
                context.store_for(principal.workspace_id)
        try:
            with checks.deadline(max(0, end - monotonic())):
                worker_args = dict(args)
                result = initial
                while True:
                    checks.remaining(0)
                    if result is None:
                        result = self.workers.call_tool(principal, name, worker_args)
                    if not isinstance(result, dict):
                        raise WorkerUnavailable()
                    if result.get("error") or not isinstance(result.get("results"), list):
                        return result
                    limit = max(1, min(int(args.get("limit", 5)), MAX_SEARCH_CANDIDATES))
                    fetched = max(1, min(int(worker_args.get("limit", 5)), MAX_SEARCH_CANDIDATES))
                    candidates = result["results"]
                    result = gate(
                        self.gateway,
                        principal,
                        "search",
                        {
                            **result,
                            "results": [
                                h
                                for h in candidates
                                if _scrub(h, principal.policy.can_read_wing) is not _DROP
                            ],
                        },
                    )
                    result = {**result, "results": result.get("results", [])[:limit]}
                    # Worker diagnostics describe candidates before authorization.
                    for key in ("total", "total_before_filter", "filtered_by_max_distance"):
                        result.pop(key, None)
                    if "count" in result:
                        result["count"] = len(result["results"])
                    checks.remaining(0)
                    if (
                        len(result["results"]) >= limit
                        or len(candidates) < fetched
                        or fetched == MAX_SEARCH_CANDIDATES
                    ):
                        return result
                    worker_args["limit"] = min(fetched * 2, MAX_SEARCH_CANDIDATES)
                    result = None
        except TimeoutError:
            return {"query": args.get("query", ""), "results": []}

    def _scoped_fan_out_search(self, principal, name, args) -> dict:
        """Rank the readable wing union, refilling after drawer authorization."""
        from .handoff.models import MIRROR_WING
        from .handoff.overview import project

        listing = project(self.gateway, principal, self.workers, "mempalace_list_wings")
        requested = args.get("wings")
        wings = sorted(
            w
            for w in (listing.get("wings") or {})
            if principal.policy.can_read_wing(w)
            and (not args.get("cli_compatible") or canonical_wing(w) != MIRROR_WING)
            and (
                requested is None or any(canonical_wing(w) == canonical_wing(r) for r in requested)
            )
        )
        if len(wings) > MAX_FANOUT_WINGS:
            raise Denied(f"pass a wing: this connection reads {len(wings)} wings")
        if not wings:
            return {"query": args.get("query", ""), "results": [], "wings_searched": []}
        worker_args = {**args, "wings": wings}
        if args.get("cli_compatible"):
            worker_args["cli_compatible"] = False
        search = (
            self._readable_search
            if (
                getattr(self.gateway, "handoff", None) is not None
                and not principal.policy.sees_all_wings
                and not worker_args.get("cli_compatible")
            )
            else self.workers.call_tool
        )
        result = search(principal, name, worker_args)
        if not isinstance(result, dict):
            raise WorkerUnavailable()
        if result.get("error"):
            return result
        result = dict(result)
        result["results"] = [
            h
            for h in result.get("results", [])
            if _scrub(h, principal.policy.can_read_wing) is not _DROP
        ]
        result["wings_searched"] = wings
        return result


# ── pure helpers ──
def _fact_floor(args: dict) -> str:
    """The least sensitivity a fact may have: from its wing and its words."""
    floor = "private" if args.get("wing") and is_private_wing(args["wing"]) else "internal"
    words = " ".join(
        str(args[key])
        for key in ("subject", "predicate", "object", "old_object", "new_object")
        if args.get(key) is not None
    )
    flags = privacy.scan(words)
    if any(flag.startswith("secret:") for flag in flags):
        return "secret"
    if "health" in flags:
        return strictest(floor, "private")
    return floor


def _wing_of(args: dict) -> Optional[str]:
    wing = args.get("wing")
    return wing if isinstance(wing, str) and wing else None


def _agent_wing(agent_name) -> str:
    if not isinstance(agent_name, str) or not agent_name.strip():
        return ""
    agent = agent_name.strip().lower()
    return f"wing_{normalize_wing_name(agent) or agent}"


def _only_literal_wing(policy: Policy) -> str:
    literal = [w for w in policy.read_wings if not any(c in w for c in "*?[")]
    return literal[0] if len(literal) == 1 and len(policy.read_wings) == 1 else ""


def _wings_text(policy: Policy) -> str:
    return ", ".join(policy.read_wings) or "no wings"


_WING_ARGS = ("wing", "source_wing", "target_wing", "wing_a", "wing_b")
_ID_ARGS = ("drawer_id", "source_drawer_id", "target_drawer_id")


def _check_argument_types(args: dict, *, name=None) -> None:
    """Wing and drawer arguments must already be what the policy checks.

    The worker coerces arguments (a JSON string becomes an array, a number a
    string), so a value the gateway can't read as-is must never reach it.
    ``drawer_ids`` given as a JSON string is parsed here, once, and the
    parsed list is what gets checked and forwarded.
    """
    if name == "mempalace_kg_query" and "search" in args and type(args["search"]) is not bool:
        raise Denied("'search' must be true or false")
    for key in _WING_ARGS + _ID_ARGS:
        if key in args and args[key] is not None and not isinstance(args[key], str):
            raise Denied(f"'{key}' must be a string")
    for key in ("wings", "sensitivities"):
        value = args.get(key)
        if value is not None and (
            not isinstance(value, list) or not all(isinstance(v, str) and v for v in value)
        ):
            raise Denied(f"'{key}' must be a list of names")
    if "drawer_ids" in args:
        ids = args["drawer_ids"]
        if isinstance(ids, str):
            try:
                ids = json.loads(ids)
            except (ValueError, RecursionError):
                ids = None
        if not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids):
            raise Denied("'drawer_ids' must be a list of drawer id strings")
        args["drawer_ids"] = ids


def _drawer_ids(args: dict) -> Optional[list]:
    if "drawer_ids" in args:
        ids = args["drawer_ids"]
        if isinstance(ids, list) and all(isinstance(i, str) for i in ids) and 0 < len(ids) <= 500:
            return ids
        return None
    drawer_id = args.get("drawer_id")
    return [drawer_id] if isinstance(drawer_id, str) and drawer_id else None


def _target_ids(args: dict, result) -> list:
    ids = []
    for key in ("drawer_id", "tunnel_id", "hallway_id", "event_id", "artifact_id"):
        if isinstance(args.get(key), str):
            ids.append(args[key])
    if isinstance(args.get("drawer_ids"), list):
        ids.extend(i for i in args["drawer_ids"] if isinstance(i, str))
    if isinstance(result, dict):
        for key in ("drawer_id", "entry_id", "triple_id", "tunnel_id", "event_id", "artifact_id"):
            value = result.get(key)
            if isinstance(value, str) and value not in ids:
                ids.append(value)
    return ids


def _scrub(node, can_read: Callable[[str], bool], import_allowed=None):
    """``node`` without anything from an unreadable wing.

    A list drops the items that carry one. Any other object that carries one,
    itself or below it, is dropped whole, so the caller fails closed.
    """
    if isinstance(node, dict):
        wing = node.get("wing")
        if (
            isinstance(wing, str)
            and wing
            and not can_read(wing)
            and not (import_allowed is not None and import_allowed(node))
        ):
            return _DROP
        out = {}
        for key, value in node.items():
            cleaned = _scrub(value, can_read, import_allowed)
            if cleaned is _DROP:
                return _DROP
            out[key] = cleaned
        return out
    if isinstance(node, list):
        return [c for c in (_scrub(v, can_read, import_allowed) for v in node) if c is not _DROP]
    return node


def _unhide(response, unhide: dict):
    """Put the caller's real ids back where the worker echoed the stand-ins."""
    result = _tool_result(response) if isinstance(response, dict) else None
    if result is None:
        return response

    def swap(node):
        if isinstance(node, str):
            for fake, real in unhide.items():
                node = node.replace(fake, real)
            return node
        if isinstance(node, dict):
            return {k: swap(v) for k, v in node.items()}
        if isinstance(node, list):
            return [swap(v) for v in node]
        return node

    return _replace_result(response, swap(result))


def _filter_wing_keys(result, policy: Policy):
    """list_wings / get_taxonomy keyed by wing: keep only the readable wings."""
    if not isinstance(result, dict):
        return {"error": "not found", "denied": True}
    for key in ("wings", "taxonomy"):
        if isinstance(result.get(key), dict):
            return {key: {w: v for w, v in result[key].items() if policy.can_read_wing(w)}}
    return {"error": "not found", "denied": True}


def _filter_drawer_batch(result, policy: Policy, import_allowed=None):
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        return _scrub(result, policy.can_read_wing, import_allowed)
    items = []
    errors = 0
    for item in result["results"]:
        cleaned = _scrub(item, policy.can_read_wing, import_allowed)
        if cleaned is _DROP:
            drawer_id = item.get("drawer_id") if isinstance(item, dict) else None
            errors += 1
            items.append({"drawer_id": drawer_id, "error": f"Drawer not found: {drawer_id}"})
        else:
            if isinstance(cleaned, dict) and cleaned.get("error"):
                errors += 1
            items.append(cleaned)
    return {"results": items, "count": len(items), "errors": errors}


# ── HTTP ──
RouteHandler = Callable[[BaseHTTPRequestHandler], None]


def _host_name(authority: str) -> str:
    """Normalize a Host's name, validating (but ignoring) its optional port."""
    if not authority or any(ord(c) <= 32 or ord(c) >= 127 for c in authority):
        raise ValueError("invalid host")
    parts = urlparse("//" + authority)
    if (
        parts.username is not None
        or parts.password is not None
        or parts.path
        or parts.params
        or parts.query
        or parts.fragment
        or authority.endswith(":")
        or "?" in authority
        or "#" in authority
        or "\\" in authority
        or "%" in authority
        or (parts.port is not None and not 0 < parts.port <= 65535)
    ):
        raise ValueError("invalid host")
    host = (parts.hostname or "").lower().removesuffix(".")
    if authority.startswith("["):
        if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", authority):
            raise ValueError("invalid host")
        return str(ipaddress.IPv6Address(host))
    if len(host) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")
    ):
        raise ValueError("invalid host")
    return host


def _public_route(method: str, path: str) -> bool:
    if path.startswith("/api/bridge/in/"):
        return True  # chat-platform intake: the platform's signature is the credential
    if method == "GET":
        return path in (
            "/app",
            "/app/login",
            "/oauth/authorize",
            "/machine-setup.sh",
            "/api/live/install",  # a one-time pairing code is the credential
            "/api/live/bridge.py",  # the bridge program; no secret in it
        ) or path.startswith(("/app/", "/s/", "/.well-known/", "/skills/decks/", "/p/"))
    return method == "POST" and (
        path.startswith("/app/auth/")
        or path
        in (
            "/oauth/register",
            "/oauth/token",
            "/oauth/revoke",
            "/api/runner-enrollment/exchange",
            "/api/runner-enrollment/recover",
            "/api/runner-pairing/check",
        )
    )


def _write_request(method: str, path: str, request) -> bool:
    if path != "/mcp":
        return method in ("POST", "PATCH", "DELETE")
    if not isinstance(request, dict) or request.get("method") != "tools/call":
        return False
    params = request.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    if not isinstance(name, str):
        return False
    local = extensions.get(name)
    return local.kind == "write" if local else classify_tool(name) in ("write", "maintenance")


def _rest_tool(method, path):
    """REST aliases share MCP's tool visibility gate, before route execution."""
    parts = [unquote(part) for part in path.split("/") if part]
    if parts == ["api", "card-starts"]:
        return {"POST": "card_start", "GET": "card_start_status"}.get(method)
    if len(parts) == 4 and parts[:2] == ["api", "card-starts"] and method == "POST":
        return {"cancel": "card_start_cancel", "resolve": "card_start_resolve"}.get(parts[3])
    if parts == ["api", "topology", "proposals"] and method == "POST":
        return "topology_propose"
    if parts == ["api", "spaces"]:
        return {"GET": "board_list", "POST": "board_add"}.get(method)
    if len(parts) == 3 and parts[:2] == ["api", "spaces"] and method == "GET":
        return "board_list"
    if len(parts) == 4 and parts[:2] == ["api", "spaces"]:
        return {
            "cards": {"GET": "task_list", "POST": "task_add"},
            "chat": {"GET": "space_read", "POST": "space_post"},
        }.get(parts[3], {}).get(method)
    if parts == ["api", "boards"]:
        return {"GET": "board_list", "POST": "board_add"}.get(method)
    if len(parts) == 4 and parts[:2] == ["api", "boards"] and parts[3] == "cards":
        return {"GET": "task_list", "POST": "task_add"}.get(method)
    if parts == ["api", "needs-me"] and method == "GET":
        return "needs_me"
    if parts == ["api", "costs"] and method == "GET":
        return "costs_summary"
    if parts == ["api", "me", "model-mode"] and method == "GET":
        return "model_mode"
    if parts == ["api", "topology"] and method == "GET":
        return "topology_get"
    if parts == ["api", "topology", "route"] and method == "GET":
        return "topology_route"
    if parts[:2] == ["api", "cards"]:
        if len(parts) == 3:
            return {"GET": "task_show", "PATCH": "task_update"}.get(method)
        if len(parts) == 4 and method == "POST":
            return {
                "comments": "task_comment",
                "handoff": "task_handoff",
                "decide": "decide",
                "heartbeat": "task_heartbeat",
                "approve": "task_approve",
            }.get(parts[3])
    if parts[:2] == ["api", "memory"]:
        return _memory_rest_tool(method, parts)
    if parts[:2] == ["api", "webhooks"]:
        if len(parts) == 2:
            return {"GET": "webhook_list", "POST": "webhook_add"}.get(method)
        if len(parts) == 3 and method == "DELETE":
            return "webhook_remove"
        if len(parts) == 4:
            if method == "GET" and parts[3] == "deliveries":
                return "webhook_list"
            if method == "POST" and parts[3] == "test":
                return "webhook_test"
    return None


def _memory_rest_tool(method, parts):
    if len(parts) == 4 and parts[3] == "delete" and method == "POST":
        return "mempalace_delete_drawer"
    if len(parts) == 2 and method == "POST":
        return "memory_save"
    if len(parts) == 3 and method == "GET":
        return "memory_search" if parts[2] in ("search", "map") else "memory_get"
    return None


def _rest_tool_refusal(gateway, principal, tool, method, path, handler=None):
    """Why a connection's REST alias is refused: its own policy first, then the owner's."""
    if principal is None or principal.person:
        return None
    from . import person_actions

    if (
        handler is not None
        and person_actions.chat_post_path(method, path)
        and person_actions.chat_person(gateway, handler) is not None
    ):
        return None
    if tool and not principal.policy.tool_visible(tool):
        return {"error": "tool not allowed for this connection"}
    held = tool_policy.rest_refusal(gateway, principal, tool, method, path)
    return None if held is None else {"error": held, "code": "tool_policy"}


def _origin(value):
    """A strict serialized HTTP origin, normalized for default ports."""
    try:
        if not value or any(ord(c) <= 32 or ord(c) >= 127 for c in value):
            return None
        parsed = urlparse(value)
        if (
            parsed.scheme not in ("http", "https")
            or parsed.path
            or parsed.params
            or "?" in value
            or "#" in value
        ):
            return None
        _host_name(parsed.netloc)
        host = parsed.hostname.lower()
        return parsed.scheme, host, parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None


def _session_write_allowed(gateway, handler):
    media = handler.headers.get_all("Content-Type", [])
    expected = (
        "application/octet-stream"
        if handler.command == "POST" and urlparse(handler.path).path == "/api/voice/transcribe"
        else "application/json"
    )
    if len(media) != 1 or media[0].split(";", 1)[0].strip().lower() != expected:
        return False
    return _same_origin_allowed(gateway, handler)


def _same_origin_allowed(gateway, handler):
    """Validate browser Origin without imposing a request content type."""
    origins = handler.headers.get_all("Origin", [])
    if not origins:
        return True
    if len(origins) != 1 or (origin := _origin(origins[0])) is None:
        return False
    app = urlparse(urls.APP_URL)
    allowed = {_origin(app.scheme + "://" + app.netloc)}
    hosts = handler.headers.get_all("Host", [])
    if len(hosts) == 1:
        scheme = "https" if gateway.secure_cookies else "http"
        allowed.add(_origin(scheme + "://" + hosts[0]))
    return origin in allowed


class Gateway:
    """The HTTP front. ``routes`` is the seam OAuth plugs its endpoints into."""

    def __init__(
        self,
        db: ControlDB,
        supervisor: WorkerSupervisor,
        authenticators: Optional[list] = None,
    ):
        self.db = db
        from commonplace.rules.checks import configure

        configure(self)
        self.supervisor = supervisor
        self.authenticators: list = authenticators or [PersonalTokenAuthenticator(db)]
        self.mediator = Mediator(db, WorkerClient(supervisor))
        self.mediator.gateway = self
        self.routes: dict = {}
        self.prefix_routes: list = []
        self._warmed: dict = {}
        self._warm_lock = threading.Lock()
        self.rate_limits = os.environ.get("COMMONPLACE_RATE_LIMITS", "").lower() != "off"
        self.limiter = ratelimit.TokenBuckets()
        self.write_limit, self.backfill = ratelimit.limits_from_env()
        self.wall_clock = time.time
        backfill_allowance.ensure_schema(db)
        self.storage_meter = plans.StorageMeter()
        allowed = os.environ.get("COMMONPLACE_ALLOWED_HOSTS")
        self.allowed_hosts = (
            {_host_name(host.strip()) for host in allowed.split(",")} if allowed else None
        )
        app_url = os.environ.get("COMMONPLACE_APP_URL") or os.environ.get(
            "COMMONPLACE_BASE_URL", ""
        )
        self.secure_cookies = app_url.startswith("https://")
        events.ensure_schema(db)
        sessions.ensure_schema(db)
        extensions.install(self)

    def add_route(self, method: str, path: str, handler: RouteHandler) -> None:
        self.routes[(method.upper(), path)] = handler

    def add_prefix_route(self, method: str, prefix: str, handler: RouteHandler) -> None:
        """Serve every path under ``prefix`` (longest prefix wins). The handler
        gets the request handler; ``urlparse(h.path)`` gives the rest."""
        self.prefix_routes.append((method.upper(), prefix, handler))
        self.prefix_routes.sort(key=lambda r: len(r[1]), reverse=True)

    def find_route(self, method: str, path: str):
        handler = self.routes.get((method, path))
        if handler is not None:
            return handler
        for m, prefix, h in self.prefix_routes:
            if m == method and (path == prefix.rstrip("/") or path.startswith(prefix)):
                return h
        return None

    def warm_memory(self, workspace_id: str) -> None:
        """Start the workspace's memory worker in the background, if it is not running.

        A caller that is about to search (the Memory page opening) gets the
        worker's start and warm-up a head start, so its first search does not
        pay them alone. Never blocks, never raises, and asks at most once per
        workspace every ``_WARM_MEMORY_EVERY_S`` seconds.
        """
        now = monotonic()
        with self._warm_lock:
            if now - self._warmed.get(workspace_id, -_WARM_MEMORY_EVERY_S) < _WARM_MEMORY_EVERY_S:
                return
            self._warmed[workspace_id] = now
            if len(self._warmed) > _WARM_TABLE_PRUNE_AT:
                self._warmed = {
                    ws: at for ws, at in self._warmed.items() if now - at < _WARM_MEMORY_EVERY_S
                }

        def start():
            try:
                self.supervisor.get(workspace_id)
            except Exception as exc:
                # A backup pause, a closing gateway or a failed start: the
                # search that follows reports it in the usual way.
                logger.debug("memory worker warm-up start skipped: %s", exc)

        threading.Thread(target=start, name="memory-warm", daemon=True).start()

    def release_idle_memory(self) -> None:
        """Hand back what idle workspaces' open stores hold. Never raises."""
        try:
            handoff = getattr(self, "handoff", None)
            if handoff is not None:
                handoff.release_idle_memory()
        except Exception as exc:
            logger.debug("idle memory release skipped: %s", exc)

    def workspace_dir(self, workspace_id: str) -> str:
        from .admission import GATE

        path = self.supervisor.workspace_dir(workspace_id)
        with GATE.creating(path):
            path.mkdir(parents=True, exist_ok=True)
        return str(path)

    def principal_for(self, handler) -> Optional[Principal]:
        """A route's caller: a bearer token, else the web session cookie."""
        if hasattr(handler, "_commonplace_principal"):
            return handler._commonplace_principal
        header = handler.headers.get("Authorization")
        if header:
            return self.authenticate(header)
        session = sessions.cookie_value(handler.headers.get("Cookie"))
        if session:
            return sessions.session_principal(self.db, session)
        return None

    def call_memory_tool(self, principal: Principal, name: str, arguments: dict):
        """Run a MemPalace tool for ``principal`` through the full policy path."""
        request = {
            "jsonrpc": "2.0",
            "id": "commonplace-local",
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        try:
            from commonplace.rules.checks import internal_call

            with internal_call(), memory_wait(_request_wait_s()):
                response = self.mediator._tools_call(principal, request)
        except WorkerPaused as exc:
            raise extensions.RetryableToolError(
                f"Memory is paused for a backup; retry in {exc.retry_after_s} s",
                exc.retry_after_s,
                "paused",
            ) from None
        except WorkerBusy as exc:
            raise extensions.RetryableToolError(
                f"{BUSY_INDEXING}; try again in a moment", exc.retry_after_s, "busy"
            ) from None
        except WorkerStarting as exc:
            raise extensions.RetryableToolError(
                "Memory is starting; try again in a few seconds", exc.retry_after_s, "starting"
            ) from None
        except WorkerStorageFull as exc:
            raise extensions.RetryableToolError(
                storage_guard.MESSAGE, exc.retry_after_s, "storage"
            ) from None
        except WorkerUnavailable:
            raise extensions.ToolError("Memory is unavailable right now") from None
        if "error" in response:
            error = response["error"]
            if error.get("code") == STORAGE_FULL_RPC_CODE:
                raise extensions.RetryableToolError(
                    storage_guard.MESSAGE, _retry_after(error), "storage"
                )
            if error.get("code") == BUSY_RPC_CODE:
                data = error.get("data")
                wait = data.get("retry_after_s") if isinstance(data, dict) else None
                raise extensions.RetryableToolError(
                    error.get("message", BUSY_INDEXING),
                    wait if isinstance(wait, int) and 0 < wait <= 60 else 2,
                    "starting" if isinstance(data, dict) and data.get("warming_up") else "busy",
                )
            raise extensions.ToolError(error.get("message", "refused"))
        result = _tool_result(response)
        if isinstance(result, dict) and result.get("error_class") == storage_guard.ERROR_CLASS:
            # Cut short by a full disk after it started: rolled back, same call can be sent again.
            raise extensions.RetryableToolError(
                storage_guard.MESSAGE, _retry_after(result), "storage"
            )
        if response.get("result", {}).get("isError") or (
            isinstance(result, dict) and result.get("error")
        ):
            message = result.get("error") if isinstance(result, dict) else "refused"
            raise extensions.ToolError(str(message))
        return result

    def authenticate(self, header: Optional[str]) -> Optional[Principal]:
        bearer = bearer_from_header(header)
        if not bearer:
            return None
        for authenticator in self.authenticators:
            principal = authenticator.authenticate(bearer)
            if principal is not None:
                return principal
        return None

    def build_server(self, host: str, port: int) -> ThreadingHTTPServer:
        gateway = self

        class Server(ThreadingHTTPServer):
            def server_close(self):
                try:
                    super().server_close()
                finally:
                    try:
                        email_auth = getattr(gateway, "email_auth", None)
                        if email_auth is not None:
                            email_auth.close()
                    finally:
                        github = getattr(gateway, "github", None)
                        if github is not None:
                            github.close()

        server = Server((host, port), _GatewayHandler)
        server.gateway = self
        server.daemon_threads = True
        return server

    def serve(self, host: str, port: int, idle_check_s: float = 60.0) -> None:
        from commonplace.backup_pause import PauseServer, supported
        from commonplace.rules.checks import deploy

        # One gateway per data directory. The online-backup socket is bound
        # first in serve, before deploy checks, workers or HTTP: an online
        # backup pauses and fences only the gateway that answers it, so a
        # second gateway on the same data directory (or any gateway without
        # its socket) would write unseen during the copy. Where the socket is
        # supported, serve refuses to run without it. Opening the control
        # database (and its idempotent schema setup) happens before this, in
        # the caller and in Gateway.__init__.
        self.pause_server = None
        root = getattr(self.supervisor, "root", None)
        if root is not None:
            self.pause_server = PauseServer(self.supervisor, str(root.parent))
            if not self.pause_server.start() and supported():
                raise ControlError(_pause_refusal(self.pause_server))
        try:
            deploy(self)
            server = self.build_server(host, port)
        except BaseException:
            if self.pause_server is not None:
                self.pause_server.stop()
            raise
        self._http_server = server
        from commonplace.memtrace import start as start_memtrace

        memtrace = start_memtrace()
        stop = threading.Event()

        def reap():
            while not stop.wait(idle_check_s):
                self.supervisor.stop_idle()
                self.release_idle_memory()

        threading.Thread(target=reap, daemon=True).start()
        if threading.current_thread() is threading.main_thread():
            import signal

            def _terminate(signum, frame):
                # Unwind through serve_forever so the finally block stops every worker.
                raise SystemExit(0)

            signal.signal(signal.SIGTERM, _terminate)
        logger.info("commonplace gateway on %s:%s", host, server.server_address[1])
        try:
            server.serve_forever()
        finally:
            stop.set()
            if memtrace is not None:
                memtrace.close()
            try:
                # Database-polling workers go first, so none can settle a row
                # or claim a job while the rest of the gateway is closing.
                self._stop_db_workers()
                if self.pause_server is not None:
                    self.pause_server.stop()
            finally:
                server.server_close()
            try:
                handoff = getattr(self, "handoff", None)
                if handoff is not None:
                    handoff.close()
            finally:
                self.supervisor.close()

    def _stop_db_workers(self) -> None:
        """Stop the answer-hold and chat workers; one failing never skips the rest."""
        for name in ("hold_worker", "chat_worker"):
            worker = getattr(self, name, None)
            try:
                if worker is not None:
                    worker.stop()
            except Exception:
                logger.exception("could not stop %s", name)

    def shutdown(self) -> None:
        """Stop a running ``serve`` (from another thread); it then cleans up."""
        server = getattr(self, "_http_server", None)
        if server is not None:
            server.shutdown()


def _pause_refusal(pause_server) -> str:
    from commonplace.backup_pause import answering

    hello = answering(pause_server.path) if pause_server.path is not None else None
    if hello and os.path.realpath(str(hello.get("data_dir") or "")) == pause_server.data_dir:
        return (
            f"another gateway (pid {hello.get('gateway_pid')}) already serves this data "
            "directory; run one gateway per data directory"
        )
    return (
        f"the online backup socket did not start ({pause_server.start_error}); "
        "serve refuses to run without it"
    )


class _GatewayHandler(BaseHTTPRequestHandler):
    server_version = "commonplace"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Targets contain login tokens and memory-search text. Do not
        # log targets, headers, or the stdlib's raw request line.
        return

    def send_response(self, code, message=None):
        self._response_started = True
        self._connection_header = False
        self.send_response_only(code, message)
        self.send_header("Date", self.date_time_string())

    def send_header(self, keyword, value):
        if keyword.lower() == "connection":
            self._connection_header = True
        if keyword.lower() not in ("server", "x-content-type-options"):
            super().send_header(keyword, value)

    def end_headers(self):
        notice = getattr(self, "_rules_notice", "")
        if notice:
            super().send_header("Commonplace-Rules-Notice", notice)
            self._rules_notice = ""
        if self.close_connection and not getattr(self, "_connection_header", False):
            super().send_header("Connection", "close")
        super().send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self._send_json(code, {"error": "request refused"})

    def _send_json(self, status: int, payload, extra_headers=None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _body_length(self, path):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            self._send_json(411, {"error": "send a Content-Length, not Transfer-Encoding"})
            return None
        try:
            if len(lengths) > 1:
                raise ValueError
            text = lengths[0] if lengths else "0"
            if not text.isascii() or not text.isdecimal():
                raise ValueError
            length = int(text)
        except ValueError:
            self.close_connection = True
            self._send_json(400, {"error": "invalid request body"})
            return None
        cap = (
            MAX_REQUEST_BYTES
            if path == "/mcp"
            else HANDOFF_REQUEST_BYTES
            if path
            in (
                "/api/handoff",
                "/api/import",
                "/api/capture",
                "/api/memory/import/preview",
                "/api/memory/import/confirm",
            )
            else 1_920_000
            if path == "/api/voice/transcribe"
            else 65536
            if path.startswith("/oauth/")
            else 1024 * 1024
        )
        if length > cap:
            self.close_connection = True
            self._send_json(413, {"error": "request too large"})
            return None
        return length

    def _rate_limit(self, path, principal, request=None):
        if not self.server.gateway.rate_limits:
            return False
        forwarded = ",".join(self.headers.get_all("X-Forwarded-For", []))
        ip = ratelimit.client_ip(self.client_address[0], forwarded)
        policies = []
        topup = False
        asset = self.command == "GET" and ratelimit.app_asset(path)
        if asset:
            # Public files share a generous per-IP ceiling, never the session/API budget.
            policies.append((ratelimit.STATIC_ASSETS, ip))
        if (
            path.startswith("/app/auth/")
            and path != "/app/auth/providers"
            or path in ("/app/login", "/app/join", "/app/join/context")
            or self.command == "POST"
            and path in ("/oauth/token", "/oauth/register", "/oauth/authorize")
        ):
            policies.append((ratelimit.CREDENTIALS, ip))
        if principal is not None and not asset:
            if principal.person:
                session = sessions.cookie_value(self.headers.get("Cookie")) or ""
                identity = "session:" + hashlib.sha256(session.encode()).hexdigest()
            else:
                identity = "connection:" + principal.connection_id
            untrusted = principal.policy.trust == "untrusted"
            policies.append(
                (ratelimit.UNTRUSTED if untrusted else ratelimit.AUTHENTICATED, identity)
            )
            if untrusted and _write_request(self.command, path, request):
                policies.append((self.server.gateway.write_limit, identity))
                topup = (
                    not principal.person
                    and self.command == "POST"
                    and path in ("/api/capture", "/api/import")
                )
        # Short links replace the anonymous policy with their own budget.
        if self.command == "GET" and path.startswith("/s/"):
            policies.append((ratelimit.SHORT_LINKS, ip))
        elif principal is None and not asset:
            # Only shell reads use this budget. Credential routes keep BOTH
            # their original anonymous and sensitive limits, including GETs.
            shell = self.command == "GET" and (
                path == "/app/auth/providers"
                or path in ("/app", "/app/")
                or path.startswith("/app/")
                and not path.startswith("/app/auth/")
                and path not in ("/app/login", "/app/join", "/app/join/context")
            )
            policies.append((ratelimit.APP_SHELL if shell else ratelimit.ANONYMOUS, ip))
        gateway = self.server.gateway
        retry = gateway.limiter.check(policies)
        if not retry:
            return False
        if topup:
            # A per-minute refusal wins: waiting that out, not the hourly limit, is what helps.
            wait = self._backfill_allowance(principal, policies)
            if wait == 0:
                return False
            retry = wait if wait > 0 else retry
        self.close_connection = True
        if (
            path.startswith("/app/")
            and (ratelimit.CREDENTIALS, ip) in policies
            and "text/html" in self.headers.get("Accept", "")
        ):
            from .web import signin_recovery

            signin_recovery(self, "throttled", 429, {"Retry-After": str(retry)})
        else:
            self._send_json(429, {"error": "slow down"}, {"Retry-After": str(retry)})
        return True

    def _backfill_allowance(self, principal, policies):
        """Spend one first-backfill write when only the steady write limit refused.

        Returns 0 on admission, the Retry-After of another budget that refused,
        or -1 when the allowance is spent. Every other budget (per-minute
        included) is still charged, and refunded if the allowance is spent.
        """
        gateway = self.server.gateway
        others = [(limit, ident) for limit, ident in policies if limit is not gateway.write_limit]
        wait = gateway.limiter.check(others)
        if wait:
            return wait
        if backfill_allowance.admit(
            gateway.db,
            workspace_id=principal.workspace_id,
            connection_id=principal.connection_id,
            now=gateway.wall_clock(),
            limits=gateway.backfill,
        ):
            return 0
        gateway.limiter.refund(others)
        return -1

    def _dispatch(self):
        self._response_started = False
        # The stdlib reuses this object for keepalive requests.
        self.__dict__.pop("_commonplace_principal", None)
        self.__dict__.pop("_instance_context", None)
        try:
            self._handle()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:
            log_failure(logger, "gateway request failed", exc)
            self.close_connection = True
            if not self._response_started:
                if storage_guard.is_storage_full(exc):
                    self._send_json(
                        507,
                        {
                            "error": storage_guard.MESSAGE,
                            "code": "storage_full",
                            "retry_after_s": storage_guard.RETRY_AFTER_S,
                        },
                        {"Retry-After": str(storage_guard.RETRY_AFTER_S)},
                    )
                    return
                self._send_json(500, {"error": "internal error"})

    def _instance_admission(self, path, principal):
        self._instance_charged = False
        if not path.startswith("/api/instance-admin/") or principal is None:
            return False
        from . import instance_admin
        from .web.admin import ReadContext

        if self._rate_limit(path, principal):
            return True
        context = ReadContext(self.server.gateway.admin_clock)
        self._instance_context = context
        try:
            allowed = instance_admin.flag(self.server.gateway, principal, context)
        except Exception:
            self.close_connection = True
            self._send_json(503, {"error": "source_unavailable"})
            return True
        if not allowed:
            self.close_connection = True
            try:
                instance_admin.audit(
                    self.server.gateway,
                    principal,
                    context,
                    "instance_admin.denied",
                    decision="deny",
                    reason="access_required",
                )
            except Exception:
                logger.error("Instance denial audit unavailable")
            self._send_json(403, {"error": instance_admin.DENIAL})
            return True
        self._instance_charged = True
        return False

    def _account_plan_admission(self, path, principal, request, parse_error):
        if (
            principal is None
            or parse_error
            or path.startswith("/api/instance-admin/")
            or not plans.enabled()
        ):
            return False
        account = plans.workspace_account(self.server.gateway.db, principal.workspace_id)
        plan = plans.get_plan(self.server.gateway.db, account) if account else None
        if self._plan_limit(path, principal, request, plan):
            return True
        if path == "/mcp" or path.startswith("/api/"):
            delay = plans.load_delay(plan)
            if delay:
                sleep(delay)
        return False

    def _pipeline_token_refused(self, path, principal):
        """A feeder token (one feed scope, nothing else) reaches its own routes and no others."""
        if principal is None or principal.person:
            return False
        scopes = tuple(principal.policy.scopes)
        if len(scopes) != 1 or scopes[0] not in FEED_SCOPES:
            return False
        allowed, text = _FEED_ROUTES[scopes[0]]
        if (self.command, path) in allowed:
            return False
        self.close_connection = True
        self._send_json(403, {"error": text})
        return True

    def _handle(self):
        path = urlparse(self.path).path
        if path in ("/health", "/healthz"):
            self.close_connection = True
            if self._body_length(path) is not None:
                self._send_json(200, {"ok": True})
            return
        if self.server.gateway.allowed_hosts is not None:
            try:
                hosts = self.headers.get_all("Host", [])
                valid = (
                    len(hosts) == 1 and _host_name(hosts[0]) in self.server.gateway.allowed_hosts
                )
            except ValueError:
                valid = False
            if not valid:
                self.close_connection = True
                self._send_json(421, {"error": "host refused"})
                return
        length = self._body_length(path)
        if length is None:
            return
        principal = self.server.gateway.principal_for(self)
        self._commonplace_principal = principal
        if self._pipeline_token_refused(path, principal) or self._instance_admission(
            path, principal
        ):
            return
        from .runner import enrollment_api

        if enrollment_api.preflight(self.server.gateway, self, path, principal):
            return
        if (
            principal is not None
            and not principal.person
            and path.startswith("/api/card-starts/")
            and path.endswith("/launch-output")
        ):
            self._send_json(404, {"error": "not found"})
            return
        if (
            principal is not None
            and getattr(principal, "runner", None) == "machine"
            and not path.startswith("/api/runner/")
        ):
            self.close_connection = True
            self._send_json(404, {"error": "not found"})
            return
        from .runner.registry import WORKER_TOOLS

        tool = _rest_tool(self.command, path)
        # Worker scopes are not authority for arbitrary extension routes.
        # Only MCP and REST aliases of the fixed worker tuple may dispatch.
        if (
            principal is not None
            and principal.runner == "worker"
            and path != "/mcp"
            and tool not in WORKER_TOOLS
        ):
            self.close_connection = True
            self._send_json(403, {"error": "tool not allowed for this connection"})
            return
        if (
            principal is not None
            and principal.person
            and self.command in ("POST", "PATCH", "DELETE")
            and (path.startswith("/api/") or path == "/app/logout")
            and not _session_write_allowed(self.server.gateway, self)
        ):
            self.close_connection = True
            self._send_json(403, {"error": "JSON and same-origin request required"})
            return
        handler = self.server.gateway.find_route(self.command, path)
        request, parse_error = None, None
        if path == "/mcp" and self.command == "POST" and principal is not None:
            media = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if media != "application/json":
                parse_error = (415, {"error": "POST /mcp needs application/json"})
            else:
                try:
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise ValueError
                    request = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeError, RecursionError):
                    parse_error = (400, _rpc_error(None, -32700, "Parse error"))
        if not self._instance_charged and self._rate_limit(path, principal, request):
            return
        refused = _rest_tool_refusal(self.server.gateway, principal, tool, self.command, path, self)
        if refused is not None:
            self.close_connection = True
            self._send_json(403, refused)
            return
        # OAuth POST has a browser-bound login-token stage. Its handler
        # checks sign-in before validating the authorization form.
        oauth_login = self.command == "POST" and path == "/oauth/authorize"
        if (
            principal is None
            and (handler is not None or path == "/mcp")
            and not _public_route(self.command, path)
            and not oauth_login
        ):
            self.close_connection = True
            challenge = (
                'Bearer resource_metadata="'
                + urls.AGENT_URL
                + '/.well-known/oauth-protected-resource"'
            )
            self._send_json(401, {"error": "unauthorized"}, {"WWW-Authenticate": challenge})
            return
        if self._account_plan_admission(path, principal, request, parse_error):
            return
        if path == "/mcp":
            if self.command != "POST":
                self.close_connection = True
                self._send_json(405, {"error": "use POST"}, {"Allow": "POST"})
            elif parse_error:
                self.close_connection = True
                self._send_json(*parse_error)
            else:
                self._mcp(principal, request)
            return
        if handler is None:
            self.close_connection = True
            self._send_json(404, {"error": "not found"})
            return
        # A route can reject a body before reading it. Close so its
        # remaining bytes cannot become another HTTP request.
        self.close_connection = True
        handler(self)

    def _plan_limit(self, path, principal, request, plan):
        if path in (
            "/api/import",
            "/api/capture",
            "/api/settings/capture",
            "/api/memory/import/preview",
            "/api/memory/import/confirm",
        ):
            # Ingest checks projected storage per thread inside the store
            # transaction, and permits no-op reimports even at the limit.
            return False
        if path != "/mcp" and not path.startswith("/api/"):
            return False
        if plan is None or plan.storage_bytes is None:
            return False
        if not _write_request(self.command, path, request) or self.command == "DELETE":
            return False
        if path == "/mcp":
            name = request["params"]["name"]
            if "delete" in name or "remove" in name:
                return False
        if _rest_tool(self.command, path) == "mempalace_delete_drawer":
            return False  # Deleting a note can reduce an exceeded storage quota.
        gateway = self.server.gateway
        if (
            gateway.storage_meter.used(
                principal.workspace_id, gateway.workspace_dir(principal.workspace_id)
            )
            < plan.storage_bytes
        ):
            return False
        gateway.storage_meter.audit_limit(gateway.db, principal)
        message = plans.storage_message(plan)
        self.close_connection = True
        if path == "/mcp":
            response = {
                "jsonrpc": "2.0",
                "id": request.get("id"),
                "result": {"content": [{"type": "text", "text": message}], "isError": True},
            }
            self._send_json(200, response)
        else:
            self._send_json(507, {"error": message, "limit": "storage"})
        return True

    def _mcp(self, principal, request):
        initializing = isinstance(request, dict) and request.get("method") == "initialize"
        session_id = (
            secrets.token_urlsafe(32) if initializing else self.headers.get("Mcp-Session-Id", "")
        )
        if len(session_id) > 200 or (session_id and not session_id.isascii()):
            self._send_json(400, {"error": "Invalid Mcp-Session-Id"})
            return
        token = _CLAIM_SESSION.set(session_id)
        try:
            response = self.server.gateway.mediator.handle(principal, request)
        except Exception as exc:
            req_id = request.get("id") if isinstance(request, dict) else None
            log_failure(logger, f"gateway MCP request failed ({_call_label(request)})", exc)
            if db_busy.is_busy(exc):
                self._send_json(
                    200,
                    _rpc_error(
                        req_id,
                        BUSY_RPC_CODE,
                        "The workspace database is busy right now; retry shortly",
                        {"retryable": True, "retry_after_s": db_busy.RETRY_AFTER_S},
                    ),
                )
                return
            if storage_guard.is_storage_full(exc):
                self._send_json(
                    200,
                    _rpc_error(
                        req_id,
                        STORAGE_FULL_RPC_CODE,
                        storage_guard.MESSAGE,
                        _storage_full_data(storage_guard.RETRY_AFTER_S),
                    ),
                )
                return
            self.close_connection = True
            self._send_json(500, _rpc_error(req_id, -32603, "Internal error"))
            return
        finally:
            _CLAIM_SESSION.reset(token)
        if response is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send_json(
            200,
            response,
            extra_headers={"Mcp-Session-Id": session_id}
            if initializing and "result" in response
            else None,
        )

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _dispatch
