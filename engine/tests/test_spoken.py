"""Spoken punctuation, sound-alike word-list hints, and how both reach the cleanup."""
import json
import unittest

from dictation_eval import spoken, vocab
from dictation_eval.providers import AnthropicCleanup, RuleCleanup, guard_ok, prepare


class SpokenPunctuation(unittest.TestCase):
    CASES = [
        # what the recogniser wrote -> what is typed before the AI pass
        ("hello comma how are you question mark", "Hello, how are you?"),
        # the recogniser's own marks around a command are replaced, not doubled
        ("Hello, comma, how are you question mark", "Hello, how are you?"),
        ("Thanks. Full stop. See you tomorrow full stop", "Thanks. See you tomorrow."),
        ("Hi Sandesh comma. Can you review this?", "Hi Sandesh, can you review this?"),
        ("Hello comma, Rajesh. How are you", "Hello, Rajesh. How are you"),
        ("Is it ready question mark", "Is it ready?"),
        ("wait exclamation mark", "Wait!"),
        ("first semicolon second", "First; second"),
        ("and then dot dot dot", "And then..."),
        # quotes: inverted commas (said the same way to open and close), open/close quote,
        # quote ... unquote, single inverted commas
        ("He said inverted comma I will be late inverted comma full stop",
         'He said "I will be late".'),
        ("He said, open quote, I will be late, close quote.", 'He said, "I will be late."'),
        ("he said quote we are done unquote and left", 'He said "we are done" and left'),
        ("open inverted commas urgent close inverted commas", '"Urgent"'),
        ("single inverted comma test single inverted comma", "'Test'"),
        ("open quote hello", '"Hello"'),  # never left open
        # brackets
        ("the results open bracket see table two close bracket are final",
         "The results (see table two) are final"),
        # lines and paragraphs; a dictated comma before them stays
        ("Dear team comma new paragraph please find the report attached full stop",
         "Dear team,\n\nPlease find the report attached."),
        ("call me new line thanks", "Call me\nThanks"),
    ]

    # used as words, not commands: left alone
    WORDS = [
        "put a comma after the name",
        "write it in inverted commas please",
        "we launched a new line of products",
        "send me a quote for the panel",
        "the trial period ends Monday",
        "colon cancer screening",
        "the full stop is missing",
    ]

    def test_commands(self):
        for raw, want in self.CASES:
            self.assertEqual(spoken.apply(raw).text, want, raw)

    def test_words_kept(self):
        for raw in self.WORDS:
            r = spoken.apply(raw)
            self.assertEqual(r.text, raw)
            self.assertFalse(r.changed)

    def test_marks_counted(self):
        r = spoken.apply("he said inverted comma hi inverted comma new paragraph bye")
        self.assertEqual(r.marks, {'"': 2, "\n": 2})

    def test_rules_cleanup_uses_it(self):
        self.assertEqual(RuleCleanup().clean("um so hello comma how are you question mark").text,
                         "So hello, how are you?")
        self.assertEqual(RuleCleanup().clean("he said inverted comma I I am late inverted comma").text,
                         'He said "I am late".')
        self.assertEqual(RuleCleanup().clean("dear team comma new line please review").text,
                         "Dear team,\nPlease review.")
        self.assertEqual(RuleCleanup(spoken_punctuation=False).clean("hello comma there").text,
                         "Hello comma there.")

    def test_prepare_runs_it_after_repeats(self):
        self.assertEqual(prepare("the the report comma um ready full stop"), "The report, ready.")
        self.assertEqual(prepare("nothing to change here"), "nothing to change here")

    def test_guard_rejects_lost_dictated_marks(self):
        raw = 'He said "I will be late".\nThanks'
        marks = {'"': 2, "\n": 1}
        self.assertTrue(guard_ok(raw, 'He said "I will be late."\nThanks', marks))
        self.assertFalse(guard_ok(raw, "He said I will be late. Thanks", marks))
        self.assertFalse(guard_ok(raw, 'He said "I will be late." Thanks', marks))
        self.assertTrue(guard_ok("a b c", "A b c.", {}))  # nothing dictated: no check


