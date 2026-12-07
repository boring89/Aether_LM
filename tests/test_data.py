import unittest

from aether.core import CoreError, DataType, Kind, Lifetime, Schema
from aether.core.data import DataRegistry, DataSlot


class SchemaTest(unittest.TestCase):

    def test_scalar_types(self):
        self.assertIsNone(Schema(float).validate(1))
        self.assertIsNone(Schema(float).validate(1.5))
        self.assertEqual(Schema(float).validate("x")[0], CoreError.INVALID_TYPE)
        self.assertEqual(Schema(float).validate(True)[0], CoreError.INVALID_TYPE)
        self.assertEqual(Schema(int).validate(1.0)[0], CoreError.INVALID_TYPE)
        self.assertIsNone(Schema().validate(object()))

    def test_range_and_choices(self):
        schema = Schema(float, minimum=0, maximum=180)
        self.assertIsNone(schema.validate(180))
        self.assertEqual(schema.validate(-1)[0], CoreError.INVALID_RANGE)
        self.assertEqual(schema.validate(181)[0], CoreError.INVALID_RANGE)
        self.assertEqual(Schema(str, choices=("a", "b")).validate("c")[0], CoreError.INVALID_RANGE)

    def test_struct(self):
        schema = Schema.struct(text=str, count=Schema(int, optional=True))
        self.assertIsNone(schema.validate({"text": "hi"}))
        self.assertIsNone(schema.validate({"text": "hi", "count": 2}))
        self.assertEqual(schema.validate({})[0], CoreError.INVALID_TYPE)
        self.assertEqual(schema.validate({"text": "hi", "extra": 1})[0], CoreError.INVALID_TYPE)
        code, message = schema.validate({"text": 3})
        self.assertEqual(code, CoreError.INVALID_TYPE)
        self.assertIn("value.text", message)

    def test_json_schema(self):
        schema = Schema.struct(path=Schema(str, description="file"), depth=Schema(int, optional=True, minimum=0))
        self.assertEqual(schema.to_json_schema(), {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "file"},
                "depth": {"type": "integer", "minimum": 0},
            },
            "required": ["path"],
        })


class DataTypeTest(unittest.TestCase):

    def test_name_must_start_with_provider(self):
        DataType("Arm.Current.Position", "Arm")
        with self.assertRaises(ValueError):
            DataType("Vision.Frame", "Arm")
        with self.assertRaises(ValueError):
            DataType("Arm", "Arm")
        with self.assertRaises(ValueError):
            DataType("Arm.bad-name", "Arm")

    def test_only_target_state_is_writable(self):
        self.assertTrue(DataType("Arm.Target", "Arm", Kind.TARGET_STATE).writable)
        self.assertFalse(DataType("Arm.Current", "Arm", Kind.CURRENT_STATE).writable)


class SlotAndHandleTest(unittest.TestCase):

    def test_generation_and_staleness(self):
        slot = DataSlot(DataType("A.Value", "A"))
        self.assertIsNone(slot.read())

        first = slot.write(1)
        self.assertEqual(first.generation, 1)
        self.assertFalse(first.is_stale())
        self.assertIs(slot.read(), first)

        second = slot.write(2)
        self.assertEqual(second.generation, 2)
        self.assertTrue(first.is_stale())
        self.assertEqual(first.value, 1)
        self.assertEqual(second.instance_id, first.instance_id)

    def test_handle_does_not_copy_and_is_read_only(self):
        payload = {"x": [1, 2]}
        handle = DataSlot(DataType("A.Value", "A")).write(payload)
        self.assertIs(handle.value["x"], payload["x"])
        with self.assertRaises(TypeError):
            handle.value["x"] = 3

    def test_events_are_not_retained(self):
        slot = DataSlot(DataType("A.Happened", "A", lifetime=Lifetime.EVENT))
        handle = slot.write("now")
        self.assertEqual(handle.value, "now")
        self.assertIsNone(slot.read())

    def test_release_invalidates(self):
        slot = DataSlot(DataType("A.Value", "A"))
        handle = slot.write(1)
        slot.release()
        self.assertFalse(handle.is_valid())
        with self.assertRaises(RuntimeError):
            slot.write(2)


class DataRegistryTest(unittest.TestCase):

    def test_duplicate_and_unregister(self):
        registry = DataRegistry()
        data_type = DataType("A.Value", "A")
        slot = DataSlot(data_type)
        registry.register(data_type, slot)

        with self.assertRaises(ValueError):
            registry.register(DataType("A.Value", "A"), DataSlot(data_type))

        self.assertIs(registry.lookup("A.Value").slot, slot)
        self.assertEqual(registry.unregister_provider("A"), ["A.Value"])
        self.assertIsNone(registry.lookup("A.Value"))
        self.assertTrue(slot.released)


if __name__ == "__main__":
    unittest.main()
