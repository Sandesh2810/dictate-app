"""Engine tests against local stand-ins: a websocket server that speaks Deepgram's live
protocol, and the HTTP stub (Deepgram batch, Groq, Anthropic) from test_providers_stub.
Nothing here touches the network. Needs the 'websockets' package (.venv)."""
import asyncio
import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

try:
    from websockets.asyncio.server import serve
    HAVE_WS = True
except ImportError:
    HAVE_WS = False

from dictation_engine import audio as A
from dictation_engine import cli
from dictation_engine.engine import DictationEngine, EngineConfig
from dictation_engine.transport import KeepAlivePool, with_retries
from dictation_eval.providers import (
    GRAMMAR_PROMPT, ProviderError, RuleCleanup, keyterms, parse_terms, spellings,
)

from .test_providers_stub import Stub

SPEECH = A.tone(1.6)  # 1.6 s of "not silence"


class WSStub:
    """Deepgram live protocol stand-in. mode: ok | reject | drop | hang | slow_open."""

    def __init__(self, mode="ok", text="so I was thinking we should meet on Thursday"):
        self.mode, self.text = mode, text
        self.paths: list[str] = []
        self.auth: list[str] = []
        self.bytes = 0
        self.got_close_stream = False
        self.keepalives = 0

    async def __aenter__(self):
        self.server = await serve(self.handler, "127.0.0.1", 0, process_request=self.process_request)
        port = next(iter(self.server.sockets)).getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()

    async def process_request(self, connection, request):
        self.paths.append(request.path)
        self.auth.append(request.headers.get("Authorization"))
        if self.mode == "slow_open":
            await asyncio.sleep(0.3)
        if self.mode == "reject_terms" and "keyterm=" in request.path:
            return connection.respond(HTTPStatus.BAD_REQUEST, "keyterm limit exceeded\n")
        if self.mode == "reject_language" and ("language=" in request.path
                                               or "nova-3-medical" in request.path):
            return connection.respond(HTTPStatus.BAD_REQUEST, "language not supported\n")
        if self.mode == "reject" or request.headers.get("Authorization") != "Token test-dg":
            return connection.respond(HTTPStatus.UNAUTHORIZED, "invalid credentials\n")
        return None

    async def handler(self, ws):
        first = True
        async for msg in ws:
            if isinstance(msg, bytes):
                self.bytes += len(msg)
                if self.mode == "drop":
                    await ws.close(1011, "internal error")
                    return
                if first:
                    first = False
                    await ws.send(json.dumps({"type": "Results", "is_final": False,
                                              "channel": {"alternatives": [{"transcript": "so I was"}]}}))
                continue
            d = json.loads(msg)
            if d.get("type") == "KeepAlive":
                self.keepalives += 1
                continue
            if d.get("type") == "CloseStream":
                self.got_close_stream = True
                if self.mode == "hang":
                    await ws.wait_closed()
                    return
                half = len(self.text.split()) // 2
                for part in (" ".join(self.text.split()[:half]), " ".join(self.text.split()[half:])):
                    await ws.send(json.dumps({"type": "Results", "is_final": True,
                                              "channel": {"alternatives": [{"transcript": part}]}}))
                await ws.send(json.dumps({"type": "Metadata", "request_id": "x"}))
                await ws.close()
                return

    def query(self) -> dict:
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.paths[-1]).query)


@unittest.skipUnless(HAVE_WS, "websockets not installed (use .venv)")
class EngineCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.http = Stub()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = {
            "DEEPGRAM_API_KEY": "test-dg", "GROQ_API_KEY": "test-groq", "ANTHROPIC_API_KEY": "test-ant",
            "DEEPGRAM_BASE_URL": self.http.base, "GROQ_BASE_URL": self.http.base,
            "ANTHROPIC_BASE_URL": self.http.base,
        }
        p = mock.patch.dict(os.environ, self.env)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.http.close)
        self.addCleanup(self.tmp.cleanup)

    def engine(self, ws_url=None, **kw) -> DictationEngine:
        if ws_url:
            os.environ["DEEPGRAM_WS_URL"] = ws_url
        else:
            os.environ["DEEPGRAM_WS_URL"] = "ws://127.0.0.1:9"  # nothing listens there
        kw.setdefault("save_failed_dir", str(self.dir / "failed"))
        kw.setdefault("connect_timeout_s", 1.0)
        kw.setdefault("finalize_timeout_s", 1.0)
        kw.setdefault("cleanup_budget_per_word_s", 0.0)  # the budget tests time a fixed budget
        return DictationEngine(EngineConfig(**kw))

    def calls(self, prefix):
        return [r for r in self.http.requests if r["path"].startswith(prefix)]


