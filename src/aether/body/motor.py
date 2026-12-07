"""Motor control: PID pointer trajectories and verified actions (M7).

Raw HID events can be lost and a real pointer does not land exactly where it
was sent. The Body closes the loop: it observes after it acts, steers the
pointer with a PID controller until it is on target, and checks that every
action had an effect before it reports success.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..hal import DeviceError, Driver, Frame
from ..hal.components import frame_text, locate


@dataclass
class PID:
    """One axis. ``step(error)`` returns the correction for this tick."""

    kp: float = 0.6
    ki: float = 0.05
    kd: float = 0.15
    limit: float = 12.0          # largest move per tick (trajectory smoothness)
    _integral: float = 0.0
    _previous: float | None = None

    def reset(self) -> None:
        self._integral, self._previous = 0.0, None

    def step(self, error: float) -> float:
        self._integral = max(-self.limit, min(self.limit, self._integral + error))  # anti-windup
        derivative = 0.0 if self._previous is None else error - self._previous
        self._previous = error
        output = self.kp * error + self.ki * self._integral + self.kd * derivative
        return max(-self.limit, min(self.limit, output))


@dataclass
class Trajectory:
    target: tuple[int, int]
    points: list[tuple[int, int]] = field(default_factory=list)
    reached: bool = False

    @property
    def steps(self) -> int:
        return max(0, len(self.points) - 1)


class VerifyError(Exception):
    def __init__(self, message: str, attempts: int):
        super().__init__(message)
        self.attempts = attempts


def _towards(output: float, error: int) -> int:
    move = round(output)
    if move == 0 and error != 0:
        move = 1 if error > 0 else -1  # never stall short of the target
    return move


class Motor:

    def __init__(self, driver: Driver, *, max_steps: int = 60, attempts: int = 3,
                 pid: tuple[float, float, float] = (0.6, 0.05, 0.15), max_speed: float = 12.0):
        self.driver = driver
        self.max_steps = max_steps
        self.attempts = attempts
        self.gains = pid
        self.max_speed = max_speed

    # ------------------------------------------------------------------
    # Pointer
    # ------------------------------------------------------------------

    def pointer(self) -> tuple[int, int]:
        frame = self.driver.capture()
        if frame.pointer is None:
            raise DeviceError("NO_POINTER", f"the {self.driver.name} world has no pointer")
        return frame.pointer

    def move_to(self, x: int, y: int) -> Trajectory:
        """Steer the pointer to (x, y) by relative moves, using what it observes after each one."""
        kp, ki, kd = self.gains
        axes = (PID(kp, ki, kd, self.max_speed), PID(kp, ki, kd, self.max_speed))
        position = self.pointer()
        trajectory = Trajectory((x, y), [position])
        for _ in range(self.max_steps):
            ex, ey = x - position[0], y - position[1]
            if ex == 0 and ey == 0:
                trajectory.reached = True
                break
            dx = _towards(axes[0].step(ex), ex) if ex else 0
            dy = _towards(axes[1].step(ey), ey) if ey else 0
            position = tuple(self.driver.move(dx, dy))
            trajectory.points.append(position)
        else:
            trajectory.reached = position == (x, y)
        return trajectory

    # ------------------------------------------------------------------
    # Verified actions
    # ------------------------------------------------------------------

    def click_at(self, x: int, y: int, expect: str | None = None) -> dict:
        """Move there, click, and confirm the screen reacted (and shows ``expect``, if given)."""
        last = ""
        for attempt in range(1, self.attempts + 1):
            trajectory = self.move_to(x, y)
            if not trajectory.reached:
                last = f"pointer did not reach ({x}, {y}) in {self.max_steps} steps"
                continue
            before = self.driver.capture()
            self.driver.button()
            after = self.driver.capture()
            if after.number == before.number:
                last = "the click had no effect (lost?)"
                continue
            if expect is not None and expect not in frame_text(after):
                raise VerifyError(f"clicked, but {expect!r} did not appear", attempt)
            return {"attempts": attempt, "steps": trajectory.steps, "frame": after}
        raise VerifyError(last, self.attempts)

    def click_text(self, text: str, occurrence: int = 1, expect: str | None = None) -> dict:
        x, y = locate(self.driver.capture(), text, occurrence)
        return self.click_at(x, y, expect)

    def press(self, key: str, expect: str | None = None, times: int = 1) -> dict:
        attempts = 0
        for _ in range(times - 1):  # key repeat: each press verified, only the last one checks `expect`
            attempts += self._press_once(key, None)["attempts"]
        outcome = self._press_once(key, expect)
        outcome["attempts"] += attempts
        return outcome

    def _press_once(self, key: str, expect: str | None) -> dict:
        last = ""
        for attempt in range(1, self.attempts + 1):
            before = self.driver.capture()
            self.driver.key(key)
            after = self.driver.capture()
            if after.number == before.number:
                last = f"{key} had no effect (lost?)"
                continue
            if expect is not None and expect not in frame_text(after):
                raise VerifyError(f"pressed {key}, but {expect!r} did not appear", attempt)
            return {"attempts": attempt, "frame": after}
        raise VerifyError(last, self.attempts)

    def type(self, text: str) -> dict:
        """Type character by character; a keystroke that changes nothing is sent again."""
        retries = 0
        for char in text:
            key = "Enter" if char == "\n" else char
            for attempt in range(1, self.attempts + 1):
                before = self.driver.capture().number
                self.driver.key(key)
                if self.driver.capture().number != before:
                    break
                retries += 1
            else:
                raise VerifyError(f"could not type {char!r} after {self.attempts} tries", self.attempts)
        return {"attempts": 1 + retries, "retries": retries, "frame": self.driver.capture()}


def frame_summary(frame: Frame) -> str:
    return frame_text(frame)