class SoundAlikeHints(unittest.TestCase):
    TERMS = ["Nexura", "Rxivo", "BRCA1", "PGx", "ScreenMyGene", "TrueTest", "Trustest",
             "CYP2D6", "Synergie", "HealthQuest", "semaglutide", "Deepgram", "HbA1c", "Novitas"]

    def test_finds_misheard_terms(self):
        cases = {
            "we sent the next era report to rexivo today": [("next era", "Nexura"), ("rexivo", "Rxivo")],
            "the bracket one result came back": [("bracket one", "BRCA1")],
            "run the p g x panel": [("p g x", "PGx")],
            "screen my gene is live": [("screen my gene", "ScreenMyGene")],
            "cyp two d six poor metaboliser": [("cyp two d six", "CYP2D6")],
            "start semi glue tide": [("semi glue tide", "semaglutide")],
            "her h b a one c is high": [("h b a one c", "HbA1c")],
        }
        for text, want in cases.items():
            self.assertEqual(vocab.hints(text, self.TERMS), want, text)

    def test_no_hint_for_ordinary_words_or_exact_spellings(self):
        for text in ("the next meeting is at ten", "i think we should go home now",
                     "novitas is our mac", "we need more tests"):
            self.assertEqual(vocab.hints(text, self.TERMS), [], text)

    def test_large_list_is_fast(self):
        import time
        terms = self.TERMS + [f"Term{i}abc" for i in range(3000)]
        vocab.hints("warm the index", terms)
        t0 = time.perf_counter()
        for _ in range(20):
            vocab.hints("we sent the next era report to rexivo today about the bracket one", terms)
        self.assertLess((time.perf_counter() - t0) / 20, 0.02)

    def test_hints_and_dictation_note_reach_the_model(self):
        sent = {}

        def post(url, headers, data, timeout):
            sent["body"] = json.loads(data)
            return {"content": [{"type": "text", "text": 'We sent the Nexura report, "today".'}]}

        import os
        os.environ.setdefault("ANTHROPIC_API_KEY", "test")
        c = AnthropicCleanup("claude-haiku-5-5", style="grammar")
        c._post = post
        r = c.clean("we sent the next era report comma inverted comma today inverted comma full stop",
                    terms=["Nexura"])
        last = sent["body"]["messages"][-1]["content"]
        self.assertIn("Possible word-list terms (heard -> term): next era -> Nexura", last)
        self.assertIn("The speaker dictated punctuation out loud.", last)
        self.assertIn('<transcript>We sent the next era report, "today".</transcript>', last)
        self.assertFalse(r.fell_back)
        self.assertEqual(r.text, 'We sent the Nexura report, "today".')


class CleanupBudget(unittest.TestCase):
    def test_grows_with_length_and_is_capped(self):
        from dictation_engine.engine import DictationEngine, EngineConfig
        e = DictationEngine(EngineConfig(cleanup="rules"))
        self.assertEqual(e.budget_s(0), 1.5)
        self.assertAlmostEqual(e.budget_s(100), 3.5)
        self.assertEqual(e.budget_s(1000), 6.0)
        e = DictationEngine(EngineConfig(cleanup="rules", cleanup_budget_s=0.3,
                                         cleanup_budget_per_word_s=0.0))
        self.assertEqual(e.budget_s(500), 0.3)

    def test_batch_fallback_gets_model_and_accent(self):
        import asyncio
        from dictation_engine import engine as E
        from dictation_engine.transport import BATCH
        seen = {}

        def fake(name):
            def fn(pcm, sr, terms, model, language, timeout):
                seen[name] = (model, language)
                if name == "deepgram":
                    raise E.ProviderError("HTTP 400 from deepgram: bad")
                return "hello comma world"
            return fn

        old = dict(BATCH)
        BATCH.update({"deepgram": fake("deepgram"), "groq": fake("groq")})
        try:
            cfg = E.EngineConfig(stream=False, cleanup="rules", language="en-IN",
                                 asr_model="nova-3-medical", save_failed_dir=None)
            pcm = (b"\x00\x40" * 8000) + (b"\x00\xc0" * 8000)
            r = asyncio.run(E.DictationEngine(cfg).transcribe_pcm(pcm))
        finally:
            BATCH.clear(); BATCH.update(old)
        self.assertEqual(seen["deepgram"], ("nova-3-medical", "en-IN"))
        self.assertEqual(seen["groq"], (None, "en"))
        self.assertEqual(r.text, "Hello, world.")


if __name__ == "__main__":
    unittest.main()
