import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from slowapi.errors import RateLimitExceeded

from src.api import auth
from src.services.feedback_guard import REPEAT_WINDOW, TOKEN_TTL, FeedbackGuard


class FeedbackGuardTests(unittest.TestCase):
    def test_expired_tokens_and_repeats(self):
        guard = FeedbackGuard()
        with patch("src.services.feedback_guard.monotonic", return_value=100) as clock:
            token, form_id = guard.issue_token()
            clock.return_value += 26
            self.assertEqual(guard.consume_token(token), (form_id, 26_000))
            self.assertIsNone(guard.consume_token(token))
            expired, _ = guard.issue_token()
            fingerprint, matches = guard.reserve_message("Текст сообщения", token, False)
            self.assertIsNotNone(fingerprint)
            self.assertEqual(matches, 0)
            clock.return_value += TOKEN_TTL
            self.assertIsNone(guard.consume_token(expired))
            self.assertEqual(guard.reserve_message("текст  сообщения", "new", True), (None, 1))
            clock.return_value = 126 + REPEAT_WINDOW
            fingerprint, matches = guard.reserve_message("текст сообщения", "new", True)
            self.assertIsNotNone(fingerprint)
            self.assertEqual(matches, 0)


class FeedbackRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.state.limiter = auth.limiter
        app.add_exception_handler(RateLimitExceeded, auth.rate_limit_exceeded_handler)
        app.include_router(auth.router)
        self.client = httpx.AsyncClient(
            base_url="http://test",
            transport=httpx.ASGITransport(app=app),
            headers={"X-Feedback-Client-IP": "192.0.2.1"},
        )
        self.addAsyncCleanup(self.client.aclose)
        self.enterContext(patch.object(auth, "feedback_guard", FeedbackGuard()))
        self.mail = self.enterContext(patch.object(auth, "send_feedback_email", new_callable=AsyncMock))

    async def token(self):
        response = await self.client.get("/auth/feedback/token")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()["token"]

    async def test_token_is_required_and_only_one_concurrent_request_can_use_it(self):
        message = {"message": "С тестовым сообщением можно связаться по телефону"}
        response = await self.client.post("/auth/feedback", json=message)
        self.assertEqual(response.status_code, 422)
        response = await self.client.post("/auth/feedback", json={**message, "form_token": "a" * 43})
        self.assertEqual(response.status_code, 409)

        payload = {**message, "form_token": await self.token()}
        responses = await asyncio.gather(
            self.client.post("/auth/feedback", json=payload),
            self.client.post("/auth/feedback", json=payload),
        )
        self.assertEqual(sorted(response.status_code for response in responses), [200, 409])
        self.mail.assert_awaited_once_with(message=message["message"], reply_email=None, page=None)

    async def test_duplicate_limit_across_ips_and_honeypot_as_secondary_signal(self):
        responses = []
        for index, (message, trap) in enumerate((
            ("Пишите   в WhatsApp +70000000000", "autofill"),
            ("пишите в whatsapp +70000000000", "filled again"),
            ("пишите в whatsapp +70000000000", ""),
            ("Пишите в WHATSAPP +70000000000", ""),
        ), start=10):
            self.client.headers["X-Feedback-Client-IP"] = f"192.0.2.{index}"
            response = await self.client.post("/auth/feedback", json={
                "message": message,
                "company_website": trap,
                "form_token": await self.token(),
            })
            responses.append(response.status_code)
        self.assertEqual(responses, [200, 429, 200, 429])
        self.assertEqual(self.mail.await_count, 2)

    async def test_logs_link_issuance_submission_and_delivery_without_payload(self):
        self.client.headers["X-Feedback-Client-IP"] = "192.0.2.40"
        issue_request_id, submit_request_id = str(uuid4()), str(uuid4())
        payload = {
            "message": "Содержимое сообщения для проверки логирования",
            "company_website": "private-trap-value",
            "reply_email": "private@example.org",
        }
        with self.assertLogs("src.api.auth", level="INFO") as logs:
            self.client.headers["X-Request-ID"] = issue_request_id
            token = await self.token()
            self.client.headers["X-Request-ID"] = submit_request_id
            response = await self.client.post("/auth/feedback", json={**payload, "form_token": token})
        self.assertEqual(response.status_code, 200)

        entries = [record.getMessage().split(" ", 1) for record in logs.records]
        self.assertEqual([event for event, _ in entries], [
            "feedback.token_issued", "feedback.submission_checked", "feedback.delivery_result",
        ])
        issued, checked, delivered = (json.loads(fields) for _, fields in entries)
        self.assertEqual(issued["request_id"], issue_request_id)
        self.assertEqual(checked["request_id"], submit_request_id)
        self.assertEqual(delivered["request_id"], submit_request_id)
        self.assertEqual(issued["form_id"], checked["form_id"])
        self.assertEqual(issued["form_id"], delivered["form_id"])
        self.assertEqual(checked["decision"], "allow")
        self.assertTrue(checked["honeypot_filled"])
        self.assertEqual(checked["recent_matches"], 0)
        self.assertGreaterEqual(checked["token_age_ms"], 0)
        self.assertEqual(delivered["outcome"], "sent")
        log_output = "\n".join(logs.output)
        for value in (*payload.values(), token, "192.0.2.40"):
            self.assertNotIn(value, log_output)

    async def test_ip_limit_keeps_separate_buckets(self):
        for index in range(5):
            response = await self.client.post("/auth/feedback", json={
                "message": f"Уникальное сообщение {index}",
                "form_token": await self.token(),
            }, headers={"X-Feedback-Client-IP": "192.0.2.20"})
            self.assertEqual(response.status_code, 200)
        with self.assertLogs("src.api.auth", level="WARNING") as logs:
            limited = await self.client.post("/auth/feedback", json={
                "message": "Уникальное сообщение сверх лимита",
                "form_token": await self.token(),
            }, headers={"X-Feedback-Client-IP": "192.0.2.20"})
        self.assertEqual(limited.status_code, 429)
        event, fields = logs.records[0].getMessage().split(" ", 1)
        self.assertEqual(event, "feedback.rate_limited")
        self.assertEqual(json.loads(fields)["stage"], "submission")
        response = await self.client.post("/auth/feedback", json={
            "message": "Уникальное сообщение 6",
            "form_token": await self.token(),
        }, headers={"X-Feedback-Client-IP": "192.0.2.21"})
        self.assertEqual(response.status_code, 200)

    async def test_failed_email_frees_the_duplicate_slot(self):
        self.client.headers["X-Feedback-Client-IP"] = "192.0.2.30"
        self.mail.side_effect = [RuntimeError("test SMTP failure"), None]
        payload = {"message": "Сообщение после сбоя почты", "company_website": "autofill"}
        with self.assertLogs("src.api.auth", level="ERROR") as logs:
            failed = await self.client.post("/auth/feedback", json={**payload, "form_token": await self.token()})
        self.assertIn('"outcome": "failed"', logs.output[0])
        self.assertNotIn("test SMTP failure", logs.output[0])
        retried = await self.client.post("/auth/feedback", json={**payload, "form_token": await self.token()})
        self.assertEqual((failed.status_code, retried.status_code), (500, 200))
