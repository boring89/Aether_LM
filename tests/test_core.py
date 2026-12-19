import threading
import unittest

from aether.core import (
    AbstractComponent,
    AetherCore,
    ComponentError,
    CoreError,
    LifecycleState,
    Result,
    Schema,
    Status,
)
from aether.security import Policy, SecurityCore

from helpers import wait_until


class Sensor(AbstractComponent):
    name = "Sensor"

    def define(self, dmz):
        dmz.data("Sensor.Reading", Schema(float))
        dmz.event("Sensor.Alarm", Schema.struct(level=int))
        dmz.current("Sensor.Current.Mode", Schema(str, choices=("idle", "busy")))
        dmz.target("Sensor.Target.Mode", Schema(str, choices=("idle", "busy")))
        dmz.capability("Sensor.Calibrate", Schema.struct(offset=float), "Calibrate the sensor")
        dmz.capability("Sensor.Beep")

    def __init__(self):
        super().__init__()
        self.offset = 0.0
        self.refuse = False
        self.block = threading.Event()
        self.block.set()

    def on_set(self, name, value):
        self.block.wait()
        if self.refuse:
            return self.reject(ComponentError.BUSY, "measuring")
        return None

    def on_request(self, name, params):
        if name == "Sensor.Calibrate":
            self.offset = params["offset"]
            return Result.completed(source=self.name, value=self.offset)
        if name == "Sensor.Beep":
            raise RuntimeError("speaker missing")
        return super().on_request(name, params)


class Listener(AbstractComponent):
    name = "Listener"

    def __init__(self, *patterns):
        super().__init__()
        self.patterns = patterns or ("Sensor.*",)
        self.received = []

    def define(self, dmz):
        dmz.subscribe(*self.patterns)

    def on_data(self, handle):
        self.received.append((handle.name, handle.value))


def make_core(policy=None):
    core = AetherCore(SecurityCore(policy or Policy()))
    sensor, listener = Sensor(), Listener()
    core.register(sensor)
    core.register(listener)
    return core, sensor, listener


class RegistrationTest(unittest.TestCase):

    def test_dmz_discovery_builds_registries(self):
        core, sensor, listener = make_core()
        self.assertIn("Sensor.Reading", core.data)
        self.assertEqual(core.router.consumers("Sensor.Reading"), ("Listener",))
        self.assertEqual(core.router.consumers("Core.Health"), ())
        self.assertEqual(sensor.state, LifecycleState.CREATED)

    def test_conflicts_and_reserved_names(self):
        core, _, _ = make_core()
        with self.assertRaises(ValueError):
            core.register(Sensor())

        class Impostor(AbstractComponent):
            name = "Other"

            def define(self, dmz):
                dmz.data("Other.X")
                dmz.capability("Other.X")

        with self.assertRaises(ValueError):
            core.register(Impostor())

        class Reserved(AbstractComponent):
            name = "Core"

        with self.assertRaises(ValueError):
            core.register(Reserved())

    def test_unregister_releases_data(self):
        core, sensor, listener = make_core()
        with core:
            result = sensor.push("Sensor.Reading", 1.0)
            core.unregister("Sensor")
            self.assertNotIn("Sensor.Reading", core.data)
            self.assertFalse(result.value.is_valid())
            self.assertEqual(sensor.state, LifecycleState.STOPPED)
            self.assertEqual(
                listener.request("Sensor.Beep").result.code, CoreError.INVALID_CAPABILITY
            )


