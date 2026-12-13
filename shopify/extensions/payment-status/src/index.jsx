import '@shopify/ui-extensions/preact';
import { render } from 'preact';
import { useEffect, useState } from 'preact/hooks';

export default function extension() {
  render(<PaymentStatus />, document.body);
}

function PaymentStatus() {
  const [payment, setPayment] = useState(null);
  const [notReady, setNotReady] = useState(false);
  const orderId = shopify.orderConfirmation.value?.order?.id;
  const shop = shopify.settings.current.value?.shop_domain?.trim();
  const validShop = /^[a-zA-Z0-9][a-zA-Z0-9-]*\.myshopify\.com$/.test(shop || '');

  useEffect(() => {
    if (!orderId || !validShop) return;
    let active = true;
    const url = new URL(`https://${shop}/apps/safe2pey/payment`);
    url.searchParams.set('order_id', orderId);
    fetch(url.toString())
      .then(response => {
        if (!response.ok) throw new Error('not ready');
        return response.json();
      })
      .then(value => { if (active) setPayment(value); })
      .catch(() => { if (active) setNotReady(true); });
    return () => { active = false; };
  }, [orderId, shop]);

  if (!orderId || !validShop) {
    return <s-banner heading="Pago CoDi" tone="info">La tienda debe configurar su dominio myshopify.com en los ajustes de esta extensión.</s-banner>;
  }
  if (payment?.status === 'paid') {
    return <s-banner heading="Pago confirmado" tone="success">Pey confirmó tu pago CoDi y notificó a la tienda.</s-banner>;
  }
  if (payment?.qr_image || payment?.qr_string) {
    return <s-section heading={`Paga el pedido ${payment.name} con CoDi`}>
      <s-stack direction="block" gap="base">
        <s-text>Monto: {(payment.amount / 100).toFixed(2)} {payment.currency}. Escanea el QR desde tu aplicación bancaria.</s-text>
        {payment.qr_image ? <s-image src={`data:image/png;base64,${payment.qr_image}`} alt="QR CoDi de Pey" /> : <s-text>{payment.qr_string}</s-text>}
        <s-text>Al recibir la confirmación de Pey, la tienda actualizará el estado del pedido.</s-text>
      </s-stack>
    </s-section>;
  }
  return <s-banner heading="Pago CoDi pendiente" tone={notReady ? 'warning' : 'info'}>
    {notReady ? 'El QR aún no está disponible. Actualiza esta página en unos segundos o contacta a la tienda.' : 'Estamos preparando tu QR CoDi. Actualiza esta página en unos segundos.'}
  </s-banner>;
}
