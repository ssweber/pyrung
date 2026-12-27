# Ideas from `how()`

`how()` looked for the inputs and waits that bring a program to a goal, such as `Motor` on. Its planner was called PILOT. Both were removed after 0.28.0. So were `effect()`, the deep walk behind `cause()`, the facts that `core/relations/` read from the generated code, and other code that only they used.

This page says what happened, and records what each tool did in the words of a tech who traces a program. The code is in the `v0.28.0` tag. File names are under `src/pyrung/core/analysis/pilot/` unless a path says otherwise. A file outside that folder may still be there in part.

## What happened

**What we wanted.** You ask how to turn something on, and pyrung works out what to press and how long to wait. Then it proves it by running it.

**What we were really after** was finding out what scales on real programs.

- **Searching every state doesn't.** A sequence with 20 steps took 24 seconds and 2 GB (0.10.0).
- **Splitting the goal into waypoints doesn't.** We tried that in 0.10.0 too, and dropped it in 0.11.0.
- **Steering does.** We got much further once we treated the program like a ship. Take a bearing on the goal by tracing backward, make one move, see where you ended up, and take a new bearing. Don't plot the whole trip in advance. The same sequence took 1.4 seconds.

**What went wrong**

- **Judgment can be simulated, but it takes a lot of code, and it's brittle.** "Is this a setback?" and "am I getting anywhere?" are easy for a person. PILOT grew to 61,000 lines, and much of that went into questions like these.
- **The tools didn't work together.** Several could answer "what would make this true?", but the first one to answer won.
- **It gave up without a reason.** "I don't need anything" and "I can't read this" looked the same.
- **We tested the hard cases and missed an easy one.** `Level >= 50.0` on a scaled input broke in 0.11.0, and nobody noticed until 0.28.0.

**What we kept.** Getting `how()` to work made us fix a lot underneath it: the record of which rungs fired, `cause()`, and the map of what each rung reads and writes. `why()` and `cause()` stand on those today.

**If it comes back,** start from the mini PILOT, on the branch `bob/how-mini`. One coordinator asks every tool. It took about 1,300 lines of its own, plus parts of PILOT.

- It reached 60 of 64 ordinary programs, and PILOT reached 55.
- It isn't better at everything. On the hard programs it reached 120, and PILOT 155. It was also too slow on big state machines.
- Leave the judgment to whoever is asking. When a program is too tangled, say so.

## How do I go about it?

- **Look, make one move, look again.** Don't plan the whole way and then follow the plan blindly. After each move, start from what the machine shows now. (`pilot.py`)
- **Try it on a copy first.** Keep the copy only if the move helped. If it didn't, throw the copy away and nothing is lost. (`steer.py`)

## What can I tell from the program alone?

- **Some values are set once at the start and never change.** If a tag is only written on the first scan, or behind a bit that latches and stays on, treat it as fixed. You don't have to think about it again. (`src/pyrung/core/analysis/init_constants.py`)
- **Cross off the contacts you already know.** If one in series is off, the rung is off, and you can stop there. If it's on, ignore it. What's left is what you still have to find out. (`src/pyrung/core/analysis/partial_eval.py`)
- **Can this number go bad?** Math on a `Real` can overflow or give "not a number". Every comparison with "not a number" is false except `!=`, so a rung can go dead for no reason you can see. This could become a warning in `pyrung check`. (`src/pyrung/core/analysis/prove/non_finite.py`)
- **Does this tag remember anything?** Some come from outside, some keep their value from scan to scan, and some are worked out fresh every scan. You can ignore the old value of the last kind. (`src/pyrung/core/analysis/prove/classify.py`)
- **What values can it really hold?** Look at everything that writes it. If rungs only ever copy 1, 2 or 5 into it, don't plan for 3. (`src/pyrung/core/analysis/prove/classify.py`)
- **Which numbers are worth trying?** Each number the program compares it with, and one on each side of it. The rest act the same. (`src/pyrung/core/analysis/prove/classify.py`)
- **A number that only goes one way and gets reset is a counter.** It may be a `math(Parts + 1, Parts)` and not a counter box. (`src/pyrung/core/analysis/prove/absorb.py`)
- **Can this latched bit ever be cleared?** Find the rungs that reset it, and check that each contact they need can really change. If none of them can run, the bit is stuck. This was `recovers()` for one tag and `stranded_bits()` for the whole program. (`src/pyrung/core/analysis/query.py`)
- **Is it just a scratch tag?** If the program always writes it before reading it, what it held last scan doesn't matter. (`src/pyrung/core/analysis/prove/elision/slice.py`)
- **Get the facts from the code that runs.** Don't keep a list by hand of what each instruction reads, writes and compares. A list can go wrong when the code changes. (`src/pyrung/core/relations/`)

