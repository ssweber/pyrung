# Ideas from `how()`

`how()` looked for the inputs and waits that bring a program to a goal, such as `Motor` on. Its planner was called PILOT. Both were removed after 0.28.0.

This page records what each tool did, in the words of a tech who traces a program. The code is in the `v0.28.0` tag. File names are under `src/pyrung/core/analysis/pilot/` unless a path says otherwise.

## What would make this turn on?

- **Work backward.** Find the rungs that write the tag, pick one, and ask what its contacts need. Repeat until you reach something an operator can set. (`trace.py`)
- **Count by pressing and releasing.** Holding a counter's input counts once. Also check that its reset or down input doesn't undo the count. (`trace.py`)
- **Hold and wait.** A timer moves by itself, so keep its input on and wait. (`trace.py`)
- **Keep what you've got.** For a latched bit or a stored value, find the rungs that would overwrite it and keep them off. (`trace.py`)
- **A subroutine's rung also needs its call.** (`trace.py`)
- **A sum is above zero if any part is.** It is zero only if every part is. (`trace.py`)
- **Which rung do I follow when several write this tag?** Skip those that can't write the value. Prefer the one closest to firing. Leave until last those that need the tag to be on already. (`writer_selection.py`)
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

## Left out

These parts only held the tools together.

- Remembering which routes were tried and rejected (`trace.py`)
- The data structure that holds a finished trace (`trace_tree.py`)
- The question and the settings passed into the trace (`trace_read.py`)
