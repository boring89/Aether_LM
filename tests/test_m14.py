"""M14 Identity: same being across models and machines; a signed, tamper-evident history."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.identity import Identity, KeyPair, LifeLog, identifier

SWIFT = shutil.which("swiftc") is not None


def fingerprint(host="h1", machine="Mac14,9"):
    return lambda: {"machine": machine, "host": host, "os": "Darwin"}


@unittest.skipUnless(SWIFT, "needs swiftc for CryptoKit")
class IdentityTest(unittest.TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.clock = [1_000_000.0]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, model="qwen-9b", host="h1", digest=None):
        return Identity(self.dir, model_name=lambda: model, fingerprint=fingerprint(host),
                        memory_digest=digest, clock=lambda: self.clock[0])

    def test_key_and_id(self):
        keys = KeyPair(self.dir)
        self.assertTrue(keys.created)
        self.assertEqual(keys.id, identifier(keys.public))
        self.assertTrue(keys.id.startswith("aether:"))
        self.assertEqual(oct((self.dir / "key.json").stat().st_mode & 0o777), "0o600")
        self.assertTrue(keys.verify(b"hello", keys.sign(b"hello")))
        self.assertFalse(keys.verify(b"hellO", keys.sign(b"hello")))
        again = KeyPair(self.dir, keys.signer)
        self.assertFalse(again.created)
        self.assertEqual(again.id, keys.id)
        keys.signer.close()

    def test_survives_model_and_machine_change(self):
        first = self.make()
        me = first.id_ = first.keys.id
        self.assertEqual(first.self_model()["embodiment"]["model"], "qwen-9b")
        first.on_stop()

        self.clock[0] += 86400 * 3
        second = self.make(model="llama-70b", host="h2")
        self.assertEqual(second.keys.id, me)
        self.assertEqual(second.changes, ["host", "model"])
        model = second.self_model()
        self.assertEqual(model["models_so_far"], ["llama-70b", "qwen-9b"])
        self.assertEqual(model["machines_so_far"], 2)
        self.assertEqual(model["age_days"], 3.0)
        prompt = second.prompt()
        self.assertIn(me, prompt)
        self.assertIn("llama-70b", prompt)
        self.assertIn("still the same Aether", prompt)
        self.assertTrue(second.log.verify()[0])
        second.on_stop()

        third = self.make(model="llama-70b", host="h2")
        self.assertEqual(third.changes, [])  # nothing changed since last time
        third.on_stop()

    def test_tampering_is_detected(self):
        identity = self.make()
        identity.log.append("note", {"text": "I helped with the report"})
        identity.on_stop()
        path = self.dir / "lifelog.jsonl"
        lines = path.read_text().splitlines()

        altered = json.loads(lines[2])
        altered["data"]["text"] = "I wrote the report alone"
        path.write_text("\n".join(lines[:2] + [json.dumps(altered)] + lines[3:]) + "\n")
        keys = KeyPair(self.dir)
        ok, message = LifeLog(path, keys).verify()
        self.assertFalse(ok)
        self.assertIn("altered", message)

        path.write_text("\n".join(lines[:2] + lines[3:]) + "\n")  # an entry removed
        self.assertFalse(LifeLog(path, keys).verify()[0])

        path.write_text("\n".join(lines) + "\n")
        self.assertTrue(LifeLog(path, keys).verify()[0])
        keys.signer.close()

    def test_a_caller_changing_its_record_afterwards_does_not_alter_the_log(self):
        """12-19: the log kept the caller's own dict, so a later change made verify call the entry altered."""
        keys = KeyPair(self.dir)
        log = LifeLog(self.dir / "life.jsonl", keys)
        log.append("genesis", {"id": identifier(keys.public), "public_key": __import__("base64").b64encode(
            keys.public).decode()})
        walk_last = {"help": 0.15, "rounds": 4}
        log.append("sleep", {"walk": walk_last})
        walk_last["grasp"] = {"kept": 0}  # the Spine goes on with its own dict
        self.assertTrue(log.verify()[0])
        self.assertNotIn("grasp", log.entries[-1]["data"]["walk"])
        keys.signer.close()

    def test_forged_entry_with_another_key(self):
        identity = self.make()
        identity.on_stop()
        other_dir = Path(tempfile.mkdtemp())
        try:
            impostor = KeyPair(other_dir)
            forged = LifeLog(self.dir / "lifelog.jsonl", impostor)
            forged.append("note", {"text": "forged"})  # recomputes the hash; signs with the wrong key
            ok, message = LifeLog(self.dir / "lifelog.jsonl", impostor).verify()
            self.assertFalse(ok)
            self.assertIn("bad signature", message)
            impostor.signer.close()
        finally:
            shutil.rmtree(other_dir, ignore_errors=True)

    def test_memory_checkpoints(self):
        state = {"digest": "a", "records": 1}
        identity = self.make(digest=lambda: dict(state))
        self.assertIsNotNone(identity.checkpoint())
        self.assertIsNone(identity.checkpoint())  # unchanged
        state.update(digest="b", records=2)
        self.assertEqual(identity.checkpoint()["data"]["records"], 2)
        identity.on_stop()

    def test_component_capabilities(self):
        from aether.core import AetherCore
        from aether.security import Operation, Policy, SecurityCore
        from aether.components.ui import UserInterface

        core = AetherCore(SecurityCore(Policy().allow("User", Operation.EXEC, "Identity.*")))
        identity, ui = self.make(), UserInterface()
        core.register(identity)
        core.register(ui)
        core.start()
        try:
            who = ui.request("Identity.Who", {}).wait(5)
            self.assertTrue(who.ok)
            self.assertEqual(who.value["id"], identity.keys.id)
            self.assertTrue(ui.request("Identity.Verify", None).wait(5).value["valid"])
            history = ui.request("Identity.History", {"limit": 2}).wait(5).value
            self.assertEqual(len(history), 2)
            attest = ui.request("Identity.Attest", {"statement": "I am Aether"}).wait(5)
            if attest.ok:  # HIGH risk: may need approval, depending on the core's defaults
                import base64
                self.assertTrue(identity.keys.verify(b"I am Aether", base64.b64decode(attest.value["signature"])))
        finally:
            core.stop()