## What would make this turn on?

- **What would have to change from here?** Take the rungs that can write the value, and name the contacts that keep each one off. Try the change on a copy before you say it works. This was `cause(to=...)`. (`src/pyrung/core/analysis/causal/projected.py`)
- **Work backward.** Find the rungs that write the tag, pick one, and ask what its contacts need. Repeat until you reach something an operator can set. (`trace.py`)
- **Say what you need in one common way.** "This tag equals 3" or "this tag is at least 50". Most instructions can take a need like that and answer with what it needs from their own inputs, and the rest say that they can't tell. So you can go backward through a copy, a calculation and a timer with the same question. (`src/pyrung/core/crossing.py`)
- **Count by pressing and releasing.** Holding a counter's input counts once. Also check that its reset or down input doesn't undo the count. (`trace.py`)
- **Hold and wait.** A timer moves by itself, so keep its input on and wait. (`trace.py`)
- **Keep what you've got.** For a latched bit or a stored value, find the rungs that would overwrite it and keep them off. (`trace.py`)
- **A subroutine's rung also needs its call.** (`trace.py`)
- **A sum is above zero if any part is.** It is zero only if every part is. That holds as long as no part can go negative. (`trace.py`)
- **Which rung do I follow when several write this tag?** Skip those that can't write the value. Prefer the one closest to firing. If two are equally close, leave the one that needs the tag to be on already until last. (`writer_selection.py`)
- **How close is this rung to firing?** Now, after something else, can't tell, or not from here. (`availability.py`)
- **A mode bit can stand for a number.** If `Manual` is on only when `Mode` is 3, needing `Manual` means needing `Mode` at 3. That exposes two needs that clash under different names. (`availability.py`)
- **What number makes this comparison true?** Work `Level >= 50` back through the math to a number on the input. Either side of the comparison can be the one to move. If the program only writes certain values or counts in steps, pick one it can really reach. (`trace_constraints.py`)
- **Which row of the table makes this true?** Try every index and keep the ones that work. The same goes for math you can't undo, such as a bit mask. Only say "never" if you know every value the index can have. (`tide_tables.py`)
- **Which way in should I take?** When there are several ways to turn something on, list them. If you can do one with inputs alone, take it. If they would put the machine in different modes, that is a real choice, so show it to the person. (`trace_routes.py`)
- **Can this route work at all?** A route that needs `Mode` at 1 and at 3 is suspect. But if every route has that same clash, it is just the machine's normal sequence, so don't hold it against any of them. (`route_judgment.py`)
- **Prefer the route that disturbs the least.** Between two routes, take the one whose inputs affect fewer other things. (`route_judgment.py`)
- **Which numbers let this rung on?** Contacts in series narrow the list, and parallel branches add to it. (`static_expressions.py`)
- **Go just past the limit.** For `> 50`, take the next value the tag can hold, and stay inside its min and max. Say it is an example, because the need is "above 50", not that number. (`static_expressions.py`)
- **How far from done am I?** Count the different things still missing. Count something once, even if ten rungs need it. (`trace_tree.py`)
- **One number has to suit every rung.** If one rung needs more than 10 and another needs less than 50, pick one that fits both, as close as you can to what it is now. (`intrascan_schedule.py`)

