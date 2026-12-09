"""Time each step of building a program, on one or more pyrung trees.

    python -I <bob plugin>/scripts/run.py --timeout 1800 -- \
        uv run python devtools/build_timing.py --tree main --tree . \
        --program tests/fixtures/tumbler --program ../ws/src/plc

The steps:

  import pyrung     ``import pyrung`` and ``import pyrung.click``
  import tags       the project's tags.py, which builds its ``TagMap``
  build Program     the project's main.py and its subroutines
  dataview          ``logic.dataview()``, which ClickNick's build calls
  TagMap.validate   ``mapping.validate(logic)``, the CLICK checks
  PLC()             ``PLC(logic)``
  first scan        ``runner.fork().step()``, as a project's run.py does

``--check`` also times ``logic.check()``, which ClickNick's Check Program runs.  The total
leaves it out.

--tree     a directory with src/pyrung (a worktree) or a git ref, whose src/ is exported with
           git archive.  Give it more than once to compare trees.  The default is this tree.
--program  a package folder that holds tags.py and main.py (``src/plc`` of a workspace), or a
           workspace folder that holds src/plc.  The default is tests/fixtures/tumbler.
--runs     how many times to build each program on each tree.  The table shows the median.
--wall     show wall time.  The table shows the CPU time of the build by default, because
           other work on the machine moves it much less.

Each build runs in a new process, so every import is cold.  The runs of the trees take turns,
so a busy machine slows each tree the same.  Each process has a time limit (--timeout) and a
memory limit (--mem-mb).  A process that goes over is ended, and the script stops with exit 1.
A build refuses to run if ``pyrung`` imports from outside the tree given.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import statistics
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any, NoReturn

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
STEPS = (
    "import pyrung",
    "import tags",
    "build Program",
    "dataview",
    "TagMap.validate",
    "PLC()",
    "first scan",
)
CHECK = "check()"


def die(message: str) -> NoReturn:
    print(f"build_timing: {message}", file=sys.stderr)
    sys.exit(2)


def export_ref(ref: str, cache: str) -> str:
    """Return a folder that holds the src/ of git ref *ref*."""
    sha = subprocess.run(
        ["git", "-C", REPO, "rev-parse", "--verify", ref + "^{commit}"],
        capture_output=True,
        text=True,
    )
    if sha.returncode:
        die(f"{ref!r} is neither a directory with src/pyrung nor a git ref")
    dest = os.path.join(cache, sha.stdout.strip())
    if not os.path.isdir(dest):
        archive = subprocess.run(
            ["git", "-C", REPO, "archive", "--format=tar", sha.stdout.strip(), "src"],
            capture_output=True,
            check=True,
        )
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(dest, filter="data")
    return dest


def package_dir(path: str) -> str:
    path = os.path.abspath(path)
    if os.path.isfile(os.path.join(path, "src", "plc", "main.py")):
        path = os.path.join(path, "src", "plc")
    if not all(os.path.isfile(os.path.join(path, name)) for name in ("tags.py", "main.py")):
        die(f"{path} holds no tags.py and main.py")
    return path


def run_child(src: str, package: str, opts: argparse.Namespace) -> dict[str, Any]:
    cmd = [sys.executable, "-I", os.path.abspath(__file__), "--child", src, package]
    cmd += ["--mem-mb", str(opts.mem_mb)]
    if opts.check:
        cmd.append("--check")
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=opts.timeout)
    except subprocess.TimeoutExpired:
        print(f"build_timing: {package} on {src} took over {opts.timeout} s", file=sys.stderr)
        sys.exit(1)
    if done.returncode:
        print(done.stdout, done.stderr, sep="\n", file=sys.stderr)
        print(f"build_timing: the build exited {done.returncode}", file=sys.stderr)
        sys.exit(1)
    return json.loads(done.stdout.strip().splitlines()[-1])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tree", action="append")
    ap.add_argument("--program", action="append")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--timeout", type=float, default=300.0, help="seconds per build")
    ap.add_argument("--mem-mb", type=int, default=3000, help="memory limit per build")
    ap.add_argument("--check", action="store_true", help="also time logic.check()")
    ap.add_argument("--wall", action="store_true", help="show wall time, not CPU time")
    opts = ap.parse_args()

    cache = os.path.join(tempfile.gettempdir(), "pyrung-build-timing")
    trees = []
    for spec in opts.tree or ["this tree"]:
        if spec == "this tree":
            root = REPO
        else:
            root = os.path.abspath(spec) if os.path.isdir(spec) else export_ref(spec, cache)
        if not os.path.isdir(os.path.join(root, "src", "pyrung")):
            die(f"{root} has no src/pyrung")
        trees.append((spec, os.path.join(root, "src")))
    default = os.path.join(REPO, "tests", "fixtures", "tumbler")
    packages = [package_dir(p) for p in opts.program or [default]]
    shown = (*STEPS, "total", CHECK) if opts.check else (*STEPS, "total")
    clock = "wall" if opts.wall else "cpu"

    print(f"python {sys.version.split()[0]}, {opts.runs} runs, median {clock} seconds")
    for package in packages:
        times: dict[str, list[dict[str, float]]] = {spec: [] for spec, _ in trees}
        peak: dict[str, float] = dict.fromkeys(times, 0.0)
        for _ in range(opts.runs):
            for spec, src in trees:
                run = run_child(src, package, opts)
                times[spec].append(run[clock])
                peak[spec] = max(peak[spec], run["peak MB"])
        print(f"\n{package}")
        # A worktree is shown by its folder name, because a full path makes the table too wide.
        labels = [os.path.basename(os.path.abspath(s)) if os.path.isdir(s) else s for s, _ in trees]
        width = max(12, *(len(label) + 2 for label in labels))
        print(f"  {'step':<16}" + "".join(f"{label:>{width}}" for label in labels))
        for step in shown:
            cells = []
            for spec, _ in trees:
                if step == "total":
                    values = [sum(run[s] for s in STEPS) for run in times[spec]]
                else:
                    values = [run[step] for run in times[spec]]
                cells.append(f"{statistics.median(values):>{width}.3f}")
            print(f"  {step:<16}" + "".join(cells))
        peaks = "".join(f"{peak[s]:>{width}.0f}" for s, _ in trees)
        print(f"  {'peak MB':<16}{peaks}", flush=True)


def child(src: str, package: str, mem_mb: int, check: bool) -> None:
    """Build *package* on the pyrung under *src* and print one JSON line of step times."""
    import importlib
    import types

    import psutil

    process = psutil.Process()
    peak = [0.0]

    def watch() -> None:
        while True:
            mb = process.memory_info().rss / 1048576
            peak[0] = max(peak[0], mb)
            if mb > mem_mb:
                print(f"build_timing: {mb:.0f} MB is over --mem-mb {mem_mb}", flush=True)
                os._exit(97)
            time.sleep(0.2)

    threading.Thread(target=watch, daemon=True).start()
    sys.path.insert(0, src)
    sys.path.insert(1, os.path.dirname(package))
    name = os.path.basename(package)
    # Register the package without running its __init__.py, which may import main.py and so
    # put the build of the Program into the import of tags.
    shell = types.ModuleType(name)
    shell.__path__ = [package]
    sys.modules[name] = shell

    # The CPU clock counts this thread only, so the memory watch is left out.
    times: dict[str, dict[str, float]] = {"wall": {}, "cpu": {}}
    clocks = {"wall": time.perf_counter, "cpu": time.thread_time}
    last = {kind: read() for kind, read in clocks.items()}

    def lap(step: str) -> None:
        for kind, read in clocks.items():
            now = read()
            times[kind][step] = now - last[kind]
            last[kind] = now

    import pyrung
    import pyrung.click

    lap("import pyrung")
    if not os.path.normcase(os.path.realpath(pyrung.__file__)).startswith(
        os.path.join(os.path.normcase(os.path.realpath(src)), "")
    ):
        die(f"pyrung came from {pyrung.__file__}, not from {src}")
    tags = importlib.import_module(f"{name}.tags")
    lap("import tags")
    logic = importlib.import_module(f"{name}.main").logic
    lap("build Program")
    logic.dataview()
    lap("dataview")
    tags.mapping.validate(logic)
    lap("TagMap.validate")
    runner = pyrung.PLC(logic)
    lap("PLC()")
    runner.fork().step()
    lap("first scan")
    if check:
        logic.check()
        lap(CHECK)
    print(json.dumps({**times, "peak MB": peak[0]}))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        child_args = argparse.ArgumentParser()
        child_args.add_argument("--child", nargs=2, metavar=("SRC", "PACKAGE"))
        child_args.add_argument("--mem-mb", type=int)
        child_args.add_argument("--check", action="store_true")
        parsed = child_args.parse_args()
        src, package = parsed.child
        child(src, package, parsed.mem_mb, parsed.check)
    else:
        main()
