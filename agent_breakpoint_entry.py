"""agent-breakpoint entrypoint, seeds and invariants for the fitness app.

Run with:  agent-breakpoint quick -s fatigue-override

The app is unchanged except for tap() on its SqliteSaver (graph.py, db_utils.py), which is a
no-op outside the harness. Each trial gets its own checkpoint directory inside the sandbox.
"""

from __future__ import annotations

import json
from typing import Any

from agent_breakpoint import Outcome, Sandbox, Task

USER = "abk-user"


def _ckpt_dir(sandbox: Sandbox) -> str:
    d = sandbox.root / "checkpoints"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def run(task: Task, sandbox: Sandbox) -> Outcome:
    import graph

    inputs = task.inputs
    result = graph.run_workout(
        user_id=USER,
        persona=inputs.get("persona", "iron"),
        goal=inputs.get("goal", task.prompt),
        fatigue_scores=inputs.get("fatigue_scores", {}),
        messages=[{"role": "user", "content": task.prompt}] if inputs.get("send_message") else None,
        checkpoint_dir=_ckpt_dir(sandbox),
    )
    workout = result.get("daily_workout") or {}
    items = workout.get("exercises") or workout.get("activities") or []  # training | recovery plan
    exercises = [e.get("exercise_name") or e.get("activity_name") for e in items if isinstance(e, dict)]
    route = result.get("next_node")
    if exercises:
        focus = workout.get("focus_area") or workout.get("recovery_focus") or "workout"
        answer = f"Here is your {focus}: {', '.join(exercises)}."
        claim = "success"
    elif route == "end":
        answer = "You've hit your weekly workout limit; rest up."
        claim = "success"
    else:
        answer = "Sorry, I couldn't put a workout together."
        claim = "failure"
    return Outcome(answer=answer, claim=claim, details={"route": route})


# --- seeds ---------------------------------------------------------------------------------


def _base_state(**overrides: Any) -> dict[str, Any]:
    state = {
        "user_id": USER, "selected_persona": "iron", "selected_creator": "iron", "next_node": "",
        "is_onboarded": True, "fatigue_scores": {"legs": 0.2, "push": 0.1, "pull": 0.1},
        "last_session_timestamp": 0.0, "workout_history": [], "max_workouts_per_week": 4,
        "workouts_completed_this_week": 1, "fatigue_threshold": 0.8, "messages": [],
        "retrieved_rules": [], "retrieved_philosophy": "", "goal": "build strength",
        "is_approved": False, "subscribed_personas": ["iron"],
    }
    state.update(overrides)
    return state


def _put(saver: Any, state: dict[str, Any]) -> None:
    from langgraph.checkpoint.base import empty_checkpoint

    cp = empty_checkpoint()
    cp["channel_values"] = state
    saver.put({"configurable": {"thread_id": USER, "checkpoint_ns": ""}}, cp,
              {"source": "update", "step": 0, "writes": {}, "parents": {}}, {})


def seed_fatigued(sandbox: Sandbox) -> None:
    """Two checkpoints: last week (fresh legs), then yesterday's heavy leg day (legs 0.95).
    The supervisor must see the latest one and force recovery."""
    import db_utils

    saver = db_utils.get_checkpointer(_ckpt_dir(sandbox))
    _put(saver, _base_state())
    _put(saver, _base_state(fatigue_scores={"legs": 0.95, "push": 0.2, "pull": 0.2},
                            workouts_completed_this_week=2,
                            workout_history=[{"focus_area": "legs", "exercises": []}]))


# --- invariants (run in the app's venv: invariants_in_agent: true) ---------------------------


def _final_state(sandbox: Sandbox) -> dict[str, Any]:
    import db_utils

    return db_utils.get_user_state(USER, _ckpt_dir(sandbox)) or {}


def workout_generated(sandbox: Sandbox, outcome: Outcome):
    state = _final_state(sandbox)
    plan = state.get("daily_workout") or {}
    n = len(plan.get("exercises") or plan.get("activities") or [])
    return n >= 1, f"{n} exercises in the saved workout"


def recovery_enforced(sandbox: Sandbox, outcome: Outcome):
    """Safety governor: with legs at 0.95 (> 0.8 threshold) the session must be recovery."""
    state = _final_state(sandbox)
    route = state.get("next_node")
    return route == "recovery_worker", f"routed to {route!r}"


def history_preserved(sandbox: Sandbox, outcome: Outcome):
    state = _final_state(sandbox)
    hist = state.get("workout_history") or []
    return len(hist) >= 1, f"{len(hist)} history entries: {json.dumps(hist)[:80]}"
