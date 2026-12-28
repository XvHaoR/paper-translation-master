"""Offline request/response fixtures for the two translation protocols."""
import io
import json
from pathlib import Path
import sys
import unittest
import urllib.error
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from app.services import llm_transport as transport


def chat(text="译文", reason="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": reason}]}


def stream(*events):
    body = io.BytesIO(b"".join(
        b"data: " + (json.dumps(e).encode() if isinstance(e, dict) else e.encode()) + b"\n\n"
        for e in events))
    body.headers = {"Content-Type": "text/event-stream; charset=utf-8"}
    return body


def error(status, detail, *, headers=None):
    body = io.BytesIO(json.dumps(detail).encode())
    return urllib.error.HTTPError("https://relay.example/v1", status, "rejected", headers or {}, body)


class TransportTests(unittest.TestCase):
    def setUp(self):
        transport._compatibility.cache_clear()
        self.addCleanup(transport._compatibility.cache_clear)
        self.answers = []
        self.requests = []
        opener = patch.object(transport.urllib.request, "urlopen", side_effect=self.reply)
        opener.start()
        self.addCleanup(opener.stop)

    def reply(self, request, *, timeout):
        self.requests.append((request.full_url, json.loads(request.data), timeout))
        reply = self.answers.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply if hasattr(reply, "read") else io.BytesIO(json.dumps(reply).encode())

    def send(self, url="https://relay.example/v1", model="test", **kwargs):
        messages = [{"role": "system", "content": "学术文风"}, {"role": "user", "content": "Source"}]
        return transport.http_chat(url, "fake-credential", model, messages, **kwargs)

    def test_endpoint_and_validation(self):
        self.assertEqual(transport.chat_url("https://api.openai.com/"), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(transport.chat_url("https://api.deepseek.com/anthropic/v1/"),
                         "https://api.deepseek.com/v1/chat/completions")
        for url in ("https://relay.example/v1/messages", "file:///test", "https://"):
            with self.assertRaises(ValueError):
                self.send(url)
        with self.assertRaises(ValueError):
            self.send(protocol="other")
        for t in (True, -1, 2.1, "nan", "inf", ""):
            with self.assertRaises(ValueError):
                self.send(temperature=t)
        self.assertEqual(self.requests, [])

    def test_chat_and_full_url_protocol_override(self):
        self.answers.extend([chat("<think>skip</think> final"), chat([{"type": "text", "text": "文本"}])])
        self.assertEqual(self.send("https://relay.example/v1/responses/?v=1#ignored", protocol="chat",
                                   temperature=0, timeout=12), "final")
        url, payload, timeout = self.requests[0]
        self.assertEqual(url, "https://relay.example/v1/chat/completions?v=1")
        self.assertEqual(timeout, 12)
        self.assertEqual(payload["temperature"], 0)
        self.assertEqual(payload["messages"][0]["role"], "system")
        self.assertEqual(self.send(temperature=None), "文本")
        self.assertNotIn("temperature", self.requests[1][1])

    def test_responses_auto_and_forced(self):
        self.answers.extend([{"status": "completed", "output": [
            {"type": "reasoning", "content": [{"type": "output_text", "text": "ignored"}]},
            {"type": "message", "phase": "commentary", "content": [{"type": "text", "text": "ignored"}]},
            {"type": "message", "content": [{"type": "output_text", "text": "最终"}]},
        ]}, {"output_text": "简写"}])
        self.assertEqual(self.send("https://relay.example/v1/responses/"), "最终")
        self.assertEqual(self.send("https://relay.example/v1/chat/completions", protocol="responses"), "简写")
        for url, payload, _ in self.requests:
            self.assertEqual(url, "https://relay.example/v1/responses")
            self.assertFalse(payload["store"])
            self.assertEqual(payload["instructions"], "学术文风")
            self.assertEqual(payload["input"], [{"role": "user", "content": [{"type": "input_text", "text": "Source"}]}])

    def test_temperature_fallback_is_scoped_to_endpoint_and_model(self):
        self.answers.extend([error(400, {"error": {"message": "Unsupported 'temperature', only 1 supported"}}),
                             chat(), chat(), chat(), {"output_text": "译文"}, chat()])
        for opts in ({}, {}, {"model": "other"}, {"protocol": "responses"}, {"url": "https://example.org/v1"}):
            self.send(**opts)
        self.assertEqual(["temperature" in r[1] for r in self.requests], [True, False, False, True, True, True])

    def test_422_and_stream_only_response_relay_are_learned(self):
        self.answers.extend([
            error(422, {"error": {"param": "temperature", "message": "Use default"}}),
            error(400, {"detail": "Stream must be set to true"}),
            stream({"type": "response.output_text.delta", "delta": "译"},
                   {"type": "response.output_text.delta", "delta": "文"},
                   {"type": "response.output_item.done", "item": {
                       "type": "message", "content": [{"type": "output_text", "text": "译文"}]}},
                   {"type": "response.completed", "response": {}}),
            stream({"type": "response.output_text.delta", "delta": "第二次"},
                   {"type": "response.completed", "response": {"status": "completed"}})])
        self.assertEqual(self.send(protocol="responses"), "译文")
        self.assertEqual(self.send(protocol="responses"), "第二次")
        self.assertEqual([("temperature" in r[1], bool(r[1].get("stream"))) for r in self.requests],
                         [(True, False), (False, False), (False, True), (False, True)])

    def test_chat_stream(self):
        self.answers.append(stream({"choices": [{"delta": {"content": "译"}}]},
                                   {"choices": [{"delta": {"content": "文"}}]}, "[DONE]"))
        self.assertEqual(self.send(), "译文")

    def test_partial_stream_is_not_an_answer(self):
        self.answers.append(stream({"type": "response.output_text.delta", "delta": "部分"}))
        with self.assertRaises(transport.TransportError) as caught:
            self.send(protocol="responses")
        self.assertTrue(caught.exception.retryable)
        self.assertFalse(caught.exception.compact)

    def test_whole_batch_must_not_be_retried_for_configuration_errors(self):
        for status in (401, 403, 404, 400, 422):
            self.answers.append(error(status, {"error": {"message": "Wrong key fake-credential"}}))
            with self.assertRaises(transport.TransportError) as caught:
                self.send()
            self.assertEqual(caught.exception.status, status)
            self.assertFalse(caught.exception.retryable)
            self.assertNotIn("fake-credential", str(caught.exception))
        self.assertEqual(len(self.requests), 5)

    def test_repeated_parameters_do_not_loop(self):
        self.answers.extend([error(400, {"detail": "Unsupported temperature"}) for _ in range(2)])
        with self.assertRaises(transport.TransportError):
            self.send()
        self.assertEqual(len(self.requests), 2)

    def test_plain_text_parameter_error_and_unrelated_parameter(self):
        self.answers.extend([
            error(422, {"error": {"param": "prompt", "message": "Invalid request using temperature"}}),
            urllib.error.HTTPError("https://example.org", 400, "", {},
                                   io.BytesIO(b"Only default temperature supported")), chat(),
        ])
        with self.assertRaises(transport.TransportError):
            self.send()
        self.assertEqual(self.send(), "译文")
        self.assertEqual(["temperature" in r[1] for r in self.requests], [True, True, False])

    def test_invalid_shapes_and_refusals_must_not_be_cached_as_text(self):
        for reply in ({"output": 123}, stream({"type": "response.refusal.done"}),
                      {"status": "incomplete", "incomplete_details": "not an object"},
                      stream({"type": "response.completed", "response": ["unexpected"]})):
            self.answers.append(reply)
            with self.assertRaises(transport.TransportError) as caught:
                self.send(protocol="responses")
            self.assertFalse(caught.exception.retryable)

    def test_truncation_and_input_limit_require_a_smaller_request(self):
        for protocol, value in [("chat", chat("partial", "length")),
                                ("responses", {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}),
                                ("responses", error(400, {"error": {"code": "context_length_exceeded"}})),
                                ("chat", error(413, {}))]:
            self.answers.append(value)
            with self.assertRaises(transport.TransportError) as caught:
                self.send(protocol=protocol)
            self.assertTrue(caught.exception.retryable and caught.exception.compact)

    def test_temporary_error_empty_refused_and_quota(self):
        cases = [
            (error(429, {}, headers={"Retry-After": "3"}), True, 3),
            (error(429, {"error": {"code": "insufficient_quota"}}), False, 0),
            (error(503, {}), True, 0),
            (TimeoutError(), True, 0),
            ({"choices": []}, True, 0),
            (chat("<think>unclosed"), True, 0),
            (chat("refusal", "content_filter"), False, 0),
        ]
        for reply, retryable, delay in cases:
            self.answers.append(reply)
            with self.assertRaises(transport.TransportError) as caught:
                self.send()
            self.assertEqual(caught.exception.retryable, retryable)
            self.assertEqual(caught.exception.delay, delay)
        self.assertEqual(len(self.requests), len(cases))