## What may I touch, and what must I leave alone?

- **Never go through a state I was told to avoid.** Check it on every scan along the way, not just at the end. If the check itself fails on a real scan, stop and say so, because no answer doesn't mean it was safe. (`avoid.py`)
- **Don't fake a sensor the machine moves itself.** If a sensor follows an output, turn the output on and wait for the sensor. So needing the sensor means needing the output. (`physical.py`)
- **Pretend the sensor is broken.** Cut that link to see how the program handles a failed sensor. (`physical.py`)
- **Will holding this get in my way later?** Holding an input can force a wrong value, or block every rung that could write the value you need next. Look before you hold it. (`candidate_policy.py`)
- **Is this a setting or a constant?** If no rung writes a number and the program only uses it as a reference, such as a state number or a table entry, leave it alone. (`program_facts.py`)
- **What does it go back to when I let go?** Usually its default. If the program clears a command on every scan, it is the cleared value. (`program_facts.py`)
- **Does this need a press or a hold?** If a rung looks for the change (`rise()` or `fall()`), being on already isn't enough. (`program_facts.py`)
- **Some values come from another device.** What a Modbus `receive()` reads isn't written by this program's logic. Treat it as an input, and tell the person that you assumed it. (`drive_setup.py`)
- **If the program only ever turns it off, somebody else has to turn it on.** That makes it a button or a request, so press it and let the program clear it. (`src/pyrung/core/analysis/steerable.py`)

## Where is the sequence, and what is it waiting for?

- **Which tag is the step number?** Look for a tag whose rungs check its own value and then write a new one. A tag that is only a copy of it, say for a display, isn't a second sequence. (`evidence.py`)
- **What moves it on?** For each rung that writes it, note the step it leaves, the step it goes to, and the contacts it needs. Next steps that come from a table count too. (`evidence.py`)
- **Draw the step map and follow it.** With the steps and the moves between them, take the shortest way from where you are to where you want to be. (`pipeline_graph.py`)
- **Which button gives this command number?** When ten buttons each write a different number to one command tag, work back from the number to the button. If the command also needs a request bit in the same scan, press both together. (`pipeline_graph.py`)
- **What is it waiting for me to press?** Look for a button that is the only thing missing for the next step. If there is exactly one, that is your move. (`awaited_actions.py`)
- **Or will it move by itself?** If the program can give that command on its own, such as when a timer finishes, wait and don't press. (`awaited_actions.py`)
- **Let go before you press again.** A one-shot that has already fired needs a release first. So does another button that is still held and gives a different command. (`route_options.py`)
- **If it's already moving, don't press again.** When the rung for the next step already has power, just give it a scan. (`route_options.py`)
- **Say which way you took, and what the other ways were.** (`target_route.py`)

## What do I try first?

- **Remember what you tried, and where.** A press that did nothing in this step may work in another one. And if two presses together did nothing, that says nothing about each one alone. (`compass.py`)
- **What do I try first?** What the program is asking for, then a wait for a step the program can finish by itself, then what worked before, then inputs you worked out yourself. Let it just run only if you can see it moving, or about to move. (`orientation.py`)
- **Press them together if the rung needs them together.** (`candidate_admission.py`)
- **It may be right when the rung reads it.** A bit that's off at the end of the scan can still have been on when your rung looked. (`candidate_admission.py`)

## I have no idea, so what can I try?

