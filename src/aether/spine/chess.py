"""Her chess look-ahead (M43 S6, planner 2, docs/m43.md §3): a board, a legal-move generator and an alpha-beta
search, in plain Python on the Mac (no numpy, nothing installed).

It is hers, not the opponent's: Stockfish in the VM plays against her and judges her moves; this looks ahead for
her. It only suggests (the best few moves, each with its score and the line behind it); the 9B still chooses.

Squares are 0x88 (rank * 16 + file, a1 = 0). Pieces are letters, uppercase white, lowercase black; "." is empty.
Scores are centipawns from the side to move.
"""

from __future__ import annotations

import time

FILES = "abcdefgh"
N, S, E, W = 16, -16, 1, -1
KNIGHT = (33, 31, 18, 14, -33, -31, -18, -14)
KING = (N, S, E, W, N + E, N + W, S + E, S + W)
ROOK = (N, S, E, W)
BISHOP = (N + E, N + W, S + E, S + W)
VALUE = {"P": 100, "N": 320, "B": 330, "R": 500, "Q": 900, "K": 0}
MATE = 100_000
START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def square(name: str) -> int:
    return (int(name[1]) - 1) * 16 + FILES.index(name[0])


def name(sq: int) -> str:
    return FILES[sq & 7] + str((sq >> 4) + 1)


def uci(move: tuple) -> str:
    return name(move[0]) + name(move[1]) + (move[2].lower() if move[2] else "")


