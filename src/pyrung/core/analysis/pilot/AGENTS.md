# `pilot/` — steer a PLC fork toward a target

PILOT answers `PLC.how(...)`: from the PLC's current state, what safe,
evidence-backed input changes, waits, and temporary guarded holds can make the
requested condition true?

PILOT is an online controller, not a stored-plan executor. It repeatedly reads
the current world, chooses one immediate action, tries it on a disposable fork,
and learns from the result. Static analysis proposes; executed PLC scans are the
oracle.

Use WWTD — *what would the tech do?* — as the first-principles check: read the
ladder and trend first, make the smallest reversible intervention, then observe
what the program actually did.

Module docstrings are the source of truth for local responsibilities. This file
only records the cross-cutting contracts that are difficult to recover from one
module.

## Public contract

- PILOT never drives the caller's PLC. It works on forks.
- A drive's forks carry the session's forces and pending patches
  (`fork_with_pilot_rungs`), so a plan holds on the session as it is. Those are
  not the plan's steps. A plan that needs a force off says so as its first step
  (`restart.try_release`); the public `PLC.fork()` still starts clean.
- Only `session_overrides.py` reads a PLC's forces and pending patches, or
  replaces them directly.
  The rest of PILOT reads the `SessionOverrides` copy that it returns.
  `devtools/semantic_lint.py` flags a direct read anywhere else in PILOT.
- `PlanStatus.REACHED` carries the reached fork. Its scan log and synthesis
  holds are the replayable witness; replay does not re-plan.
- Once a drive reaches, `trim.py` runs it again from the anchor with each hold
  left out, then as a plain Set, and keeps the simpler run when it reaches on the
  same scan with nothing avoided. The kept run is the plan's fork, so text and
  replay stay one recording. The per-scan holds come from the fork's epochs (each
  compiled hold carries the PilotRungs it was built from), not from `hold_log`,
  which keeps reverted installs too. Each wait of a try arms the avoid checks
  where it starts and judges every member where it ends, so a member true at
  the anchor is watched again once the plan has left it. An avoid check raising
  on a try's state ends that try only: the state is not the returned plan's. A
  release (a hold of False) is tried as a Set before a drop, so a momentary
  command stays let go of. A person can't make two moves less than a second
  apart (`_HUMAN_FLOOR_S`), so a Set isn't tried when another printed Set
  comes less than a second before or after it. Sets on one scan count as one
  move. The hold is then tried only as a drop, as for an input that can't be
  Set, so a release may be dropped and its command stay pressed. A one-rung
  install's lever notes move to its Set; a noted install of several rungs is
  not trimmed. The text hides a patch of a held input (`_controlled_at`), so a
  hold whose input the recording patches to its value where it goes in is only
  ever that Set, or stays when that Set comes too soon. One whose input is
  patched on another scan it is in stays.
- `PlanStatus.CANNOT_REACH` requires a proof of incompatibility or
  unreachability, over every write to the tags involved and not one traced route
  (`static_proofs.py`). What a proof cannot enumerate is `STOPPED`. Two writes it
  does not see yet: a text Copy spilling past its first slot from a tag source, and
  a block write onto a plain tag named like the slot.
- `PlanStatus.STOPPED` means PILOT exhausted its bounded supply of safe,
  evidence-backed actions. It is not a proof that no path exists.
- `Plan.journal`, `journey`, and the event stream explain the drive. They do not
  determine the verdict.
- A multi-target `how(A, B, ...)` succeeds only when all targets hold in one
  final committed state. One drive carries their conjunction through every
  fresh read and verification. There is no sequence of target waypoints; a
  satisfied member may temporarily become false on the way to the joint goal.
- `pilot_events()` is currently a single-target diagnostic stream;
  `pilot_how()` also accepts conjunctive goals.
- `avoid=` constrains route selection, applied actions, transient execution
  states, and retained landing states. `unlink=` deliberately makes named
  harness feedback steerable for fault injection.

The public `how()` docstring calls the result an input-change sequence, not a
minimum one (the pre-v0.11 BFS engine did return shortest paths). Internally,
PILOT uses deterministic preference and bounded search rather than an evident
global shortest-path proof. Do not strengthen or rely on global optimality
without making that contract and proof explicit.

## Authority chain