- **Poke each input once and watch.** On a copy, change one input, run one scan, and see if anything you need moved. If no single input does it, try pairs. Compare with a scan where you touched nothing, so you don't take credit for what the program was doing anyway. (`guidance.py`)
- **Hold everything else still.** When you can't read a rung, freeze every tag that has nothing to do with it, change one input on a copy, and see what the rung does. Only try numbers the tag is declared to allow, or numbers at or next to one the program compares it with. (`skiff.py`)
- **Just wait and see.** Before touching anything, let a copy run until something moves or settles, then look again. (`last_resort.py`)
- **Then try one input, and own up to it.** If that works, say that nothing in the program pointed to it. It means you missed something when you read the program. (`last_resort.py`)
- **Take the force off.** If nothing works with the forces on, release them, but only the ones you must. (`restart.py`)
- **Stop it and start it again.** If a restart doesn't help either, a value that survives it may be the reason. Find the fewest such values that must be reset, and name the rungs that write them. Writing them by hand is advice to the person, not something to do for them. (`restart.py`)
- **What's the least I can change to turn this rung off, or on?** To turn it off, open one contact in series, or one in every parallel branch. Pick the one that needs the fewest inputs changed. (`guard_forcing.py`)
- **What would happen if I changed this?** Run one scan with the change on a copy, and see what comes out different. This was `effect(from_=...)`. (`src/pyrung/core/analysis/causal/projected.py`)

## How long do I wait, and how do I hold things while I do?

- **Wait for something to happen, not for a time.** Know what you're waiting for and stop on the exact scan it comes. Also stop if the machine leaves the step you're in, if nothing is moving any more, or if you hit something you were told to avoid. (`coast.py`)
- **Let it settle before you judge.** One press can run through several steps, and a sensor may answer late. Look at where it lands, not at the first change. (`coast.py`)
- **What moves this value, and how long will it take?** Find the one timer, counter, drum or analog ramp that drives it, and work out the time from there. If two of them drive the same value, don't guess. (`advance.py`)
- **Ask the instruction itself.** Each timer, counter and drum can say how to move it one step: what to keep on, what to press, what tells you that step is done, and what shows it's still moving. A drum answers "keep the auto input on, pulse this event, until the step number changes". Then no tool has to know how each instruction works. This was `AdvanceStep` in an `AdvanceProfile`. (`src/pyrung/core/instruction/advance.py`)
- **What must stay true while I wait?** Look at the rung for the next step again. Some of its contacts you have to hold, and the rest is what you're waiting for. (`wait_options.py`)
- **A step can come and go within one scan.** If you don't see it at the end of the scan, look for the rung that used it. (`wait_options.py`)
- **Hold an input with a temporary rung, not a force.** The rung says when to hold and when to let go, so nothing stays on by accident. If two of them hold the same input, the last one wins, as in any ladder. (`overlay.py`)
- **Press it like a person would.** If a rung looks for the change, let go first. Then press, and give the program a few scans to react. (`pulse.py`)
- **When will the sensor answer?** Treat a sensor that follows an output like a timer. Its delay or its ramp speed tells you how long to wait. (`src/pyrung/core/harness.py`)
- **Get through a long wait quickly.** If the next scan would do the same as one you've seen, just repeat it. Slow down and look when something is about to change. (`src/pyrung/core/coast_run.py`)
- **How many more times will this repeat?** If the same few scans keep coming round and only counts move, work out which turn will be the first to go differently. (`src/pyrung/core/cycle_jump.py`)
- **Only look when something you're watching changes.** Find out which tags your question depends on, and skip the scans that don't touch them. (`src/pyrung/core/read_trace.py`)

## Did my move count?

