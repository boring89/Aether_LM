"""Planner 1: goals and tasks (M43 S3, docs/m43.md §3). Plain search, no model, no training.

A goal is stated as facts that should become true; actions have preconditions and effects over a small fixed
vocabulary; A* (each action costs 1, the heuristic counts unmet goal facts) lays out the shortest plan. Each step
names the bus capability that does it and the expectation Guard checks after it. When no action reaches a goal fact
the plan is STUCK, with the fact that nothing reaches: the 9B's goal is not doable by her actions, and is said so.

The vocabulary (what she can do on her own today):

| action  | capability       | needs       | gives       | expectation                                   |
|---------|------------------|-------------|-------------|-----------------------------------------------|
| recall  | Memory.Search    |             | recalled, read | something of hers came back to work from   |
| task    | Tasks.Propose    |             | read        | a step done by reading files or her memory    |
| search  | Library.Search   |             | found       | a text about it was found                     |
| read    | Library.Read     | found       | read        | the reading is in the life log                |
| note    | Memory.Store     | read        | noted       | a note made from what was read                |
| claim   | (the 9B)         | read        | claimed     | one claim of what she now knows               |
| check   | Guard.Ground     | claimed     | grounded    | every sentence of the claim is in what she read |
| propose | Self.Propose     | recalled    | proposed    | a change to her own code, reviewed and tested |

``needs`` of a goal: ``knowledge`` → {grounded}; ``self`` (a habit or behaviour of her own) → {proposed}, only when
Self.Propose exists; otherwise nothing gives it and the plan is STUCK.
"""

from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass


@dataclass(frozen=True)
class Action:
    name: str
    capability: str
    needs: frozenset
    gives: frozenset
    expect: str


VOCABULARY = (
    Action("recall", "Memory.Search", frozenset(), frozenset({"recalled", "read"}),
           "something of mine came back to work from"),
    Action("task", "Tasks.Propose", frozenset(), frozenset({"read"}),
           "a step done by reading files or my memory, its result kept"),
    Action("search", "Library.Search", frozenset(), frozenset({"found"}), "a text about it was found"),
    Action("read", "Library.Read", frozenset({"found"}), frozenset({"read"}), "the reading is in my life log"),
    Action("note", "Memory.Store", frozenset({"read"}), frozenset({"noted"}), "a note made from what I read"),
    Action("claim", "", frozenset({"read"}), frozenset({"claimed"}), "one claim of what I now know"),
    Action("check", "Guard.Ground", frozenset({"claimed"}), frozenset({"grounded"}),
           "every sentence of the claim is in what I read"),
    Action("propose", "Self.Propose", frozenset({"recalled"}), frozenset({"proposed"}),
           "a change to my own code, reviewed and tested"),
)
NEEDS = {"knowledge": frozenset({"grounded"}), "self": frozenset({"proposed"})}
# 12-17: a reading goal is reached by reading, not by recalling or a background task (the first live plan, goal 27,
# came out recall → claim → check: shortest, but not what she does for it)
NOT_FOR = {"reading": {"recall", "task"}}


def plan(needs: str, have: frozenset = frozenset(), available=None, kind: str = "goal") -> dict:
    """{steps: [{action, capability, expect}], stuck: None} or {steps: [], stuck: <why>}."""
    goal = NEEDS.get(needs)
    if goal is None:
        return {"steps": [], "stuck": f"I do not know how to reach a goal of kind {needs!r}"}
    actions = [a for a in VOCABULARY if (not a.capability or available is None or a.capability in available)
               and a.name not in NOT_FOR.get(kind, ())]
    reachable = set(have).union(*(a.gives for a in actions))
    missing = sorted(goal - reachable)
    if missing:
        return {"steps": [], "stuck": f"none of my actions gives {', '.join(missing)}"}
    count = itertools.count()
    frontier = [(len(goal - have), 0, next(count), have, [])]
    seen = {have}
    while frontier:
        _, cost, _, state, path = heapq.heappop(frontier)
        if goal <= state:
            return {"steps": [{"action": a.name, "capability": a.capability, "expect": a.expect} for a in path],
                    "stuck": None}
        for action in actions:
            if action.needs <= state and not action.gives <= state:
                nxt = state | action.gives
                if nxt not in seen:
                    seen.add(nxt)
                    heapq.heappush(frontier, (cost + 1 + len(goal - nxt), cost + 1, next(count), nxt, path + [action]))
    return {"steps": [], "stuck": "no order of my actions gets there"}
