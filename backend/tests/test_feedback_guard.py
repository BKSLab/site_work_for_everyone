import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from src.api import auth
from src.services.feedback_guard import REPEAT_WINDOW, TOKEN_TTL, FeedbackGuard


class FeedbackGuardTests(unittest.TestCase):
    def test_expired_tokens_and_repeats(self):
        guard = FeedbackGuard()
        with patch("src.services.feedback_guard.monotonic", return_value=100) as clock:
            token = guard.issue_token()
            self.assertTrue(guard.consume_token(token))
            self.assertFalse(guard.consume_token(token))
            expired = guard.issue_token()
            self.assertIsNotNone(guard.reserve_message("Текст сообщения", token, ""))
            clock.return_value += TOKEN_TTL
            self.assertFalse(guard.consume_token(expired))
            self.assertIsNone(guard.reserve_message("текст  сообщения", "new", "trap"))
            clock.return_value = 100 + REPEAT_WINDOW
            self.assertIsNotNone(guard.reserve_message("текст сообщения", "new", "trap"))


class FeedbackRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.state.limiter = auth.limiter
        app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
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

    async def test_ip_limit_keeps_separate_buckets(self):
        for index in range(6):
            response = await self.client.post("/auth/feedback", json={
                "message": f"Уникальное сообщение {index}",
                "form_token": await self.token(),
            }, headers={"X-Feedback-Client-IP": "192.0.2.20"})
            self.assertEqual(response.status_code, 200 if index < 5 else 429)
        response = await self.client.post("/auth/feedback", json={
            "message": "Уникальное сообщение 6",
            "form_token": await self.token(),
        }, headers={"X-Feedback-Client-IP": "192.0.2.21"})
        self.assertEqual(response.status_code, 200)

    async def test_failed_email_frees_the_duplicate_slot(self):
        self.client.headers["X-Feedback-Client-IP"] = "192.0.2.30"
        self.mail.side_effect = [RuntimeError("test SMTP failure"), None]
        payload = {"message": "Сообщение после сбоя почты", "company_website": "autofill"}
        with self.assertLogs("src.api.auth", level="ERROR"):
            failed = await self.client.post("/auth/feedback", json={**payload, "form_token": await self.token()})
        retried = await self.client.post("/auth/feedback", json={**payload, "form_token": await self.token()})
        self.assertEqual((failed.status_code, retried.status_code), (500, 200))