```text
current World + durable Knowledge
              |
              v
 trace/read candidates --proposal--> Orientation --one result--> Bearing
                                                               or typed request
              ^                                                   |
              |                                                   v
      apply observations <--- verify <--- ExecutionReceipt <--- forked execution
                                    |              |
                                    | accepted     | rejected
                                    v              v
                            atomic World adopt   discard fork
                                    |
                                    v
                         progress / recovery policy
                         | retain       | restore
                         v              v
                    fresh read     checkpoint World
```

There are three separate decisions:

1. **What can be tried next?** Orientation reads the current world and returns
   one `Bearing`, a typed evidence/research request, or `Stuck`.
2. **Did the attempt produce trustworthy local evidence?** Execution is frozen
   into an `ExecutionReceipt`; verification applies the ordered acceptance
   gates.
3. **Did the accepted result become durable progress?** Post-commit progress
   policy may retain it, hold a departure pending, investigate it, or restore a
   checkpoint.

Do not merge these judgments. In particular, verification acceptance is
eligibility for atomic adoption, not a promise that the adopted world will be
retained.

## Fresh reads, never executable suffixes

`Compass.orient()` is an observational current-world read. Candidate building
creates one immutable `CandidateRead`/`OrientationRead` for that world, and
ordinary and WorkingTheory lowering consume that same read.

A `Bearing` authorizes exactly one immediate act. Its world key, objective,
policy, prerequisites, and effect expectation belong to that read. Execution
must reject a stale Bearing. After any observation, execution, correction, or
restore, return to Compass and read again.

`ReadIdentity` binds that authority to the exact execution state, input
configuration, synthesis, and navigation knowledge. The projected search key
can alias accumulator values and is insufficient for freshness. Read identity
is ephemeral; never use its Epoch/clock identity for cycle detection or retain
it as recovery state. A disposable exploratory clone explicitly binds its own
trial identity and supplies evidence only.

Joint-goal input supports are static preferences for the current trace. They
do not exclude detours, create holds, or survive as a selected route. Public
goal conjunction is a condition on the retained landing, not a requirement
that sibling producers read each other's targets in the same scan.

Never retain a route suffix, candidate cursor, future Bearing, executable
callable, fork, or World as recovery/theory state. Reporting provenance may
describe an earlier route, but it must not constrain a later read.

Static uncertainty should usually leave a frontier or request evidence. It
must not manufacture action authority. Conversely, an action proposed by
static or learned evidence still needs physical execution and the same
verification gates.

Effect accountability and proposal admission are orthogonal. An
`EffectExpectation` says what producer result the act promises;
`ExpectationExemption.UNRESOLVED_EFFECT` only says that no such promise is
available. Every executable Bearing also carries an `AdmissionBasis` naming
why the execution is worth attempting: a producer expectation, channel
heading, crossing fidelity, direct target satisfaction, learned transition,
program input/continuation, activation predecessor, entry/intrascan evidence,
or an exact WorkingTheory requirement. `EXPLORATORY` proposals are never
admitted as ordinary Bearings. At their declared precedence slot, Compass may
first return one bounded `ExploratoryTrialRequest`: the kernel runs its Bearing
on a cloned World, commits only navigation observations, and cannot adopt or
recover that fork. A later fresh read may turn those observations into an
evidence-backed Bearing. Once that world's probe budget is exhausted, Compass
continues considering lower-precedence evidence-backed proposals and otherwise
returns a detached `GuidanceRequest` for an external guidance layer.

Before returning external guidance, `guidance.py` performs a bounded survey
of current-scan assignments over relevant declared steerable inputs. It tries
single assignments, then simultaneous pairs, from the same exact source. The
prover's compiled snapshot machinery screens at most 64 evaluations; ordinary
forked control/intervention scans confirm useful effects. There is no successor
queue, accumulated route, or adopted survey fork. Confirmed observations return
to Compass for a fresh read and normal Bearing admission. Exhaustion remains
`STOPPED`, never a proof of unreachability.

Trace is the common happy-path instrument, not the fallback owner. One
`CandidateRead` collects the applicable cheap current-world readings; ordinary
act proposers are considered in one declared precedence and every nominated
act crosses the same activation, requirement, and nogood gate. WorkingTheory
may instead declare an exact causal question. If that question consults
ordinary steering more than once, Orientation lazily computes and reuses one
ordinary disposition from the same read. A genuinely different producer
frontier remains a new subgoal World and therefore gets its own read.
Fork-consuming instruments remain typed, bounded requests.

