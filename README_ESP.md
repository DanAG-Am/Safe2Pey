# Safe2Pey

Prototipo de aplicación para comerciantes de Shopify que desean que sus clientes realicen pagos mediante CoDi antes de procesar el pedido. Safe2Pey detecta los pedidos realizados a través de un **método de pago manual** configurado, genera un código QR de CoDi mediante Pey y marca el pedido en Shopify como pagado solo después de recibir un *webhook* firmado por Pey que confirme tanto el código QR como el importe esperado.

> Este es un prototipo desarrollado para un *hackathon*; no constituye un producto financiero ni una pasarela de pagos de Shopify Payments. El modo de demostración no establece conexión con Shopify ni con Pey, y no realiza ningún movimiento de dinero.

## Funcionalidades

- Instalación mediante el flujo de código de autorización OAuth de Shopify, con validación de estado (*state*) y HMAC.
- Suscripción a los *webhooks* de Shopify: `orders/create`, `orders/cancelled` y `app/uninstalled`.
- Verificación precisa del método de pago, validación de la moneda (MXN) y el importe, y gestión de *webhooks* de Shopify mediante identificadores idempotentes.
- Generación de códigos QR de CoDi a través de Pey (`POST /codi/qr`), incluyendo metadatos externos del pedido.
- Validación de firmas y marcas de tiempo (*timestamps*) en los *webhooks* de Pey para las notificaciones de pago.
- Panel de control (*dashboard*) que muestra el código QR, el estado, métricas para el comerciante y el plazo límite; incluye una opción para reenviar el código QR manualmente.
- Extensión de interfaz de usuario (UI) en la página de agradecimiento (*Thank you page*) que recupera el ID del pedido y solicita el código QR correspondiente a través de un *proxy* de la aplicación en Shopify.
- Infraestructura basada en AWS CDK que incluye: funciones Lambda (Python 3.12), API Gateway (HTTP API), DynamoDB, EventBridge y Secrets Manager.

El código QR de CoDi tiene una validez de 10 minutos; el plazo límite para realizar el pago es configurable entre 1 y 72 horas (por defecto, 24 horas). El sistema marca los pedidos vencidos como **"Vencido"** en el panel de control. No se cancelan automáticamente los pedidos en Shopify ni se envían recordatorios a los clientes; el comerciante debe gestionar los vencimientos y ponerse en contacto con el cliente. Este prototipo no gestiona reembolsos, transferencias de fondos a beneficiarios, ni almacena datos de contacto o direcciones de los clientes.

## Tipografía en el panel de control

El panel de control utiliza la tipografía predeterminada del sistema operativo, empleando una fuente monoespaciada para las referencias de los pedidos y los importes; no se descargan ni incluyen fuentes externas.

## Ejecutar una demostración sin credenciales

Requisitos: Python 3.10 o superior y un navegador web moderno. ```bash
cd /path/to/Safe2Pay
MODE=demo python3 api/local.py
```

Abre [http://localhost:8000/safe2pey](http://localhost:8000/safe2pey), selecciona **Probar demo**, crea un pedido simulado y, a continuación, elige **Simular pago**. El sistema utiliza una base de datos SQLite local ubicada en `.safe2pey.db`. El contenido de los códigos QR de demostración no permite realizar pagos reales. El servidor local se vincula a `127.0.0.1`.

Ejecuta las pruebas:

```bash
python3 -m unittest discover -s tests -v
```

## Despliegue de la infraestructura en AWS

Esta infraestructura es independiente del proyecto TandaPey. El uso de recursos puede generar cargos en AWS; la base de datos DynamoDB se conserva incluso tras eliminar la infraestructura.

1. Instala Node.js/npm y configura tus credenciales y región de AWS.
2. Desde el directorio `infra/`, instala las dependencias y genera la configuración (síntesis):

```bash
npm ci
npm run synth
```

3. Si es necesario, realiza el *bootstrap* de CDK (una vez por cuenta/región) y, a continuación, despliega el modo de demostración:

```bash
npx cdk bootstrap
npm run deploy
```

La salida `AppUrl` corresponde al panel de control de la demostración y a la raíz de la API. El modo de demostración es seguro para los jueces, ya que no utiliza códigos QR ni pagos reales.

4. Crea dos secretos en formato JSON en AWS Secrets Manager, dentro de la misma región de la infraestructura:
- Credenciales de la aplicación Shopify: `{"shopify_client_id":"...","shopify_client_secret":"..."}`
- Una clave de API de Pey y un secreto de webhook específicos: `{"api_key":"...","webhook_secret":"whsec_..."}`

Utiliza credenciales y claves independientes para esta aplicación. Actualmente, Pey solo permite una URL de webhook por clave de API; compartir la clave de TandaPey podría sobrescribir su destino de webhook. Nunca incluyas valores secretos en el repositorio ni como argumentos en la línea de comandos. 5. Implementa la integración real utilizando los ARN completos de los secretos (los ARN son identificadores, no los valores secretos en sí):

```bash
npx cdk deploy -c mode=pey \
-c shopifySecretArn=arn:aws:secretsmanager:REGION:ACCOUNT:secret:SHOPIFY_SECRET \
-c peySecretArn=arn:aws:secretsmanager:REGION:ACCOUNT:secret:PEY_SECRET
```

Anota los valores de `AppUrl`, `ShopifyWebhookUrl`, `PeyWebhookUrl` y `ShopifyCallbackUrl`.

## Conectar una tienda de desarrollo de Shopify

Shopify restringe las integraciones de proveedores de pago de terceros. Por ello, Safe2Pey utiliza un **método de pago manual** convencional y no pretende añadir una nueva pasarela a Shopify Payments.

1. Crea una aplicación de Shopify en el panel de desarrollo (Dev Dashboard) e introduce el ID de cliente (*client ID*) y el secreto de cliente (*client secret*) de la aplicación en el secreto de AWS Secrets Manager mencionado anteriormente.
2. Edita el archivo `shopify/shopify.app.toml`: configura `client_id` y `application_url` con el valor de `AppUrl` obtenido del CDK. En la URL de redirección de OAuth, sustituye `REPLACE_WITH_CDK_APP_URL` por esa misma URL HTTPS seguida de `/auth/callback`. Asimismo, en la URI de suscripción a *webhooks* de Shopify, sustituye dicho marcador por la misma URL seguida de `/webhooks/shopify`.
3. Instala las dependencias del espacio de trabajo de Shopify, vincula el proyecto a la aplicación y, a continuación, despliega la configuración y la extensión de la aplicación:

```bash
cd shopify
npm ci
npm run link
npm run deploy
```

Asegúrate de que la versión de la aplicación cuente con los permisos indicados en el archivo TOML: `read_orders`, `write_orders` y `write_app_proxy`. La suscripción a *webhooks* específica de la aplicación se despliega a partir del archivo TOML.
4. Instala la aplicación en una tienda de desarrollo. En el panel de control de Safe2Pey, utiliza el dominio `*.myshopify.com` de la tienda y autoriza la conexión mediante OAuth de Shopify.
5. En Shopify, añade un **método de pago manual**...
