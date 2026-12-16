from __future__ import annotations

import ast
import io
import sys
import tokenize
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONDITION_FILE = PROJECT_ROOT / "src" / "pyrung" / "core" / "condition.py"
TESTS_DIR = PROJECT_ROOT / "tests"


def _is_comparison_class(name: str) -> bool:
    return name.startswith("Compare") or name.startswith("IndirectCompare")


def _is_ctx_get_tag_without_default(call: ast.Call) -> bool:
    return (
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "ctx"
        and call.func.attr == "get_tag"
        and len(call.args) == 1
        and len(call.keywords) == 0
    )


class CompareDefaultVisitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self._class_stack: list[str] = []
        self.violations: list[tuple[int, str, str]] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        class_name = self._class_stack[-1] if self._class_stack else ""
        if _is_comparison_class(class_name) and _is_ctx_get_tag_without_default(node):
            self.violations.append((node.lineno, class_name, "ctx.get_tag(...) missing default"))
        self.generic_visit(node)


def _calls_rung_class(expr: ast.expr) -> bool:
    # Walk down the call chain so that `Rung(A).continued()` counts as a call to Rung.
    while isinstance(expr, ast.Call):
        func = expr.func
        if isinstance(func, ast.Name):
            return func.id == "Rung"
        if not isinstance(func, ast.Attribute):
            return False
        if func.attr == "Rung":
            return True
        expr = func.value
    return False


def find_with_rung_class(paths: list[Path]) -> list[tuple[Path, int]]:
    """Return the file and line of each `with Rung(...)` in *paths*.

    The tests call the DSL as `rung`. This check catches a `with Rung(` that a new test or
    an older branch brings back. It does not read code inside strings.
    """
    found = []
    for path in paths:
        source = path.read_text(encoding="utf-8")
        # Parsing every test file costs seconds, and most of them never write `Rung(`.
        if "Rung(" not in source:
            continue
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.With, ast.AsyncWith)):
                found.extend(
                    (path, item.context_expr.lineno)
                    for item in node.items
                    if _calls_rung_class(item.context_expr)
                )
    return found


COMMITTED_READ_DIRS = (
    PROJECT_ROOT / "src" / "pyrung" / "click",
    PROJECT_ROOT / "src" / "pyrung" / "dap",
)
COMMITTED_READ_MARK = "# committed state:"
_STATE_ATTRS = ("current_state", "_state", "state")
_QUEUE_ATTRS = ("_pending_patches", "_forces")
_SCOPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
    ast.ClassDef,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)

#: Each name a scope binds, with the line of each binding and whether it binds a state.
_Bindings = dict[str, list[tuple[int, bool]]]


def _attribute(node: ast.AST) -> tuple[ast.expr, str] | None:
    """Return the object and name that ``obj.name`` or ``getattr(obj, "name")`` reads."""
    if isinstance(node, ast.Attribute):
        return node.value, node.attr
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    ):
        return node.args[0], node.args[1].value
    return None


def _is_state(node: ast.AST | None) -> bool:
    found = None if node is None else _attribute(node)
    return found is not None and found[1] in _STATE_ATTRS


def _own_nodes(scope: ast.AST) -> list[ast.AST]:
    """Return the nodes of *scope*, without the bodies of the functions and classes in it."""
    found = []
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        found.append(node)
        if not isinstance(node, _SCOPES):
            stack.extend(ast.iter_child_nodes(node))
    return found


def _bindings(nodes: list[ast.AST]) -> _Bindings:
    """Return each name that *nodes* bind.  Only ``name = <state>`` binds a state."""
    found: _Bindings = {}

    def bind(target: ast.AST, value: ast.AST | None) -> None:
        if isinstance(target, ast.Name):
            found.setdefault(target.id, []).append((target.lineno, _is_state(value)))
            return
        for node in ast.walk(target):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                found.setdefault(node.id, []).append((node.lineno, False))

    for node in nodes:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(target, node.value)
        elif isinstance(node, ast.AnnAssign):
            bind(node.target, node.value)
        elif isinstance(
            node, ast.AugAssign | ast.For | ast.AsyncFor | ast.NamedExpr | ast.comprehension
        ):
            bind(node.target, None)
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            bind(node.optional_vars, None)
        elif isinstance(node, ast.arg):
            bind(ast.Name(id=node.arg, ctx=ast.Store(), lineno=node.lineno), None)
    return found


def _holds_state(name: str, line: int, chain: list[_Bindings]) -> bool:
    """Return whether *name*, read at *line*, holds a state that this file bound to it.

    The innermost scope that binds the name decides, by its last binding before the read.
    """
    for bindings in chain:
        if name in bindings:
            before = sorted(binding for binding in bindings[name] if binding[0] < line)
            return bool(before) and before[-1][1]
    return False


def _committed_read(node: ast.expr, chain: list[_Bindings]) -> str | None:
    """Return the expression text if *node* reads state that misses a pending write or force."""
    found = _attribute(node)
    if found is None:
        return None
    obj, attr = found
    if attr in _QUEUE_ATTRS:
        return f".{attr}"
    if attr != "tags":
        return None
    if _is_state(obj):
        inner = _attribute(obj)
        assert inner is not None
        return f".{inner[1]}.tags"
    if isinstance(obj, ast.Name) and _holds_state(obj.id, node.lineno, chain):
        return f"{obj.id}.tags"
    return None


def _comments(source: str) -> dict[int, str]:
    """Return each line's comment, so a mark inside a string does not count."""
    found = {}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            found[token.start[0]] = token.string
    return found


