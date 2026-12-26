import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient

from test_mini_playlist_import import api, bot, db, telegram_auth


class PremiumPlansTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(db, "DB_PATH", str(Path(directory.name) / "music.db")))
        await db.init_db()
        self.user_id = (await db.get_user(502))["id"]
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        clock = self.enterContext(patch.object(db, "datetime", wraps=datetime))
        clock.now.return_value = self.now
        self.http = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://test", headers=telegram_auth(502),
        ))

    async def set_expiry(self, expiry):
        async with db.get_db() as conn:
            await conn.execute(
                "UPDATE users SET is_premium = 1, premium_expires_at = ? WHERE id = ?",
                (expiry.isoformat(), self.user_id),
            )
            await conn.commit()

    async def test_quotes_are_read_only(self):
        endpoint = "/api/premium/plans"
        plans = (await self.http.get(endpoint)).json()["plans"]
        self.assertEqual([(plan["months"], plan["stars"], plan["discount"]) for plan in plans],
                         [(1, 115, 0), (3, 307, 11), (6, 573, 17), (12, 1104, 20)])
        self.assertEqual((await self.http.get(endpoint, params={"months": 2})).status_code, 400)
        for offset in (-4, 7):
            expiry = self.now + timedelta(days=offset)
            await self.set_expiry(expiry)
            for plan in plans:
                months = plan["months"]
                response = await self.http.get(endpoint, params={"months": months})
                self.assertEqual(response.status_code, 200)
                quote = response.json()
                self.assertEqual(quote["days"], months * 30)
                expected = max(expiry, self.now) + timedelta(days=months * 30)
                self.assertEqual(quote["expires_at"], int(expected.timestamp()))
                self.assertEqual(quote["stars"], plan["stars"])
            user = await db.get_user(502)
            self.assertEqual(db.parse_premium_expiry(user["premium_expires_at"]), expiry)
        async with db.get_db() as conn:
            async with conn.execute("SELECT COUNT(*) FROM premium_payments") as cursor:
                self.assertEqual((await cursor.fetchone())[0], 0)

    async def test_payment_uses_tariff_and_extends_once(self):
        await self.set_expiry(self.now - timedelta(days=4))
        payment = {"charge_id": "charge-1", "currency": "XTR", "stars": 307, "confirmed_at": self.now}
        with self.assertRaises(ValueError):
            await db.apply_premium_plan_payment(self.user_id, 1, **payment)
        confirmed = await asyncio.gather(*[
            db.apply_premium_plan_payment(self.user_id, 3, **payment) for _ in range(2)
        ])
        self.assertEqual(confirmed, [self.now + timedelta(days=90)] * 2)
        end = await db.apply_premium_plan_payment(self.user_id, 1, **{
            **payment, "charge_id": "charge-2", "stars": 115,
        })
        self.assertEqual(end, self.now + timedelta(days=120))

    async def test_invoice_uses_server_price_and_binds_the_buyer(self):
        create = AsyncMock(return_value="https://t.me/$test")
        with patch.object(api.bot, "create_invoice_link", create):
            unauthorized = await self.http.post("/api/buy_premium", headers={"Authorization": "TWA invalid"})
            self.assertEqual(unauthorized.status_code, 401)
            invalid = await self.http.post("/api/buy_premium", json={"months": 2})
            self.assertEqual(invalid.status_code, 400)
            create.assert_not_awaited()
            for months, plan in db.PREMIUM_PLANS.items():
                invoice = await self.http.post("/api/buy_premium", json={"months": months, "stars": 1})
                self.assertEqual(invoice.json(), {"link": "https://t.me/$test"})
                kwargs = create.await_args.kwargs
                self.assertEqual(kwargs["payload"], db.premium_invoice_payload(months, 502))
                self.assertEqual(kwargs["currency"], "XTR")
                self.assertEqual([price.amount for price in kwargs["prices"]], [plan["stars"]])
                self.assertNotIn("subscription_period", kwargs)
        self.assertFalse((await db.get_user(502))["is_premium"])

    async def test_checkout_and_receipt_validate_the_invoice(self):
        await self.set_expiry(self.now + timedelta(days=7))
        invoice = {
            "invoice_payload": db.premium_invoice_payload(6, 502),
            "currency": "XTR", "total_amount": 573,
        }
        for payer, changes in [(502, {}), (503, {}), (502, {"currency": "USD"}), (502, {"total_amount": 1}),
                               (502, {"invoice_payload": "premium_30_days"})]:
            details = {**invoice, **changes}
            buyer = SimpleNamespace(id=payer)
            query = SimpleNamespace(from_user=buyer, answer=AsyncMock(), **details)
            await bot.process_pre_checkout_query(query)
            valid = payer == 502 and not changes
            self.assertEqual(query.answer.await_args.kwargs["ok"], valid)
            if not valid and changes.get("invoice_payload") != "premium_30_days":
                message = SimpleNamespace(from_user=buyer, answer=AsyncMock(), date=self.now,
                                          successful_payment=SimpleNamespace(telegram_payment_charge_id="wrong", **details))
                await bot.process_successful_payment(message)
                message.answer.assert_not_awaited()
        self.assertEqual(db.parse_premium_expiry((await db.get_user(502))["premium_expires_at"]),
                         self.now + timedelta(days=7))

        message = SimpleNamespace(from_user=SimpleNamespace(id=502, username=None), answer=AsyncMock(), date=self.now,
                                  successful_payment=SimpleNamespace(telegram_payment_charge_id="paid-once", **invoice))
        await bot.process_successful_payment(message)
        await bot.process_successful_payment(message)
        user = await db.get_user(502)
        self.assertEqual(db.parse_premium_expiry(user["premium_expires_at"]), self.now + timedelta(days=187))
