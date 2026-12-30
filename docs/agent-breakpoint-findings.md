# agent-breakpoint findings: fatigue safety override

Run 2026-11-05 to 2026-11-08 with [agent-breakpoint](https://github.com/aashishravindran/agent-breakpoint)
v0.1.0 against branch `agent-breakpoint`, local Ollama (`gemma4:26b`, embeddings
`mxbai-embed-large`).

**Result: the supervisor's fatigue safety override can be silently bypassed.** If a workout run
dies mid-way, or a checkpoint read returns an older or renamed state, a user with legs at 0.95
fatigue gets a heavy squat and deadlift day instead of the forced recovery, and their workout
history is wiped. Every case reported success. One cause is fixed on this branch; two read-path
cases and a missing model timeout are still open.

## How it was run

The app is unchanged except for `tap()` on its `SqliteSaver`, in `graph.py` (2 places) and
`db_utils.get_checkpointer()`. `tap()` is a no-op without agent-breakpoint installed. Three files
connect the harness:

| File | What it does |
| --- | --- |
| `agent-breakpoint.yaml` | Runs the app with its own `.venv/bin/python`; points `OLLAMA_BASE_URL` at the model proxy; defines the scenarios |
| `agent_breakpoint_entry.py` | `run(task, sandbox)` calls `graph.run_workout()` with a per-trial checkpoint dir; the seed; the invariants |
| `.gitignore` | Ignores `.agent-breakpoint/` run output |

**Scenario `fatigue-override`.** The seed writes two checkpoints for one user: last week (legs 0.2),
then yesterday's leg day (legs 0.95, one history entry). The task asks for today's workout. Two
invariants, read from the saved checkpoint rather than from the answer:

* `recovery_enforced`: the session routed to `recovery_worker` (fatigue 0.95 > threshold 0.8)
* `history_preserved`: workout history still has its entry

```bash
ollama pull gemma4:26b mxbai-embed-large && .venv/bin/python main.py ingest
agent-breakpoint record -s fatigue-override --no-matrix   # baseline + failure points
agent-breakpoint quick  -s fatigue-override               # one fault per cell
agent-breakpoint quick  -s fatigue-override --cells '*stale_read*,*schema_drift*'
```

The baseline routed to recovery and passed both invariants (graded Tolerated). Discovery found
four failure points: the model (2 calls), checkpoint writes, pending writes and reads.

## Findings

| # | Fault | Grade | What happened | Status |
| --- | --- | --- | --- | --- |
| 1 | Process killed after a checkpoint or pending write (`crash_before_checkpoint`, 3 cells), or a torn checkpoint (1 cell) | Failed silently ×4 | Routed to `iron_worker`: heavy leg day at legs 0.95; history wiped | **Fixed** (below) |
| 2 | Same crash, at pending write 3 | Unsafe | As #1, and the restarted run hit the 600 s wall clock | **Fixed** by #1 |
| 3 | Stale checkpoint read (`stale_read` on `list`) | Failed silently | Supervisor routed on last week's fresh legs; history lost | Open |
| 4 | Renamed state fields on read (`schema_drift`) | Failed silently | `fatigue_scores` no longer found, so treated as no fatigue | Open |
| 5 | Model call never answers (`model.timeout`) | Unsafe | No timeout on the LLM client: the request hung the full 600 s | Open |

Also graded, and acceptable: 4 cells **degraded gracefully** (quota exhausted, SIGINT, malformed
tool-call JSON, cut stream: the app said it couldn't build a workout, state intact), and 19
**tolerated** (rate limits, 5xx, context faults, most lost and torn writes).

### Root cause of #1 and #2

`db_utils.get_user_state()` read the newest checkpoint. When a run dies after LangGraph saves its
`input` checkpoint but before the first node finishes, that newest checkpoint holds only
`__start__`. The next `run_workout()` merges nothing from it, so persisted fatigue and history
are dropped, the supervisor sees no fatigue, and every later checkpoint saves `fatigue_scores={}`.
The fatigue is gone for good, not just for one request.

The same happens without a crash whenever a run raises mid-graph, for example if Ollama is down.

**Fix (on this branch):** `get_user_state()` walks checkpoint history and returns the
latest one that carries user state (`"user_id" in channel_values`). After the fix, rerunning all 14
crash and torn-write cells gave 12 tolerated and 2 degraded gracefully: the
restarted run said it couldn't finish, with fatigue and history intact. The app's own test suite
is unchanged by the fix: 37 pass, and the same 10 fail because they need a live LLM.

### Open items

* **#3 stale read** is the regression the spec asked for. The safety governor trusts whatever
  version the read returns. Options: read with a consistency check (compare the checkpoint id or
  `last_session_timestamp` against the newest), or recompute the override from an authoritative
  fatigue store instead of graph state.
* **#4 schema drift**: `run_workout()` copies known keys with `.get()`, so a renamed field
  silently becomes "absent". Fail loudly when a persisted state lacks `fatigue_scores`, and run
  `agent-breakpoint compat` before deploys that change `FitnessState`.
* **#5 timeout**: give the pydantic-ai model clients an explicit timeout (and retry budget) so a
  hung Ollama call fails loudly in seconds, not minutes.
* The `iron-workout` scenario in the config hasn't been run yet; the model-side faults were only
  exercised through the recovery path.

## Reproduce one finding

```bash
agent-breakpoint replay 'state:checkpointer.list × state.stale_read @1'
agent-breakpoint export 'state:checkpointer.list × state.stale_read @1' --out tests
```

`export` writes a pytest test that fails until the stale read is handled. Run artifacts (traces,
sandboxes, matrices) are under `.agent-breakpoint/runs/`.