def find_committed_reads(paths: list[Path]) -> list[tuple[Path, int, str]]:
    """Return the file, line and expression of each read of committed state in *paths*.

    A Modbus read and the console's ``get`` show what a CLICK's memory holds now.  So do the
    Tags pane and the watches between scans.  (Inside a paused scan they show the scan's
    draft.)  Memory is the force, then a write that no scan has stored, then the committed
    value, and ``runner.live_value()`` reads it in that order.  The committed state alone
    misses the first two.

    The rule flags these reads:

    - ``x.current_state.tags``, ``x._state.tags`` and any ``x.state.tags``
    - ``getattr()`` with one of those names as a constant
    - ``name.tags``, when *name* was last set to ``x.current_state`` (or ``_state`` or
      ``state``) before the read, in the innermost scope that sets it
    - any ``._pending_patches`` or ``._forces``

    It misses a state that reaches the code another way.  That includes a parameter, a
    state passed straight to a call, a tuple target, a walrus and an attribute such as
    ``self.state``.  It also misses a bind and a read on the same line, a closure defined
    before the name is bound, and an if/else whose last branch by line binds something else.

    A site that means the committed scan carries ``# committed state: <reason>`` in a
    comment on one of its lines, or on the line above.
    """
    found = []
    for path in paths:
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        comments = _comments(source)
        tree = ast.parse(source, filename=str(path))
        pending: list[tuple[ast.AST, list[_Bindings]]] = [(tree, [])]
        while pending:
            scope, outer = pending.pop()
            nodes = _own_nodes(scope)
            chain = [_bindings(nodes), *outer]
            # A method does not see the names of its class body.
            inner = outer if isinstance(scope, ast.ClassDef) else chain
            for node in nodes:
                if isinstance(node, _SCOPES):
                    pending.append((node, inner))
                if not isinstance(node, ast.expr):
                    continue
                text = _committed_read(node, chain)
                if text is not None and not _marked(node, lines, comments):
                    found.append((path, node.lineno, text))
    return sorted(found, key=lambda item: (str(item[0]), item[1]))


def _marked(node: ast.expr, lines: list[str], comments: dict[int, str]) -> bool:
    """Return whether a comment on *node*'s lines, or on the line above, gives a reason."""
    end = node.end_lineno or node.lineno
    candidates = list(range(node.lineno, end + 1))
    above = node.lineno - 1
    if above >= 1 and lines[above - 1].strip().startswith("#"):
        candidates.append(above)
    return any(
        comments.get(line, "").partition(COMMITTED_READ_MARK)[2].strip() for line in candidates
    )


PILOT_DIR = PROJECT_ROOT / "src" / "pyrung" / "core" / "analysis" / "pilot"
PILOT_OVERRIDES_MODULE = PILOT_DIR / "session_overrides.py"
_OVERRIDE_ATTRS = (
    "_input_overrides",
    "_forces",
    "_pending_patches",
    "forces_mutable",
    "pending_patches",
)


def find_override_reads(paths: list[Path]) -> list[tuple[Path, int, str]]:
    """Return the file, line and attribute of each direct read of a PLC's forces or patches.

    PILOT reads the forces and pending patches of a PLC through
    ``pilot/session_overrides.py``.  The rest of PILOT reads a copy, so a later force or
    patch cannot change what an earlier read saw.  The rule flags these reads:

    - any ``._input_overrides``, ``._forces``, ``._pending_patches``, ``.forces_mutable`` or
      ``.pending_patches``
    - ``getattr()`` with one of those names as a constant

    It misses a read of the public ``PLC.forces``.  A ``SessionOverrides`` copy has a
    ``forces`` field too, and the rule cannot tell the two apart.
    """
    found = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.expr):
                continue
            read = _attribute(node)
            if read is not None and read[1] in _OVERRIDE_ATTRS:
                found.append((path, node.lineno, f".{read[1]}"))
    return sorted(found, key=lambda item: (str(item[0]), item[1]))


def main() -> int:
    source = CONDITION_FILE.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(CONDITION_FILE))
    visitor = CompareDefaultVisitor()
    visitor.visit(tree)
    with_rung = find_with_rung_class(sorted(TESTS_DIR.rglob("*.py")))
    committed = find_committed_reads(
        sorted(path for root in COMMITTED_READ_DIRS for path in root.rglob("*.py"))
    )
    override_reads = find_override_reads(
        sorted(path for path in PILOT_DIR.rglob("*.py") if path != PILOT_OVERRIDES_MODULE)
    )

    if not visitor.violations and not with_rung and not committed and not override_reads:
        print("semantic-lint: ok")
        return 0

    if visitor.violations:
        print("semantic-lint: found comparison get_tag calls without defaults:")
        for line, class_name, message in visitor.violations:
            print(f"  - {CONDITION_FILE}:{line} ({class_name}): {message}")
    if with_rung:
        print("semantic-lint: found `with Rung(` in tests. Use `with rung(` instead:")
        for path, line in with_rung:
            print(f"  - {path}:{line}")
    if committed:
        print(
            "semantic-lint: found reads of committed state in click/ or dap/. Read"
            " runner.live_value() instead. If the site means the committed scan, add a comment"
            f" `{COMMITTED_READ_MARK} <reason>` on one of its lines or on the line above:"
        )
        for path, line, text in committed:
            print(f"  - {path}:{line}: {text}")
    if override_reads:
        print(
            "semantic-lint: found direct reads of a PLC's forces or patches in PILOT. Call"
            " the functions in pilot/session_overrides.py instead:"
        )
        for path, line, text in override_reads:
            print(f"  - {path}:{line}: {text}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