class Position:
    __slots__ = ("board", "white", "castling", "ep", "half", "full")

    def __init__(self, board, white, castling, ep, half=0, full=1):
        self.board, self.white, self.castling, self.ep, self.half, self.full = board, white, castling, ep, half, full

    @classmethod
    def from_fen(cls, fen: str = START) -> "Position":
        parts = fen.split()
        board = ["."] * 128
        for r, row in enumerate(parts[0].split("/")):
            f = 0
            for ch in row:
                if ch.isdigit():
                    f += int(ch)
                else:
                    board[(7 - r) * 16 + f] = ch
                    f += 1
        castling = "" if len(parts) < 3 or parts[2] == "-" else parts[2]
        ep = -1 if len(parts) < 4 or parts[3] == "-" else square(parts[3])
        half = int(parts[4]) if len(parts) > 4 else 0
        full = int(parts[5]) if len(parts) > 5 else 1
        return cls(board, len(parts) < 2 or parts[1] == "w", castling, ep, half, full)

    def fen(self) -> str:
        rows = []
        for r in range(7, -1, -1):
            row, empty = "", 0
            for f in range(8):
                p = self.board[r * 16 + f]
                if p == ".":
                    empty += 1
                else:
                    row += (str(empty) if empty else "") + p
                    empty = 0
            rows.append(row + (str(empty) if empty else ""))
        return (f"{'/'.join(rows)} {'w' if self.white else 'b'} {self.castling or '-'} "
                f"{name(self.ep) if self.ep >= 0 else '-'} {self.half} {self.full}")

    # ------------------------------------------------------------------ attacks and moves

    def attacked(self, sq: int, by_white: bool) -> bool:
        b = self.board
        pawn = "P" if by_white else "p"
        for d in ((S + E, S + W) if by_white else (N + E, N + W)):
            t = sq + d
            if not t & 0x88 and b[t] == pawn:
                return True
        knight, king = ("N", "K") if by_white else ("n", "k")
        for d in KNIGHT:
            t = sq + d
            if not t & 0x88 and b[t] == knight:
                return True
        for d in KING:
            t = sq + d
            if not t & 0x88 and b[t] == king:
                return True
        rq, bq = ("R", "Q") if by_white else ("r", "q")
        for dirs, a, q in ((ROOK, rq, bq), (BISHOP, "B" if by_white else "b", bq)):
            for d in dirs:
                t = sq + d
                while not t & 0x88:
                    p = b[t]
                    if p != ".":
                        if p == a or p == q:
                            return True
                        break
                    t += d
        return False

    def king(self, white: bool) -> int:
        k = "K" if white else "k"
        return self.board.index(k)

    def in_check(self) -> bool:
        return self.attacked(self.king(self.white), not self.white)

    def pseudo(self, captures_only: bool = False) -> list[tuple]:
        b, white, moves = self.board, self.white, []
        own = str.isupper if white else str.islower
        for sq in range(128):
            if sq & 0x88:
                continue
            p = b[sq]
            if p == "." or not own(p):
                continue
            kind = p.upper()
            if kind == "P":
                fwd, start, last = (N, 1, 7) if white else (S, 6, 0)
                t = sq + fwd
                if not captures_only and not t & 0x88 and b[t] == ".":
                    if t >> 4 == last:
                        moves += [(sq, t, q) for q in "QRBN"]
                    else:
                        moves.append((sq, t, ""))
                        if sq >> 4 == start and b[t + fwd] == ".":
                            moves.append((sq, t + fwd, ""))
                for d in (fwd + E, fwd + W):
                    t = sq + d
                    if t & 0x88:
                        continue
                    if (b[t] != "." and not own(b[t])) or t == self.ep:
                        if t >> 4 == last:
                            moves += [(sq, t, q) for q in "QRBN"]
                        else:
                            moves.append((sq, t, ""))
            elif kind in "NK":
                for d in (KNIGHT if kind == "N" else KING):
                    t = sq + d
                    if t & 0x88:
                        continue
                    q = b[t]
                    if q == "." and not captures_only or q != "." and not own(q):
                        moves.append((sq, t, ""))
            else:
                dirs = ROOK if kind == "R" else BISHOP if kind == "B" else ROOK + BISHOP
                for d in dirs:
                    t = sq + d
                    while not t & 0x88:
                        q = b[t]
                        if q == ".":
                            if not captures_only:
                                moves.append((sq, t, ""))
                        else:
                            if not own(q):
                                moves.append((sq, t, ""))
                            break
                        t += d
        if not captures_only:  # castling: the king not in check, not passing or landing on an attacked square
            rank, k, opp = (0, "K", False) if white else (112, "k", True)
            if b[rank + 4] == k:
                if (("K" if white else "k") in self.castling and b[rank + 5] == b[rank + 6] == "."
                        and b[rank + 7] == ("R" if white else "r")
                        and not any(self.attacked(rank + f, opp) for f in (4, 5, 6))):
                    moves.append((rank + 4, rank + 6, ""))
                if (("Q" if white else "q") in self.castling and b[rank + 1] == b[rank + 2] == b[rank + 3] == "."
                        and b[rank] == ("R" if white else "r")
                        and not any(self.attacked(rank + f, opp) for f in (4, 3, 2))):
                    moves.append((rank + 4, rank + 2, ""))
        return moves

    def play(self, move: tuple) -> "Position":
        fr, to, promo = move
        b = self.board[:]
        p = b[fr]
        captured = b[to]
        b[to], b[fr] = p, "."
        kind = p.upper()
        ep = -1
        if kind == "P":
            if to == self.ep:  # en passant: the pawn taken is behind the square moved to
                b[to + (S if self.white else N)] = "."
                captured = "p"
            if abs(to - fr) == 32:
                ep = (fr + to) // 2
            if promo:
                b[to] = promo.upper() if self.white else promo.lower()
        elif kind == "K" and abs(to - fr) == 2:  # castling: the rook jumps over
            rank = fr & 0x70
            if to > fr:
                b[rank + 5], b[rank + 7] = b[rank + 7], "."
            else:
                b[rank + 3], b[rank] = b[rank], "."
        castling = self.castling
        if castling:
            for sq, lose in ((4, "KQ"), (116, "kq"), (0, "Q"), (7, "K"), (112, "q"), (119, "k")):
                if fr == sq or to == sq:
                    castling = "".join(c for c in castling if c not in lose)
        half = 0 if kind == "P" or captured != "." else self.half + 1
        return Position(b, not self.white, castling, ep, half, self.full + (0 if self.white else 1))

    def legal(self) -> list[tuple]:
        out = []
        for m in self.pseudo():
            nxt = self.play(m)
            if not nxt.attacked(nxt.king(self.white), nxt.white):
                out.append(m)
        return out

    def parse(self, text: str) -> tuple | None:
        for m in self.legal():
            if uci(m) == text:
                return m
        return None


def perft(pos: Position, depth: int) -> int:
    if depth == 0:
        return 1
    return sum(perft(pos.play(m), depth - 1) for m in pos.legal())


# ---------------------------------------------------------------------------------------------------------------
# Evaluation: material and simple piece-square terms (centre, advanced pawns, an early king kept home)
# ---------------------------------------------------------------------------------------------------------------

def _centre(sq: int) -> int:
    f, r = sq & 7, sq >> 4
    return 6 - (abs(2 * f - 7) + abs(2 * r - 7)) // 2  # 6 in the centre, 0 in the corners


def evaluate(pos: Position) -> int:
    score = 0
    pieces = 0
    for sq in range(128):
        if sq & 0x88:
            continue
        p = pos.board[sq]
        if p == ".":
            continue
        white = p.isupper()
        kind = p.upper()
        v = VALUE[kind]
        if kind in "NB":
            v += 4 * _centre(sq)
        elif kind == "P":
            rank = (sq >> 4) if white else 7 - (sq >> 4)
            v += 6 * (rank - 1) + (8 if 2 <= (sq & 7) <= 5 and rank >= 3 else 0)
        elif kind == "Q":
            v += _centre(sq)
        if kind != "K" and kind != "P":
            pieces += 1
        score += v if white else -v
    for white in (True, False):  # the king: home and castled while pieces remain, central in the endgame
        k = pos.king(white)
        home = (k >> 4) == (0 if white else 7)
        bonus = (10 if home else -20) + (15 if home and (k & 7) in (1, 2, 6) else 0) if pieces > 6 \
            else 4 * _centre(k)
        score += bonus if white else -bonus
    return score if pos.white else -score


