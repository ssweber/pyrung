# Analysis

pyrung's analysis tools answer five questions, each requiring different inputs. Pick the page that matches what you have:

1. **[Program Structure](analysis-structure.md)** — just the program. DataView and simplified forms. "What does my program look like?"

2. **[Ladder Lints](ladder-lints.md)** — just the program. Static checks for contradictory rungs, conflicting outputs, suspicious comparisons, and other structural problems. "What looks wrong before I run it?"

3. **[Diagnosis](analysis-diagnosis.md)** — program + snapshot. `why()`. "My machine is down — what's wrong?"

4. **[Causes and recovery](analysis-causal.md)** — program + scan history. `cause()`, `recovers()`, `assume=`. "What changed, and what would have to change?"

5. **[Test Coverage](analysis-coverage.md)** — program + test suite. Cold/hot rungs, stranded bits, pytest plugin, CI gating. "Is my testing complete?"

The five pages escalate by what you need to bring. They also map to the lifecycle: write → deploy → debug → verify.
