"""M46: the world's service on the G16. The root step cannot run here; this keeps what the design depends on
from being edited away, and checks that both scripts parse."""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "g16"
SETUP = (SCRIPTS / "world-setup.sh").read_text("utf-8")
DEPLOY = (SCRIPTS / "world-deploy.sh").read_text("utf-8")
UNIT = SETUP[SETUP.index("<<UNIT"):SETUP.index("\nUNIT\n")]


class ServiceTest(unittest.TestCase):
    def test_the_scripts_parse(self):
        for name in ("world-setup.sh", "world-deploy.sh"):
            self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPTS / name)]).returncode, 0, name)

    def test_the_unit_is_sandboxed(self):
        for line in ("User=aetherworld", "NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes",
                     "PrivateDevices=yes", "CapabilityBoundingSet=", "IPAddressDeny=any", "IPAddressAllow=localhost",
                     "RestrictAddressFamilies=AF_INET AF_UNIX", "CPUAffinity=20 21", "Restart=always",
                     "ReadWritePaths=$ROOT/data"):
            self.assertIn(line + "\n", UNIT)
        self.assertEqual(len(re.findall(r"^ReadWritePaths=", UNIT, re.M)), 1)  # the data folder and nothing else
        self.assertIn("--headless", UNIT)
        self.assertNotRegex(UNIT, r"12|13|14|15|16|17|18|19")  # QEMU's cores

    def test_the_key_can_only_relay(self):
        self.assertIn("""'from="%s",command="%s/relay.py",restrict %s\\n'""", SETUP)
        self.assertIn("install -d -o root -g root -m 0755 \"$HOME_DIR/.ssh\"", SETUP)
        self.assertIn("usermod -p '*' aetherworld", SETUP)

    def test_it_downloads_nothing_and_checks_the_binary(self):
        for word in ("curl", "wget", "apt-get", "apt install"):
            self.assertNotIn(word, SETUP)
        self.assertIn("sha512sum -c", SETUP)
        self.assertIn("cmp -s", SETUP)

    def test_sudo_only_for_the_four_verbs(self):
        rule = [l for l in SETUP.splitlines() if "NOPASSWD" in l][0]
        self.assertEqual(re.findall(r"systemctl (\w+) aether-world", rule), ["start", "stop", "restart", "status"])
        self.assertEqual(rule.count("/usr/bin/systemctl"), 4)
        self.assertIn("sudo -n /usr/bin/systemctl restart aether-world", DEPLOY)


if __name__ == "__main__":
    unittest.main()
