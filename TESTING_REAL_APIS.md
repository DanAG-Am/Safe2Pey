# Guía de pruebas con APIs reales — Safe2Pey

Todo lo descrito aquí es gratuito. Los únicos costos reales son los pagos CoDi de prueba que tú mismo envíes (monto mínimo que defina tu banco, típicamente $1 MXN), y el costo de AWS que para un hackatón queda en centavos de dólar o cero con el free tier.

---

## Prerequisitos

| Herramienta | Versión mínima | Verificar |
|---|---|---|
| Python | 3.10+ | `python3 --version` |
| Node.js | 18+ | `node --version` |
| AWS CLI | 2.x | `aws --version` |
| Shopify CLI | 3.x | `npm i -g @shopify/cli` |
| ngrok | cualquiera | `ngrok --version` |

```bash
# instalar ngrok (gratis, sin cuenta requerida para pruebas cortas)
brew install ngrok/ngrok/ngrok
# o descarga el binario desde https://ngrok.com/download
```

---

## Fase 1 — Cuenta y API key de Pey

> Pey no tiene sandbox. Los pagos de prueba son pagos reales de CoDi por montos pequeños. Registra la cuenta, genera una API key dedicada para Safe2Pey y configura el webhook antes de hacer cualquier pedido real.

### 1.1 Crear cuenta en Pey

