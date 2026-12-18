"""Her chess evaluation, learned from games (M43, 12-19): what a position is worth, as piece-square tables for the
middle game and the endgame, tapered by how many pieces are left, tuned from the results of games her own search
plays against itself (the Texel method: a logistic fit of the outcome to the score). Plain Python on the Mac.

Planner 2 ("AlphaZero-style") in a form that runs here: the loop is the same (play yourself, learn what wins,
keep the new evaluation only if it beats the old one), but the learned part is a table, not a deep net, because
a search in plain Python evaluates thousands of positions a move and a net would be a hundred times slower. It
starts from the hand-written evaluation and is kept only when it wins a match against the one in use.
"""

from __future__ import annotations

import concurrent.futures as cf
import math
import os
import random
import time

from . import chess

KINDS = "PNBRQK"
PHASE = {"N": 1, "B": 1, "R": 2, "Q": 4}
FULL_PHASE = 24


def _centre(i: int) -> int:
    return chess._centre((i // 8) * 16 + i % 8)


def from_hand() -> dict:
    """The hand-written evaluation as tables (white's view, a1 = 0, h8 = 63): the starting point."""
    mg, eg = {}, {}
    for k in KINDS:
        m, e = [], []
        for i in range(64):
            rank, file = i // 8, i % 8
            v = chess.VALUE[k]
            if k in "NB":
                v += 4 * _centre(i)
            elif k == "P":
                v += 6 * (rank - 1) + (8 if 2 <= file <= 5 and rank >= 3 else 0)
            elif k == "Q":
                v += _centre(i)
            if k == "K":
                m.append((10 if rank == 0 else -20) + (15 if rank == 0 and file in (1, 2, 6) else 0))
                e.append(4 * _centre(i))
            else:
                m.append(v)
                e.append(v)
        mg[k], eg[k] = m, e
    return {"mg": mg, "eg": eg}


def features(pos: chess.Position) -> tuple[int, list[tuple[str, int, int]]]:
    """(phase, [(kind, square from its own side's view, +1 white / -1 black)])."""
    phase, out = 0, []
    for sq in range(128):
        if sq & 0x88:
            continue
        p = pos.board[sq]
        if p == ".":
            continue
        k = p.upper()
        rank, file = sq >> 4, sq & 7
        if p.isupper():
            out.append((k, rank * 8 + file, 1))
        else:
            out.append((k, (7 - rank) * 8 + file, -1))
        phase += PHASE.get(k, 0)
    return min(phase, FULL_PHASE), out


def score_of(table: dict, phase: int, feats) -> float:
    """White's score in centipawns."""
    mg, eg = table["mg"], table["eg"]
    a = sum(mg[k][i] * s for k, i, s in feats)
    b = sum(eg[k][i] * s for k, i, s in feats)
    return (a * phase + b * (FULL_PHASE - phase)) / FULL_PHASE


def make_eval(table: dict):
    """An evaluation for chess.Search: centipawns from the side to move."""
    def evaluate(pos: chess.Position) -> int:
        phase, feats = features(pos)
        v = int(score_of(table, phase, feats))
        return v if pos.white else -v
    return evaluate


# ------------------------------------------------------------------ games against herself

def play_game(white: dict | None, black: dict | None, seed: int, nodes: int = 1500, plies: int = 160,
              opening: int = 6) -> tuple[float, list]:
    """One game, each side searching with its table (None: the hand-written one) up to ``nodes`` a move. The first
    ``opening`` plies are random, so no two games are alike. Returns (white's result 1/0.5/0, quiet positions)."""
    rng = random.Random(seed)
    evals = {True: make_eval(white) if white else chess.evaluate, False: make_eval(black) if black else chess.evaluate}
    pos, seen, quiet = chess.Position.from_fen(), {}, []
    for ply in range(plies):
        legal = pos.legal()
        if not legal:
            return (0.0 if pos.white else 1.0) if pos.in_check() else 0.5, quiet
        key = " ".join(pos.fen().split()[:4])
        seen[key] = seen.get(key, 0) + 1
        if seen[key] >= 3 or pos.half >= 100:
            return 0.5, quiet
        if ply < opening:
            move = rng.choice(legal)
        else:
            found = chess.Search(seconds=10.0, max_nodes=nodes, evaluate=evals[pos.white]).look(pos, top=1)
            move = pos.parse(found["moves"][0]["move"]) if found["moves"] else rng.choice(legal)
            if ply >= opening + 2 and not pos.in_check() and pos.board[move[1]] == ".":
                quiet.append(features(pos))
        pos = pos.play(move)
    # out of moves: the side ahead by the hand-written count of material wins only when far ahead
    material = sum((chess.VALUE[p.upper()] if p.isupper() else -chess.VALUE[p.upper()])
                   for p in pos.board if p not in ".")
    return (1.0 if material > 300 else 0.0 if material < -300 else 0.5), quiet


def _below_her() -> None:
    os.nice(10)  # the practice's processes run below the daemon itself


def _game(args):
    white, black, seed, nodes = args
    return play_game(white, black, seed, nodes)


def self_play(table: dict | None, games: int, seed: int, workers: int = 4, nodes: int = 1500) -> list:
    """Positions labelled with the game's result: [(result, phase, feats)]."""
    out = []
    with cf.ProcessPoolExecutor(max_workers=workers, initializer=_below_her) as pool:
        for result, quiet in pool.map(_game, [(table, table, seed + g, nodes) for g in range(games)]):
            out += [(result, phase, feats) for phase, feats in quiet]
    return out


def match(new: dict, old: dict | None, games: int, seed: int, workers: int = 4, nodes: int = 1500) -> float:
    """The new table's score against the old (1 a win, 0.5 a draw), colours alternating."""
    jobs = [((new, old) if g % 2 == 0 else (old, new)) + (seed + g, nodes) for g in range(games)]
    total = 0.0
    with cf.ProcessPoolExecutor(max_workers=workers, initializer=_below_her) as pool:
        for g, (result, _quiet) in enumerate(pool.map(_game, jobs)):
            total += result if g % 2 == 0 else 1.0 - result
    return total / games


# ------------------------------------------------------------------ learning

def _sigmoid(cp: float) -> float:
    return 1.0 / (1.0 + 10 ** (-cp / 400.0))


def error(table: dict, data: list) -> float:
    return sum((r - _sigmoid(score_of(table, ph, f))) ** 2 for r, ph, f in data) / max(1, len(data))


def tune(table: dict, data: list, epochs: int = 30, rate: float = 2000.0, kings_fixed: bool = False) -> dict:
    """Gradient steps on the mean squared error between the result and the score's win chance. Copies the table."""
    t = {"mg": {k: list(v) for k, v in table["mg"].items()}, "eg": {k: list(v) for k, v in table["eg"].items()}}
    n = max(1, len(data))
    c = math.log(10) / 400.0
    for _ in range(epochs):
        gm = {k: [0.0] * 64 for k in KINDS}
        ge = {k: [0.0] * 64 for k in KINDS}
        for r, ph, feats in data:
            s = _sigmoid(score_of(t, ph, feats))
            d = -2.0 * (r - s) * s * (1.0 - s) * c
            wm, we = d * ph / FULL_PHASE, d * (FULL_PHASE - ph) / FULL_PHASE
            for k, i, sign in feats:
                gm[k][i] += wm * sign
                ge[k][i] += we * sign
        for k in KINDS:
            if k == "K" and kings_fixed:
                continue
            for i in range(64):
                t["mg"][k][i] -= rate * gm[k][i] / n * 100
                t["eg"][k][i] -= rate * ge[k][i] / n * 100
    for part in ("mg", "eg"):
        for k in KINDS:
            t[part][k] = [round(v, 1) for v in t[part][k]]
    return t


class Practice:
    """Her chess practice's state: the table in use (None: the hand-written one), its generation, the positions
    kept from recent games, and what each round did."""

    keep_at = 0.58   # a new table is kept when it scores this much against the one in use, over match_games
    positions_max = 40_000

    def __init__(self, state: dict | None = None, workers: int = 4, nodes: int = 1500, clock=time.monotonic,
                 seed: int | None = None):
        state = state or {}
        self.table = state.get("table")
        self.generation = int(state.get("generation", 0))
        self.data = [tuple(d) for d in state.get("data") or []]
        self.history = list(state.get("history") or [])[-50:]
        self.games = int(state.get("games", 0))
        self.workers, self.nodes, self.clock = workers, nodes, clock
        self.seed = seed if seed is not None else random.randrange(10 ** 9)

    def state(self) -> dict:
        return {"table": self.table, "generation": self.generation, "games": self.games,
                "data": [list(d) for d in self.data[-self.positions_max:]], "history": self.history[-50:]}

    def round(self, games: int = 48, match_games: int = 64, epochs: int = 30) -> dict:
        """Play ``games`` against herself, learn from all positions kept, and keep the new table if it wins."""
        began = self.clock()
        fresh = self_play(self.table, games, self.seed + self.games * 7, self.workers, self.nodes)
        self.games += games
        self.data = (self.data + fresh)[-self.positions_max:]
        base = self.table or from_hand()
        new = tune(base, self.data, epochs=epochs)
        before, after = error(base, self.data), error(new, self.data)
        score = match(new, self.table, match_games, self.seed + 10 ** 6 + self.games, self.workers, self.nodes)
        kept = score >= self.keep_at
        if kept:
            self.table, self.generation = new, self.generation + 1
        done = {"games": games, "positions": len(self.data), "error": [round(before, 5), round(after, 5)],
                "match": round(score, 3), "kept": kept, "generation": self.generation,
                "seconds": round(self.clock() - began)}
        self.history.append({"time": round(time.time()), **done})
        return done
