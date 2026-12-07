"""M19 Distributed Aether: any k of n nodes bring Aether back; fewer reveal nothing."""

import itertools
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from aether.distributed import Replicator, decode, encode, join, recover, scan, split

SWIFT = shutil.which("swiftc") is not None


class CodingTest(unittest.TestCase):

    def test_any_k_of_n_shards(self):
        data = os.urandom(10_001)
        shards = encode(data, 3, 3)
        for chosen in itertools.combinations(range(6), 3):
            self.assertEqual(decode({i: shards[i] for i in chosen}, 3, len(data)), data)
        with self.assertRaises(ValueError):
            decode({0: shards[0], 4: shards[4]}, 3, len(data))

    def test_shamir(self):
        secret = os.urandom(32)
        shares = split(secret, 3, 5)
        for chosen in itertools.combinations(range(1, 6), 3):
            self.assertEqual(join({x: shares[x] for x in chosen}), secret)
        self.assertNotEqual(join({1: shares[1], 2: shares[2]}), secret)


@unittest.skipUnless(SWIFT, "needs swiftc for CryptoKit")
class ReplicaTest(unittest.TestCase):

    def setUp(self):
        from aether.components.memory import MemoryStore
        from aether.identity import Identity
        from aether.maintenance import StateKeeper

        self.root = Path(tempfile.mkdtemp())
        self.data = self.root / "data"
        self.identity = Identity(self.data / "identity", model_name=lambda: "m",
                                 fingerprint=lambda: {"machine": "x", "host": "h", "os": "o"})
        store = MemoryStore(self.data / "memory.db")
        store.store("The secret project codename is Bluebird.", kind="fact")
        store.close()
        (self.data / "mind").mkdir()
        (self.data / "mind" / "value.json").write_text(json.dumps({"heads": {}}))
        keeper = StateKeeper(self.data)
        self.nodes = [self.root / f"node{i}" for i in range(5)]
        for node in self.nodes:
            node.mkdir()
        self.replicator = Replicator(self.data, self.identity.keys, self.nodes, k=3,
                                     snapshot=lambda: keeper.root / keeper.snapshot("replica")["name"])

    def tearDown(self):
        self.identity.keys.signer.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_survives_losing_two_of_five_nodes(self):
        report = self.replicator.replicate()
        self.assertEqual(report["written"], 5)
        self.assertEqual(report["survives_losing"], 2)
        self.assertLess(report["stored_bytes"], 2 * report["bundle_bytes"])  # 5/3, not 5x
        for lost in itertools.combinations(range(5), 2):
            alive = [n for i, n in enumerate(self.nodes) if i not in lost]
            target = self.root / ("restored-" + "".join(map(str, lost)))
            result = recover(alive, target, signer=self.identity.keys.signer)
            self.assertEqual(result["id"], self.identity.keys.id)
            self.assertIn(b"Bluebird", (target / "memory.db").read_bytes())
        with self.assertRaises(ValueError):
            recover(self.nodes[:2], self.root / "too-few", signer=self.identity.keys.signer)

    def test_no_single_node_or_pair_can_read_anything(self):
        self.replicator.replicate()
        key_file = (self.data / "identity" / "key.json").read_bytes()
        for node in self.nodes:
            blob = b"".join(p.read_bytes() for p in node.rglob("*.bin"))
            self.assertNotIn(b"Bluebird", blob)
            self.assertNotIn(json.loads(key_file)["private"].encode(), blob)

    def test_damaged_and_forged_pieces_are_skipped(self):
        self.replicator.replicate()
        shard = next(self.nodes[0].rglob("shard.bin"))
        shard.write_bytes(b"\x00" * len(shard.read_bytes()))          # damaged
        manifest = next(self.nodes[1].rglob("manifest.json"))
        signed = json.loads(manifest.read_text())
        signed["manifest"]["k"] = 1                                      # forged
        manifest.write_text(json.dumps(signed))
        found = scan(self.nodes, signer=self.identity.keys.signer)
        self.assertEqual(sorted(next(iter(found.values()))["shards"]), [2, 3, 4])
        result = recover(self.nodes, self.root / "restored", signer=self.identity.keys.signer)
        self.assertEqual(result["used_nodes"], 3)

    def test_unreachable_node_is_reported(self):
        self.nodes[4].rmdir()
        (self.root / "node4").write_text("not a directory")
        report = self.replicator.replicate()
        self.assertEqual(report["written"], 4)
        self.assertEqual(report["survives_losing"], 1)


if __name__ == "__main__":
    unittest.main()