An actionless read authorizes program motion only through a positive
`ContinuationRead`, currently an exact prerequisite, self-advancing frontier,
ready writer, or satisfied trace awaiting its writer. A self-advancing frontier
is either an advance profile on the leaf or, where the trace stops at a
program-written numeric value, an unchanged four-scan projection
(`read_frontier_motion`) in which that value only closes on the traced one: a
Math fed its own result reads like a timer. Absence of a diagnosis
does not authorize motion. Orientation lowers positive evidence to the named
`ProgramContinuation` act; its `seek` and `settle` modes reuse the bounded coast
mechanics and ordinary verification gates without representing the decision as
an ambient terminal fallback. A genuinely unresolved read returns an evidence
request or `Stuck` for an external guidance layer.

`BearingCoast` and `ProgramContinuation` are distinct navigation decisions.
`CoastReceipt` is lower-level physical execution evidence shared by both; its
name does not grant navigation authority. Compass retains only the typed
`ProgramContinuationObservation` needed to select `settle` after `seek`.

## World, knowledge, and rollback

`_PilotState` deliberately separates two kinds of state.

**`_World` is revertible executable truth:**

- the current PLC fork;
- committed acts and replay steps;
- active `PilotRung` overlay;
- trend and productive-dwell accounting.

A checkpoint restores these together. Never restore only the PLC while
leaving its operation journal or overlay behind.

**Knowledge survives rollback:**

- Compass observations, transitions, nogoods, probes, and coast receipts;
- active requirements and expectation/effect receipts;
- WorkingTheory lifecycle facts;
- earned-work and departure evidence;
- the append-only `journey` and other diagnostics.

This is why an attempted world can be discarded while the evidence learned
from it remains. `Compass.apply(...)` is the navigation-knowledge mutation
boundary. WorkingTheory facts enter through their reducer/recording boundary.
Readers and renderers do not mutate either store.

## Physical time and receipt identity

Scan numbers alone are not historical identity. Every executed span belongs to
the immutable `Epoch` that ran it, and rollback sources belong to exact
checkpoint owners. Use `EpochRef`, `CheckpointRef`, exact boundaries, and
receipts rather than reconstructing ownership from integers or current state.
Ambiguous or missing ownership fails closed.

`ExecutionReceipt` is the physical truth for one steer/run/observe cycle. It
owns the before/after snapshots, epoch-owned kernel spans, configurations,
coast timeline, stop boundary, effect observations, and verified progress
evidence. Later stages should carry or query this receipt instead of copying
parallel fields.

Pulse execution may distinguish the source scan, productive assertion scan,
and a retained look-ahead or exact consumer boundary. A productive scan does
not imply that the landing still owns its progress; `ScanProgressReceipt`
records that distinction. A coast runs every scan, its long stretches in the guarded
scan loop (`core/coast_run.py`); a span owns all the scans of its range, whichever
engine ran them. The loop is an execution optimization, not permission to invent
physical occurrences.

Invocation search work and productive simulated dwell are separate quantities.
`SearchBudget` is shared by disposable experiments and lives outside `_World`:
discarding an attempt or restoring a checkpoint never refunds work. Receipted scans are
charged once by epoch ownership. A scan's price depends on its place in the search and never
on which engine ran it (`coast_run.UNIT_SCANS_AT_START`). So a change to the loop cannot move
an answer through the ledger. A stepped scan is a unit. So are a coast's first two scans
and its landing. Its other scans are one unit per `STRETCH_SCANS_PER_UNIT`, interpreted or
not. The runner names the interpreted ones (`_loop_priced_scans`), and
`ExecutionSpan.loop_priced` carries them to the ledger. A coast no loop may ever run pays a
unit a scan. The coast settles that after its first two scans, from the kernel gate
(`_kernel_for`), a force and its stop predicate. When a stop predicate starts to read what no
loop can watch, the rest of the coast pays a unit a scan. The scans at the loop's price are charged when their
seek returns and never stop it (charging them by the scan would turn right answers into
declines). A seek's unit scans stop at what the ledger has left. A seek's own budget counts scans, except a live wait under the plan's holds with a ledger that can pay for it
(`CoastSession.loop_scans_per_unit`), which counts them as the ledger does: its timers' length
is not what should end it, and the wall clock and the memory cap bound it. Research requests consume at least one
work unit and retain their local caps. The allowance is not a wall-clock deadline;
`WallClock` is one, on by default in `how()` and off in tests that assert answers. The
assignment survey and frontier probes check the remaining allowance before scans.

