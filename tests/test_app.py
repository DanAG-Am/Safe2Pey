import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
import app


class Safe2PeyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"SAFE2PEY_DB": str(Path(self.temp.name) / "data.db"),
                                           "MODE": "demo"}, clear=False)
        self.env.start()
        self.store = app.Store()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    @staticmethod
    def shopify_headers(raw, event_id="event-1", topic="orders/create"):
        key = b"shopify-test-secret"
        signature = base64.b64encode(hmac.new(key, raw, hashlib.sha256).digest()).decode()
        return {
            "X-Shopify-Hmac-Sha256": signature,
            "X-Shopify-Shop-Domain": "demo-store.myshopify.com",
            "X-Shopify-Webhook-Id": event_id,
            "X-Shopify-Topic": topic,
        }

    def test_demo_order_and_simulated_payment_are_idempotent(self):
        status, order, _ = app.handle("POST", "/api/demo/orders")
        self.assertEqual(status, 201)
        self.assertEqual(order["status"], "pending")
        self.assertEqual(order["qr_string"], "DEMO-SIN-PAGO-REAL")
        first = app.simulate_payment(order["id"], self.store)
        second = app.simulate_payment(order["id"], self.store)
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        result = app.demo_dashboard(self.store)
        self.assertEqual(result["metrics"]["paid"], 1)

    def test_lambda_serves_the_dashboard_and_assets_without_json_encoding(self):
        for path, content_type, prefix in (
            ("/safe2pey", "text/html", "<!doctype html>"),
            ("/safe2pey/app.js", "text/javascript", "const root"),
            ("/safe2pey/style.css", "text/css", ":root"),
        ):
            with self.subTest(path=path):
                result = app.lambda_handler({"rawPath": path, "requestContext": {"http": {"method": "GET"}}}, None)
                self.assertEqual(result["statusCode"], 200)
                self.assertTrue(result["headers"]["content-type"].startswith(content_type))
                self.assertTrue(result["body"].startswith(prefix))

    def test_shopify_webhook_validates_hmac_and_deduplicates_order(self):
        shop = "demo-store.myshopify.com"
        self.store.put(app.shop_pk(shop), "META", {
            "gateway_name": "Safe2Pey CoDi", "deadline_hours": 24, "installed": True,
        })
        payload = {
            "id": 417, "admin_graphql_api_id": "gid://shopify/Order/417", "name": "#1042",
            "financial_status": "pending", "currency": "MXN", "total_price": "499.50",
            "payment_gateway_names": ["Safe2Pey CoDi"],
        }
        raw = json.dumps(payload).encode()
        headers = self.shopify_headers(raw)
        with patch.object(app, "config", return_value={"shopify_client_secret": "shopify-test-secret"}):
            first = app.handle_shopify_webhook(raw, headers, self.store)
            duplicate = app.handle_shopify_webhook(raw, headers, self.store)
        self.assertEqual(first["status"], "pending")
        self.assertEqual(first["amount"], 49950)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(len([row for row in self.store.list(app.shop_pk(shop)) if row.get("id")]), 1)
        with patch.object(app, "config", return_value={"shopify_client_secret": "wrong-secret"}):
            with self.assertRaises(app.APIError) as error:
                app.handle_shopify_webhook(raw, headers, self.store)
        self.assertEqual(error.exception.status, 401)

    def test_unrelated_or_non_mxn_order_does_not_create_charge(self):
        shop = "demo-store.myshopify.com"
        self.store.put(app.shop_pk(shop), "META", {"gateway_name": "Safe2Pey CoDi", "deadline_hours": 24})
        payload = {"id": 1, "financial_status": "pending", "currency": "USD", "total_price": "10",
                   "payment_gateway_names": ["Safe2Pey CoDi"]}
        result = app.handle_order_create(shop, payload, self.store)
        self.assertTrue(result["ignored"])
        self.assertEqual(self.store.list(app.shop_pk(shop)), [{"gateway_name": "Safe2Pey CoDi", "deadline_hours": 24}])

    def test_real_charge_uses_pey_codi_qr_contract(self):
        shop = "demo-store.myshopify.com"
        self.store.put(app.shop_pk(shop), "META", {"gateway_name": "Safe2Pey CoDi", "deadline_hours": 24})
        payload = {"id": 417, "admin_graphql_api_id": "gid://shopify/Order/417", "name": "#1042",
                   "financial_status": "pending", "currency": "MXN", "total_price": "499.50",
                   "payment_gateway_names": ["Safe2Pey CoDi"]}
        with patch.dict(os.environ, {"MODE": "pey"}), \
             patch.object(app, "config", return_value={"pey_api_key": "test-key"}), \
             patch.object(app, "http_json", return_value={"id": "qr-417", "qrString": "codi-payload",
                                                           "qrImage": "base64-image"}) as request:
            order = app.handle_order_create(shop, payload, self.store)
        url, body, headers = request.call_args.args
        self.assertEqual(url, "https://api.pey.mx/codi/qr")
        self.assertEqual(headers["Authorization"], "Bearer test-key")
        self.assertEqual(body["amount"], 499.5)
        self.assertTrue(body["generateImage"])
        self.assertEqual(body["expiration"], 600)
        self.assertLessEqual(len(body["concept"]), 40)
        self.assertEqual(body["metadata"], {"shop": shop, "orderId": "417"})
        self.assertEqual(order["qr_id"], "qr-417")

    def test_signed_pey_webhook_checks_qr_and_amount_and_marks_paid_once(self):
        shop = "demo-store.myshopify.com"
        order = {"id": "9001", "admin_gid": "gid://shopify/Order/9001", "name": "#9001",
                 "amount": 1100, "currency": "MXN", "status": "pending", "qr_id": "qr-9001",
                 "transactions": []}
        self.store.put(app.shop_pk(shop), app.order_sk("9001"), order)
        secret_bytes = b"pey-test-secret"
        secret = "whsec_" + base64.b64encode(secret_bytes).decode()
        payload = {"type": "codi.qr.payment_received", "amount": 11,
                   "codiQrId": "qr-9001", "transactionId": "tx-1", "datePaid": int(time.time()),
                   "metadata": {"externalMetadata": {"shop": shop, "orderId": "9001"}}}
        raw = json.dumps(payload).encode()
        timestamp, webhook_id = str(int(time.time())), "msg-1"
        signature = base64.b64encode(hmac.new(secret_bytes, webhook_id.encode() + b"." + timestamp.encode() + b"." + raw,
                                               hashlib.sha256).digest()).decode()
        headers = {"Webhook-Id": webhook_id, "Webhook-Timestamp": timestamp,
                   "Webhook-Signature": "v1," + signature}
        with patch.object(app, "config", return_value={"pey_webhook_secret": secret}), \
             patch.object(app, "mark_shopify_paid") as mark_paid:
            first = app.handle_pey_payment(raw, headers, self.store)
            second = app.handle_pey_payment(raw, headers, self.store)
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(mark_paid.call_count, 1)
        saved = self.store.get(app.shop_pk(shop), app.order_sk("9001"))
        self.assertEqual(saved["status"], "paid")
        self.assertEqual(saved["transactions"], ["tx-1"])
        bad_payload = dict(payload, amount=12)
        bad_raw = json.dumps(bad_payload).encode()
        bad_signature = base64.b64encode(hmac.new(
            secret_bytes, webhook_id.encode() + b"." + timestamp.encode() + b"." + bad_raw, hashlib.sha256
        ).digest()).decode()
        with patch.object(app, "config", return_value={"pey_webhook_secret": secret}):
            with self.assertRaises(app.APIError):
                app.handle_pey_payment(bad_raw, dict(headers, **{"Webhook-Signature": "v1," + bad_signature}), self.store)

    def test_shop_domain_and_session_validation(self):
        with self.assertRaises(app.APIError):
            app.checked_shop("trusted.myshopify.com.attacker.test")
        cookie = app.new_session("demo-store.myshopify.com", "secret")
        headers = {"cookie": "safe2pey_session=" + cookie}
        self.assertEqual(app.session_shop(headers, "secret"), "demo-store.myshopify.com")
        with self.assertRaises(app.APIError):
            app.session_shop(headers, "different-secret")

    def test_oauth_and_app_proxy_signatures_reject_tampering(self):
        oauth = {"shop": "demo-store.myshopify.com", "timestamp": str(int(time.time())),
                 "state": "opaque-state", "code": "temporary-code"}
        message = "&".join(f"{key}={oauth[key]}" for key in sorted(oauth))
        oauth["hmac"] = hmac.new(b"app-secret", message.encode(), hashlib.sha256).hexdigest()
        app.verify_shopify_query(oauth, "app-secret")
        proxy = {"shop": "demo-store.myshopify.com", "timestamp": str(int(time.time())),
                 "path_prefix": "/apps/safe2pey", "order_id": "gid://shopify/Order/42"}
        message = "".join(f"{key}={proxy[key]}" for key in sorted(proxy))
        proxy["signature"] = hmac.new(b"app-secret", message.encode(), hashlib.sha256).hexdigest()
        app.verify_proxy(proxy, "app-secret")
        proxy["order_id"] = "gid://shopify/Order/43"
        with self.assertRaises(app.APIError):
            app.verify_proxy(proxy, "app-secret")

    def test_settings_validate_deadline_and_gateway(self):
        shop = "demo-store.myshopify.com"
        self.store.put(app.shop_pk(shop), "META", {"gateway_name": "Safe2Pey CoDi", "deadline_hours": 24})
        updated = app.update_settings(shop, {"gateway_name": "Pago CoDi", "deadline_hours": 12}, self.store)
        self.assertEqual(updated, {"gateway_name": "Pago CoDi", "deadline_hours": 12})
        with self.assertRaises(app.APIError):
            app.update_settings(shop, {"gateway_name": "Pago CoDi", "deadline_hours": 0}, self.store)

    def test_generate_ai_reminder_calls_bedrock_and_returns_text(self):
        order = {"id": "5001", "name": "#5001", "amount": 34900, "currency": "MXN", "status": "expired"}
        # In demo mode, generate_ai_reminder returns None without calling Bedrock.
        with patch.dict(os.environ, {"MODE": "demo", "AI_ENABLED": "1"}):
            self.assertIsNone(app.generate_ai_reminder(order))
        # In pey mode without AI_ENABLED, also returns None.
        with patch.dict(os.environ, {"MODE": "pey", "AI_ENABLED": ""}):
            self.assertIsNone(app.generate_ai_reminder(order))
        # In pey mode with AI_ENABLED, calls Bedrock and returns the generated text.
        bedrock_response = {
            "results": [{"outputText": "Tu pedido #5001 por $349.00 MXN no ha sido pagado. Escanea el QR antes de que venza el plazo."}]
        }
        mock_body = type("Body", (), {"read": lambda self: json.dumps(bedrock_response).encode()})()
        mock_client = type("Client", (), {"invoke_model": lambda self, **kw: {"body": mock_body}})()
        import sys
        import types
        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.client = lambda service: mock_client
        with patch.dict(os.environ, {"MODE": "pey", "AI_ENABLED": "1"}), \
             patch.dict(sys.modules, {"boto3": fake_boto3}):
            result = app.generate_ai_reminder(order)
        self.assertIsNotNone(result)
        self.assertIn("#5001", result)

    def test_expire_orders_stores_ai_reminder_on_expired_order(self):
        shop = "demo-store.myshopify.com"
        past = (app.now() - dt.timedelta(hours=1)).isoformat()
        order = {"id": "6001", "admin_gid": "gid://shopify/Order/6001", "name": "#6001",
                 "amount": 15000, "currency": "MXN", "status": "pending",
                 "deadline": past, "created_at": past, "attempts": 1}
        self.store.put(app.shop_pk(shop), app.order_sk("6001"), order)
        with patch.dict(os.environ, {"MODE": "pey", "AI_ENABLED": "1"}), \
             patch.object(app, "generate_ai_reminder", return_value="Paga tu pedido antes de que venza.") as mock_ai:
            app.expire_orders(self.store)
        saved = self.store.get(app.shop_pk(shop), app.order_sk("6001"))
        self.assertEqual(saved["status"], "expired")
        self.assertEqual(saved["ai_reminder"], "Paga tu pedido antes de que venza.")
        mock_ai.assert_called_once()


if __name__ == "__main__":
    unittest.main()
