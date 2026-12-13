# Safe2Pey

App prototype for Shopify merchants who want customers to pay CoDi before fulfillment. Safe2Pey listens for orders using a configured **manual payment method**, creates a CoDi QR with Pey, and marks the Shopify order paid only after a signed Pey webhook confirms the expected QR and amount.

> This is a hackathon prototype, not a financial product or a Shopify Payments gateway. The demo mode does not contact Shopify or Pey and never moves money.

## What works

- Shopify OAuth authorization-code installation with state and HMAC validation.
- Shopify `orders/create`, `orders/cancelled`, and `app/uninstalled` webhook subscriptions.
- Exact payment-method matching, MXN and amount validation, and idempotent Shopify webhook IDs.
- Pey CoDi QR creation (`POST /codi/qr`) with external order metadata.
- Standard Webhooks signature/timestamp validation for Pey payment notifications.
- QR, status, merchant metrics, deadline, and one controlled manual QR re-send in the dashboard.
- Order-status **Thank you** UI extension reads the order ID and requests its signed QR through a Shopify app proxy.
- AWS CDK stack with Python 3.12 Lambda, API Gateway HTTP API, DynamoDB, EventBridge, and Secrets Manager.

The CoDi QR expires after 10 minutes; the order payment deadline is configurable from 1–72 hours (default 24). The scheduler marks overdue orders **Vencido** in the panel. It does not automatically cancel the Shopify order or send customer reminders; the merchant must handle expiry and contact the customer. The prototype does not issue refunds, settle funds to a beneficiary, or store customer contact/address data.

## Dashboard typography

The dashboard uses the system UI font stack and operating-system monospace for order references and amounts; it does not download or bundle external fonts.

## Run a no-credential demo

Requirements: Python 3.10+ and a modern browser.

```bash
cd /path/to/Safe2Pay
MODE=demo python3 api/local.py
```

Open [http://localhost:8000/safe2pey](http://localhost:8000/safe2pey), choose **Probar demo**, create a simulated order, then **Simular pago**. It uses a local SQLite database at `.safe2pey.db`. Demo QR contents are deliberately non-payable. The local server binds to `127.0.0.1`.

Run tests:

```bash
python3 -m unittest discover -s tests -v
```

## Deploy the AWS stack

The stack is independent of the TandaPey project. Resources may incur AWS charges; DynamoDB is retained on stack deletion.

1. Install Node.js/npm and configure AWS credentials and region.
2. From `infra/`, install dependencies and synthesize:

   ```bash
   npm ci
   npm run synth
   ```

3. Bootstrap CDK once per account/region if needed, then deploy demo mode:

   ```bash
   npx cdk bootstrap
   npm run deploy
   ```

   The `AppUrl` output is the demo dashboard and API root. Demo mode is safe for judges: there are no real QR codes or payments.

4. Create two AWS Secrets Manager JSON secrets, in the stack's region:
   - Shopify app credentials: `{"shopify_client_id":"...","shopify_client_secret":"..."}`
   - A dedicated Pey API key and webhook secret: `{"api_key":"...","webhook_secret":"whsec_..."}`

   Use separate credentials/keys for this app. Pey currently allows one webhook URL per API key; sharing TandaPey's key can overwrite its webhook destination. Never put secret values in the repository or command-line arguments.

5. Deploy the real integration with the full secret ARNs (ARNs are identifiers, not secret values):

   ```bash
   npx cdk deploy -c mode=pey \
     -c shopifySecretArn=arn:aws:secretsmanager:REGION:ACCOUNT:secret:SHOPIFY_SECRET \
     -c peySecretArn=arn:aws:secretsmanager:REGION:ACCOUNT:secret:PEY_SECRET
   ```

   Record `AppUrl`, `ShopifyWebhookUrl`, `PeyWebhookUrl`, and `ShopifyCallbackUrl`.

## Connect a Shopify development store

Shopify restricts third-party payment-provider integrations. Safe2Pey therefore uses an ordinary **manual payment method** and does not claim to add a new Shopify Payments gateway.

1. Create a Shopify app in the Dev Dashboard, and put the app's client ID and client secret in the Shopify Secrets Manager secret above.
2. Edit `shopify/shopify.app.toml`: set the `client_id`, `application_url` to the CDK `AppUrl`, replace `REPLACE_WITH_CDK_APP_URL` in the OAuth redirect URL with that same HTTPS URL plus `/auth/callback`, and replace it in the Shopify webhook subscription URI with that URL plus `/webhooks/shopify`.
3. Install the Shopify workspace dependencies, link it to the app, then deploy the app configuration and extension:

   ```bash
   cd shopify
   npm ci
   npm run link
   npm run deploy
   ```

   Ensure the app version has the permissions shown in the TOML: `read_orders`, `write_orders`, and `write_app_proxy`. The app-specific webhook subscription is deployed from the TOML.
4. Install the app on a development store. In the Safe2Pey dashboard, use the store's `*.myshopify.com` domain and authorize through Shopify OAuth.
5. In Shopify, add a **manual payment method** named exactly `Safe2Pey CoDi` (or set the exact title in Safe2Pey settings). Customers select it during checkout; orders stay pending and must not be fulfilled before confirmation.
6. Enable the **Pago CoDi de Safe2Pey** block on the Thank you page using the checkout editor. Set its `shop_domain` extension setting to that store's `*.myshopify.com` domain. This block polls the signed app-proxy endpoint for the order QR. The first page render may precede the `orders/create` webhook; refresh after a moment if it says the QR is being prepared.
7. Configure the dedicated Pey API key's webhook to the `PeyWebhookUrl` output. This integration expects the Standard Webhooks signing secret associated with that key.
8. Use a small, pre-authorized real payment only after confirming the Pey account, bank account and webhook configuration. Pey has no sandbox; test payments are real and may not be returned.

The Shopify app's credentials and offline token/refresh-token pairs are kept in Secrets Manager. Customer order records in DynamoDB contain only the order identifier/name, amount, currency, QR and payment states. The session cookie is HTTP-only, Secure, SameSite=Lax, and expires after eight hours.

## API contract and state flow

See [PEY_SHOPIFY_INTEGRATION.md](PEY_SHOPIFY_INTEGRATION.md) for the Pey/Shopify API endpoints, webhook signatures, and demo script.

```text
Shopify manual payment order
  -> signed orders/create webhook
  -> POST api.pey.mx/codi/qr
  -> Thank you extension -> signed Shopify app proxy -> customer QR
  -> signed Pey codi.qr.payment_received webhook
  -> verify QR + amount -> Shopify orderMarkAsPaid + confirmado-codi tag
```

The app proxy exposes only a signed read of the order's payment status/QR. The OAuth flow validates the callback HMAC, shop domain and one-time state. Failed Shopify/Pey operations return explicit errors; payment state is retained for merchant review rather than silently treated as success.

## Prototype limitations / launch checklist

- No full Shopify Payments app, card processing, COD cash collection, automated WhatsApp/email, automatic refund, accounting/SAT workflow, or beneficiary payout.
- The expiry scheduler marks orders expired in Safe2Pey only. Merchants decide whether to cancel an unpaid Shopify order.
- Test the Shopify extension on an actual development checkout and the end-to-end webhook flow with an authorized low-value payment before presenting it as live. The workspace cannot authenticate to a Shopify store, Pey account, or AWS account by itself.
- Before real customers: add access control/roles, abuse protection, operational monitoring, recovery/reconciliation, privacy review, and production-grade error recovery. Do not use for third-party funds.