- **Did that do anything?** If the machine is right back where it was, the press did nothing, unless a sensor is still on its way or a count went up. (`trial_gates.py`)
- **Have I been here before?** Landing in a state you've already seen means you're going in circles, unless you finished some work on the way round. (`trial_gates.py`)
- **Did it move the thing I need?** Some contact you were waiting for should now be right. If none is, and nothing more can happen from here, it's a dead end. (`trial_gates.py`)
- **Save your place whenever you get closer.** If things get worse, go back to the last saved spot and find out why. (`progress.py`)
- **Looking further away isn't always worse.** A new step can show ten new things to do and still be the right step. Start the count over from there. (`progress.py`)
- **Which contact really decided it?** Go by what each contact read when the rung ran, not at the end of the scan. If a contact was never looked at, don't blame it. (`guard_evaluation.py`)
- **Did the rung I was aiming at get my value?** Check that it read the value your press produced, before anything overwrote it. If it did, the press worked, even if the value is gone now. (`effect_observation.py`)
- **Is this the same place as before?** Compare the tags, but don't compare a timer's exact count. What matters is whether it's running, whether it's done, and which limits it has passed. (`world_key.py`)

## What did that rung need?

- **Why didn't it fire?** Either a contact was off, or its one-shot was already used up, or it did fire and another rung wrote over it. Each one has a different fix. (`requirement_derivation.py`)
- **Look at the rungs above, in the same scan.** A contact can be off only because an earlier rung just changed it. Follow it up through the scan before you look at older scans. (`requirement_sources.py`)
- **If the program sets that contact, go back to when it last changed.** You can't press it yourself, so find the scan that changed it and what that rung needed then. (`requirement_repair.py`)
- **Stop the timer from starting.** By the time an alarm timer is done, it's too late to fix. Go back to what started it. (`regression_requirements.py`)
- **A preset somebody set isn't yours to change.** If a timer's preset was set by the program or by a person, work around it. Don't raise it to get what you want. (`requirements.py`)
- **Don't undo what's already right.** Turn down a move that breaks something you need and already have. If it was wrong before you started, the move isn't to blame. (`requirement_admission.py`)
- **Say what should happen before you press.** Name the rung that should write the value and the rung that should use it. Then you can tell whether it really worked, or something else moved. (`effects.py`)

## It went wrong, so what happened?

- **Is this a detour or a setback?** The machine left the step you were in. Let it settle, then ask whether you lost any finished work, and whether there's still a way forward that doesn't redo it. If you can't tell, say so. (`departure.py`)
- **Did I do that?** Follow the change back through the scans that ran, to the last input that moved. If that was your input, don't do it again there, or keep it where it was. (`causal.py`)
- **It could be something that never moved.** If no input changed, look for one that sat in the wrong place the whole time, such as a door that was never closed. (`causal.py`)
- **If the program writes it, it isn't yours to set.** The scans show who really wrote a tag, even when the program text left it open. (`causal.py`)
- **What would have stopped it?** Look at the alarm that latched, or the timer that ran out, and find the input that breaks that rung. For a timer, reset it in time or stop holding what drives it. (`corrections.py`)
- **Several alarms at once need one fix for all of them.** Clearing just one looks like it did nothing. (`corrections.py`)
- **Hold the fix only where the trouble is.** Tie it to the step where the alarm fired, not to the whole run. (`corrections.py`)
- **Which fix do I try first?** One that's part of what really happened, then one that moved just before the trouble, then the one that touches the fewest inputs. Drop any fix that blocks what you need next. (`correction_candidates.py`)
- **How far did my value get in the scan?** It may never be written, be written and overwritten, or be used by the next rung. If the same rung stops it twice, read that rung before you try again. (`conductivity.py`)
- **Give a detour a limit.** If you can't tell whether it's a detour or a setback, carry on for a while. If nothing has come of it by then, go back, but don't call it a bad move. (`departure_state.py`)
- **If your own press made things worse, it's a setback.** That's true even if a count went up in the same scan. (`departure_state.py`)
- **See what the first scan does by itself.** A program can set things up, or trip something, before you touch anything. Look at that before you blame a press. (`bootstrap.py`)

## What does the recording tell me?

