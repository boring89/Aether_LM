"""Boards and other grids (M40, 12-13): many equal boxes on a regular lattice, named by cell.

A chessboard, a map of tiles, a spreadsheet's cells or a game's inventory are all the same thing to the eyes: at
least nine flat regions of one size (within 2 px), in at least three rows and three columns, at a regular pitch,
filling at least 80% of the lattice they span. The cells are not listed one by one; what lies in them is, named
by cell (``r1c1`` is the top left) so a move reads "r5c4 -> r4c4".
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from .rules import Box, box

MIN_CELL = 12


@dataclass
class Grid:
    x: int
    y: int
    cols: int
    rows: int
    pitch_x: float
    pitch_y: float
    members: tuple[int, ...] = ()   # the flats that are its cells

    @property
    def box(self) -> Box:
        return (self.x, self.y, round(self.cols * self.pitch_x), round(self.rows * self.pitch_y))

    def cell(self, point) -> str | None:
        col = int((point[0] - self.x) // self.pitch_x)
        row = int((point[1] - self.y) // self.pitch_y)
        if 0 <= col < self.cols and 0 <= row < self.rows:
            return f"r{row + 1}c{col + 1}"
        return None

    def centre(self, row: int, col: int) -> tuple[float, float]:
        """The centre of cell r{row}c{col} (1-based), the point a ``CLICK r4c4`` lands on (12-13, review)."""
        return self.x + (col - 0.5) * self.pitch_x, self.y + (row - 0.5) * self.pitch_y

    def as_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "cols": self.cols, "rows": self.rows,
                "pitch": [round(self.pitch_x, 1), round(self.pitch_y, 1)]}


def _axis(values: list[int]) -> tuple[list[int], float] | None:
    """The lattice positions along one axis (values within 2 px merged) and their pitch, if regular."""
    merged: list[int] = []
    for v in sorted(values):
        if not merged or v - merged[-1] > 2:
            merged.append(v)
    if len(merged) < 3:
        return None
    gaps = [b - a for a, b in zip(merged, merged[1:])]
    pitch = min(gaps)
    if pitch < MIN_CELL or any(abs(g / pitch - round(g / pitch)) > 0.08 for g in gaps):
        return None
    return merged, float(pitch)


def find_grid(flats: list[dict]) -> Grid | None:
    sizes: dict[tuple[int, int], list[int]] = {}
    for i, f in enumerate(flats):
        if f["w"] >= MIN_CELL and f["h"] >= MIN_CELL:
            key = next((k for k in sizes if abs(k[0] - f["w"]) <= 2 and abs(k[1] - f["h"]) <= 2), (f["w"], f["h"]))
            sizes.setdefault(key, []).append(i)
    best = None
    for key, members in sizes.items():
        if len(members) < 9:
            continue
        xs = _axis([flats[i]["x"] for i in members])
        ys = _axis([flats[i]["y"] for i in members])
        if xs is None or ys is None:
            continue
        cols = round((xs[0][-1] - xs[0][0]) / xs[1]) + 1
        rows = round((ys[0][-1] - ys[0][0]) / ys[1]) + 1
        if cols < 3 or rows < 3 or len(members) < 0.8 * cols * rows:
            continue
        grid = Grid(xs[0][0], ys[0][0], cols, rows, xs[1], ys[1], tuple(members))
        if best is None or len(members) > len(best.members):
            best = grid
    return best


def cell_fill(flats: list[dict], grid: Grid, point) -> list[int] | None:
    """The fill of the cell under a point (its own flat region, or the commonest cell colour)."""
    for i in grid.members:
        b = box(flats[i])
        if b[0] <= point[0] < b[0] + b[2] and b[1] <= point[1] < b[1] + b[3]:
            return flats[i]["fill"]
    fills = [tuple(flats[i]["fill"]) for i in grid.members]
    return list(statistics.mode(fills)) if fills else None
