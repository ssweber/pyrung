"""Benchmark and profile the scans of a PackML program.

The default case steps one runner in the interpreter, with its history.

Usage:
    uv run python bench/bench_scan.py
    uv run python bench/bench_scan.py --engine all
    uv run python bench/bench_scan.py --engine replay --profile --scans 500
    uv run python bench/bench_scan.py --profile --scans 500
"""

from __future__ import annotations

import argparse
import cProfile
import gc
import math
import pstats
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from examples.packml_bench import logic
from pyrung.circuitpy.codegen import compile_kernel
from pyrung.core import PLC, CompiledPLC


def _new_runner() -> PLC:
    # Keep every state, so that dropping old ones takes no part in the measurement.
    return PLC(logic, history_budget=math.inf)


def _time_plain(scans: int) -> float:
    plc = _new_runner()
    plc.run(20)
    gc.collect()
    gc.disable()
    try:
        start = time.perf_counter()
        plc.run(scans)
        return (time.perf_counter() - start) * 1_000_000 / scans
    finally:
        gc.enable()


def _measure_scans(run: Callable[[int], object], scans: int) -> float:
    gc.collect()
    gc.disable()
    try:
        start = time.perf_counter()
        run(scans)
        return (time.perf_counter() - start) * 1_000_000 / scans
    finally:
        gc.enable()


def _time_compiled(scans: int) -> float:
    compiled = compile_kernel(logic)
    plc = CompiledPLC(logic, compiled=compiled)
    plc.run(20)
    return _measure_scans(plc.run, scans)


def _time_replay(scans: int) -> float:
    compiled = compile_kernel(logic)
    plc = CompiledPLC(logic, compiled=compiled)
    for _ in range(20):
        plc.step_replay()

    def run(count: int) -> None:
        for _ in range(count):
            plc.step_replay()

    return _measure_scans(run, scans)


def _time_kernel(scans: int) -> float:
    compiled = compile_kernel(logic)
    kernel = compiled.create_kernel()

    def step() -> None:
        compiled.step_fn(kernel.tags, kernel.blocks, kernel.memory, kernel.prev, 0.010)
        kernel.capture_prev(compiled.edge_tags)
        kernel.advance(0.010)

    for _ in range(20):
        step()

    def run(count: int) -> None:
        for _ in range(count):
            step()

    return _measure_scans(run, scans)


def _profile(engine: str, scans: int, lines: int) -> None:
    if engine == "interpreted":
        plc = _new_runner()
        plc.run(20)
        run = plc.run
    elif engine == "compiled":
        plc = CompiledPLC(logic, compiled=compile_kernel(logic))
        plc.run(20)
        run = plc.run
    elif engine == "replay":
        plc = CompiledPLC(logic, compiled=compile_kernel(logic))
        for _ in range(20):
            plc.step_replay()

        def run(count: int) -> None:
            for _ in range(count):
                plc.step_replay()

    else:
        raise ValueError("profiling supports interpreted, compiled, or replay")

    profiler = cProfile.Profile()
    profiler.enable()
    run(scans)
    profiler.disable()
    pstats.Stats(profiler).strip_dirs().sort_stats("cumulative").print_stats(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scans", type=int, default=2_000, help="scans per measured runner")
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument(
        "--engine",
        choices=("interpreted", "compiled", "replay", "kernel", "all"),
        default="interpreted",
        help="execution layer to benchmark",
    )
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--lines", type=int, default=40, help="profile rows to print")
    args = parser.parse_args()

    if args.scans < 1 or args.repeats < 1:
        parser.error("--scans and --repeats must be positive")

    if args.profile:
        if args.engine in ("all", "kernel"):
            parser.error("--profile requires interpreted, compiled, or replay")
        _profile(args.engine, args.scans, args.lines)
        return

    timers = {
        "interpreted": _time_plain,
        "compiled": _time_compiled,
        "replay": _time_replay,
        "kernel": _time_kernel,
    }
    for label in timers if args.engine == "all" else (args.engine,):
        samples = [timers[label](args.scans) for _ in range(args.repeats)]
        print(f"{label}: {[round(sample, 1) for sample in samples]} us/scan")
        print(f"median={statistics.median(samples):.1f} us/scan min={min(samples):.1f} us/scan")


if __name__ == "__main__":
    main()
