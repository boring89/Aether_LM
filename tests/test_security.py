import unittest

from aether.security import Operation, Policy, SecurityCore


class PolicyTest(unittest.TestCase):

    def test_default_deny(self):
        self.assertFalse(Policy().is_allowed("LM", "READ", "Vision.Frame"))

    def test_patterns_and_operations(self):
        policy = Policy().allow("LM", "READ", "Vision.*").allow("LM", Operation.EXEC, "Browser.Search")
        self.assertTrue(policy.is_allowed("LM", "READ", "Vision.ObjectDetection"))
        self.assertFalse(policy.is_allowed("LM", "WRITE", "Vision.ObjectDetection"))
        self.assertFalse(policy.is_allowed("Other", "READ", "Vision.Frame"))
        self.assertTrue(policy.is_allowed("LM", "EXEC", "Browser.Search"))
        self.assertFalse(policy.is_allowed("LM", "EXEC", "Browser.Open"))

    def test_from_dict_and_revoke(self):
        policy = Policy.from_dict({"LM": {"READ": ["A.*", "B.X"], "WRITE": ["A.Target"]}})
        self.assertEqual(len(policy.grants()), 3)
        self.assertEqual(policy.revoke("LM", "READ"), 2)
        self.assertFalse(policy.is_allowed("LM", "READ", "B.X"))
        self.assertTrue(policy.is_allowed("LM", "WRITE", "A.Target"))

    def test_invalid_operation(self):
        with self.assertRaises(ValueError):
            Policy().allow("LM", "DELETE", "A.B")


class SecurityCoreTest(unittest.TestCase):

    def test_records_denials_only(self):
        security = SecurityCore(Policy().allow("LM", "READ", "A.*"))
        self.assertTrue(security.authorize("LM", "READ", "A.X"))
        self.assertFalse(security.authorize("LM", "WRITE", "A.X"))
        self.assertFalse(security.is_allowed("LM", "EXEC", "A.Y"))

        denials = security.denials()
        self.assertEqual(len(denials), 1)
        self.assertEqual((denials[0].component, denials[0].operation, denials[0].target), ("LM", "WRITE", "A.X"))
        self.assertEqual(security.denied_count, 1)


if __name__ == "__main__":
    unittest.main()
