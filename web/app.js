const root = document.querySelector("#app");
const toast = document.querySelector("#toast");
const escapeHTML = value => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = cents => new Intl.NumberFormat("es-MX", { style: "currency", currency: "MXN" }).format(cents / 100);
const labels = { pending: "Pendiente", payment_received: "Confirmando en Shopify", paid: "Pagado", expired: "Vencido", cancelled: "Cancelado", error: "Revisar cobro", creating: "Creando QR" };
const dateLabel = value => {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Fecha no disponible" : new Intl.DateTimeFormat("es-MX", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }).format(date);
};

function message(text) {
  toast.textContent = text;
  toast.classList.add("show");
  clearTimeout(message.timer);
  message.timer = setTimeout(() => toast.classList.remove("show"), 4000);
}

async function api(path, body) {
  const response = await fetch(path, body === undefined ? { credentials: "same-origin" } : {
    method: "POST", credentials: "same-origin", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || "No se pudo completar la solicitud.");
  return value;
}

function home() {
  root.innerHTML = `<section class="hero"><div class="hero-copy"><div class="eyebrow">SHOPIFY + CoDi® · HECHO PARA MÉXICO</div>
    <h1>Confirma el pago.<br><em>Luego envía.</em></h1>
    <p>Safe2Pey convierte pedidos manuales pendientes en cobros CoDi verificables. El pedido solo se marca pagado cuando Pey confirma el monto y el QR.</p>
    <div class="hero-actions"><button class="button button-green" id="connect">Conectar tienda Shopify ↗</button><button class="button button-outline" id="demo">Probar demo</button></div></div>
    <div class="hero-art"><div class="art-spark">✳</div><div class="art-heading">UNA COMPRA · UN QR CoDi</div><div class="art-card"><small>PEDIDO PENDIENTE</small><strong>$1,299.00 MXN</strong><div class="art-status">Pago confirmado por Pey</div></div></div></section>
    <section class="features"><article class="feature"><div class="feature-icon">01</div><h3>Pedido de Shopify</h3><p>El cliente elige el método manual CoDi. El pedido queda pendiente y fuera de surtido.</p></article>
    <article class="feature"><div class="feature-icon">02</div><h3>QR de Pey</h3><p>Safe2Pey genera un QR CoDi para el monto y la moneda MXN del pedido.</p></article>
    <article class="feature"><div class="feature-icon">03</div><h3>Confirmación firmada</h3><p>Solo un webhook válido de Pey puede marcar el pedido como pagado.</p></article></section>
    <p class="footnote">La demostración simula eventos, no genera QR ni mueve dinero. Pey prueba directamente en producción: no hay sandbox.</p>`;
  document.querySelector("#connect").onclick = connectForm;
  document.querySelector("#demo").onclick = () => showDashboard(true);
}

function connectForm() {
  root.innerHTML = `<section class="connect"><div class="eyebrow">CONFIGURACIÓN SEGURA</div><h2>Conecta tu tienda</h2><p>Autoriza Safe2Pey con Shopify. No pegues ni envíes un token de Admin API.</p>
    <form id="connect-form"><div class="field"><label for="shop">Dominio de la tienda</label><input id="shop" name="shop" placeholder="mi-tienda.myshopify.com" required pattern="[A-Za-z0-9][A-Za-z0-9-]*\\.myshopify\\.com"></div>
    <button class="button button-green" type="submit">Continuar con Shopify ↗</button></form><p class="hint" id="install-hint"></p></section>`;
  document.querySelector("#connect-form").onsubmit = event => {
    event.preventDefault();
    const shop = new FormData(event.currentTarget).get("shop").trim().toLowerCase();
    location.href = `/safe2pey/install?shop=${encodeURIComponent(shop)}`;
  };
  api("/safe2pey/api/config").then(value => {
    if (!value.install_available) document.querySelector("#install-hint").textContent = "La conexión OAuth estará disponible cuando se configuren las credenciales de Shopify en AWS Secrets Manager.";
  }).catch(error => message(error.message));
}

function orderCard(order, demo, changedOrderId, expanded = false) {
  const status = order.status || "pending";
  const qr = order.qr_image || order.qr_string;
  const stateLabel = labels[status] || status;
  const paymentStep = qr ? "Cobro generado" : "Cobro en preparación";
  const paymentStepClass = qr ? "step-done" : "step-current";
  const finalStepClass = status === "paid" ? "step-done" : `step-current status-${escapeHTML(status)}`;
  const action = demo && status === "pending" ? `<button class="button button-accent small" data-pay="${escapeHTML(order.id)}">Simular pago</button>`
    : !demo && ["error", "expired"].includes(status) && order.attempts < 2 ? `<button class="button button-outline small" data-retry="${escapeHTML(order.id)}">Generar reenvío</button>`
      : !demo && ["pending", "payment_received"].includes(status) ? '<span class="action-note">No surtir hasta confirmar.</span>' : "";
  const changed = changedOrderId && String(order.id) === String(changedOrderId);
  const showAiSection = !demo && ["expired", "error"].includes(status);
  const aiBlock = showAiSection ? (order.ai_reminder
    ? `<div class="ai-reminder"><div class="ai-reminder-label"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a10 10 0 1 0 0 20A10 10 0 0 0 12 2Zm0 5v5l3 2"/><circle cx="12" cy="12" r="1"/></svg>Recordatorio sugerido por IA</div><p>${escapeHTML(order.ai_reminder)}</p></div>`
    : `<button class="ai-reminder-load" data-ai-reminder="${escapeHTML(order.id)}">✦ Generar recordatorio con IA</button>`)
    : "";
  return `<tbody class="movement${changed ? " state-changed" : ""}">
    <tr class="order-row">
      <th scope="row" data-label="Folio"><span class="folio">${escapeHTML(order.name)}</span><span class="order-meta">${dateLabel(order.created_at)} · ${escapeHTML(order.currency || "MXN")}</span></th>
      <td class="order-amount" data-label="Importe"><span class="cell-label">Importe</span><strong>${money(order.amount)}</strong></td>
      <td class="order-status" data-label="Estado"><span class="cell-label">Estado</span><span class="status-text status-${escapeHTML(status)}">${escapeHTML(stateLabel)}</span></td>
      <td class="order-actions" data-label="Acción">${action}</td>
    </tr>
    <tr class="order-detail"><td colspan="4"><details class="order-details"${expanded || changed ? " open" : ""}>
      <summary>${qr ? "Ver QR y seguimiento" : "Ver seguimiento"} <span class="details-state">${escapeHTML(stateLabel)}</span></summary>
      <div class="detail-grid"><ol class="timeline" aria-label="Avance del pedido">
        <li class="step-done">Pedido creado</li><li class="${paymentStepClass}">${paymentStep}</li><li class="${finalStepClass}">${escapeHTML(stateLabel)}</li>
      </ol>
      ${qr ? `<div class="qr">${order.qr_image ? `<img alt="QR CoDi" src="data:image/png;base64,${escapeHTML(order.qr_image)}">` : `<code>${escapeHTML(order.qr_string)}</code>`}<span class="hint">${demo ? "Muestra no pagable" : `QR Pey · ${escapeHTML(order.qr_id || "")}`}</span></div>` : ""}
      ${order.deadline ? `<span class="deadline">Vence ${escapeHTML(order.deadline.replace("T", " ").slice(0, 16))} UTC</span>` : ""}
      ${order.simulated ? '<p class="simulation-note">Pago simulado; no se notificó a Shopify ni se movió dinero.</p>' : ""}
      ${aiBlock}
      </div>
    </details></td></tr>
  </tbody>`;
}

const metricIcons = {
  orders: '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M7 3.75h7l4 4v12.5H7a2 2 0 0 1-2-2v-12.5a2 2 0 0 1 2-2Z"/><path d="M14 4v4h4M8.5 12h7M8.5 15.5h7"/></svg>',
  paid: '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><circle cx="12" cy="12" r="8.5"/><path d="m8.5 12.25 2.25 2.25 4.75-5"/></svg>',
  pending: '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3.25 2"/></svg>',
};

async function showDashboard(demo, changedOrderId = null) {
  root.innerHTML = '<div class="loading">Cargando pedidos…</div>';
  try {
    const data = await api(demo ? "/safe2pey/api/demo/dashboard" : "/safe2pey/api/dashboard");
    root.innerHTML = `<section class="dashboard"><header class="dashboard-header"><div><div class="eyebrow">${demo ? "TIENDA DE PRUEBA" : "ADMINISTRACIÓN DE TIENDA"}</div><h1>${demo ? "Pedidos y pagos" : escapeHTML(data.shop)}</h1><p>${demo ? "Revisa cobros CoDi y confirma los pedidos." : "Confirma CoDi antes de preparar el envío."}</p></div>${demo ? '<button class="button button-accent" id="new-order">Crear pedido demo</button>' : '<button class="button button-outline small" id="home">Inicio</button>'}</header>
    <aside class="notice ${demo ? "demo" : ""}" role="note"><span class="notice-label">${demo ? "MODO DEMO" : "MODO PEY"}</span><span>${demo ? "Demo simulada: ningún movimiento real. Pedidos, QR y pagos son ficticios; no se conectan con Shopify ni Pey ni mueven dinero." : "Los QR son reales. Pey no ofrece sandbox; valida cada confirmación con su webhook firmado."}</span></aside>
    <section class="summary-strip" aria-label="Resumen de pedidos"><span class="summary-heading">Resumen</span><span class="summary-item"><span class="summary-icon" aria-hidden="true">${metricIcons.orders}</span><strong>${data.metrics.orders}</strong> en seguimiento</span><span class="summary-item summary-item-paid"><span class="summary-icon" aria-hidden="true">${metricIcons.paid}</span><strong>${data.metrics.paid}</strong> ${data.metrics.paid === 1 ? "pagado" : "pagados"}</span><span class="summary-item summary-item-pending"><span class="summary-icon" aria-hidden="true">${metricIcons.pending}</span><strong>${data.metrics.pending}</strong> ${data.metrics.pending === 1 ? "pendiente" : "pendientes"}</span></section>
    <div class="workspace ${demo ? "workspace-demo" : "workspace-live"}"><section class="ledger-section" aria-labelledby="ledger-heading"><div class="ledger-heading"><div><h2 id="ledger-heading">Pedidos recientes</h2><p>Consulta importes, estado del cobro y folio.</p></div><span class="order-count">${data.orders.length} ${data.orders.length === 1 ? "pedido" : "pedidos"}</span></div>
    ${data.orders.length ? `<div class="ledger-scroll"><table class="ledger" aria-label="Pedidos y pagos"><thead><tr><th scope="col">Pedido</th><th scope="col">Importe</th><th scope="col">Estado del pago</th><th scope="col"><span class="visually-hidden">Acción</span></th></tr></thead>${data.orders.map((order, index) => orderCard(order, demo, changedOrderId, demo && index === 0)).join("")}</table></div>` : '<p class="empty">Todavía no hay pedidos. Configura el método manual “Safe2Pey CoDi” en Shopify.</p>'}</section>
    ${demo ? `<section class="trial-flow" aria-labelledby="trial-heading"><div><div class="eyebrow">AYUDA RÁPIDA</div><h2 id="trial-heading">Flujo de prueba</h2></div><ol class="step-list"><li><span>01</span><div><h3>Crea un pedido simulado</h3><p>Se agrega a esta lista con un QR de muestra.</p></div></li><li><span>02</span><div><h3>Revisa el detalle del pedido</h3><p>Abre “Ver QR y seguimiento”; el QR demo no es pagable.</p></div></li><li><span>03</span><div><h3>Simula la confirmación</h3><p>El estado cambia a pagado. No se notifica a Shopify ni se mueve dinero.</p></div></li></ol><p class="footnote">Ninguna acción demo llama a Shopify, Pey ni AWS.</p></section>` :
    `<section class="panel"><div class="panel-head"><h2>Reglas de pago</h2></div><div class="panel-body"><form id="settings" class="settings-form"><div class="field"><label for="gateway">Nombre exacto del método manual</label><input id="gateway" name="gateway_name" value="${escapeHTML(data.gateway_name)}" maxlength="60" required></div><div class="field"><label for="deadline">Plazo antes de vencer (horas)</label><input id="deadline" name="deadline_hours" type="number" min="1" max="72" value="${escapeHTML(data.deadline_hours)}" required></div><button class="button button-green" type="submit">Guardar reglas</button></form><p class="footnote">El QR Pey dura 10 minutos. El plazo del pedido es independiente; el reenvío manual genera un QR nuevo. El vencimiento aparece en el panel para que el comerciante gestione el pedido.</p></div></section>`}
    </div></section>`;
    const homeButton = document.querySelector("#home");
    if (homeButton) homeButton.onclick = home;
    const create = document.querySelector("#new-order");
    if (create) create.onclick = async () => { try { await api("/safe2pey/api/demo/orders", {}); await showDashboard(true); } catch (e) { message(e.message); } };
    document.querySelectorAll("[data-pay]").forEach(button => button.onclick = async () => {
      button.disabled = true;
      try { await api(`/safe2pey/api/demo/orders/${encodeURIComponent(button.dataset.pay)}/pay`, {}); await showDashboard(true, button.dataset.pay); message("Pago demo simulado."); }
      catch (e) { button.disabled = false; message(e.message); }
    });
    document.querySelectorAll("[data-retry]").forEach(button => button.onclick = async () => {
      button.disabled = true;
      try { await api(`/safe2pey/api/orders/${encodeURIComponent(button.dataset.retry)}/retry`, {}); await showDashboard(false); message("QR nuevo generado en Pey."); }
      catch (e) { button.disabled = false; message(e.message); }
    });
    document.querySelectorAll("[data-ai-reminder]").forEach(button => button.onclick = async () => {
      button.disabled = true;
      button.textContent = "Generando…";
      try {
        const result = await api(`/safe2pey/api/orders/${encodeURIComponent(button.dataset.aiReminder)}/reminder`);
        if (result.reminder) {
          const block = document.createElement("div");
          block.className = "ai-reminder";
          block.innerHTML = `<div class="ai-reminder-label"><svg viewBox="0 0 24 24" aria-hidden="true" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a10 10 0 1 0 0 20A10 10 0 0 0 12 2Zm0 5v5l3 2"/><circle cx="12" cy="12" r="1"/></svg>Recordatorio sugerido por IA</div><p>${escapeHTML(result.reminder)}</p>`;
          button.replaceWith(block);
        } else {
          message("El recordatorio por IA no está disponible en este entorno.");
          button.disabled = false;
          button.textContent = "✦ Generar recordatorio con IA";
        }
      } catch (e) { button.disabled = false; button.textContent = "✦ Generar recordatorio con IA"; message(e.message); }
    });
    const settings = document.querySelector("#settings");
    if (settings) settings.onsubmit = async event => {
      event.preventDefault();
      const fields = new FormData(settings);
      try {
        await api("/safe2pey/api/settings", { gateway_name: fields.get("gateway_name"), deadline_hours: Number(fields.get("deadline_hours")) });
        message("Reglas guardadas.");
      } catch (e) { message(e.message); }
    };
  } catch (error) {
    if (demo) { message(error.message); home(); return; }
    if (error.message.includes("sesión") || error.message.includes("conectada")) { connectForm(); return; }
    root.innerHTML = `<section class="connect"><h2>No se pudo cargar el panel</h2><p class="error-message">${escapeHTML(error.message)}</p><button class="button button-outline" id="retry">Intentar de nuevo</button></section>`;
    document.querySelector("#retry").onclick = () => showDashboard(false);
  }
}

async function start() {
  const params = new URLSearchParams(location.search);
  if (params.get("demo") === "1") {
    history.replaceState(null, "", "/safe2pey");
    await showDashboard(true);
    return;
  }
  home();
  if (params.get("connected") === "1") await showDashboard(false);
}
start();
