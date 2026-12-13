"""Safe2Pey: signed Shopify/Pey webhooks, CoDi payments and merchant panel."""
import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

BEDROCK_MODEL = "amazon.titan-text-lite-v1"

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)
ROOT = Path(__file__).resolve().parents[1]
SHOP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*\.myshopify\.com$")
API_VERSION = "2026-10"
SESSION_SECONDS = 8 * 60 * 60


class APIError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class Store:
    def __init__(self):
        self.table_name = os.environ.get("TABLE_NAME")
        if self.table_name:
            import boto3
            self.table = boto3.resource("dynamodb").Table(self.table_name)
        else:
            self.db_path = os.environ.get("SAFE2PEY_DB", str(ROOT / ".safe2pey.db"))
            with closing(sqlite3.connect(self.db_path)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS items (pk TEXT, sk TEXT, data TEXT, PRIMARY KEY(pk, sk))")

    def get(self, pk, sk):
        if self.table_name:
            row = self.table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")
            return json.loads(row["data"]) if row else None
        with closing(sqlite3.connect(self.db_path)) as db, db:
            row = db.execute("SELECT data FROM items WHERE pk=? AND sk=?", (pk, sk)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, pk, sk, data, only_if_absent=False):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if self.table_name:
            item = {"pk": pk, "sk": sk, "data": body}
            if isinstance(data.get("expires"), int):
                item["expires"] = data["expires"]
            options = {"Item": item}
            if only_if_absent:
                options["ConditionExpression"] = "attribute_not_exists(pk)"
            try:
                self.table.put_item(**options)
                return True
            except Exception as exc:
                from botocore.exceptions import ClientError
                if isinstance(exc, ClientError) and exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    return False
                raise
        with closing(sqlite3.connect(self.db_path)) as db, db:
            if only_if_absent:
                try:
                    db.execute("INSERT INTO items VALUES (?, ?, ?)", (pk, sk, body))
                    return True
                except sqlite3.IntegrityError:
                    return False
            db.execute("INSERT INTO items VALUES (?, ?, ?) ON CONFLICT(pk,sk) DO UPDATE SET data=excluded.data",
                       (pk, sk, body))
            return True

    def delete(self, pk, sk):
        if self.table_name:
            self.table.delete_item(Key={"pk": pk, "sk": sk})
        else:
            with closing(sqlite3.connect(self.db_path)) as db, db:
                db.execute("DELETE FROM items WHERE pk=? AND sk=?", (pk, sk))

    def list(self, pk):
        if self.table_name:
            from boto3.dynamodb.conditions import Key
            page = self.table.query(KeyConditionExpression=Key("pk").eq(pk))
            items = page.get("Items", [])
            while page.get("LastEvaluatedKey"):
                page = self.table.query(KeyConditionExpression=Key("pk").eq(pk),
                                        ExclusiveStartKey=page["LastEvaluatedKey"])
                items.extend(page.get("Items", []))
            return [json.loads(row["data"]) for row in items]
        with closing(sqlite3.connect(self.db_path)) as db, db:
            rows = db.execute("SELECT data FROM items WHERE pk=?", (pk,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def all_orders(self):
        if self.table_name:
            page = self.table.scan(ProjectionExpression="pk, sk, #d", ExpressionAttributeNames={"#d": "data"})
            items = page.get("Items", [])
            while page.get("LastEvaluatedKey"):
                page = self.table.scan(ProjectionExpression="pk, sk, #d",
                                       ExpressionAttributeNames={"#d": "data"},
                                       ExclusiveStartKey=page["LastEvaluatedKey"])
                items.extend(page.get("Items", []))
            return [(row["pk"], row["sk"], json.loads(row["data"])) for row in items
                    if row["sk"].startswith("ORDER#")]
        with closing(sqlite3.connect(self.db_path)) as db, db:
            rows = db.execute("SELECT pk,sk,data FROM items WHERE sk LIKE 'ORDER#%'").fetchall()
        return [(r[0], r[1], json.loads(r[2])) for r in rows]


def now():
    return dt.datetime.now(dt.timezone.utc)


def as_money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0 or amount > Decimal("10000000") or amount != amount.quantize(Decimal(".01")):
            raise InvalidOperation
        return int(amount * 100)
    except (InvalidOperation, ValueError, TypeError):
        raise APIError(400, "El total debe ser mayor a cero y tener hasta dos decimales.")


def checked_shop(value):
    if not isinstance(value, str) or not SHOP_RE.fullmatch(value):
        raise APIError(400, "Usa un dominio de tienda terminado en .myshopify.com.")
    return value.lower()


def config():
    result = {}
    arn = os.environ.get("SHOPIFY_SECRET_ARN")
    if arn:
        import boto3
        result.update(json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"]))
    else:
        result.update({"shopify_client_id": os.environ.get("SHOPIFY_CLIENT_ID", ""),
                       "shopify_client_secret": os.environ.get("SHOPIFY_CLIENT_SECRET", "")})
    pey_arn = os.environ.get("PEY_SECRET_ARN")
    if pey_arn:
        import boto3
        pey = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=pey_arn)["SecretString"])
        result.setdefault("pey_api_key", pey.get("api_key", ""))
        result.setdefault("pey_webhook_secret", pey.get("webhook_secret", ""))
    else:
        result.setdefault("pey_api_key", os.environ.get("PEY_API_KEY", ""))
        result.setdefault("pey_webhook_secret", os.environ.get("PEY_WEBHOOK_SECRET", ""))
    return result


def shop_pk(shop):
    return "SHOP#" + shop


def order_sk(order_id):
    return "ORDER#" + str(order_id)


def http_json(url, payload=None, headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        LOG.exception("External API request failed")
        raise APIError(502, "No se pudo completar la solicitud con Shopify o Pey.") from exc


def verify_shopify_webhook(raw, signature, secret):
    if not signature or not secret:
        raise APIError(401, "Falta la firma de Shopify.")
    expected = base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()
    if not hmac.compare_digest(signature, expected):
        raise APIError(401, "La firma de Shopify no es válida.")


def verify_shopify_query(params, secret):
    signature = params.get("hmac", "")
    if not signature or not secret:
        raise APIError(401, "Falta la firma OAuth de Shopify.")
    values = {}
    for key, value in params.items():
        if key not in ("hmac", "signature"):
            values.setdefault(key, []).append(str(value))
    message = "&".join(f"{key}={','.join(values[key])}" for key in sorted(values))
    expected = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise APIError(401, "La firma OAuth de Shopify no es válida.")
    try:
        if abs(int(time.time()) - int(params.get("timestamp", ""))) > 600:
            raise ValueError
    except (TypeError, ValueError):
        raise APIError(401, "La autorización OAuth expiró.")


def verify_proxy(params, secret):
    signature = params.get("signature", "")
    if not signature or not secret:
        raise APIError(401, "Falta la firma del proxy de Shopify.")
    values = {}
    for key, value in params.items():
        if key != "signature":
            values.setdefault(key, []).append(str(value))
    message = "".join(f"{key}={','.join(values[key])}" for key in sorted(values))
    expected = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise APIError(401, "La firma del proxy de Shopify no es válida.")
    try:
        if abs(int(time.time()) - int(params.get("timestamp", ""))) > 600:
            raise ValueError
    except (TypeError, ValueError):
        raise APIError(401, "La solicitud del proxy de Shopify expiró.")


def new_session(shop, secret):
    payload = base64.urlsafe_b64encode(f"{shop}|{int(time.time()) + SESSION_SECONDS}".encode()).decode().rstrip("=")
    return payload + "." + hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def session_shop(headers, secret):
    cookies = dict(part.strip().split("=", 1) for part in headers.get("cookie", "").split(";") if "=" in part)
    try:
        payload, signature = cookies["safe2pey_session"].rsplit(".", 1)
        expected = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        shop, expires = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode().rsplit("|", 1)
        checked_shop(shop)
        if int(expires) < int(time.time()):
            raise ValueError
        return shop
    except (KeyError, ValueError, UnicodeDecodeError, APIError):
        raise APIError(401, "Tu sesión terminó. Vuelve a conectar tu tienda.")


def save_tokens(shop, tokens, store):
    previous = store.get(shop_pk(shop), "META") or {}
    if os.environ.get("TABLE_NAME"):
        import boto3
        client = boto3.client("secretsmanager")
        encoded = json.dumps(tokens, separators=(",", ":"))
        if previous.get("token_secret_arn"):
            client.put_secret_value(SecretId=previous["token_secret_arn"], SecretString=encoded)
            arn = previous["token_secret_arn"]
        else:
            arn = client.create_secret(Name=f"safe2pey/shop/{shop}", SecretString=encoded)["ARN"]
        updated = {
            "shop": shop, "installed": True, "token_secret_arn": arn,
            "gateway_name": previous.get("gateway_name", "Safe2Pey CoDi"),
            "deadline_hours": previous.get("deadline_hours", 24),
        }
    else:
        updated = {
            "shop": shop, "installed": True, "tokens": tokens,
            "gateway_name": previous.get("gateway_name", "Safe2Pey CoDi"),
            "deadline_hours": previous.get("deadline_hours", 24),
        }
    store.put(shop_pk(shop), "META", updated)
    return updated


def tokens_for(shop, store):
    data = store.get(shop_pk(shop), "META")
    if not data or data.get("uninstalled"):
        raise APIError(404, "La tienda no está conectada a Safe2Pey.")
    if data.get("tokens"):
        return data, data["tokens"]
    arn = data.get("token_secret_arn")
    if not arn:
        raise APIError(503, "No encontramos el token Shopify.")
    import boto3
    tokens = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"])
    return data, tokens


def shopify_graphql(shop, store, query, variables=None):
    credentials = config()
    data, tokens = tokens_for(shop, store)
    if tokens.get("access_expires_at", 0) <= int(time.time()) + 60:
        if tokens.get("refresh_expires_at", 0) <= int(time.time()):
            raise APIError(401, "La autorización Shopify expiró; reinstala la app.")
        refreshed = http_json(f"https://{shop}/admin/oauth/access_token", {
            "client_id": credentials["shopify_client_id"],
            "client_secret": credentials["shopify_client_secret"],
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
        }, {"Content-Type": "application/json"})
        issued = int(time.time())
        tokens = {
            "access_token": refreshed["access_token"], "refresh_token": refreshed["refresh_token"],
            "access_expires_at": issued + int(refreshed["expires_in"]),
            "refresh_expires_at": issued + int(refreshed["refresh_token_expires_in"]),
            "scope": refreshed.get("scope", tokens.get("scope", "")),
        }
        save_tokens(shop, tokens, store)
    response = http_json(f"https://{shop}/admin/api/{API_VERSION}/graphql.json",
                         {"query": query, "variables": variables or {}},
                         {"Content-Type": "application/json", "X-Shopify-Access-Token": tokens["access_token"]})
    if response.get("errors"):
        LOG.error("Shopify GraphQL errors: %s", response["errors"])
        raise APIError(502, "Shopify rechazó la operación solicitada.")
    return response.get("data", {})


def install_start(query, store):
    shop = checked_shop(query.get("shop"))
    credentials = config()
    if not credentials.get("shopify_client_id") or not credentials.get("shopify_client_secret"):
        raise APIError(503, "Configura primero las credenciales de la app Shopify.")
    state = secrets.token_urlsafe(32)
    store.put("OAUTH#" + state, "STATE", {"shop": shop, "expires": int(time.time()) + 600})
    base = os.environ.get("BASE_URL", "").rstrip("/")
    if not base:
        raise APIError(503, "Falta configurar la URL pública del API.")
    params = urllib.parse.urlencode({
        "client_id": credentials["shopify_client_id"],
        "scope": "read_orders,write_orders,write_app_proxy",
        "redirect_uri": base + "/auth/callback",
        "state": state,
    })
    return f"https://{shop}/admin/oauth/authorize?{params}"


def oauth_callback(query, store):
    credentials = config()
    shop = checked_shop(query.get("shop"))
    verify_shopify_query(query, credentials.get("shopify_client_secret", ""))
    state = query.get("state", "")
    saved = store.get("OAUTH#" + state, "STATE")
    if not saved or saved.get("shop") != shop or saved.get("expires", 0) < int(time.time()):
        raise APIError(401, "La sesión de autorización Shopify expiró o no coincide.")
    store.delete("OAUTH#" + state, "STATE")
    token = http_json(f"https://{shop}/admin/oauth/access_token", {
        "client_id": credentials["shopify_client_id"],
        "client_secret": credentials["shopify_client_secret"],
        "code": query.get("code", ""), "expiring": 1,
    }, {"Content-Type": "application/json"})
    required = ("access_token", "refresh_token", "expires_in", "refresh_token_expires_in")
    if not all(name in token for name in required):
        raise APIError(502, "Shopify no devolvió credenciales renovables.")
    scopes = set((token.get("scope") or "").split(","))
    expected_scopes = {"read_orders", "write_orders", "write_app_proxy"}
    if not expected_scopes.issubset(scopes):
        raise APIError(403, "Shopify no concedió todos los permisos requeridos.")
    issued = int(time.time())
    save_tokens(shop, {
        "access_token": token["access_token"], "refresh_token": token["refresh_token"],
        "access_expires_at": issued + int(token["expires_in"]),
        "refresh_expires_at": issued + int(token["refresh_token_expires_in"]),
        "scope": ",".join(sorted(scopes)),
    }, store)
    return shop


def create_qr(shop, order):
    if os.environ.get("MODE", "demo") == "demo":
        return {"id": "demo-" + secrets.token_hex(8), "qrString": "DEMO-SIN-PAGO-REAL"}
    credentials = config()
    if not credentials.get("pey_api_key"):
        raise APIError(503, "Configura una API key de Pey para cobrar.")
    return http_json("https://api.pey.mx/codi/qr", {
        "amount": order["amount"] / 100,
        "concept": f"Pedido {order['name']} - Safe2Pey"[:40],
        "expiration": 600,
        "generateImage": True,
        "metadata": {"shop": shop, "orderId": order["id"]},
    }, {"Authorization": f"Bearer {credentials['pey_api_key']}", "Content-Type": "application/json"})


def gateway_matches(payload, gateway):
    names = payload.get("payment_gateway_names") or payload.get("paymentGatewayNames") or []
    return isinstance(names, list) and gateway.casefold() in {str(n).strip().casefold() for n in names}


def handle_order_create(shop, payload, store):
    meta = store.get(shop_pk(shop), "META")
    if not meta or meta.get("uninstalled"):
        raise APIError(404, "La tienda ya no está conectada.")
    raw_id = payload.get("admin_graphql_api_id") or payload.get("id")
    if not raw_id:
        raise APIError(400, "Shopify envió un pedido sin identificador.")
    order_id = str(raw_id).rsplit("/", 1)[-1]
    key, sk = shop_pk(shop), order_sk(order_id)
    existing = store.get(key, sk)
    if existing and existing["status"] in ("pending", "paid", "cancelled", "expired", "error", "creating"):
        return existing
    if not gateway_matches(payload, meta.get("gateway_name", "Safe2Pey CoDi")):
        return {"ignored": True}
    if payload.get("financial_status") not in ("pending", "authorized"):
        return {"ignored": True}
    currency = payload.get("currency") or payload.get("presentment_currency")
    if currency != "MXN":
        return {"ignored": True, "reason": "CoDi sólo admite pedidos MXN"}
    cents = as_money(payload.get("current_total_price") or payload.get("total_price"))
    created = now()
    order = {
        "id": order_id, "admin_gid": payload.get("admin_graphql_api_id") or f"gid://shopify/Order/{order_id}",
        "name": str(payload.get("name") or f"#{order_id}"), "amount": cents, "currency": currency,
        "status": "creating", "attempts": int(existing.get("attempts", 0)) if existing else 0,
        "created_at": created.isoformat(),
        "deadline": (created + dt.timedelta(hours=int(meta.get("deadline_hours", 24)))).isoformat(),
    }
    store.put(key, sk, order)
    try:
        qr = create_qr(shop, order)
        if not isinstance(qr, dict) or not isinstance(qr.get("id"), str) or not qr["id"]:
            raise APIError(502, "Pey no devolvió el identificador del QR.")
    except Exception:
        order["status"] = "error"
        store.put(key, sk, order)
        raise
    order.update({
        "status": "pending", "qr_id": qr["id"], "qr_image": qr.get("qrImage"),
        "qr_string": qr.get("qrString"), "attempts": order["attempts"] + 1,
        "qr_expires_at": (created + dt.timedelta(minutes=10)).isoformat(),
    })
    store.put(key, sk, order)
    return order


def verify_pey(raw, headers, secret):
    lowered = {str(k).lower(): v for k, v in headers.items()}
    webhook_id = lowered.get("webhook-id", "")
    timestamp = lowered.get("webhook-timestamp", "")
    signatures = lowered.get("webhook-signature", "")
    if not secret.startswith("whsec_"):
        raise APIError(503, "Configura el secreto del webhook de Pey.")
    try:
        if not webhook_id or abs(time.time() - int(timestamp)) > 300:
            raise ValueError
        key = base64.b64decode(secret[6:], validate=True)
        message = webhook_id.encode() + b"." + timestamp.encode() + b"." + raw
        expected = base64.b64encode(hmac.new(key, message, hashlib.sha256).digest()).decode()
        if not any(hmac.compare_digest(sig[3:], expected) for sig in signatures.split() if sig.startswith("v1,")):
            raise ValueError
    except (TypeError, ValueError):
        raise APIError(401, "La firma del webhook de Pey no es válida.")


def mark_shopify_paid(shop, order, store):
    mutation = """mutation orderMarkAsPaid($input: OrderMarkAsPaidInput!) {
      orderMarkAsPaid(input: $input) { order { id } userErrors { field message } }
    }"""
    current = shopify_graphql(shop, store, "query orderPaymentState($id: ID!) { order(id: $id) { displayFinancialStatus } }",
                              {"id": order["admin_gid"]})
    payment_state = (current.get("order") or {}).get("displayFinancialStatus")
    if payment_state != "PAID":
        result = shopify_graphql(shop, store, mutation, {"input": {"id": order["admin_gid"]}})
        errors = result.get("orderMarkAsPaid", {}).get("userErrors", [])
        if errors:
            LOG.error("Shopify orderMarkAsPaid failure: %s", errors)
            raise APIError(502, "Pey confirmó el pago, pero Shopify no pudo actualizar el pedido.")
    tags = """mutation tagsAdd($id: ID!, $tags: [String!]!) {
      tagsAdd(id: $id, tags: $tags) { userErrors { field message } }
    }"""
    tag_errors = shopify_graphql(shop, store, tags, {
        "id": order["admin_gid"], "tags": ["confirmado-codi"],
    }).get("tagsAdd", {}).get("userErrors", [])
    if tag_errors:
        LOG.error("Shopify tag operation failed: %s", tag_errors)
        raise APIError(502, "El pedido se pagó, pero faltó agregar la etiqueta en Shopify.")


def handle_pey_payment(raw, headers, store):
    credentials = config()
    verify_pey(raw, headers, credentials.get("pey_webhook_secret", ""))
    try:
        event = json.loads(raw)
        if event.get("type") != "codi.qr.payment_received":
            return {"ignored": True}
        external = event["metadata"]["externalMetadata"]
        shop = checked_shop(external["shop"])
        order_id = str(external["orderId"]).rsplit("/", 1)[-1]
        transaction_id, qr_id = event["transactionId"], event["codiQrId"]
        cents = as_money(event["amount"])
        paid_at = dt.datetime.fromtimestamp(event["datePaid"], dt.timezone.utc).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError):
        raise APIError(400, "El webhook de Pey está incompleto o es inválido.")
    order = store.get(shop_pk(shop), order_sk(order_id))
    if not order or qr_id not in [order.get("qr_id"), *order.get("previous_qr_ids", [])]:
        raise APIError(409, "El QR de Pey no coincide con un pedido.")
    if order["amount"] != cents:
        raise APIError(409, "El monto del pago no coincide con el pedido.")
    duplicate = transaction_id in order.get("transactions", [])
    if not duplicate:
        order.setdefault("transactions", []).append(transaction_id)
        order.update({"status": "payment_received", "paid_at": paid_at})
        store.put(shop_pk(shop), order_sk(order_id), order)
    if order["status"] != "paid":
        mark_shopify_paid(shop, order, store)
        order.update({"status": "paid", "paid_at": paid_at})
        store.put(shop_pk(shop), order_sk(order_id), order)
    return {"paid": True, "duplicate": duplicate}


def handle_shopify_webhook(raw, headers, store):
    headers = {str(k).lower(): v for k, v in headers.items()}
    credentials = config()
    verify_shopify_webhook(raw, headers.get("x-shopify-hmac-sha256"), credentials.get("shopify_client_secret", ""))
    shop = checked_shop(headers.get("x-shopify-shop-domain"))
    event_id = headers.get("x-shopify-webhook-id")
    if not event_id:
        raise APIError(400, "Falta el identificador del evento Shopify.")
    event_pk, event_sk = "EVENT#" + shop, "SHOPIFY#" + event_id
    if not store.put(event_pk, event_sk, {"expires": int(time.time()) + 86400}, only_if_absent=True):
        return {"duplicate": True}
    try:
        payload = json.loads(raw)
        topic = headers.get("x-shopify-topic", "").lower()
        if topic == "orders/create":
            result = handle_order_create(shop, payload, store)
        elif topic == "orders/cancelled":
            order_id = str(payload.get("id", "")).rsplit("/", 1)[-1]
            order = store.get(shop_pk(shop), order_sk(order_id))
            if order and order["status"] != "paid":
                order["status"] = "cancelled"
                store.put(shop_pk(shop), order_sk(order_id), order)
            result = {"cancelled": bool(order)}
        elif topic == "app/uninstalled":
            meta = store.get(shop_pk(shop), "META") or {"shop": shop}
            arn = meta.pop("token_secret_arn", None)
            meta.pop("tokens", None)
            meta["uninstalled"] = True
            store.put(shop_pk(shop), "META", meta)
            if arn and os.environ.get("TABLE_NAME"):
                import boto3
                boto3.client("secretsmanager").delete_secret(SecretId=arn, ForceDeleteWithoutRecovery=True)
            result = {"uninstalled": True}
        else:
            result = {"ignored": True}
        store.put(event_pk, event_sk, {"expires": int(time.time()) + 86400, "done": True})
        return result
    except Exception:
        store.delete(event_pk, event_sk)
        raise


def dashboard(shop, store):
    meta = store.get(shop_pk(shop), "META")
    if not meta or meta.get("uninstalled"):
        raise APIError(404, "La tienda no está conectada.")
    orders = [r for r in store.list(shop_pk(shop)) if r.get("id") and r.get("status")]
    orders.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    return {"shop": shop, "gateway_name": meta.get("gateway_name", "Safe2Pey CoDi"),
            "deadline_hours": meta.get("deadline_hours", 24), "orders": orders[:100],
            "metrics": {"orders": len(orders), "paid": sum(r["status"] == "paid" for r in orders),
                        "pending": sum(r["status"] in ("pending", "payment_received", "error", "creating") for r in orders)}}


def update_settings(shop, body, store):
    meta = store.get(shop_pk(shop), "META")
    if not meta or meta.get("uninstalled"):
        raise APIError(404, "La tienda no está conectada.")
    gateway, hours = body.get("gateway_name"), body.get("deadline_hours")
    if not isinstance(gateway, str) or not gateway.strip() or len(gateway.strip()) > 60:
        raise APIError(400, "Indica el nombre exacto del método de pago manual de Shopify.")
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= 72:
        raise APIError(400, "El plazo debe estar entre 1 y 72 horas.")
    meta.update({"gateway_name": gateway.strip(), "deadline_hours": hours})
    store.put(shop_pk(shop), "META", meta)
    return {"gateway_name": gateway.strip(), "deadline_hours": hours}


def retry_qr(shop, order_id, store):
    order = store.get(shop_pk(shop), order_sk(order_id))
    if not order:
        raise APIError(404, "No encontramos el pedido.")
    if order["status"] in ("paid", "cancelled"):
        raise APIError(409, "No se puede crear otro cobro para este pedido.")
    if order.get("attempts", 0) >= 2:
        raise APIError(409, "Ya hubo un QR inicial y un reenvío. Concilia el pedido en Pey.")
    if order.get("qr_id"):
        order.setdefault("previous_qr_ids", []).append(order["qr_id"])
    meta = store.get(shop_pk(shop), "META") or {}
    created = now()
    qr = create_qr(shop, order)
    if not isinstance(qr, dict) or not qr.get("id"):
        raise APIError(502, "Pey no devolvió un identificador de QR.")
    order.update({"status": "pending", "qr_id": qr["id"], "qr_image": qr.get("qrImage"),
                  "qr_string": qr.get("qrString"), "attempts": order.get("attempts", 0) + 1,
                  "qr_expires_at": (created + dt.timedelta(minutes=10)).isoformat(),
                  "deadline": (created + dt.timedelta(hours=int(meta.get("deadline_hours", 24)))).isoformat()})
    store.put(shop_pk(shop), order_sk(order_id), order)
    return order


def generate_ai_reminder(order):
    """Generate a personalized payment reminder using Amazon Bedrock Titan Text Lite.

    Returns a plain-text message in Spanish the merchant can send to the customer,
    or None when Bedrock is unavailable (demo mode, missing permissions, etc.).
    The model is invoked only once per order expiry; the result is stored on the
    order record so subsequent reads are free.
    """
    if os.environ.get("MODE", "demo") == "demo":
        return None
    if not os.environ.get("AI_ENABLED"):
        return None
    try:
        import boto3
        client = boto3.client("bedrock-runtime")
        amount_fmt = f"${order['amount'] / 100:,.2f} MXN"
        prompt = (
            "Eres el asistente de Safe2Pey, una app de pagos CoDi para tiendas Shopify en México. "
            f"El pedido {order['name']} por {amount_fmt} no fue pagado antes de que venciera el plazo. "
            "Escribe un recordatorio breve (máximo 3 oraciones) en español, amable y directo, "
            "dirigido al cliente. Menciona el número de pedido y el monto. "
            "No incluyas saludos genéricos ni firmas. Solo el texto del mensaje."
        )
        body = json.dumps({
            "inputText": prompt,
            "textGenerationConfig": {
                "maxTokenCount": 120,
                "temperature": 0.4,
                "topP": 0.9,
            },
        })
        response = client.invoke_model(
            modelId=BEDROCK_MODEL,
            contentType="application/json",
            accept="application/json",
            body=body,
        )
        result = json.loads(response["body"].read())
        text = (result.get("results") or [{}])[0].get("outputText", "").strip()
        return text if text else None
    except Exception:
        LOG.warning("Bedrock reminder generation failed for order %s", order.get("name"), exc_info=True)
        return None


def expire_orders(store):
    for pk, sk, order in store.all_orders():
        if order.get("status") != "pending":
            continue
        try:
            deadline = dt.datetime.fromisoformat(order["deadline"])
        except (KeyError, ValueError, TypeError):
            LOG.warning("Invalid Safe2Pey order deadline in %s", sk)
            continue
        if deadline <= now():
            reminder = generate_ai_reminder(order)
            order.update({"status": "expired", "expired_at": now().isoformat()})
            if reminder:
                order["ai_reminder"] = reminder
            store.put(pk, sk, order)


def json_response(status, body, headers=None):
    values = {"content-type": "application/json; charset=utf-8", "cache-control": "no-store"}
    values.update(headers or {})
    return {"statusCode": status, "headers": values, "body": json.dumps(body, ensure_ascii=False)}


def demo_dashboard(store):
    shop = "demo.myshopify.com"
    if not store.get(shop_pk(shop), "META"):
        store.put(shop_pk(shop), "META", {"shop": shop, "installed": True,
                                         "gateway_name": "Safe2Pey CoDi", "deadline_hours": 24})
    return dashboard(shop, store)


def create_demo_order(store):
    if os.environ.get("MODE", "demo") != "demo":
        raise APIError(404, "La demostración está desactivada.")
    order_id = "demo-" + secrets.token_hex(5)
    created = now()
    order = {"id": order_id, "admin_gid": "gid://shopify/Order/" + order_id,
             "name": "#DEMO-" + order_id[-4:].upper(), "amount": 12990, "currency": "MXN",
             "status": "pending", "qr_id": "demo-" + secrets.token_hex(8),
             "qr_string": "DEMO-SIN-PAGO-REAL", "attempts": 1,
             "created_at": created.isoformat(), "qr_expires_at": (created + dt.timedelta(minutes=10)).isoformat(),
             "deadline": (created + dt.timedelta(hours=24)).isoformat()}
    store.put(shop_pk("demo.myshopify.com"), order_sk(order_id), order)
    return order


def simulate_payment(order_id, store):
    if os.environ.get("MODE", "demo") != "demo":
        raise APIError(404, "La demostración está desactivada.")
    order = store.get(shop_pk("demo.myshopify.com"), order_sk(order_id))
    if not order:
        raise APIError(404, "No encontramos el pedido demo.")
    if order["status"] == "paid":
        return {"paid": True, "duplicate": True}
    if order["status"] != "pending":
        raise APIError(409, "El pedido demo no está pendiente.")
    order.update({"status": "paid", "paid_at": now().isoformat(), "simulated": True})
    store.put(shop_pk("demo.myshopify.com"), order_sk(order_id), order)
    return {"paid": True, "duplicate": False}


def handle(method, path, raw=b"", headers=None, query=None):
    store, headers, query = Store(), {str(k).lower(): v for k, v in (headers or {}).items()}, query or {}
    try:
        if method == "GET" and path in ("/", "/safe2pey"):
            return 200, (ROOT / "web" / "index.html").read_text(), {"content-type": "text/html; charset=utf-8"}
        if method == "GET" and path in ("/app.js", "/style.css"):
            asset = ROOT / "web" / path.lstrip("/")
            mime = "text/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8"
            return 200, asset.read_text(), {"content-type": mime}
        if method == "GET" and path == "/install":
            return 302, "", {"location": install_start(query, store)}
        if method == "GET" and path == "/auth/callback":
            shop = oauth_callback(query, store)
            cookie = new_session(shop, config()["shopify_client_secret"])
            return 302, "", {"location": "/safe2pey?connected=1", "set-cookie":
                              f"safe2pey_session={cookie}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age={SESSION_SECONDS}"}
        if method == "GET" and path == "/api/config":
            settings = config()
            return 200, {"mode": os.environ.get("MODE", "demo"),
                         "install_available": bool(settings.get("shopify_client_id") and settings.get("shopify_client_secret"))}, {}
        if method == "POST" and path == "/webhooks/shopify":
            return 200, handle_shopify_webhook(raw, headers, store), {}
        if method == "POST" and path == "/webhooks/pey":
            return 200, handle_pey_payment(raw, headers, store), {}
        if method == "GET" and path == "/proxy/payment":
            verify_proxy(query, config().get("shopify_client_secret", ""))
            shop = checked_shop(query.get("shop"))
            order_id = str(query.get("order_id", "")).rsplit("/", 1)[-1]
            order = store.get(shop_pk(shop), order_sk(order_id))
            if not order:
                raise APIError(404, "El QR todavía se está preparando.")
            return 200, {key: order.get(key) for key in
                         ("name", "status", "currency", "amount", "qr_id", "qr_image", "qr_string", "qr_expires_at")}, {}
        if path.startswith("/api/demo/"):
            if method == "GET" and path == "/api/demo/dashboard":
                return 200, demo_dashboard(store), {}
            if method == "POST" and path == "/api/demo/orders":
                return 201, create_demo_order(store), {}
            match = re.fullmatch(r"/api/demo/orders/([A-Za-z0-9_-]+)/pay", path)
            if method == "POST" and match:
                return 200, simulate_payment(match.group(1), store), {}
        if path.startswith("/api/"):
            shop = session_shop(headers, config().get("shopify_client_secret", ""))
            if method == "GET" and path == "/api/dashboard":
                return 200, dashboard(shop, store), {}
            if method == "POST" and path == "/api/settings":
                body = json.loads(raw) if raw else {}
                if not isinstance(body, dict):
                    raise APIError(400, "El cuerpo debe ser un objeto JSON.")
                return 200, update_settings(shop, body, store), {}
            match = re.fullmatch(r"/api/orders/([A-Za-z0-9_-]+)/retry", path)
            if method == "POST" and match:
                return 200, retry_qr(shop, match.group(1), store), {}
            match_reminder = re.fullmatch(r"/api/orders/([A-Za-z0-9_-]+)/reminder", path)
            if method == "GET" and match_reminder:
                order = store.get(shop_pk(shop), order_sk(match_reminder.group(1)))
                if not order:
                    raise APIError(404, "No encontramos el pedido.")
                reminder = order.get("ai_reminder")
                if not reminder and order.get("status") in ("expired", "error"):
                    reminder = generate_ai_reminder(order)
                    if reminder:
                        order["ai_reminder"] = reminder
                        store.put(shop_pk(shop), order_sk(match_reminder.group(1)), order)
                return 200, {"reminder": reminder, "generated": bool(reminder)}, {}
        raise APIError(404, "Ruta no encontrada.")
    except APIError as exc:
        return exc.status, {"error": exc.message}, {}
    except (ValueError, UnicodeDecodeError):
        return 400, {"error": "La solicitud no contiene JSON válido."}, {}
    except Exception:
        LOG.exception("Safe2Pey request failed")
        return 500, {"error": "Error interno. Consulta los registros de la aplicación."}, {}


def lambda_handler(event, context):
    if event.get("source") == "aws.events":
        expire_orders(Store())
        return {"ok": True}
    request = event.get("requestContext", {}).get("http", {})
    method = request.get("method", "GET").upper()
    path = event.get("rawPath", "/")
    prefix = "/safe2pey"
    if path == prefix:
        path = "/"
    elif path.startswith(prefix + "/"):
        path = path[len(prefix):]
    body = event.get("body") or ""
    raw = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode()
    status, data, headers = handle(method, path, raw, event.get("headers"), event.get("queryStringParameters"))
    if status in (301, 302):
        return {"statusCode": status, "headers": headers, "body": data}
    if headers.get("content-type", "").startswith("text/"):
        return {"statusCode": status, "headers": headers, "body": data}
    return json_response(status, data, headers)
