import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aether.components.lm.base import ModelError
from aether.components.lm.llama_cpp import LlamaCppModel
from aether.config import settings
from aether.hosting import Standby


class Reply:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data if data is not None else {"choices": [{"message": {"content": "hi"}}]}

    def json(self):
        return self._data


class RemoteModelTest(unittest.TestCase):
    def test_the_key_goes_with_every_request_and_connecting_fails_fast(self):
        with mock.patch("aether.components.lm.llama_cpp.requests.post", return_value=Reply()) as post:
            LlamaCppModel("http://g16.local:8080/v1/chat/completions", api_key="k3y").chat([])
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer k3y"})
        self.assertEqual(kwargs["timeout"], (5.0, 300.0))

    def test_no_key_no_header(self):
        with mock.patch("aether.components.lm.llama_cpp.requests.post", return_value=Reply()) as post:
            LlamaCppModel("http://localhost:8080/v1/chat/completions").chat([])
        self.assertEqual(post.call_args.kwargs["headers"], {})

    def test_a_refused_key_is_a_model_error(self):
        with mock.patch("aether.components.lm.llama_cpp.requests.post",
                        return_value=Reply(401, {"error": {"message": "Invalid API Key"}})):
            with self.assertRaisesRegex(ModelError, "refused the key"):
                LlamaCppModel("http://g16.local:8080/v1/chat/completions", api_key="bad").chat([])

    def test_local_addresses(self):
        for url in ("http://localhost:8080/v1/x", "http://127.0.0.1:8080/v1/x", "http://[::1]:8080/v1/x"):
            self.assertTrue(settings.is_local_url(url), url)
        for url in ("http://192.168.1.20:8080/v1/x", "http://g16.local:8080/v1/x"):
            self.assertFalse(settings.is_local_url(url), url)

    def test_the_key_is_read_from_its_file_and_only_sent_away(self):
        from aether.app.application import default_model
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "key"
            key.write_text("s3cret\n")
            with mock.patch.object(settings, "MODEL_KEY_FILE", key), \
                    mock.patch.object(settings, "MODEL_URL", "http://192.168.1.20:8080/v1/chat/completions"), \
                    mock.patch.object(settings, "MODEL_FALLBACK_URLS", ["http://localhost:8080/v1/chat/completions"]):
                self.assertEqual(settings.model_key(), "s3cret")
                remote, local = default_model().backend.backends
        self.assertEqual(remote._headers, {"Authorization": "Bearer s3cret"})
        self.assertEqual(local._headers, {})

    def test_no_key_file_no_key(self):
        with mock.patch.object(settings, "MODEL_KEY_FILE", Path("/nonexistent/key")):
            self.assertIsNone(settings.model_key())


class StandbyTest(unittest.TestCase):
    def setUp(self):
        self.remote = True
        self.local = True
        self.busy = False
        self.events = []
        self.standby = Standby(
            remote_up=lambda: self.remote, local_loaded=lambda: self.local,
            start_local=lambda: self._set_local(True), stop_local=lambda: self._set_local(False),
            gpu_busy=lambda: self.busy, hold=lambda reason: self.events.append("hold"),
            release=lambda: self.events.append("release"), record=lambda kind, data: self.events.append(kind))

    def _set_local(self, on):
        self.local = on
        self.events.append("start" if on else "stop")
        return True

    def test_the_stand_in_stops_when_the_other_machine_answers_and_starts_when_it_is_gone(self):
        self.assertIsNone(self.standby.step())  # one answer is not enough
        self.assertEqual(self.standby.step(), "remote")
        self.assertFalse(self.local)
        self.remote = False
        self.assertIsNone(self.standby.step())  # one miss is not enough
        self.assertEqual(self.standby.step(), "local")
        self.assertTrue(self.local)
        self.remote = True
        self.standby.step()
        self.assertEqual(self.standby.step(), "remote")
        self.assertEqual([e for e in self.events if e in ("start", "stop")], ["stop", "start", "stop"])

    def test_with_the_gpu_busy_it_waits_instead_of_starting_the_stand_in(self):
        self.standby.step(), self.standby.step()  # remote, local stopped
        self.remote, self.busy = False, True
        self.standby.step()
        self.assertEqual(self.standby.step(), "held")
        self.assertFalse(self.local)
        self.assertIsNone(self.standby.step())  # held once, not again
        self.assertEqual(self.events.count("hold"), 1)
        self.remote = True
        self.standby.step()
        self.standby.step()
        self.assertEqual(self.events[-1], "release")  # it never left the other machine: no move to record
        self.assertFalse(self.standby.held)


if __name__ == "__main__":
    unittest.main()
