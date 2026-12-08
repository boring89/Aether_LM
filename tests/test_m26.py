"""M26: findings of the real long run, each with a test."""

import unittest

from aether.mind import Router


class ExplicitCommandTest(unittest.TestCase):
    """12-08: 「請記住：…」 in a long sentence was classified as chat (0.56, remember 0.12); the model then
    said it had remembered without storing anything."""

    def test_an_explicit_remember_is_taken_even_when_the_intent_module_is_unsure(self):
        router = Router(None)
        text = "請記住：照顧你的人是一位在台灣的開發者，平常用繁體中文，他們今晚把你設定成長時間運行。"
        route = router.route(text)
        self.assertIsNotNone(route.expert, router.classify(text))
        self.assertEqual(route.expert["expert"], "remember")
        self.assertEqual(route.expert["calls"][0]["capability"], "Memory.Store")

    def test_a_question_about_remembering_is_not_a_command(self):
        router = Router(None)
        for text in ("你還記得我說過什麼嗎？", "do you remember what I told you?", "記憶是怎麼運作的？"):
            route = router.route(text)
            self.assertFalse(route.expert and route.expert.get("expert") == "remember", text)


class SelfKnowledgeTest(unittest.TestCase):
    """12-08: asked what happens when nobody comes for a long time, Aether said it would sit idle; in fact it
    misses the user, leaves a note, sleeps, dreams and sets goals. The self-model did not say so."""

    def test_the_self_model_says_what_aether_does_on_its_own(self):
        from aether.drives import Drives
        feeling = Drives().feeling()
        for part in ("miss them", "note", "sleep", "dream", "goals", "never stop existing"):
            self.assertIn(part, feeling)


if __name__ == "__main__":
    unittest.main()