- **A contact that has been on for a while was turned on by something.** Go back to the scan where it came on, and carry on from there. (`src/pyrung/core/analysis/causal/recorded.py`)
- **What did this change next?** Go forward one rung at a time and ask if it would have gone the other way without the change. This was the recorded form of `effect()`. (`src/pyrung/core/analysis/causal/recorded.py`)
- **For math or a copy, see which numbers moved.** You don't have to undo the math. Look at what it read, what changed since the last scan, and what isn't zero. (`src/pyrung/core/analysis/causal/crossings_recorded.py`)
- **Give the answer as steps, and prove it by running it again.** The recording is the answer. Replay it on a fresh PLC, and it should end up in the same place. (`src/pyrung/core/analysis/graph.py`)

## Would my fix have worked?

- **Try the fix on the same trouble.** Go back to just before it went wrong, run the same thing again with the fix in place, and see if it holds this time. (`investigation_replay.py`)
- **It worked, then it went back.** If your press changed a value and it didn't last, find the rung that put it back and keep that rung off. (`investigation_replay.py`)
- **Go back to the last good point, not to the start.** Rewind just far enough to put the fix in, and keep the work that was sound. (`recovery_investigation.py`)
- **A request that gets cleared may be finished, not lost.** If the rung that used it also set off the reset, that's how it's meant to work. (`recovery_investigation.py`)
- **If the number wasn't enough, use the moment it failed.** Take the values from the scan where it went wrong, and work out the number again from those. (`refinement.py`)
- **What if this had been on right here?** On a copy, change one value for one rung in the middle of the scan. If that would have worked, find a real way to have it on by then. That may mean making the press one scan earlier. (`intrascan_research.py`)

## How do I stick with a problem?

- **When was the missing thing needed?** That tells you what to do next. (`attempt_interpretation.py`)
  - Before you pressed: set it up first, then press.
  - In the same scan: do both together.
  - Later on: your press worked, so hold what the later step needs and go again.
- **Work one problem until it's solved.** Keep what you've learned about it, even when you go back and try again. But only trust it in the place where you learned it. (`working_theory.py`)
- **Finish what you started before trying another way in.** If your last move got something going that you still need, carry on with that. (`theory_orientation.py`)
- **Add as little as you can to the next try.** If a press needs help, bring in what that one rung needs before anything else. (`theory_orientation.py`)
- **It was there for a moment.** If the goal came on and went off again, you're close. Find what took it away. (`attempt_verification.py`)

## Am I getting anywhere, and when can I say it's impossible?

- **Is the program already doing it by itself?** Run a copy for a few scans without touching anything. If the value you need is closing in on its own, leave it alone. (`program_step.py`)
- **Is it only waiting on one input?** If the copy gets stuck, change the one input that's missing and see if the program carries on from there. (`program_step.py`)
- **What progress could I lose?** Find the count or step number that goes up as the job gets done, and know which rungs reset it. A move that costs you ten finished parts isn't a step forward. (`earned_work.py`)
- **When can I say it's impossible?** Only when you've checked every rung that could write the tag, and each one needs something that can never happen. If you can't list every writer, say you didn't find a way, not that there isn't one. (`static_proofs.py`)
- **An alarm timer may never finish while the sensor works.** If the sensor always answers in one second and the alarm needs five, you can't get the alarm without a failed sensor. (`static_proofs.py`)
- **Can I have both at once?** One tag can't hold two values. Two bits can't both be on if they aren't now, and every rung that turns either one on leaves the other off. (`multitarget.py`)
- **Start with what both need.** When you want two things together, look at the inputs each one requires before choosing a way in. (`multitarget.py`)
- **Which of my holds did I really need?** Once it works, run it again without each one and keep the simpler version if it still gets there. (`trim.py`)
- **Don't ask for what hands can't do.** Two moves less than a second apart aren't something a person can follow. (`trim.py`)
- **Set a limit, and say when you hit it.** Limit the scans, the time and the memory. Waiting on a timer is cheap and trying things is not, so count them differently. If you run out, say so. It doesn't mean there's no way. (`budget.py`)

## Left out

