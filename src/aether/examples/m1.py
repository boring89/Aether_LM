"""M1 prototype (spec §85, §91): two dummy components run the full loop.

    START -> register -> discover DMZ -> build registries -> RUN
    Arm pushes Current State -> Core routes -> Planner gets data
    Planner sets Arm's Target State -> Arm updates Current State
    Core observes health -> STOP

Run:  PYTHONPATH=src python -m aether.examples.m1
"""

from __future__ import annotations

import threading

from aether.core import AbstractComponent, AetherCore, ComponentError, DataHandle, Result, Schema
from aether.security import Policy, SecurityCore


POSITION = "Arm.Current.Position"
TEMPERATURE = "Arm.Current.Temperature"
TARGET = "Arm.Target.Position"
REACHED = "Arm.Reached"
RESET = "Arm.Reset"


class Arm(AbstractComponent):
    """Dummy actuator: moves its Current Position toward its Target Position."""

    name = "Arm"
    tick_interval = 0.02

    def __init__(self, step: float = 10.0, temperature: float = 40.0, max_temperature: float = 80.0):
        super().__init__()
        self.step = step
        self.position = 0.0
        self.target = 0.0
        self.temperature = temperature
        self.max_temperature = max_temperature

    def define(self, dmz):
        dmz.current(POSITION, Schema(float, minimum=0, maximum=180), "Joint angle in degrees")
        dmz.current(TEMPERATURE, Schema(float), "Motor temperature in °C")
        dmz.target(TARGET, Schema(float, minimum=0, maximum=180), "Desired joint angle")
        dmz.event(REACHED, Schema.struct(position=float), "Target position reached")
        dmz.capability(RESET, None, "Return to 0° and clear the target")

    def on_initialize(self):
        self.push(POSITION, self.position)
        self.push(TEMPERATURE, self.temperature)

    def on_set(self, name, value):
        if self.temperature >= self.max_temperature:
            return self.reject(ComponentError.OVERHEAT, f"motor at {self.temperature:.0f}°C")
        self.target = float(value)
        return None

    def on_request(self, name, params):
        if name == RESET:
            self.target = 0.0
            return Result.completed(source=self.name, message="resetting to 0°")
        return super().on_request(name, params)

    def tick(self):
        if self.position == self.target:
            return

        delta = self.target - self.position
        self.position += max(-self.step, min(self.step, delta))
        self.temperature += 1.0

        self.push(POSITION, self.position)
        self.push(TEMPERATURE, self.temperature)

        if self.position == self.target:
            self.push(REACHED, {"position": self.position})


class Planner(AbstractComponent):
    """Dummy controller: watches the arm and asks it to reach a goal."""

    name = "Planner"

    def __init__(self, goal: float = 90.0):
        super().__init__()
        self.goal = goal
        self.observed: list[float] = []
        self.set_ticket = None
        self.reached = threading.Event()

    def define(self, dmz):
        dmz.subscribe(POSITION, REACHED)

    def on_data(self, handle: DataHandle):
        if handle.name == REACHED:
            if handle.value["position"] == self.goal:
                self.reached.set()
            return

        # Routed data arrives as a handle; get() returns the latest generation.
        latest = self.get(POSITION)
        self.observed.append(latest.value.value)

        if self.set_ticket is None and latest.value.value != self.goal:
            self.set_ticket = self.set(TARGET, self.goal)


def default_policy() -> Policy:
    return (
        Policy()
        .allow("Planner", "READ", "Arm.Current.*", REACHED)
        .allow("Planner", "WRITE", TARGET)
    )


def build(goal: float = 90.0, **core_options) -> tuple[AetherCore, Arm, Planner]:
    core = AetherCore(SecurityCore(default_policy()), **core_options)
    arm = Arm()
    planner = Planner(goal)
    core.register(arm)
    core.register(planner)
    return core, arm, planner


def main() -> None:
    core, arm, planner = build()

    print("[M1] registered:", ", ".join(core.components.names()))
    print("[M1] data types:", ", ".join(sorted(core.data.names())))

    with core:
        reached = planner.reached.wait(5.0)
        print(f"[M1] planner set {TARGET}: {planner.set_ticket.wait(1.0).status}")
        print(f"[M1] arm reached goal: {reached}; position={arm.position}, observed {len(planner.observed)} updates")

        print("[M1] structural rejection:", planner.set(TARGET, "hello").result.code)
        print("[M1] not writable:", planner.set(POSITION, 10.0).result.code)
        print("[M1] no permission:", planner.request(RESET).result.code)

        arm.temperature = 99.0
        final = planner.set(TARGET, 10.0).wait(1.0)
        print(f"[M1] runtime rejection: {final.code} from {final.source}")

        for name, health in core.check_health().items():
            print(f"[M1] health {name}: {health.state} healthy={health.healthy} errors={health.error_count}")

    print("[M1] stopped:", {c.name: str(c.state) for c in core.components.all()})


if __name__ == "__main__":
    main()