# ---------------------------------------------------------------------------------------------------------------
# Search: iterative deepening, alpha-beta with a capture-only quiescence, captures first (most valuable victim)
# ---------------------------------------------------------------------------------------------------------------

class Timeout(Exception):
    pass


class Search:
    def __init__(self, seconds: float = 4.0, clock=time.monotonic, max_nodes: int = 400_000, evaluate=None):
        self.seconds, self.clock, self.max_nodes = seconds, clock, max_nodes
        self.evaluate = evaluate or globals()["evaluate"]  # 12-19: her learned evaluation, when she has one
        self.nodes = 0
        self.deadline = 0.0

    def _tick(self):
        self.nodes += 1
        if self.nodes & 1023 == 0 and (self.clock() > self.deadline or self.nodes > self.max_nodes):
            raise Timeout

    @staticmethod
    def _order(pos: Position, moves: list[tuple], first: tuple | None = None) -> list[tuple]:
        b = pos.board

        def key(m):
            if m == first:
                return -10_000
            victim = b[m[1]]
            if victim != ".":
                return -(VALUE[victim.upper()] * 10 - VALUE[b[m[0]].upper()] // 10)
            return -800 if m[2] else 0
        return sorted(moves, key=key)

    def quiesce(self, pos: Position, alpha: int, beta: int, ply: int) -> int:
        self._tick()
        stand = self.evaluate(pos)
        if stand >= beta:
            return stand
        alpha = max(alpha, stand)
        for m in self._order(pos, pos.pseudo(captures_only=True)):
            nxt = pos.play(m)
            if nxt.attacked(nxt.king(pos.white), nxt.white):
                continue
            score = -self.quiesce(nxt, -beta, -alpha, ply + 1)
            if score >= beta:
                return score
            alpha = max(alpha, score)
        return alpha

    def negamax(self, pos: Position, depth: int, alpha: int, beta: int, ply: int) -> tuple[int, list]:
        self._tick()
        if depth <= 0:
            return self.quiesce(pos, alpha, beta, ply), []
        best, line, any_legal = -MATE * 2, [], False
        for m in self._order(pos, pos.pseudo()):
            nxt = pos.play(m)
            if nxt.attacked(nxt.king(pos.white), nxt.white):
                continue
            any_legal = True
            score, sub = self.negamax(nxt, depth - 1, -beta, -alpha, ply + 1)
            score = -score
            if score > best:
                best, line = score, [m] + sub
            if score > alpha:
                alpha = score
            if alpha >= beta:
                break
        if not any_legal:
            return (-MATE + ply if pos.in_check() else 0), []
        return best, line

    def look(self, pos: Position, top: int = 3) -> dict:
        """The best ``top`` moves, each with its score and the line it expects, from the deepest search finished
        in time. Every root move is searched with the full window, so each score is exact at that depth."""
        self.nodes, start = 0, self.clock()
        self.deadline = start + self.seconds
        moves = self._order(pos, pos.legal())
        if not moves:
            return {"moves": [], "depth": 0, "nodes": 0, "seconds": 0.0}
        done, depth = None, 0
        try:
            for depth in range(1, 8):
                scored = []
                for m in moves:
                    score, sub = self.negamax(pos.play(m), depth - 1, -MATE * 2, MATE * 2, 1)
                    scored.append((-score, m, [m] + sub))
                scored.sort(key=lambda s: -s[0])
                done, moves = (depth, scored), [s[1] for s in scored]
                if abs(scored[0][0]) > MATE - 100:  # a mate found: deeper will not change it
                    break
        except Timeout:
            pass
        if done is None:  # not even depth 1 in time: the ordered moves, unscored
            return {"moves": [{"move": uci(m), "score": None, "line": [uci(m)]} for m in moves[:top]],
                    "depth": 0, "nodes": self.nodes, "seconds": round(self.clock() - start, 2)}
        depth, scored = done
        return {"moves": [{"move": uci(m), "score": s, "line": [uci(x) for x in line[:6]]} for s, m, line in
                          scored[:top]],
                "depth": depth, "nodes": self.nodes, "seconds": round(self.clock() - start, 2)}


def describe(score: int | None) -> str:
    """A score in words for the 9B: pawns, or mate in N."""
    if score is None:
        return "not scored"
    if abs(score) > MATE - 100:
        n = (MATE - abs(score) + 1) // 2
        return f"mate in {n} for you" if score > 0 else f"you are mated in {n}"
    return f"{score / 100:+.1f} pawns"
