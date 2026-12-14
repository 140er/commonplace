"""Wiring contracts for the two places a new command has to be registered twice.

A new MCP tool needs a handler in ``tools_*.py`` and a ``TOOLS`` entry; a new CLI command needs an argparse
subcommand and a dispatch route. Forgetting the second half fails only at runtime, so these checks fail first.
"""

import ast
from pathlib import Path

from mempalace import mcp_server

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "mempalace" / "mcp_server"
PARSER = ROOT / "mempalace" / "cli" / "parser.py"

# tool_* functions that other tools call and that are not MCP tools themselves.
INTERNAL_TOOL_HELPERS = {"tool_kg_search"}


def tool_registry_problems(tools: dict, defined: set[str], internal: set[str]) -> list[str]:
    problems = []
    for name, entry in tools.items():
        if not name.startswith("mempalace_"):
            problems.append(f"{name}: tool names start with mempalace_")
        if not callable(entry.get("handler")):
            problems.append(f"{name}: handler is not callable")
        if entry.get("input_schema", {}).get("type") != "object":
            problems.append(f"{name}: input_schema must be an object schema")
        if not entry.get("description"):
            problems.append(f"{name}: description is empty")
    registered = {e["handler"].__name__ for e in tools.values() if callable(e.get("handler"))}
    for fn in sorted(defined - registered - internal):
        problems.append(
            f"{fn}: defined in tools_*.py but not in TOOLS (register it or list it as internal)"
        )
    for fn in sorted(internal - defined):
        problems.append(f"{fn}: listed as internal but no longer defined")
    return problems


def _defined_tool_functions() -> set[str]:
    names = set()
    for path in TOOLS_DIR.glob("tools_*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
                "tool_"
            ):
                names.add(node.name)
    return names


def cli_routing_problems(source: str) -> list[str]:
    """Subcommands added to ``sub`` in ``main()`` versus the routes ``main()`` dispatches to."""
    main = next(
        n
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.FunctionDef) and n.name == "main"
    )
    added, dispatched, special = set(), set(), set()
    for node in ast.walk(main):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_parser"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "sub"
        ):
            added.add(node.args[0].value)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "dispatch" for t in node.targets
        ):
            dispatched = {k.value for k in node.value.keys}
        elif (
            isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Attribute)
            and node.left.attr == "command"
        ):
            special |= {c.value for c in node.comparators if isinstance(c, ast.Constant)}
    problems = [
        f"{c}: subcommand has no route in main()" for c in sorted(added - dispatched - special)
    ]
    problems += [
        f"{c}: route has no subcommand parser" for c in sorted((dispatched | special) - added)
    ]
    return problems


def test_every_mcp_tool_is_registered_and_well_formed():
    assert (
        tool_registry_problems(mcp_server.TOOLS, _defined_tool_functions(), INTERNAL_TOOL_HELPERS)
        == []
    )


def test_registry_check_flags_a_handler_that_was_never_registered():
    def tool_registered():
        pass

    tools = {
        "mempalace_registered": {
            "handler": tool_registered,
            "input_schema": {"type": "object"},
            "description": "x",
        }
    }
    assert tool_registry_problems(tools, {"tool_registered", "tool_forgotten"}, set()) == [
        "tool_forgotten: defined in tools_*.py but not in TOOLS (register it or list it as internal)"
    ]


def test_registry_check_flags_a_malformed_entry():
    tools = {"search": {"handler": None, "input_schema": {}, "description": ""}}
    assert len(tool_registry_problems(tools, set(), set())) == 4


def test_every_cli_subcommand_has_a_route():
    assert cli_routing_problems(PARSER.read_text(encoding="utf-8")) == []


def test_routing_check_flags_a_subcommand_without_a_route():
    source = (
        "def main():\n"
        "    sub.add_parser('init')\n"
        "    sub.add_parser('forgotten')\n"
        "    dispatch = {'init': cmd_init, 'ghost': cmd_ghost}\n"
    )
    assert cli_routing_problems(source) == [
        "forgotten: subcommand has no route in main()",
        "ghost: route has no subcommand parser",
    ]