What a coast leaves behind has its cap in `coast_run.py`: kernels and paths in the memo,
checkpoints on the runner (spaced wider inside a stretch, thinned past `MAX_CHECKPOINTS`),
record runs (past `MAX_RECORD_RUNS` a stretch's scans settle when asked, or a named error
past `SETTLE_SCAN_LIMIT`). What ends a search from under a question is a BaseException
(`SearchOutOfTime`, `SearchOutOfMemory`, `SearchQuestionRefused`), so the `except Exception`
around causal reads means only "no evidence" and cannot turn one of those into a verdict.
An avoid check that raises on a real state travels the same way (`_AvoidCheckRaised`, from
`avoid.py`), and `api.py` names it `AvoidCheckError` for the caller. A real state is the one
how() starts from or a scan a trial really ran, failed trials included: a check that raised on
one has not said it is clear, so no gate may read it as a pass. Any other state is only weighed,
and a raise on it says nothing about the route: a hold or a route's demands laid over a state,
the resting baseline, the state a trial stands on before it scans, and the state a restart lands
on (`restart.py`). That member is not violated, the others keep their answers, and the gates
judge the scans those choices lead to. Evaluate avoid
through `avoid.py`, not by calling it, and pick by the state you hold: `_avoid_scan_names` and
`_member_on_scan` for a real state, `_avoid_weighed_names`, `_member_weighed` and what is built
on them (`_avoid_violations`, `route_forces`) for the rest.

## Attempt transaction

`attempt_transition.transition_once()` coordinates one Bearing and does not
own repetition:

1. preserve the source checkpoint and current-read evidence;
2. `steer.execute()` validates freshness and runs exactly one act on a fork;
3. freeze the physical result as an `ExecutionReceipt`;
4. `verify.verify_gates()` judges the exact applied artifact and receipt;
5. record accepted or rejected evidence once;
6. `trial_commit.adopt_trial()` atomically adopts an accepted fork and its
   replay steps.

Verification consumes the complete physical `ActPolicy.applied` artifact.
Requested action pairs remain policy/nogood identity, but they are not a
substitute for what actually executed.

Rejections are narrowly scoped. A failed joint act does not reject its members
individually, and the same act may remain admissible in another world. Proof
rejections and empirical nogoods remain distinct evidence.

Runtime empirical act nogoods carry a detached concrete source scope including
raw tags, scan memory, time, pending patches, and forces. The abstract cycle key
alone cannot apply those failures to another accumulator or edge state. Queries
without a concrete source see only explicitly broad exclusions. Restoring the
same concrete source restores applicability without retaining an Epoch or fork.
A failed singleton experiment also does not reject a confirmed joint artifact.

## Progress, departure, and recovery

`progress.py` owns post-commit retention. A locally valid action may expose a
later channel departure, erase previously earned target work, or land beyond
the productive occurrence. Progress policy may therefore:

- bank a qualified checkpoint;
- continue observing a pending departure;
- investigate exact causal evidence;
- retain new requirements or correction evidence;
- restore the exact source World.

A pending departure that expires without proof is rolled back without
manufacturing a nogood. Investigation and counterfactual replay produce
evidence only; their disposable forks are never adopted directly.

`journey` includes later-reverted attempts. `_World.committed_acts` and the
successful fork contain only the clean replay path.

## Temporal repair and WorkingTheory

An observed failed effect can become an inert, exact requirement. WorkingTheory
retains the detached causal and lifecycle facts needed to answer what the
current tip requires next. It survives rollback but owns no executable future.

The lifecycle is:

```text
accepted execution evidence
        -> failed effect / requirement
        -> exact source checkpoint and expectation receipts
        -> WorkingTheory facts reduced into the ledger
        -> fresh current-world CandidateRead
        -> at most one composed correction or setup act
        -> execute, verify, record progress
        -> fresh read again
```

Detached requirements must be resolved to a unique current active requirement
before execution. Source/version/receipt ownership is revalidated at mutation
and execution boundaries. That defensive repetition is intentional: these are
different trust boundaries, not one manager waiting to be extracted.

Temporal Boolean requirements are lazy: a top-level `AND` is one obligation
set, while `OR` alternatives are explored one branch at a time. Only
authority-approved adjustable operands become assignments. Intrascan research
and counterfactual patches remain analysis-only.

## Nonlocal invariants

- Production execution forks must include the active `PilotRung` overlay.
- One physical scan cannot belong to multiple committed executions.
- A target is accepted only at a receipted replay tip; never annex an
  unreceipted suffix merely because the target appears there.
- Avoidance is enforced before execution, across observable execution, and at
  the retained landing.