class PushAndRoutingTest(unittest.TestCase):

    def test_push_routes_to_authorized_subscribers(self):
        core, sensor, listener = make_core(Policy().allow("Listener", "READ", "Sensor.Reading"))
        with core:
            self.assertTrue(sensor.push("Sensor.Reading", 1.5).ok)
            self.assertTrue(sensor.push("Sensor.Alarm", {"level": 2}).ok)
            self.assertTrue(wait_until(lambda: len(listener.received) >= 1))
            threading.Event().wait(0.05)

        self.assertEqual(listener.received, [("Sensor.Reading", 1.5)])
        self.assertIn("Sensor.Alarm", [d.target for d in core.security.denials()])

    def test_push_validation(self):
        core, sensor, listener = make_core()
        self.assertEqual(sensor.push("Sensor.Reading", "x").code, CoreError.INVALID_TYPE)
        self.assertEqual(sensor.push("Sensor.Nope", 1.0).code, CoreError.UNKNOWN_DATA)
        self.assertEqual(listener.push("Sensor.Reading", 1.0).code, CoreError.NOT_OWNER)

    def test_late_subscriber_gets_current_value_but_not_events(self):
        core = AetherCore(SecurityCore(Policy().allow("Listener", "READ", "Sensor.*")))
        sensor, listener = Sensor(), Listener()
        core.register(sensor)
        with core:
            sensor.push("Sensor.Reading", 3.0)
            sensor.push("Sensor.Alarm", {"level": 1})
            core.register(listener)
            self.assertTrue(wait_until(lambda: listener.received))
            threading.Event().wait(0.05)
        self.assertEqual(listener.received, [("Sensor.Reading", 3.0)])

    def test_lifecycle_events_are_published(self):
        core = AetherCore(SecurityCore(Policy().allow("Watcher", "READ", "Core.*")))
        watcher = Listener("Core.ComponentState")
        watcher.name = "Watcher"
        watcher.dmz.owner = "Watcher"
        core.register(watcher)
        core.register(Sensor())
        with core:
            self.assertTrue(wait_until(
                lambda: ("Core.ComponentState", {"component": "Sensor", "previous": "READY", "state": "RUNNING"})
                in [(n, dict(v)) for n, v in watcher.received]
            ))


class GetTest(unittest.TestCase):

    def test_get_requires_permission_and_data(self):
        core, sensor, listener = make_core(Policy().allow("Listener", "READ", "Sensor.Reading"))
        self.assertEqual(listener.get("Sensor.Reading").code, CoreError.NOT_AVAILABLE)

        sensor.push("Sensor.Reading", 2.0)
        result = listener.get("Sensor.Reading")
        self.assertEqual(result.status, Status.COMPLETED)
        self.assertEqual(result.value.value, 2.0)

        denied = listener.get("Sensor.Current.Mode")
        self.assertEqual((denied.code, denied.source), (CoreError.NO_PERMISSION, "SecurityCore"))
        self.assertEqual(listener.get("Sensor.Alarm").code, CoreError.NOT_AVAILABLE)
        self.assertEqual(listener.get("Nope.X").code, CoreError.UNKNOWN_DATA)

    def test_owner_reads_own_data_without_grant(self):
        core, sensor, _ = make_core()
        sensor.push("Sensor.Current.Mode", "idle")
        self.assertTrue(sensor.get("Sensor.Current.Mode").ok)


class SetTest(unittest.TestCase):

    def setUp(self):
        self.core, self.sensor, self.listener = make_core(
            Policy().allow("Listener", "WRITE", "Sensor.Target.*").allow("Listener", "READ", "Sensor.Target.*")
        )

    def test_stage_one_rejections(self):
        listener = self.listener
        with self.core:
            self.assertEqual(listener.set("Sensor.Target.Mode", "fly").result.code, CoreError.INVALID_RANGE)
            self.assertEqual(listener.set("Sensor.Target.Mode", 1).result.code, CoreError.INVALID_TYPE)
            self.assertEqual(listener.set("Sensor.Current.Mode", "idle").result.code, CoreError.NOT_WRITABLE)
            self.assertEqual(listener.set("Sensor.Nope", "idle").result.code, CoreError.UNKNOWN_DATA)

        rejected = listener.set("Sensor.Target.Mode", "busy")
        self.assertEqual(rejected.result.code, CoreError.COMPONENT_UNAVAILABLE)
        self.assertTrue(rejected.done())

    def test_no_permission(self):
        core, sensor, listener = make_core()
        with core:
            ticket = listener.set("Sensor.Target.Mode", "busy")
            self.assertEqual(ticket.result.code, CoreError.NO_PERMISSION)
            self.assertEqual(ticket.wait(0).code, CoreError.NO_PERMISSION)

    def test_accepted_updates_target_and_routes(self):
        with self.core:
            ticket = self.listener.set("Sensor.Target.Mode", "busy")
            self.assertEqual(ticket.result.status, Status.ACCEPTED)
            final = ticket.wait(1.0)
            self.assertEqual((final.status, final.source), (Status.ACCEPTED, "Sensor"))
            self.assertEqual(self.sensor.read("Sensor.Target.Mode"), "busy")
            self.assertTrue(wait_until(lambda: ("Sensor.Target.Mode", "busy") in self.listener.received))

    def test_stage_two_rejection(self):
        self.sensor.refuse = True
        with self.core:
            final = self.listener.set("Sensor.Target.Mode", "busy").wait(1.0)
        self.assertEqual((final.status, final.code, final.source), (Status.REJECTED, ComponentError.BUSY, "Sensor"))
        self.assertIsNone(self.sensor.read("Sensor.Target.Mode"))

    def test_updates_apply_in_order(self):
        self.sensor.block.clear()
        with self.core:
            tickets = [self.listener.set("Sensor.Target.Mode", m) for m in ("busy", "idle", "busy", "idle")]
            self.sensor.block.set()
            results = [t.wait(1.0) for t in tickets]
        generations = [r.value.generation for r in results]
        self.assertEqual(generations, sorted(generations))
        self.assertEqual(self.sensor.read("Sensor.Target.Mode"), "idle")

    def test_paused_component_queues_requests(self):
        with self.core:
            self.core.pause("Sensor")
            ticket = self.listener.set("Sensor.Target.Mode", "busy")
            self.assertTrue(ticket.ok)
            self.assertEqual(ticket.wait(0.2).status, Status.TIMEOUT)
            self.core.resume("Sensor")
            self.assertEqual(ticket.wait(1.0).status, Status.ACCEPTED)

    def test_stop_rejects_pending_requests(self):
        self.sensor.block.clear()
        with self.core:
            first = self.listener.set("Sensor.Target.Mode", "busy")
            second = self.listener.set("Sensor.Target.Mode", "idle")
            threading.Thread(target=lambda: (
                wait_until(lambda: self.sensor.state is LifecycleState.STOPPING),
                self.sensor.block.set(),
            )).start()
        self.assertEqual(first.wait(1.0).status, Status.ACCEPTED)
        self.assertEqual(second.wait(1.0).code, CoreError.COMPONENT_UNAVAILABLE)


