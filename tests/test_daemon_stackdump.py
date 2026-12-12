import faulthandler
import signal
import unittest

from aether import daemon


class StackDumpTest(unittest.TestCase):
    def test_usr1_is_registered(self):
        try:
            self.assertTrue(daemon.listen_for_stack_dump())
        finally:
            faulthandler.unregister(signal.SIGUSR1)


if __name__ == "__main__":
    unittest.main()