- Endpoint coincidence is insufficient when selected effect obligations or
  active requirements are unsatisfied.
- Already-earned target work cannot be erased merely to obtain a transient
  target appearance.
- Writer availability ranks candidates; it is not proof for rejecting one.
- Learned transitions and static routes are suggestions, never substitutes for
  live verification.
- Occurrence identity belongs to the execution Epoch. Do not reinterpret an
  old scan beneath a newer overlay.
- Checkpoint, Epoch, expectation, requirement, and speculative-world identities
  are deliberately distinct. Consolidate only identical projections, not the
  concepts.
- Recovery may retain facts and restore a World; it may not retain executable
  navigation state.
- Recording and event rendering have no decision authority.

## Where to start

- Public behavior and result assembly: `api.py`, then `graph.py::Plan`.
- Main loop: `pilot.py::_pilot_loop_events`.
- Current-world reading: `orientation.py`, `options.py`,
  `navigation_contracts.py`.
- One attempted transition: `attempt_transition.py`, `steer.py`, `verify.py`,
  `trial_commit.py`.
- Physical evidence and rollback: `execution.py`, `world.py`, `types.py`.
- Post-commit judgment: `progress.py` and the recovery/investigation modules.
- Temporal repair: `working_theory.py`, `theory_reducer.py`,
  `theory_recording.py`, `theory_drive.py`, `theory_orientation.py`.

Read the relevant module docstrings after choosing a path. Do not recreate a
file-by-file ownership index here.

## Vocabulary

- **Bearing** — one next direction bound to a current-world read.
- **Compass** — immutable navigation facade over static references and durable
  navigation knowledge; Orientation makes the selection.
- **BearingCoast** — route-owned motion toward one declared channel boundary.
- **ProgramContinuation** — positively authorized, bounded program-owned
  motion without a new input action.
- **frontier** — unresolved non-steerable needs in the selected trace.
- **world key** — executable-state and active-overlay identity used to scope
  observations and nogoods.
- **PilotRung** — temporary guarded steering logic, not a user ladder rung.
- **earned work** — conservative target-relative evidence of completed work.
- **requirement** — inert evidence describing an exact unmet effect; not an
  executable assignment.
- **WorkingTheory** — rollback-stable causal/lifecycle facts used during fresh
  orientation; never a stored plan.
- **consumer boundary** — the exact dynamic read occurrence that consumed a
  produced value.
- **checkpoint-local repair** — restore an exact source, compose at most one
  correction, and return to fresh orientation.

Avoid extending the nautical metaphor in technical contracts. Prefer ordinary
architecture terms when they name the concept more directly.

## Changing PILOT

Prefer changes that make authority easier to see:

- pass an existing typed owner or receipt instead of parallel copied fields;
- derive fields from that owner at the consuming boundary;
- name a repeated exact identity projection, but keep distinct trust-boundary
  validation;
- keep selection, execution, verification, adoption, and retention separate.

Do not introduce a broad manager/facade merely to hide lifecycle complexity.
When a decision moves, update the affected module docstrings and this document
only if the cross-cutting contract changed.

### When a stop turns out to be passable

The pilot's tools mostly exist; what fails is how they compose. So when something
gets past a `STOPPED` (a plain wait, one input change, a last-resort move), first
ask which existing tool should have answered and why it was not asked. That is a
fix to the normal pilot, not a new reader or engine. So far: a wait chose a timer
that was not running although `AdvanceStep.progress` names the live one; `Pulse`
feedback had no `AdvanceProfile`; intrascan interprets only failed effect
expectations, so a prerequisite hold that promises nothing never asks it.

The last resort (`last_resort.py`) and the force release and restart (`restart.py`)
keep to these limits:

- They stay small: wait, set one input, release a force, or stop and go back to
  RUN. They run only when the pilot is about to stop, so a plan that reaches
  without them cannot change.
- They relax "absence of a diagnosis does not authorize motion" there and nowhere
  else. Anything may be tried on a fork; only the result keeps it.
- A `REACHED` plan says in `str(plan)` when it relied on one of these moves. A
  plan that rests on a wait or an input change names a gap to teach the normal
  pilot.

Run:

```text
make lint
make test-pilot
make test-tumbler
```

`make test-pilot` is the bounded core suite. Run it before the generated-program
Tumbler gate. For long or stalled generated drives, use the process-isolated
watch tools under `devtools/`; their own help and module documentation define
the current diagnostics and budgets.