@unittest.skipUnless(SWIFT, "needs swiftc for CryptoKit")
class MigrationTest(unittest.TestCase):

    def test_export_and_restore_on_another_machine(self):
        import tarfile
        from aether.identity.migrate import export, restore

        old, new = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp()) / "data"
        try:
            first = Identity(old / "identity", model_name=lambda: "qwen", fingerprint=fingerprint("h1"))
            (old / "memory.db").write_bytes(b"memories")
            (old / "mind").mkdir()
            (old / "mind" / "value.json").write_text("{}")
            first.on_stop()
            bundle = old / "aether.tar.gz"
            export(old, bundle, first.keys)
            self.assertEqual(restore(bundle, new), first.keys.id)
            self.assertEqual((new / "memory.db").read_bytes(), b"memories")
            moved = Identity(new / "identity", model_name=lambda: "qwen", fingerprint=fingerprint("h2"))
            self.assertEqual(moved.keys.id, first.keys.id)
            self.assertEqual(moved.changes, ["host"])
            self.assertIn("exported", [e["kind"] for e in moved.log.entries])
            moved.on_stop()
            with self.assertRaises(FileExistsError):
                restore(bundle, new)

            # a bundle altered in transit is refused
            tampered = old / "tampered.tar.gz"
            with tarfile.open(bundle) as src, tarfile.open(tampered, "w:gz") as dst:
                for member in src.getmembers():
                    data = src.extractfile(member).read()
                    if member.name == "memory.db":
                        data = b"implanted"
                        member.size = len(data)
                    import io
                    dst.addfile(member, io.BytesIO(data))
            with self.assertRaises(ValueError):
                restore(tampered, Path(tempfile.mkdtemp()) / "x")
        finally:
            shutil.rmtree(old, ignore_errors=True)
            shutil.rmtree(new.parent, ignore_errors=True)


@unittest.skipUnless(SWIFT, "needs swiftc for CryptoKit")
class ApplicationIdentityTest(unittest.TestCase):

    def test_self_model_reaches_the_prompt(self):
        from aether.app.application import Application
        from aether.components.lm.base import ModelReply

        seen = []

        class Model:
            def chat(self, messages, tools=None):
                seen.append(messages)
                return ModelReply(content="I am Aether.")

        data = Path(tempfile.mkdtemp())
        workspace = data / "ws"
        workspace.mkdir()
        try:
            app = Application(Model(), workspace=workspace, data_dir=data, vectors=False, perception=False, body=None)
            with app:
                app.chat("who are you?", timeout=20)
            system = seen[-1][0]
            self.assertEqual(system["role"], "system")
            self.assertIn(app.identity.keys.id, system["content"])
            again = Application(Model(), workspace=workspace, data_dir=data, vectors=False, perception=False,
                                body=None)
            self.assertEqual(again.identity.keys.id, app.identity.keys.id)
            again.identity.keys.signer.close()
        finally:
            shutil.rmtree(data, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
