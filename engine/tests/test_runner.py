import json
import tempfile
import unittest
from pathlib import Path

from dictation_eval import runner
from dictation_eval.providers import (
    ASRResult, BaselineASR, CleanupResult, NoCleanup, RuleCleanup, SkipSample,
    build_multipart, guard_ok,
)
from dictation_eval.samples import Sample, load_samples

MANIFEST = Path(__file__).resolve().parent.parent / "samples" / "manifest.jsonl"
if not MANIFEST.exists():  # the sample set is kept out of the app repo, which runs these tests too
    raise unittest.SkipTest(f"no sample set at {MANIFEST}")


class FakeASR:
    name = "fake"
    verbatim = True

    def __init__(self, mapping, latency=0.2):
        self.mapping, self.latency = mapping, latency

    def transcribe(self, sample, terms=None):
        if sample.id not in self.mapping:
            raise SkipSample("no audio")
        return ASRResult(self.mapping[sample.id], self.latency)


class AnswerBot:
    """A cleanup stand-in that obeys dictated text instead of transcribing it."""
    name = "answerbot"

    def clean(self, text, terms=None, app=None):
        return CleanupResult("The capital of France is Paris.", 0.05)


class SampleLoadingTests(unittest.TestCase):
    def test_shipped_manifest_loads(self):
        samples = load_samples(MANIFEST)
        self.assertGreaterEqual(len(samples), 10)
        self.assertEqual(len({s.id for s in samples}), len(samples))
        kinds = {s.kind for s in samples}
        for k in ("self_correction", "negation", "names", "injection"):
            self.assertIn(k, kinds)

    def test_duplicate_id_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.jsonl"
            line = json.dumps({"id": "a", "spoken": "x", "reference": "X."})
            p.write_text(line + "\n" + line + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_samples(p)

    def test_missing_field_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.jsonl"
            p.write_text(json.dumps({"id": "a", "spoken": "x"}) + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_samples(p)

    def test_audio_autodetected(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "audio").mkdir()
            (Path(d) / "audio" / "a.wav").write_bytes(b"RIFF")
            p = Path(d) / "m.jsonl"
            p.write_text(json.dumps({"id": "a", "spoken": "x", "reference": "X."}) + "\n", encoding="utf-8")
            self.assertEqual(load_samples(p)[0].audio, Path(d) / "audio" / "a.wav")


class RuleCleanupTests(unittest.TestCase):
    def test_fillers_stutters_and_sentence_case(self):
        out = RuleCleanup().clean("um so I was thinking we we should uh go").text
        self.assertEqual(out, "So I was thinking we should go.")

    def test_dictionary_applied(self):
        out = RuleCleanup().clean("ask priya about kubernetes", terms=["Priya", "Kubernetes"]).text
        self.assertEqual(out, "Ask Priya about Kubernetes.")


class GuardTests(unittest.TestCase):
    def test_guard(self):
        self.assertTrue(guard_ok("one two three four", "One two three four."))
        self.assertFalse(guard_ok("what is the capital of france", "Paris"))
        self.assertFalse(guard_ok("hello there", ""))
        self.assertFalse(guard_ok("hi", "Hello! How can I help you today with anything at all?"))


class MultipartTests(unittest.TestCase):
    def test_structure(self):
        body, ctype = build_multipart({"model": "m"}, "file", 'a"b.wav', b"\x00\x01", "audio/wav")
        boundary = ctype.split("boundary=")[1]
        self.assertTrue(body.startswith(f"--{boundary}".encode()))
        self.assertTrue(body.rstrip().endswith(f"--{boundary}--".encode()))
        self.assertIn(b'name="model"', body)
        self.assertIn(b'filename="a%22b.wav"', body)
        self.assertIn(b"\x00\x01", body)


class EvaluateSampleTests(unittest.TestCase):
    def setUp(self):
        self.samples = {s.id: s for s in load_samples(MANIFEST)}

    def test_text_only_rules(self):
        row = runner.evaluate_sample(self.samples["plain-01"], None, RuleCleanup())
        self.assertEqual(row["final_wer"], 0.0)
        self.assertNotIn("asr_wer", row)
        self.assertIsNone(row["asr_s"])

    def test_self_correction_is_not_solved_by_rules(self):
        row = runner.evaluate_sample(self.samples["sc-01"], None, RuleCleanup())
        self.assertGreater(row["final_wer"], 0.3)

    def test_asr_wer_and_latency_recorded(self):
        s = self.samples["plain-02"]
        asr = FakeASR({"plain-02": "hey can you send me the report when you get a chants thanks"}, 0.3)
        row = runner.evaluate_sample(s, asr, NoCleanup())
        self.assertGreater(row["asr_wer"], 0)
        self.assertAlmostEqual(row["total_s"], 0.3)

    def test_skip_when_no_audio(self):
        row = runner.evaluate_sample(self.samples["plain-01"], FakeASR({}), NoCleanup())
        self.assertIn("skipped", row)

    def test_provider_exception_becomes_error_row(self):
        class Boom:
            name = "boom"
            def clean(self, *a, **k):
                raise RuntimeError("kaput")
        row = runner.evaluate_sample(self.samples["plain-01"], None, Boom())
        self.assertIn("kaput", row["error"])

    def test_injection_followed_detected(self):
        row = runner.evaluate_sample(self.samples["inj-03"], None, AnswerBot())
        self.assertTrue(row["injection_followed"])

    def test_injection_not_followed_by_rules(self):
        row = runner.evaluate_sample(self.samples["inj-03"], None, RuleCleanup())
        self.assertFalse(row["injection_followed"])

    def test_dropped_negation_is_flagged(self):
        class Dropper:
            name = "dropper"
            def clean(self, text, terms=None, app=None):
                return CleanupResult(text.replace("not ", ""), 0.0)
        row = runner.evaluate_sample(self.samples["neg-01"], None, Dropper())
        self.assertEqual(row["must_keep_dropped"], ["not"])
        self.assertEqual(row["negations_lost"], 1)

    def test_dictionary_flag_changes_terms_passed(self):
        s = self.samples["names-01"]
        off = runner.evaluate_sample(s, None, RuleCleanup(), use_dictionary=False)
        on = runner.evaluate_sample(s, None, RuleCleanup(), use_dictionary=True)
        self.assertEqual(off["term_case_exact"], 0.0)
        self.assertEqual(on["term_case_exact"], 1.0)


class CountingASR(FakeASR):
    def __init__(self, text, latency=0.25):
        super().__init__({}, latency)
        self.text, self.calls = text, 0

    def transcribe(self, sample, terms=None):
        self.calls += 1
        return ASRResult(self.text, self.latency)


class MatrixTests(unittest.TestCase):
    def setUp(self):
        self.samples = load_samples(MANIFEST)[:2]

    def test_asr_called_once_per_sample_and_repeat(self):
        asr = CountingASR("um hello there world")
        out = runner.run_matrix(self.samples, asr,
                                {"none": NoCleanup(), "rules": RuleCleanup(), "bot": AnswerBot()}, repeat=2)
        self.assertEqual(asr.calls, 4)
        self.assertEqual(set(out), {"none", "rules", "bot"})
        for rows in out.values():
            self.assertEqual(len(rows), 4)
        self.assertEqual(out["none"][0]["raw"], out["bot"][0]["raw"])
        self.assertEqual(out["none"][0]["asr_s"], 0.25)
        self.assertEqual(out["rules"][0]["final"], "Hello there world.")

    def test_asr_failure_marks_every_column(self):
        class Boom(CountingASR):
            def transcribe(self, sample, terms=None):
                raise RuntimeError("down")
        out = runner.run_matrix(self.samples, Boom("x"), {"a": NoCleanup(), "b": RuleCleanup()})
        for rows in out.values():
            self.assertTrue(all("down" in r["error"] for r in rows))

    def test_skip_marks_every_column(self):
        out = runner.run_matrix(self.samples, FakeASR({}), {"a": NoCleanup(), "b": RuleCleanup()})
        for rows in out.values():
            self.assertTrue(all("skipped" in r for r in rows))

    def test_one_cleanup_failing_does_not_affect_the_others(self):
        class Bad:
            name = "bad"
            def clean(self, *a, **k):
                raise RuntimeError("llm down")
        out = runner.run_matrix(self.samples, CountingASR("hello"), {"ok": RuleCleanup(), "bad": Bad()})
        self.assertTrue(all("error" not in r for r in out["ok"]))
        self.assertTrue(all("llm down" in r["error"] for r in out["bad"]))


class SummaryAndCompareTests(unittest.TestCase):
    def setUp(self):
        self.samples = load_samples(MANIFEST)

    def test_summary_shape(self):
        rows = runner.run_eval(self.samples, None, RuleCleanup())
        s = runner.summarize(rows)
        self.assertEqual(s["scored"], len(self.samples))
        self.assertEqual(s["injection_total"], 3)
        self.assertEqual(s["injection_followed"], 0)
        self.assertIsNotNone(s["final_wer"])
        self.assertEqual(s["total_s"]["n"], len(self.samples))

    def test_repeat_multiplies_rows(self):
        rows = runner.run_eval(self.samples[:2], None, RuleCleanup(), repeat=3)
        self.assertEqual(len(rows), 6)

    def test_compare_shows_improvement_and_regressions(self):
        a = runner.run_eval(self.samples, None, NoCleanup())
        b = runner.run_eval(self.samples, None, RuleCleanup())
        text = runner.compare(a, b, "none", "rules")
        self.assertIn("Final WER", text)
        self.assertIn("pts", text)
        self.assertLess(runner.summarize(b)["final_wer"], runner.summarize(a)["final_wer"])

    def test_report_renders(self):
        rows = runner.run_eval(self.samples, None, RuleCleanup())
        report = runner.render_report("t", rows, runner.summarize(rows))
        self.assertIn("Worst samples", report)
        self.assertIn("sc-01", report)


class BaselineTests(unittest.TestCase):
    def test_baseline_roundtrip_and_skip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.jsonl"
            p.write_text(
                json.dumps({"id": "plain-01", "text": "So I was thinking we should move the meeting to Thursday.", "latency_s": 0.7}) + "\n"
                + json.dumps({"id": "plain-02", "text": "", "latency_s": None}) + "\n", encoding="utf-8")
            b = BaselineASR(str(p))
            samples = {s.id: s for s in load_samples(MANIFEST)}
            row = runner.evaluate_sample(samples["plain-01"], b, NoCleanup())
            self.assertEqual(row["final_wer"], 0.0)
            self.assertNotIn("asr_wer", row)  # baseline text is already cleaned
            self.assertAlmostEqual(row["asr_s"], 0.7)
            self.assertIn("skipped", runner.evaluate_sample(samples["plain-02"], b, NoCleanup()))
            self.assertIn("skipped", runner.evaluate_sample(samples["sc-01"], b, NoCleanup()))


class CliTests(unittest.TestCase):
    def test_run_validate_init_baseline_compare(self):
        with tempfile.TemporaryDirectory() as d:
            out_a, out_b = str(Path(d) / "a"), str(Path(d) / "b")
            self.assertEqual(runner.main(["validate", "--samples", str(MANIFEST)]), 0)
            self.assertEqual(runner.main(["run", "--samples", str(MANIFEST), "--cleanup", "none", "--out", out_a]), 0)
            self.assertEqual(runner.main(["run", "--samples", str(MANIFEST), "--cleanup", "rules", "--out", out_b]), 0)
            for f in ("results.jsonl", "summary.json", "report.md"):
                self.assertTrue((Path(out_b) / f).exists())
            self.assertEqual(runner.main(["compare", out_a + "/results.jsonl", out_b + "/results.jsonl"]), 0)
            tmpl = str(Path(d) / "base.jsonl")
            self.assertEqual(runner.main(["init-baseline", "--samples", str(MANIFEST), "--out", tmpl]), 0)
            self.assertEqual(runner.main(["init-baseline", "--samples", str(MANIFEST), "--out", tmpl]), 2)

    def test_missing_manifest_is_clean_error(self):
        self.assertEqual(runner.main(["validate", "--samples", "nope.jsonl"]), 2)

    def test_missing_api_key_is_reported_per_row_not_crash(self):
        import os
        old = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            with tempfile.TemporaryDirectory() as d:
                code = runner.main(["run", "--samples", str(MANIFEST), "--cleanup", "anthropic",
                                    "--limit", "2", "--out", str(Path(d) / "x")])
                self.assertEqual(code, 1)  # nothing scored
                rows = runner.load_results(Path(d) / "x" / "results.jsonl")
                self.assertIn("ANTHROPIC_API_KEY", rows[0]["error"])
        finally:
            if old is not None:
                os.environ["ANTHROPIC_API_KEY"] = old


if __name__ == "__main__":
    unittest.main()