class PauseTests(EngineCase):
    async def test_pause_sends_keepalives_and_keeps_the_dictation(self):
        """A paused dictation sends no audio; the stream must stay open and finish normally."""
        async with WSStub() as ws:
            eng = self.engine(ws.url)
            s = eng.start()
            s.stream.keepalive_s = 0.15
            for ch in A.chunks(SPEECH[: len(SPEECH) // 2], 16000, 20):
                s.feed(ch)
            await asyncio.sleep(0.6)  # paused: no audio at all
            for ch in A.chunks(SPEECH[len(SPEECH) // 2:], 16000, 20):
                s.feed(ch)
            r = await s.stop()
        self.assertGreaterEqual(ws.keepalives, 2)
        self.assertEqual(r.asr_path, "deepgram-stream")
        self.assertEqual(r.raw, "so I was thinking we should meet on Thursday")
        self.assertTrue(ws.got_close_stream)

    async def test_no_keepalives_while_audio_flows(self):
        async with WSStub() as ws:
            r = await self.engine(ws.url).transcribe_pcm(SPEECH)
        self.assertEqual(ws.keepalives, 0)
        self.assertEqual(r.asr_path, "deepgram-stream")


class StreamingPathTests(EngineCase):
    async def test_stream_then_claude(self):
        async with WSStub() as ws:
            eng = self.engine(ws.url, terms=["Thursday", "Kubernetes"])
            r = await eng.transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-stream")
        self.assertEqual(r.raw, "so I was thinking we should meet on Thursday")
        self.assertEqual(r.cleanup_path, "anthropic")
        self.assertEqual(r.text, "So I was thinking we should meet on Thursday.")
        self.assertIsNone(r.error)
        self.assertEqual(ws.bytes, len(SPEECH))          # every byte reached the server
        self.assertTrue(ws.got_close_stream)
        self.assertEqual(ws.auth[-1], "Token test-dg")
        q = ws.query()
        self.assertEqual(q["encoding"], ["linear16"])
        self.assertEqual(q["sample_rate"], ["16000"])
        self.assertEqual(q["keyterm"], ["Thursday", "Kubernetes"])
        self.assertEqual(self.calls("/v1/listen"), [])    # no batch call needed
        body = json.loads(self.calls("/v1/messages")[-1]["body"])
        self.assertEqual(body["system"], GRAMMAR_PROMPT)
        self.assertEqual(body["thinking"], {"type": "disabled"})
        for k in ("release_to_raw_s", "cleanup_s", "release_to_text_s", "connect_s"):
            self.assertIn(k, r.timings)

    async def test_refused_word_list_still_streams(self):
        async with WSStub(mode="reject_terms") as ws:
            r = await self.engine(ws.url, terms=["Kubernetes"]).transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-stream")
        self.assertEqual(r.raw, "so I was thinking we should meet on Thursday")
        self.assertEqual(len(ws.paths), 2)
        self.assertNotIn("keyterm", ws.query())
        self.assertIn("Deepgram refused the word list; dictated without it", r.notes)
        self.assertEqual(self.calls("/v1/listen"), [])    # no slow batch fallback

    async def test_accent_and_model_are_sent(self):
        async with WSStub() as ws:
            r = await self.engine(ws.url, language="en-IN", asr_model="nova-3-medical",
                                  terms=["Kubernetes"]).transcribe_pcm(SPEECH)
        q = ws.query()
        self.assertEqual(q["language"], ["en-IN"])
        self.assertEqual(q["model"], ["nova-3-medical"])
        self.assertEqual(r.asr_path, "deepgram-stream")

    async def test_refused_accent_falls_back_to_the_default_model(self):
        async with WSStub(mode="reject_language") as ws:
            r = await self.engine(ws.url, language="en-IN", asr_model="nova-3-medical",
                                  terms=["Kubernetes"]).transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-stream")
        self.assertEqual(len(ws.paths), 3)  # with the word list, without it, then the default
        self.assertNotIn("language", ws.query())
        self.assertEqual(ws.query()["model"], ["nova-3"])
        self.assertIn("Deepgram refused the chosen accent or model; used its default", r.notes)

    async def test_huge_word_list_stays_within_deepgram_and_prompt_limits(self):
        names = [f"Brand{i}x" for i in range(4000)]
        async with WSStub() as ws:
            r = await self.engine(ws.url, terms=names).transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-stream")
        sent = ws.query()["keyterm"]
        self.assertLessEqual(len(sent), 100)
        self.assertEqual(sent, names[:len(sent)])         # earlier lines win
        body = json.loads(self.calls("/v1/messages")[-1]["body"])
        user = body["messages"][-1]["content"]
        user = user if isinstance(user, str) else "".join(b.get("text", "") for b in user)
        spell = user.split("Preferred spellings: ", 1)[1].split("\n", 1)[0]
        self.assertLessEqual(len(spell), 1500)
        self.assertTrue(spell.startswith("Brand0x, Brand1x"))

    async def test_audio_spoken_before_the_socket_opens_is_kept(self):
        async with WSStub(mode="slow_open") as ws:
            eng = self.engine(ws.url)
            r = await eng.transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-stream")
        self.assertEqual(ws.bytes, len(SPEECH))

    async def test_real_time_pacing_and_interim_callback(self):
        seen = []
        async with WSStub() as ws:
            eng = self.engine(ws.url)
            t0 = time.perf_counter()
            r = await eng.transcribe_pcm(A.tone(0.5), speed=1.0, on_interim=seen.append)
            elapsed = time.perf_counter() - t0
        self.assertGreaterEqual(elapsed, 0.45)            # it really played in real time
        self.assertIn("so I was", seen)
        self.assertLess(r.timings["release_to_text_s"], 1.0)

    async def test_feed_from_another_thread(self):
        async with WSStub() as ws:
            eng = self.engine(ws.url)
            s = eng.start()
            t = threading.Thread(target=lambda: [s.feed(c) for c in A.chunks(SPEECH, 16000)])
            t.start()
            await asyncio.to_thread(t.join)
            r = await s.stop()
        self.assertEqual(ws.bytes, len(SPEECH))
        self.assertEqual(r.asr_path, "deepgram-stream")


class FailoverTests(EngineCase):
    async def test_rejected_stream_falls_back_to_deepgram_batch(self):
        async with WSStub(mode="reject") as ws:
            r = await self.engine(ws.url).transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-batch")
        self.assertEqual(r.raw, "hello there world")
        self.assertTrue(any("stream:" in n and "401" in n for n in r.notes), r.notes)
        sent = self.calls("/v1/listen")[0]
        self.assertEqual(sent["headers"]["content-type"], "audio/wav")
        self.assertGreater(len(sent["body"]), len(SPEECH))  # the whole recording, as WAV

    async def test_dropped_stream_falls_back(self):
        async with WSStub(mode="drop") as ws:
            r = await self.engine(ws.url).transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-batch")
        self.assertTrue(any("1011" in n or "dropped" in n for n in r.notes), r.notes)

    async def test_hung_finalize_is_bounded_then_falls_back(self):
        async with WSStub(mode="hang") as ws:
            r = await self.engine(ws.url, finalize_timeout_s=0.5).transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-batch")
        self.assertLess(r.timings["release_to_raw_s"], 1.0)
        self.assertTrue(any("no final result" in n for n in r.notes), r.notes)

    async def test_no_server_at_all(self):
        r = await self.engine().transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-batch")

    async def test_transient_error_retried_then_next_provider(self):
        self.http.overrides["/v1/listen"] = (503, {"err_msg": "busy"})
        r = await self.engine(stream=False, retries=1).transcribe_pcm(SPEECH)
        self.assertEqual(len(self.calls("/v1/listen")), 2)  # one try + one retry
        self.assertEqual(r.asr_path, "groq-batch")
        self.assertEqual(r.raw, "hello there world")

    async def test_auth_error_is_not_retried(self):
        os.environ["DEEPGRAM_API_KEY"] = "wrong"
        r = await self.engine(stream=False, retries=3).transcribe_pcm(SPEECH)
        self.assertEqual(len(self.calls("/v1/listen")), 1)
        self.assertEqual(r.asr_path, "groq-batch")

    async def test_everything_fails_audio_is_saved(self):
        self.http.overrides["/v1/listen"] = (500, {})
        self.http.overrides["/audio/transcriptions"] = (500, {})
        r = await self.engine(stream=False, retries=0).transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "failed")
        self.assertEqual(r.text, "")
        self.assertIn("audio saved", r.error)
        pcm, sr = A.read_wav(r.saved_audio)
        self.assertEqual((pcm, sr), (SPEECH, 16000))       # the exact recording, retryable
        self.assertEqual(self.calls("/v1/messages"), [])

    async def test_partial_stream_used_when_batch_also_fails(self):
        self.http.overrides["/v1/listen"] = (500, {})
        self.http.overrides["/audio/transcriptions"] = (500, {})
        async with WSStub(mode="hang") as ws:
            r = await self.engine(ws.url, finalize_timeout_s=0.3, retries=0).transcribe_pcm(SPEECH)
        self.assertEqual(r.asr_path, "deepgram-stream-partial")
        self.assertEqual(r.raw, "so I was")


class CleanupTests(EngineCase):
    async def test_llm_over_budget_uses_rules_within_budget(self):
        orig = self.http.respond

        def slow(route, headers, body):
            if route == "/v1/messages":
                time.sleep(1.5)
            return orig(route, headers, body)
        self.http.respond = slow
        async with WSStub() as ws:
            r = await self.engine(ws.url, cleanup_budget_s=0.3).transcribe_pcm(SPEECH)
        self.assertEqual(r.cleanup_path, "rules (LLM over budget)")
        self.assertEqual(r.text, "So I was thinking we should meet on Thursday.")
        self.assertLess(r.timings["cleanup_s"], 0.6)

    async def test_guard_rejection_uses_rules(self):
        self.http.overrides["/v1/messages"] = (200, {"content": [{"type": "text", "text":
            "Sure! Here is a long helpful answer to your question about meeting days and more."}]})
        async with WSStub(text="um can you tell me what day it is") as ws:
            r = await self.engine(ws.url).transcribe_pcm(SPEECH)
        self.assertEqual(r.cleanup_path, "rules (LLM output rejected)")
        self.assertEqual(r.text, "Can you tell me what day it is.")

    async def test_rejected_answer_is_retried_once(self):
        orig, seen = self.http.respond, []

        def first_bad(route, headers, body):
            if route == "/v1/messages":
                seen.append(1)
                if len(seen) == 1:
                    return 200, {"content": [{"type": "text", "text": "Sure! Here is a long helpful "
                                 "answer to your question about meeting days and much more."}]}
            return orig(route, headers, body)
        self.http.respond = first_bad
        async with WSStub(text="um can you tell me what day it is") as ws:
            r = await self.engine(ws.url).transcribe_pcm(SPEECH)
        self.assertEqual(len(self.calls("/v1/messages")), 2)
        self.assertEqual(r.cleanup_path, "anthropic (retry)")
        self.assertTrue(any("rejected" in n for n in r.notes), r.notes)

    async def test_no_retry_when_budget_is_spent(self):
        orig = self.http.respond

        def slow_bad(route, headers, body):
            if route == "/v1/messages":
                time.sleep(0.4)
                return 200, {"content": [{"type": "text", "text": "Sure! Here is a long helpful "
                             "answer to your question about meeting days and much more."}]}
            return orig(route, headers, body)
        self.http.respond = slow_bad
        async with WSStub(text="um can you tell me what day it is") as ws:
            r = await self.engine(ws.url, cleanup_budget_s=0.7).transcribe_pcm(SPEECH)
        self.assertEqual(len(self.calls("/v1/messages")), 1)
        self.assertEqual(r.cleanup_path, "rules (LLM output rejected)")
        self.assertLess(r.timings["cleanup_s"], 0.7)

    async def test_retries_can_be_turned_off(self):
        self.http.overrides["/v1/messages"] = (200, {"content": [{"type": "text", "text":
            "Sure! Here is a long helpful answer to your question about meeting days and more."}]})
        async with WSStub(text="um can you tell me what day it is") as ws:
            r = await self.engine(ws.url, llm_retries=0).transcribe_pcm(SPEECH)
        self.assertEqual(len(self.calls("/v1/messages")), 1)
        self.assertEqual(r.cleanup_path, "rules (LLM output rejected)")

    async def test_llm_error_uses_rules(self):
        self.http.overrides["/v1/messages"] = (529, {"type": "error"})
        async with WSStub() as ws:
            r = await self.engine(ws.url).transcribe_pcm(SPEECH)
        self.assertEqual(r.cleanup_path, "rules (LLM error)")
        self.assertTrue(r.text)

    async def test_short_utterance_skips_the_llm(self):
        async with WSStub(text="sounds good") as ws:
            r = await self.engine(ws.url).transcribe_pcm(SPEECH)
        self.assertEqual(r.cleanup_path, "rules (short)")
        self.assertEqual(r.text, "Sounds good.")
        self.assertEqual(self.calls("/v1/messages"), [])

    async def test_silence_calls_nothing(self):
        async with WSStub() as ws:
            r = await self.engine(ws.url).transcribe_pcm(b"\x00\x00" * 16000)
        self.assertEqual((r.text, r.asr_path), ("", "silence"))
        self.assertEqual(self.http.requests, [])

    async def test_light_style_and_groq_cleanup(self):
        async with WSStub() as ws:
            r = await self.engine(ws.url, cleanup="groq", style="light").transcribe_pcm(SPEECH)
        self.assertEqual(r.cleanup_path, "groq")
        body = json.loads(self.calls("/chat/completions")[-1]["body"])
        self.assertNotIn("Fix clear grammar", body["messages"][0]["content"])

    async def test_rules_only(self):
        async with WSStub() as ws:
            r = await self.engine(ws.url, cleanup="rules").transcribe_pcm(SPEECH)
        self.assertEqual(r.cleanup_path, "rules")
        self.assertEqual(self.calls("/v1/messages"), [])


class KeepAliveTests(unittest.TestCase):
    def setUp(self):
        self.peers = []
        test = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                test.peers.append(self.client_address)
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                data = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=lambda: self.srv.serve_forever(poll_interval=0.01), daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def test_warm_then_reuse_one_connection(self):
        pool = KeepAlivePool()
        pool.warm(self.base)
        for _ in range(3):
            self.assertEqual(pool.post(self.base + "/x", {"Content-Type": "application/json"}, b"{}"), {"ok": True})
        self.assertEqual(pool.opened, 1)
        self.assertEqual(len(set(self.peers)), 1)

    def test_stale_connection_is_replaced_transparently(self):
        pool = KeepAlivePool()
        pool.post(self.base + "/x", {}, b"{}")
        for conns in pool._idle.values():  # simulate the server dropping the idle socket
            for c in conns:
                c.sock.close()
        self.assertEqual(pool.post(self.base + "/x", {}, b"{}"), {"ok": True})
        self.assertEqual(pool.opened, 2)


class RetryTests(unittest.TestCase):
    def test_retries_only_transient(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise ProviderError("HTTP 429 from x: slow down")
            return "ok"
        self.assertEqual(with_retries(flaky, retries=2, backoff_s=0.01), "ok")
        calls.clear()

        def bad():
            calls.append(1)
            raise ProviderError("HTTP 400 from x: bad request")
        with self.assertRaises(ProviderError):
            with_retries(bad, retries=5, backoff_s=0.01)
        self.assertEqual(len(calls), 1)

    def test_deadline_stops_retries(self):
        calls = []

        def down():
            calls.append(1)
            raise ProviderError("network error calling x: timeout")
        with self.assertRaises(ProviderError):
            with_retries(down, retries=10, backoff_s=0.2, deadline=time.perf_counter() + 0.1)
        self.assertEqual(len(calls), 1)


class WordListTests(unittest.TestCase):
    def test_default_file_explicit_file_and_opt_out(self):
        with tempfile.TemporaryDirectory() as d:
            default = Path(d) / "my_words.txt"
            default.write_text("# comment\nDeepgram\n\nGitHub Actions\n", encoding="utf-8")
            other = Path(d) / "other.txt"
            other.write_text("Kubernetes\n", encoding="utf-8")
            parse = cli.build_parser().parse_args
            with mock.patch.object(cli, "DEFAULT_WORDS", default):
                self.assertEqual(cli._word_list(parse(["serve"])), ["Deepgram", "GitHub Actions"])
                self.assertEqual(cli._word_list(parse(["serve", "--terms", str(other)])), ["Kubernetes"])
                self.assertEqual(cli._word_list(parse(["serve", "--no-word-list"])), [])
            with mock.patch.object(cli, "DEFAULT_WORDS", Path(d) / "missing.txt"):
                self.assertEqual(cli._word_list(parse(["serve"])), [])

    @unittest.skipUnless(cli.DEFAULT_WORDS.exists(), "personal word list is not in the app repo")
    def test_shipped_word_list_parses(self):
        self.assertTrue(cli._terms_file(str(cli.DEFAULT_WORDS)))


class WordListParsingTests(unittest.TestCase):
    def test_commas_semicolons_duplicates_and_comments(self):
        text = "# my names\nRxivo, AlterMe; ScreenMyGene\n rxivo \nUltimate Feel Great\n\n"
        self.assertEqual(parse_terms(text), ["Rxivo", "AlterMe", "ScreenMyGene", "Ultimate Feel Great"])

    def test_everyday_words_and_pasted_sentences_are_dropped(self):
        text = "the, with, that, not, from, was\nKubernetes\n" + "word " * 30 + "\n" + "x" * 80
        self.assertEqual(parse_terms(text), ["Kubernetes"])

    def test_keyterms_respect_deepgram_limits(self):
        many = [f"Name{i}" for i in range(500)]
        got = keyterms(many)
        self.assertLessEqual(len(got), 100)
        self.assertLessEqual(sum(max(len(t.split()), -(-len(t) // 3)) for t in got), 450)
        self.assertEqual(got, many[:len(got)])
        long_phrases = ["Alpha Beta Gamma Delta Epsilon"] * 1 + ["Zed"]
        self.assertEqual(keyterms(long_phrases), long_phrases)

    def test_spellings_are_capped(self):
        out = spellings([f"Term{i}" for i in range(2000)], max_chars=100)
        self.assertLessEqual(len(out), 100)
        self.assertTrue(out.startswith("Term0, Term1"))

    def test_rules_apply_casing_only_from_cased_terms(self):
        rules = RuleCleanup()
        terms = parse_terms("iPhone, Rxivo\nhouse\n" + ", ".join(f"Co{i}Name" for i in range(3000)))
        t0 = time.perf_counter()
        out = rules.clean("House rules: my iphone runs rxivo and co7name", terms).text
        self.assertEqual(out, "House rules: my iPhone runs Rxivo and Co7Name.")
        self.assertLess(time.perf_counter() - t0, 1.0)
        t0 = time.perf_counter()
        rules.clean("again with the same list", terms)
        self.assertLess(time.perf_counter() - t0, 0.05)   # the pattern is built once


class AudioTests(unittest.TestCase):
    def test_stereo_downmix_and_roundtrip(self):
        import wave
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.wav"
            with wave.open(str(p), "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(b"\x10\x00\x30\x00" * 100)  # L=16, R=48 -> mono 32
            pcm, sr = A.read_wav(p)
        self.assertEqual(sr, 16000)
        self.assertEqual(pcm, b"\x20\x00" * 100)
        self.assertTrue(A.is_silent(b"\x00\x00" * 1000))
        self.assertFalse(A.is_silent(A.tone(0.1)))


@unittest.skipUnless(HAVE_WS, "websockets not installed (use .venv)")
class CliTests(EngineCase):
    async def test_bench_end_to_end(self):
        audio = self.dir / "audio"
        audio.mkdir()
        for sid in ("a1", "a2"):
            (audio / f"{sid}.wav").write_bytes(A.wav_bytes(SPEECH, 16000))
        m = self.dir / "m.jsonl"
        m.write_text("\n".join(json.dumps({"id": i, "spoken": "so I was thinking we should meet on Thursday",
                                           "reference": "So I was thinking we should meet on Thursday."})
                               for i in ("a1", "a2")) + "\n", encoding="utf-8")
        out = self.dir / "bench"
        async with WSStub() as ws:
            os.environ["DEEPGRAM_WS_URL"] = ws.url
            buf, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
                args = cli.build_parser().parse_args(["bench", "--samples", str(m), "--speed", "0",
                                                      "--out", str(out)])
                code = await args.fn(args)
        self.assertEqual(code, 0, err.getvalue())
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["dictations"], 2)
        self.assertEqual(summary["final_wer"], 0.0)
        self.assertEqual(summary["asr_paths"], {"deepgram-stream": 2})
        self.assertNotIn("test-dg", buf.getvalue() + err.getvalue())
        self.assertNotIn("test-ant", (out / "results.jsonl").read_text(encoding="utf-8"))