These parts only held the tools together.

- Remembering which routes were tried and rejected (`trace.py`)
- The data structure that holds a finished trace (`trace_tree.py`)
- The question and the settings passed into the trace (`trace_read.py`)
- Copying forces and waiting patches between copies of the PLC (`session_overrides.py`)
- Turning a path on the step map into candidate moves (`route_options.py`)
- Picking and packaging the route for the report (`target_route.py`)
- Packaging the wait for the rest of the search (`wait_options.py`)
- Building the temporary rungs and putting them on each copy of the PLC (`overlay.py`)
- Giving each fix an identity and combining them (`correction_candidates.py`)
- Recording what was learned and handing control back to the search (`recovery_investigation.py`)
- A narrow check that the program carries on after a fix (`recovery_continuation.py`)
- Keeping the saved spots and passing the decisions on (`progress.py`)
- Finding which scans to replay (`effect_observation.py`)
- The rest of each file under "What did that rung need?", which stored and matched exact reads and writes
- Turning what a scan showed into needs, and storing them (`requirement_evidence.py`)
- Listing the ways a stored need could be met (`temporal_need.py`)
- Looking at one scan by calling the files above (`intrascan.py`)
- The rest of the main loop, and running, saving and admitting moves (`pilot.py`, `steer.py`, `compass.py`, `orientation.py`, `candidate_admission.py`)
- Running the "Did my move count?" checks in order (`verify.py`)
- Sorting a result by who caused it and whether it helped (`outcome.py`)
- Collecting the possible moves from every tool (`options.py`)
- Setting up one look at the machine for the tools (`orientation_reading.py`)
- The data structures for possible moves (`candidate_read.py`)
- The rest of the bookkeeping for one open problem (`attempt_interpretation.py`, `working_theory.py`, `theory_orientation.py`, `attempt_verification.py`)
- Going back to the right spot and setting up the next try (`theory_drive.py`)
- Turning a try into facts for the open problem (`theory_evidence.py`)
- Writing those facts down (`theory_recording.py`)
- The rules for updating the open problem (`theory_reducer.py`)
- Finding the exact reads and writes that a try made (`attempt_observation.py`)
- Running one move from start to finish (`attempt_transition.py`)
- The rest of the setup and bookkeeping for one search (`budget.py`, `world_key.py`, `departure_state.py`, `drive_setup.py`, `bootstrap.py`)
- Checking whether any way forward is still open (`constrained_reachability.py`)
- The record of what was lost and when (`incidents.py`)
- The record of a fix that worked (`correction_records.py`)
- The data structure for a saved spot (`world.py`)
- Making a copy that passed its checks the one to carry on from (`trial_commit.py`)
- One line that says what the folder is (`__init__.py`)
- Reading the goal, running the search and building the answer (`api.py`)
- Keeping the record of the first scan (`entry_execution.py`)
- The data structures for what one run did (`execution.py`)
- The data structures for a move, a wait and a goal (`navigation_contracts.py`)
- Turning the search into the steps a person reads (`recording.py`)
- The data structures the other files share (`types.py`)
- Finding which rung really wrote a value, for "Did I do that?" (`src/pyrung/core/analysis/observed.py`)
- Checking whether a one-shot is used up, for "Why didn't it fire?" (`src/pyrung/core/analysis/activation.py`)
- Changing one value in the middle of a scan, for "What if this had been on right here?" (`src/pyrung/core/intrascan_counterfactual.py`)
- Running the steps that build the static facts (`src/pyrung/core/analysis/prove/passes.py`)
- Working out whether a condition is true for a set of values (`src/pyrung/core/analysis/prove/expr.py`)
- The lookups that only the deep `cause()` and `effect()` used (`src/pyrung/core/analysis/causal/_rung_writes.py`)
- Small parts that only the wait code used (`src/pyrung/core/rung_firings.py`, `src/pyrung/core/scan_trace.py`)
