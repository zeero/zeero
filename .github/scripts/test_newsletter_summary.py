"""Offline fixture tests: no Ollama server or Slack connection needed."""
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import newsletter_summary as ns


class NewsletterTests(unittest.TestCase):
    def test_plain_japanese(self):
        result = ns.summarize("日刊", "本文です。", lambda _, data, **opts: data)
        self.assertEqual(result, ":mailbox: *日刊*\n\n本文です。")

    def test_html_is_normalized_and_only_source_links_emitted(self):
        source = ('<html><head><style>hidden</style></head><body>'
                  '<p>日本語 &amp; Swift</p><script>hidden</script>'
                  '<a href="https://example.org/news?a=1&amp;b=2">記事</a></body></html>')
        seen = []
        def chat(_, data, **opts):
            seen.append(data)
            return "概要 <例> https://example.net/not-in-source"
        result = ns.summarize("日刊", source, chat)
        self.assertEqual(seen, ["日本語 & Swift\n記事"])
        self.assertIn("<https://example.org/news?a=1&amp;b=2>", result)
        self.assertNotIn("not-in-source", result)
        self.assertIn("&lt;例&gt;", result)

    def test_multibyte_chunking_preserves_every_character(self):
        source = "日🙂 本\n語" * 1300
        parts = list(ns.chunks(source))
        self.assertEqual("".join(parts), source)
        self.assertTrue(all(len(part.encode()) <= ns.CHUNK_BYTES for part in parts))

    def test_long_input_maps_and_reduces_every_chunk(self):
        body = "\n".join(f"第{i:03}節 " + "日本語のニュース" * 160 for i in range(9))
        clean, _ = ns.normalize(body)
        expected = list(ns.chunks(clean))
        calls = []
        def chat(_, data, **options):
            self.assertLessEqual(len(data.encode()), ns.CHUNK_BYTES)
            calls.append(data)
            return "要点" * 95 if options.get("predict", 256) == 256 else "全体の概要"
        result = ns.summarize("日刊", body, chat)
        self.assertGreater(len(expected), 5)
        self.assertEqual(calls[:len(expected)], expected)
        self.assertGreater(len(calls), len(expected) + 1)
        self.assertIn("全体の概要", result)

    def test_over_budget_fails_without_invoking_model(self):
        def no_chat(*args, **kwargs):
            self.fail("must not make a model request")
        with self.assertRaisesRegex(ValueError, "bounded chunks"):
            ns.summarize("日刊", "報" * (ns.CHUNK_BYTES * ns.MAX_CHUNKS // 3 + 10), no_chat)

    def test_http_failure_does_not_echo_input(self):
        with patch.object(ns, "build_opener") as opener:
            opener.return_value.open.side_effect = HTTPError("local", 400, "bad", {}, None)
            with self.assertRaisesRegex(ValueError, r"^Ollama chat failed \(HTTP 400\)$"):
                ns.ollama_chat("要約", "非公開本文")

    def test_incomplete_response_is_rejected(self):
        with patch.object(ns, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(
                b'{"done":true,"done_reason":"length","message":{"content":"partial"}}')
            with self.assertRaisesRegex(ValueError, "incomplete"):
                ns.ollama_chat("要約", "長文")

    def test_workflow_entry_point_serializes_ollama_and_slack_payloads(self):
        requests = []
        class FakeOllama:
            def open(self, request, timeout):
                requests.append((request.full_url, json.loads(request.data)))
                return io.BytesIO(json.dumps({
                    "done": True, "done_reason": "stop",
                    "message": {"content": '引用符 "入り"\n2行目'},
                }).encode())
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "slack.json"
            with patch("urllib.request.build_opener", return_value=FakeOllama()), \
                    patch.dict(os.environ, {"TITLE": "日刊", "MESSAGE": "<p>ニュース</p>"}, clear=True), \
                    patch.object(sys, "argv", ["newsletter_summary.py", str(target)]):
                runpy.run_path(ns.__file__, run_name="__main__")
            slack = json.loads(target.read_text())
        url, payload = requests[0]
        self.assertEqual(url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(payload["messages"][1]["content"], "ニュース")
        self.assertEqual(payload["options"]["num_ctx"], ns.CONTEXT)
        self.assertFalse(payload["stream"])
        self.assertFalse(payload["truncate"])
        self.assertEqual(slack["channel"], "#magazine")
        self.assertIn('引用符 "入り"\n2行目', slack["text"])


if __name__ == "__main__":
    unittest.main()
