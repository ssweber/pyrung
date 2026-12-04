# CLICK Conformance

pyrung aims to do what a CLICK does. The conformance suite checks that. It is a set of small ladder programs that run the same way on pyrung and on a real CLICK. The expected answer is always what the CLICK does.

!!! warning "A simulator, not a substitute for testing"
    The conformance results come from one CPU (a C2-03CPU with CLICK V4.00), and yours may differ in ways the suite doesn't reach. The [known differences](#where-pyrung-knowingly-differs) are listed. Test on the real machine, with proper safeguards, before anything interacts with people. pyrung and ClickNick are independent projects, not affiliated with or endorsed by AutomationDirect.

## What a case is

A case is one sentence and a small ladder that proves it.

> A counter counts the rising edges of its rung, not the scans it is true. A bit on for scans 2..3 and 5..7 counts 2.

The ladder works out its own answer and writes it to a DS register. The test harness starts the case over Modbus, waits, and reads the register back. The harness sees only registers, so the same case runs unchanged in three places.

| Where it runs | What it checks |
|---|---|
| A pyrung `PLC`, stepped scan by scan | pyrung gives the expected answer |
| pyrung's soft PLC, over Modbus | the answer survives the Modbus server |
| A real CLICK, over Modbus | the expected answer is what a CLICK does |

The generated P1AM-200 code runs the same cases on a desktop Python.

## Confirmed on a CLICK

A case is confirmed when it passes on a real CLICK. The suite records the pass with a hash of the case's ladder. Changing the sentence, the ladder or the expected answer makes the case unconfirmed until it passes on a CLICK again.

A case that is not confirmed still runs against pyrung on every test run. Its expected answer is a hypothesis until a CLICK answers.

## Where the suite stands

pyrung 0.17.0 has 419 cases. The CLICK is a C2-03CPU with CLICK V4.00.

| State of a case | Cases |
|---|---:|
| Passed on the CLICK as it is written now | 395 |
| Records what the CLICK reads | 7 |
| Not yet run on the CLICK as it is written now | 13 |
| Cannot run on a CLICK | 4 |
| **Total** | **419** |

A case in the second row asks the CLICK an open question, such as what survives a power cycle. Its expected range holds every answer, so a pass proves nothing. The suite records what the CLICK read instead.

The cases are spread over these areas.

| Area | Cases |
|---|---:|
| How a rung solves | 32 |
| Comparisons | 7 |
| Coils and the timed Out coil types | 36 |
| Timers and counters | 39 |
| Copy, block copy, pack and text | 65 |
| Math | 60 |
| Drums, shift and search | 99 |
| Subroutines and For loops | 30 |
| System bits, fault flags and power-up | 50 |
| Modbus addressing | 1 |

## Lenient files, strict build, faithful Simulator

Files are lenient so an existing project keeps working. The build is strict so new code does what it says.

- **Files.** The CLICK import, the CLICK export and laddercodec take what CLICK's editor saves. An existing project round-trips unchanged.
- **The build.** When a CLICK would turn what you wrote into something else, pyrung refuses. `copy("Ā", txt[1])` raises an error that says `A Char tag holds one Windows-1252 character`. See [Text memory](../dialects/click.md#text-memory-txt).
- **The Simulator.** It copies CLICK's quirks on purpose, because its job is to predict the PLC. CLICK reads `DH1 OR DH2 AND DH3` from the left, so with 6, 3 and 8 it gives 0. Python reads `&` first, so `math(DH[1] | DH[2] & DH[3], DH[4])` gives 6. Write `math((DH[1] | DH[2]) & DH[3], DH[4])` to get CLICK's 0. `copy("€", txt[1])` stores 80h.
- **What no CLICK has confirmed.** When the CLICK import reads a formula whose operator order no CLICK has confirmed, pyrung applies its own reading and warns. The warning asks you to add brackets in CLICK.

The suite records the quirks the Simulator copies. [Where pyrung knowingly differs](#where-pyrung-knowingly-differs) lists the few it does not.

## Where pyrung knowingly differs

Eight cases record two known differences.

- pyrung keeps a `Real` at 64 bits. A CLICK REAL is a 32-bit float. See [Math](../instructions/math.md).
- A copy through a pointer past the end of the DD bank writes to memory on a CLICK. pyrung has no memory there and drops the write.

## What the suite does not reach

- `send` and `receive`. They need a second Modbus device.
- Interrupts, PID and the high-speed instructions. pyrung does not have them.
- Any CPU other than the one above. Yours may differ.
- Exact timer counts over Modbus. A CLICK's scan time is its own, so a case about time expects a range there.

## Run it

From a clone of the repository:

```bash
make test-conformance                    # against pyrung's soft PLC
make test-conformance PLC=192.168.1.10   # against a real CLICK
```

Each run prints one line per case, marked `confirmed` or `unconfirmed`, then the totals.

The CLICK must already hold the suite's ladder. `make conformance-export OUT=dir` writes it as CLICK projects. To put the rungs in `dir` into CLICK, use ClickNick's Review Changes. See [ClickNick's help](https://pyrung.com/clicknick/help/#review-changes). The suite is larger than the 8,000 steps one CLICK project holds, so it goes into CLICK in parts.

Use a CLICK with nothing wired to it. The suite writes to the PLC's memory.
