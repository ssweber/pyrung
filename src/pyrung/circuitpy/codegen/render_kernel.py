"""Kernel function renderer — compiles a Program into a fast step function.

Reuses the same compile_rung() pipeline as the CircuitPy renderer but
wraps the output in a plain-Python function that reads/writes kernel
dicts instead of module-level globals backed by hardware I/O.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from types import CodeType
from typing import Any

from pyrung.circuitpy.codegen._constants import (
    _FAULT_ADDRESS_ERROR_TAG,
    _STORE_TYPE_HELPERS,
    _TYPE_DEFAULTS,
)
from pyrung.circuitpy.codegen._helpers import (
    _render_helper_defs,
    _render_index_helpers,
    _with_helper_deps,
)
from pyrung.circuitpy.codegen._util import (
    MAIN_RUNGS_FUNCTION,
    _global_line,
    _subroutine_symbol,
)
from pyrung.circuitpy.codegen.compile import compile_rungs
from pyrung.circuitpy.codegen.context import CodegenContext, describe_static_range
from pyrung.core.instruction import ForLoopInstruction, ReturnInstruction
from pyrung.core.kernel import BlockSpec, CompiledKernel, ForIterationsBeyondCap
from pyrung.core.memory_block import Block, BlockRange
from pyrung.core.program import Program
from pyrung.core.rung import Rung
from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME
from pyrung.core.tag import Tag
from pyrung.core.time_mode import dt_to_ns

# Code objects by kernel source, least recently used first. A code object is immutable.
# Each kernel runs the shared code in a namespace of its own, so kernels share no state
# through it. Runners on one program compile the same source, and so do how() forks with
# the same synthesis. That is why the cache is worth having.
MAX_CACHED_CODE = 4
_CODE_BY_SOURCE: dict[str, CodeType] = {}
_CODE_LOCK = threading.Lock()


def _code_of(source: str) -> tuple[CodeType, bool]:
    """Return the code object of the kernel source, and whether an earlier compile made it."""
    with _CODE_LOCK:
        code = _CODE_BY_SOURCE.pop(source, None)
        if code is not None:
            _CODE_BY_SOURCE[source] = code
            return code, True
    code = compile(source, "<kernel>", "exec", dont_inherit=True)
    with _CODE_LOCK:
        _CODE_BY_SOURCE[source] = code
        while len(_CODE_BY_SOURCE) > MAX_CACHED_CODE:
            _CODE_BY_SOURCE.pop(next(iter(_CODE_BY_SOURCE)))
    return code, False


# Maps the type of an object to what the materialized-tag walk does with it (see
# ``_kind_of``).
_SKIP, _TAG, _RANGE, _DICT, _MAPPING, _ITEMS, _OBJECT = range(7)
# Exact types the walk never looks inside.
_PLAIN_TYPES = frozenset({type(None), str, bytes, bytearray, int, float, bool})
# Exact container types push() may read twice.  A dict's views are among them.
_SEQUENCE_TYPES = frozenset({list, tuple, set, frozenset, type({}.keys()), type({}.values())})
_OBJECT_CLASS = object.__dict__["__class__"]


def _kind_is_per_type(cls: type) -> bool:
    """Return True if every instance of *cls* answers ``__class__`` and isinstance() alike.

    A proxy, or a class that overrides attribute lookup, may answer differently for each
    instance.
    """
    if cls.__getattribute__ is not object.__getattribute__:
        return False
    for base in cls.__mro__:
        if "__class__" in base.__dict__:
            return base.__dict__["__class__"] is _OBJECT_CLASS
    return False


def _kind_of(current: Any) -> int:
    if current is None:
        return _SKIP
    if isinstance(current, Tag):
        return _TAG
    if isinstance(current, (str, bytes, bytearray, int, float, bool, Block, Program)):
        return _SKIP
    if type(current) is BlockRange:
        return _SKIP
    if isinstance(current, BlockRange):
        return _RANGE
    if type(current) is dict:
        return _DICT
    if isinstance(current, Mapping):
        return _MAPPING
    if isinstance(current, tuple | list | set | frozenset):
        return _ITEMS
    return _OBJECT


def _collect_materialized_tag_names(
    program: Program,
    ctx: CodegenContext | None = None,
) -> frozenset[str]:
    """Return the set of non-system tag names materialized in the program graph.

    ``BlockRange`` objects intentionally retain their owning ``Block``.  Walking
    into that block would make the result depend on ``Block._tag_cache`` and on
    whether compilation has already expanded static ranges.  For state seeding,
    only concrete ``Tag`` objects that appear in the program graph should count.

    A rung points back to the program that bound it (``_site_owner``). The walk stops
    there, so the names do not depend on which analyses of the program have run. The
    rungs and subroutines that it starts from are the program's own.

    The walk asks what each type is once. It skips a container of plain values without
    queueing the values. It finds the same names as a walk that queues every item.
    """

    found: set[str] = set()
    visited: set[int] = set()
    queue: list[Any] = []
    queue.extend(program.rungs)
    for subroutine_rungs in program.subroutines.values():
        queue.extend(subroutine_rungs)
    kinds: dict[type, int] = dict.fromkeys(_PLAIN_TYPES, _SKIP)

    def push(items: Any) -> None:
        # push() reads the items twice only if their container type is in _SEQUENCE_TYPES.
        # Those types return the same items each time. push() reads any other iterable once.
        if type(items) not in _SEQUENCE_TYPES:
            queue.extend(items)
        elif not _PLAIN_TYPES.issuperset(map(type, items)):
            queue.extend(items)

    while queue:
        current = queue.pop()
        cls = type(current)
        kind = kinds.get(cls)
        if kind is None:
            kind = _kind_of(current)
            if _kind_is_per_type(cls):
                kinds[cls] = kind
        if kind == _SKIP:
            continue
        if kind == _TAG:
            if current.name not in SYSTEM_TAGS_BY_NAME:
                found.add(current.name)
            continue
        if kind == _RANGE:
            layout = (
                ctx.static_range_layout(current)
                if ctx is not None
                else describe_static_range(current)
            )
            if not layout.uses_backing_storage:
                queue.extend(layout.tags)
            continue

        current_id = id(current)
        if current_id in visited:
            continue
        visited.add(current_id)

        if kind == _DICT:
            push(current.keys())
            push(current.values())
        elif kind == _MAPPING:
            queue.extend(current.keys())
            queue.extend(current.values())
        elif kind == _ITEMS:
            push(current)
        elif hasattr(current, "__dict__"):
            push(vars(current).values())
        elif hasattr(current, "__slots__"):
            for slot in current.__slots__:
                if slot in {"__weakref__", "__dict__"}:
                    continue
                if hasattr(current, slot):
                    queue.append(getattr(current, slot))

    return frozenset(found)


def _no_clock() -> float:
    return 0.0


def compile_kernel(
    program: Program,
    *,
    force_rung_enable: bool = False,
    blockless: bool = False,
    proof_metadata: bool = False,
    split_after: int | None = None,
    timings: dict[str, float] | None = None,
) -> CompiledKernel:
    """Compile a Program into a fast in-process replay kernel.

    ``split_after`` (a rung count) emits a second ``pre_step_fn`` covering the
    leading rungs — the synthesis ``plant`` pass — so the caller can drain inputs
    *between* the two passes (the plant reads the previous commit, the input-read
    phase).  ``None`` ⇒ a single ``step_fn`` for the whole program.

    The jit counters pass ``timings`` to receive the seconds that each step took.
    """
    clock = time.perf_counter if timings is not None else _no_clock
    started = clock()
    ctx = CodegenContext.for_kernel(
        program,
        force_rung_enable=force_rung_enable,
        blockless=blockless,
        proof_metadata=proof_metadata,
    )
    source = _render_kernel_source(ctx, split_after=split_after)
    rendered = clock()

    namespace: dict[str, Any] = {
        **ctx.function_objects,
        **ctx.function_constants,
        "_dt_to_ns": dt_to_ns,
        # A proof_metadata kernel raises this when a For runs past the facts' iteration cap.
        "_ForIterationsBeyondCap": ForIterationsBeyondCap,
        "_for_cap_sites": tuple(ctx.for_cap_sites),
    }
    code, reused = _code_of(source)
    compiled = clock()
    exec(code, namespace)  # noqa: S102
    executed = clock()
    step_fn = namespace["_kernel_step"]
    pre_step_fn = namespace.get("_kernel_step_pre")

    indirect_block_info: dict[str, tuple[str, int, int, frozenset[int]]] = {}
    for block_id in ctx.used_indirect_blocks:
        symbol = ctx.block_symbols[block_id]
        binding = ctx.block_bindings[block_id]
        static_addrs = frozenset(
            addr for _name, (bid, addr) in ctx.tag_block_addresses.items() if bid == block_id
        )
        indirect_block_info[symbol] = (
            binding.block.name,
            binding.start,
            binding.end,
            static_addrs,
        )

    block_specs = _build_block_specs(ctx)
    built = clock()
    materialized = _collect_materialized_tag_names(program, ctx)
    walked = clock()

    kernel = CompiledKernel(
        step_fn=step_fn,
        pre_step_fn=pre_step_fn,
        calls_functions=bool(ctx.function_objects),
        referenced_tags=dict(ctx.referenced_tags),
        block_specs=block_specs,
        # Edge contacts keep their memory per site in ``memory`` (``_edge:e{N}``).
        # Nothing reads a previous-scan tag copy.
        edge_tags=set(),
        source=source,
        blockless=blockless,
        has_io_gaps=ctx.has_io_gaps,
        indirect_block_info=indirect_block_info,
        materialized_tag_names=materialized,
        timer_unit_ns=dict(ctx.timer_unit_ns),
    )
    if timings is not None:
        timings["source"] = rendered - started
        if not reused:
            timings["python compile"] = compiled - rendered
        timings["exec"] = executed - compiled
        timings["build"] = built - executed + clock() - walked
        timings["materialized tags"] = walked - built
    return kernel


def _build_block_specs(ctx: CodegenContext) -> dict[str, BlockSpec]:
    specs: dict[str, BlockSpec] = {}
    for binding in sorted(
        ctx.emitted_bindings(),
        key=lambda b: (ctx.block_symbols[b.block_id], b.block_id),
    ):
        symbol = ctx.block_symbols[binding.block_id]
        compact = ctx.compact_block_map.get(binding.block_id)
        addresses = (
            sorted(compact) if compact is not None else list(range(binding.start, binding.end + 1))
        )
        tags = [binding.block._get_tag(addr) for addr in addresses]
        tag_names = [t.name for t in tags]
        if not tag_names:
            continue
        for tag in tags:
            ctx.referenced_tags.setdefault(tag.name, tag)
        specs[symbol] = BlockSpec(
            symbol=symbol,
            size=len(tag_names),
            default=_TYPE_DEFAULTS[binding.tag_type],
            tag_type=binding.tag_type,
            tag_names=tuple(tag_names),
        )
    return specs


def _render_kernel_source(ctx: CodegenContext, *, split_after: int | None = None) -> str:
    """Return the source that a kernel runs.

    A kernel calls each function itself, so the function's text is not run.
    """
    sub_fn_lines = _compile_subroutines(ctx)
    rungs = ctx.program.rungs
    if split_after is None:
        pre_body: list[str] | None = None
        main_body = _compile_main_body(ctx, rungs, sub_fn_lines)
    else:
        # Split the scan into a leading ``plant`` pre-pass and the main pass.  Both
        # compile against the *same* ctx (symbols already assigned over the whole
        # program in ``for_kernel``), so referenced tags / blocks / edge tags are
        # the correct union; only the rung bodies differ.  Each renders its own
        # load→run→flush, so a drain between the two passes is visible to the main
        # pass (it re-reads the tags dict).
        pre_body = _compile_rung_body(ctx, rungs[:split_after], "_kernel_step_pre")
        main_body = _compile_main_body(ctx, rungs[split_after:], sub_fn_lines)

    head: list[str] = []
    head.extend(_render_imports(ctx))
    head.extend(_render_helper_defs(_with_helper_deps(ctx.used_helpers), kernel=ctx.kernel_runtime))
    head.extend(_render_indirect_helpers(ctx))
    tail: list[str] = []
    tail.extend(_render_declarations(ctx))
    tail.extend(sub_fn_lines)
    if pre_body is not None:
        tail.extend(_render_step_function(ctx, pre_body, fn_name="_kernel_step_pre"))
    tail.extend(_render_step_function(ctx, main_body))
    source = "\n".join([*head, *tail]).rstrip() + "\n"
    return source


# -- Compilation (populates ctx side-effects) --------------------------------


def _compile_subroutines(ctx: CodegenContext) -> list[str]:
    lines: list[str] = []
    for sub_name in ctx.subroutine_names:
        fn_name = _subroutine_symbol(sub_name)
        lines.extend(_compile_scope_function(ctx, ctx.program.subroutines[sub_name], fn_name))
    return lines


def _compile_scope_function(ctx: CodegenContext, rungs: list[Any], fn_name: str) -> list[str]:
    """Return the lines of a function that runs *rungs*, as a call instruction calls it."""
    ctx.function_globals[fn_name] = set()
    ctx.set_current_function(fn_name)
    body = compile_rungs(rungs, fn_name, ctx, indent=4)
    ctx.set_current_function(None)
    globals_needed = ctx.globals_for_function(fn_name)
    if ctx.blockless:
        globals_needed = [name for name in globals_needed if name not in {"_mem", "_prev"}]
    globals_line = _global_line(globals_needed, indent=4)
    if ctx.blockless:
        lines = [f"def {fn_name}(tags, _mem, _prev, dt):"]
    elif ctx.kernel_runtime:
        lines = [f"def {fn_name}(tags):"]
    else:
        lines = [f"def {fn_name}():"]
    if globals_line is not None:
        lines.append(globals_line)
    if body:
        lines.extend(body)
    else:
        lines.append("    pass")
    lines.append("")
    return lines


def _compile_main_body(
    ctx: CodegenContext, rungs: list[Any], function_lines: list[str]
) -> list[str]:
    """Return the step's lines for the main rungs.

    An ``end_early()`` compiles to a ``return``, and so do the ``undecoded()`` and
    ``as_drawn()`` markers.  A ``return`` in the step would skip the lines that write the
    tags back.  So when the rungs hold one, they go in a function of their own, added to
    *function_lines*, and the step calls it.
    """
    if not _rungs_end_early(rungs):
        return _compile_rung_body(ctx, rungs, "_kernel_step")
    function_lines.extend(_compile_scope_function(ctx, rungs, MAIN_RUNGS_FUNCTION))
    ctx.function_globals["_kernel_step"] = set()
    if ctx.blockless:
        return [f"    {MAIN_RUNGS_FUNCTION}(tags, _mem, _prev, dt)"]
    return [f"    {MAIN_RUNGS_FUNCTION}(tags)"]


def _rungs_end_early(items: Any) -> bool:
    """Return True if a return sits in *items*, in a branch or in a loop body.

    In main, the return is an ``end_early()`` or a marker.
    """
    for item in items:
        if isinstance(item, ReturnInstruction):
            return True
        if isinstance(item, Rung) and _rungs_end_early(item._execution_items):
            return True
        if isinstance(item, ForLoopInstruction) and _rungs_end_early(item.body):
            return True
    return False


def _compile_rung_body(ctx: CodegenContext, rungs: list[Any], fn_name: str) -> list[str]:
    ctx.function_globals[fn_name] = set()
    ctx.set_current_function(fn_name)
    body = compile_rungs(rungs, fn_name, ctx, indent=4)
    ctx.set_current_function(None)
    return body


# -- Source rendering ---------------------------------------------------------


def _render_imports(ctx: CodegenContext) -> list[str]:
    lines: list[str] = []
    needs_math = (
        "_render_text_from_numeric" in ctx.used_helpers
        or "_parse_pack_text_value" in ctx.used_helpers
        or "_store_copy_value_to_type" in ctx.used_helpers
        or "_calc_math_isfinite" in ctx.used_helpers
        or "_math_func" in ctx.used_helpers
        or "_hex_div" in ctx.used_helpers
        or bool(ctx.used_helpers & set(_STORE_TYPE_HELPERS.values()))
        or "_store_word_clamped" in ctx.used_helpers
    )
    needs_struct = (
        "_int_to_float_bits" in ctx.used_helpers
        or "_float_to_int_bits" in ctx.used_helpers
        or "_computed_real" in ctx.used_helpers
        or "_parse_pack_text_value" in ctx.used_helpers
    )
    needs_re = "_parse_pack_text_value" in ctx.used_helpers
    if needs_math:
        lines.append("import math")
    if needs_re:
        lines.append("import re")
    if needs_struct:
        lines.append("import struct")
    if lines:
        lines.append("")
    return lines


def _render_indirect_helpers(ctx: CodegenContext) -> list[str]:
    lines: list[str] = []
    fault_sym = ctx.symbol_if_referenced(_FAULT_ADDRESS_ERROR_TAG)
    for binding in sorted(
        (ctx.block_bindings[bid] for bid in ctx.used_indirect_blocks),
        key=lambda b: ctx.index_helper_name(b.block_id),
    ):
        # The flag is an array cell when a pointer indexes SC.  A cell needs no ``global``.
        fault_global = fault_sym if _FAULT_ADDRESS_ERROR_TAG in ctx.scalar_tags else None
        lines.extend(_render_index_helpers(ctx, binding, fault_sym, fault_global))
    return lines


def _render_declarations(ctx: CodegenContext) -> list[str]:
    lines: list[str] = []
    for tag_name in sorted(ctx.scalar_tags):
        tag = ctx.scalar_tags[tag_name]
        symbol = ctx.symbol_table[tag_name]
        lines.append(f"{symbol} = {tag.default!r}")

    if ctx.blockless:
        for binding in sorted(
            ctx.emitted_bindings(),
            key=lambda b: (ctx.block_symbols[b.block_id], b.block_id),
        ):
            tag_names = ctx.block_layout_tag_names(binding.block_id)
            if not tag_names:
                continue
            lines.append(f"{ctx.block_name_tuple_symbol(binding.block_id)} = {tag_names!r}")
    else:
        for binding in sorted(
            ctx.emitted_bindings(),
            key=lambda b: (ctx.block_symbols[b.block_id], b.block_id),
        ):
            compact = ctx.compact_block_map.get(binding.block_id)
            if compact is not None:
                size = len(compact)
            else:
                size = binding.end - binding.start + 1
            if size == 0:
                continue
            symbol = ctx.block_symbols[binding.block_id]
            default = _TYPE_DEFAULTS[binding.tag_type]
            lines.append(f"{symbol} = [{default!r}] * {size}")

    lines.extend(["_mem = {}", "_prev = {}", ""])
    return lines


def _render_step_function(
    ctx: CodegenContext, main_body: list[str], *, fn_name: str = "_kernel_step"
) -> list[str]:
    all_symbols: set[str] = set()
    scalar_symbols = sorted(ctx.symbol_table[n] for n in ctx.scalar_tags)
    all_symbols.update(scalar_symbols)
    all_symbols.update({"_mem", "_prev"})

    active_block_bindings = []
    for binding in sorted(
        ctx.emitted_bindings(),
        key=lambda b: (ctx.block_symbols[b.block_id], b.block_id),
    ):
        if ctx.blockless:
            tag_names = ctx.block_layout_tag_names(binding.block_id)
            if tag_names:
                all_symbols.add(ctx.block_name_tuple_symbol(binding.block_id))
            continue
        compact = ctx.compact_block_map.get(binding.block_id)
        if compact is not None and len(compact) == 0:
            continue
        active_block_bindings.append(binding)
        all_symbols.add(ctx.block_symbols[binding.block_id])

    lines: list[str] = [f"def {fn_name}(tags, blocks, memory, prev, dt):"]
    globals_line = _global_line(sorted(all_symbols), indent=4)
    if globals_line is not None:
        lines.append(globals_line)

    for tag_name in sorted(ctx.scalar_tags):
        symbol = ctx.symbol_table[tag_name]
        lines.append(f"    {symbol} = tags[{tag_name!r}]")

    if not ctx.blockless:
        for binding in active_block_bindings:
            symbol = ctx.block_symbols[binding.block_id]
            lines.append(f"    {symbol} = blocks[{symbol!r}]")

    lines.extend(
        [
            "    _mem = memory",
            "    _prev = prev",
            '    memory["_dt"] = dt',
        ]
    )

    if main_body:
        lines.extend(main_body)
    else:
        lines.append("    pass")

    for tag_name in sorted(ctx.scalar_tags):
        symbol = ctx.symbol_table[tag_name]
        lines.append(f"    tags[{tag_name!r}] = {symbol}")

    lines.append("")
    return lines