class CapabilityTest(unittest.TestCase):

    def test_request_flow(self):
        core, sensor, listener = make_core(Policy().allow("Listener", "EXEC", "Sensor.Calibrate"))
        with core:
            self.assertEqual([c.name for c in listener.capabilities()], ["Sensor.Calibrate"])

            done = listener.request("Sensor.Calibrate", {"offset": 0.5}).wait(1.0)
            self.assertEqual((done.status, done.value), (Status.COMPLETED, 0.5))

            self.assertEqual(
                listener.request("Sensor.Calibrate", {"offset": "x"}).result.code, CoreError.INVALID_TYPE
            )
            self.assertEqual(listener.request("Sensor.Calibrate").result.code, CoreError.INVALID_TYPE)
            self.assertEqual(listener.request("Sensor.Beep").result.code, CoreError.NO_PERMISSION)
            self.assertEqual(listener.request("Sensor.Nope").result.code, CoreError.INVALID_CAPABILITY)

            with self.assertLogs("aether.Sensor", "ERROR"):
                failed = sensor.request("Sensor.Beep").wait(1.0)
            self.assertEqual((failed.status, failed.code), (Status.FAILED, ComponentError.INTERNAL_ERROR))
            self.assertEqual(sensor.error_count, 1)


class HealthTest(unittest.TestCase):

    def test_health_report_and_alert(self):
        class Slow(AbstractComponent):
            name = "Slow"
            busy_heartbeat_timeout = 0.2  # 12-19: a busy handler lapses only past this backstop

            def define(self, dmz):
                dmz.capability("Slow.Work")

            def on_request(self, name, params):
                threading.Event().wait(0.8)
                return None

        core = AetherCore(
            SecurityCore(Policy().allow("Listener", "READ", "Core.*")),
            health_interval=0.05,
            heartbeat_timeout=0.1,
        )
        slow, listener = Slow(), Listener("Core.HealthAlert")
        core.register(slow)
        core.register(listener)

        with core, self.assertLogs("aether.Core", "WARNING"):
            report = core.check_health()
            self.assertTrue(all(h.healthy for h in report.values()))
            self.assertEqual(listener.get("Core.Health").value.value["Slow"]["state"], "RUNNING")

            ticket = slow.request("Slow.Work")
            self.assertTrue(wait_until(lambda: listener.received, timeout=1.0))
            name, alert = listener.received[0]
            self.assertEqual((name, alert["component"]), ("Core.HealthAlert", "Slow"))
            self.assertIn("heartbeat", alert["reason"])

            ticket.wait(1.0)
            self.assertTrue(wait_until(lambda: core.check_health()["Slow"].healthy))


if __name__ == "__main__":
    unittest.main()