1. Ve a [https://pey.mx](https://pey.mx) y crea una cuenta gratuita.
2. Vincula una cuenta bancaria CLABE. Pey deposita ahí lo que cobres.
3. Verifica la identidad si el flujo lo pide (generalmente selfie + INE).

### 1.2 Generar API key dedicada

1. En el panel de Pey entra a **Desarrollador → API Keys**.
2. Crea una clave nueva y nómbrala `safe2pey-hackathon`. **No reutilices la misma key de otro proyecto**: Pey solo permite una URL de webhook por API key; cambiarla sobreescribiría el webhook del proyecto anterior.
3. Copia el valor de la key. Solo se muestra una vez.

### 1.3 Obtener el secreto del webhook

1. En la misma pantalla de la API key, entra a su configuración (ícono de engrane).
2. Encontrarás el secreto de webhook en formato `whsec_XXXXX`. Copialo.
3. La URL del webhook la configuras en la Fase 3 (necesitas la URL de AWS o ngrok primero).

---

## Fase 2 — App de Shopify y tienda de desarrollo

> Shopify Partners y las development stores son gratuitos.

### 2.1 Crear cuenta de Shopify Partners

1. Ve a [https://partners.shopify.com](https://partners.shopify.com) y crea una cuenta gratuita.

### 2.2 Crear una development store

1. En el panel de Partners, ve a **Stores → Add store → Create development store**.
2. Tipo: **Developer preview** (no "Transferable"). Nombre: `safe2pey-dev` o similar.
3. La tienda queda en `safe2pey-dev.myshopify.com` (o el slug que elijas).

### 2.3 Crear la app en Shopify

1. En Partners, ve a **Apps → Create app → Create app manually**.
2. Nombre: `Safe2Pey`. Anota el **Client ID** y el **Client secret**.
3. En **App setup → URLs**:
   - **App URL**: deja un placeholder por ahora (`https://example.com`), lo actualizas en la Fase 3.
   - **Allowed redirection URLs**: agrega `https://PLACEHOLDER/auth/callback` — también lo actualizas luego.
4. Guarda.

### 2.4 Configurar el método de pago manual en la tienda

1. En la development store, ve a **Settings → Payments**.
2. Baja hasta **Manual payment methods → Create custom payment method**.
3. Nombre exacto: `Safe2Pey CoDi`. Este nombre debe coincidir letra a letra con lo que configures en el panel de Safe2Pey.
4. Instrucciones al cliente: "Recibirás un código QR por correo. Paga desde tu app bancaria antes de 24 h para confirmar tu pedido."

---

## Fase 3 — Despliegue en AWS (free tier)

### 3.1 Preparar credenciales AWS

```bash
aws configure
# Region: us-east-1 (o la que prefieras)
# Output: json
```

La cuenta AWS free tier incluye:
- Lambda: 1 M de invocaciones/mes gratis.
- API Gateway HTTP API: 1 M de llamadas/mes gratis (12 meses).
- DynamoDB on-demand: 25 GB + 200 M de solicitudes/mes gratis permanente.
- Secrets Manager: **no está en el free tier**; cuesta ~$0.40 USD por secreto/mes. Para un hackatón son 3 secretos ≈ $1.20 USD/mes.
- Amazon Bedrock Titan Text Lite: **$0.0003/1K tokens de entrada, $0.0004/1K de salida**. Un recordatorio típico (prompt ~200 tokens, respuesta ~80 tokens) cuesta **$0.0001 USD** (~$0.002 MXN). Para un hackatón esto es costo cero en la práctica.

### 3.2 Habilitar Titan Text Lite en Bedrock

Bedrock requiere habilitar explícitamente cada modelo antes de usarlo:

1. Ve a la consola de AWS → **Amazon Bedrock → Model access**.
2. Haz clic en **Manage model access**.
3. Busca **Amazon Titan Text Lite** y actívalo.
4. Guarda. El acceso se activa en segundos y no tiene costo hasta que invoques el modelo.

### 3.2 Crear los secretos en Secrets Manager

```bash
# Secreto de Shopify
aws secretsmanager create-secret \
  --name safe2pey/shopify \
  --secret-string '{"shopify_client_id":"TU_CLIENT_ID","shopify_client_secret":"TU_CLIENT_SECRET"}'

# Secreto de Pey (webhook_secret es el whsec_ de la Fase 1.3)
aws secretsmanager create-secret \
  --name safe2pey/pey \
  --secret-string '{"api_key":"TU_PEY_API_KEY","webhook_secret":"whsec_TU_SECRETO"}'
```

Anota los ARN que devuelven ambos comandos. Los necesitas en el siguiente paso.

### 3.3 Desplegar el stack CDK

```bash
cd infra
npm ci

# Bootstrap (solo la primera vez por cuenta/región)
npx cdk bootstrap

# Deploy con integración real
npx cdk deploy -c mode=pey \
  -c shopifySecretArn=arn:aws:secretsmanager:REGION:ACCOUNT:secret:safe2pey/shopify-XXXXXX \
  -c peySecretArn=arn:aws:secretsmanager:REGION:ACCOUNT:secret:safe2pey/pey-XXXXXX
```

Al terminar, el output muestra cuatro URLs. Anótalas todas:

```
AppUrl              = https://XXXX.execute-api.us-east-1.amazonaws.com
ShopifyWebhookUrl   = https://XXXX.../webhooks/shopify
PeyWebhookUrl       = https://XXXX.../webhooks/pey
ShopifyCallbackUrl  = https://XXXX.../auth/callback
```

### 3.4 Actualizar URLs en Shopify

1. En la app de Shopify Partners, actualiza:
   - **App URL** → `AppUrl`
   - **Allowed redirection URLs** → `ShopifyCallbackUrl`
2. Edita `shopify/shopify.app.toml`: reemplaza los tres `REPLACE_WITH_CDK_APP_URL` con el valor de `AppUrl`.

---

## Fase 4 — Registrar el webhook de Pey

1. En el panel de Pey, entra a la API key `safe2pey-hackathon` → configuración (engrane).
2. Pega la `PeyWebhookUrl` como URL del webhook.
3. Guarda. Pey empezará a enviar `codi.qr.payment_received` a esa URL.

Para verificar que el endpoint responde antes de hacer un pago real:

```bash
curl -X POST https://XXXX.../webhooks/pey \
  -H "Content-Type: application/json" \
  -d '{"type":"ping"}' -i
# Espera 400 (firma inválida) — significa que el endpoint está vivo y validando
```

---

## Fase 5 — Instalar la app en la tienda y desplegar la extensión

```bash
cd shopify
npm ci

# Vincula el workspace al app ID del panel de Partners
npm run link
# Shopify CLI pregunta cuál app; selecciona Safe2Pey

# Despliega la configuración (webhooks, proxy) y la extensión Thank you
npm run deploy
```

Después del deploy, en la development store:

1. Ve al panel de Safe2Pey: `AppUrl/safe2pey`.
2. Pega el dominio de tu tienda (`safe2pey-dev.myshopify.com`) en el campo y autoriza vía OAuth.
3. Verifica que el panel muestre **"Tienda conectada"** y la configuración de gateway.
4. En **Settings**, confirma que el nombre del gateway dice exactamente `Safe2Pey CoDi` (mismo que el método manual de Shopify).

Activar el bloque en el checkout:
1. En la development store, ve a **Online Store → Customize → Thank you** (o busca "Order status" según el tema).
2. Agrega el bloque **"Pago CoDi de Safe2Pey"**.
3. En la configuración del bloque, escribe el `shop_domain` = `safe2pey-dev.myshopify.com`.
4. Guarda.

---

## Fase 6 — Flujo completo de prueba

### Prueba A — Pago exitoso

1. En la development store, agrega cualquier producto al carrito.
2. En checkout, selecciona el método de pago **Safe2Pey CoDi** y completa el pedido.
3. En la página de confirmación (Thank you), debería aparecer el QR de CoDi en unos segundos. Si dice "preparando el QR", espera 5 s y recarga; el webhook `orders/create` puede llegar con ligero retraso.
4. Abre tu app bancaria, escanea el QR y paga el monto exacto.
5. En el panel de Safe2Pey (`AppUrl/safe2pey`), el pedido debe pasar de **Pendiente** a **Pagado** en segundos.
6. En Shopify Admin, el pedido debe mostrar estado financiero **Paid** y la etiqueta `confirmado-codi`.

### Prueba B — Vencimiento sin pago

1. Haz un pedido nuevo con el método Safe2Pey CoDi.
2. Entra al panel de Safe2Pey y cambia el plazo a 1 hora en Settings.
3. No pagues el QR. Espera a que EventBridge ejecute el scheduler (cada 15 min); el pedido pasará a **Vencido** en el panel.
4. El pedido en Shopify queda sin modificar (Safe2Pey no lo cancela automáticamente); el comerciante decide si cancela manualmente.

### Prueba C — Idempotencia de webhooks

Desde el panel de Pey, entra a **Desarrollador → Webhook Logs**, localiza la entrega del pago de la Prueba A y usa el botón de reenvío (retry). El pedido debe seguir en estado **Pagado** sin duplicar la transacción. El log de Lambda mostrará `"duplicate": true`.

### Verificar logs en tiempo real

```bash
# Sustituye NOMBRE_DE_LA_FUNCION con el nombre que muestra el CDK output
aws logs tail /aws/lambda/Safe2Pey-Safe2PeyHandler --follow
```

---

## Alternativa local con ngrok (sin AWS, costo cero total)

Si prefieres no usar AWS todavía, puedes recibir webhooks reales en tu máquina:

```bash
# Terminal 1 — levanta el servidor local en modo real (no demo)
export MODE=pey
export SHOPIFY_CLIENT_ID=TU_CLIENT_ID
export SHOPIFY_CLIENT_SECRET=TU_CLIENT_SECRET
export PEY_API_KEY=TU_PEY_API_KEY
export PEY_WEBHOOK_SECRET=whsec_TU_SECRETO
export BASE_URL=https://TU_SUBDOMINIO.ngrok-free.app
python3 api/local.py

# Terminal 2 — expone el puerto al exterior
ngrok http 8000
```

ngrok imprime una URL pública como `https://abc123.ngrok-free.app`. Úsala como `AppUrl` en todos los pasos de las fases 3 y 4 (Shopify app URLs, Pey webhook URL). **Esta URL cambia cada vez que reinicias ngrok** salvo que uses un dominio estático de ngrok (también gratis con cuenta registrada).

Con la cuenta gratuita de ngrok puedes fijar un dominio estático:
```bash
ngrok config add-authtoken TU_TOKEN  # copia el token desde ngrok.com
ngrok http --domain=tu-subdominio.ngrok-free.app 8000
```

---

## Resumen de costos

| Servicio | Costo en pruebas |
|---|---|
| Shopify Partners + dev store | Gratis |
| Cuenta Pey | Gratis |
| Pagos CoDi de prueba | El monto que envíes (mín. ~$1 MXN) |
| AWS Lambda + API Gateway + DynamoDB | Gratis (free tier) |
| AWS Secrets Manager | ~$0.40 USD/secreto/mes (~$1.20 total) |
| Amazon Bedrock Titan Text Lite | ~$0.0001 USD por recordatorio (costo cero en práctica) |
| ngrok (alternativa a AWS) | Gratis |

Para evitar el costo de Secrets Manager, usa la alternativa ngrok con variables de entorno durante el desarrollo y solo despliega en AWS el día de la presentación.

---

## Checklist antes de la demo

- [ ] `python3 -m unittest discover -s tests -v` pasa sin errores.
- [ ] Pedido de prueba genera QR visible en la página Thank you.
- [ ] Pago CoDi real marca el pedido como **Paid** en Shopify con etiqueta `confirmado-codi`.
- [ ] Webhook reenvíado desde el panel de Pey no duplica el estado.
- [ ] Pedido sin pago aparece como **Vencido** en el panel tras el scheduler.
- [ ] Pedido vencido muestra el recordatorio generado por Bedrock en el panel (o el botón para generarlo).
- [ ] `cdk deploy` completo desde cero en cuenta limpia (prueba la reproducibilidad).
- [ ] Ninguna credencial en el repositorio ni en los logs de CloudWatch.
