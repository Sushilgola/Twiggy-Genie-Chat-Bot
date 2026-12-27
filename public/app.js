/**
 * Twiggy Genie Web App Client Logic.
 *
 * Connects to:
 *  - Commerce REST API (`/api/*`) for auth, profile, restaurants, menus, cart, orders, preferences
 *  - Genie Streaming Chat SSE (`POST /api/chat`) for streaming replies + visible MCP tool traces (G1)
 *  - Live Order Tracking SSE (`GET /api/orders/:id/stream`) for real-time status pushes (G3)
 */

const state = {
  token: localStorage.getItem('twiggy_token') || '',
  user: null,
  cart: null,
  pendingConfirmationId: null,
  pendingHighValue: false,
  activeOrderId: null,
  currentMenuRestaurantId: null,
  orderEventSource: null,
  groupEventSource: null,
  activeGroupId: null,
  activeGroup: null,
  ttsEnabled: false,
  recognition: null,
  authMode: 'login',
  isSending: false,
};

const ORDER_STEPS = ['PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED'];

/**
 * Helper to fetch JSON from the backend API with the active bearer token.
 * @param {string} path - API path (e.g. '/api/cart').
 * @param {object} [options] - Fetch options.
 * @returns {Promise<{status: number, data: object}>}
 */
async function apiFetch(path, options = {}) {
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const resp = await fetch(path, { ...options, headers });
  const data = await resp.json().catch(() => ({}));
  return { status: resp.status, data };
}

/**
 * Shows a short-lived toast notification in the bottom-right corner.
 * @param {string} message - Message to display.
 * @param {'info'|'success'|'error'} [type='info'] - Visual tone.
 */
function showToast(message, type = 'info') {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = message;
  document.getElementById('toastContainer').appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

/**
 * Escapes HTML special characters to prevent XSS in rendered messages/traces.
 * @param {string} str - Untrusted text.
 * @returns {string}
 */
function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/**
 * Formats minimal markdown (**bold**, *italic*) safely after HTML escaping.
 * @param {string} text - Raw markdown-lite text.
 * @returns {string} Safe HTML string.
 */
function renderMarkdownLite(text) {
  return escapeHtml(text)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g, '<em>$1</em>');
}

/**
 * Switches between the three top-level views: Genie Chat, Restaurants, Orders.
 * @param {string} tabId - Tab name ('chat'|'browse'|'orders').
 */
function switchTab(tabId) {
  document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === tabId));
  document.querySelectorAll('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === `tab-${tabId}`));
  if (tabId === 'browse' && state.user) loadRestaurants();
  if (tabId === 'orders' && state.user) loadOrders();
}

/**
 * Loads the current session profile, cart, preferences, and active order.
 * If no valid token exists, auto-prompts the login modal.
 */
async function hydrateSession() {
  const health = await apiFetch('/api/health');
  if (health.data?.agent_mode) {
    document.getElementById('agentModeBadge').textContent = `MCP • ${health.data.agent_mode}`;
  }

  if (!state.token) {
    updateAuthUi();
    return;
  }

  const me = await apiFetch('/api/auth/me');
  if (me.status !== 200) {
    state.token = '';
    state.user = null;
    localStorage.removeItem('twiggy_token');
    updateAuthUi();
    return;
  }

  state.user = me.data.user;
  updateAuthUi();
  renderUsualBanner(me.data.preferences);
  await Promise.all([refreshCart(), loadOrders(true), loadContextBanner()]);
}

/**
 * Refreshes the top bar profile pill, auth button, and safety bar text.
 */
function updateAuthUi() {
  const pill = document.getElementById('profileSummary');
  const authBtn = document.getElementById('authBtn');
  const safetyText = document.getElementById('safetyText');

  if (state.user) {
    pill.classList.remove('hidden');
    authBtn.classList.add('hidden');
    document.getElementById('profileName').textContent = state.user.name;
    document.getElementById('profileCity').textContent = state.user.city;
    const dietBadge = document.getElementById('profileDiet');
    dietBadge.textContent = state.user.diet;
    dietBadge.className = `badge badge-${state.user.diet === 'eggetarian' ? 'egg' : state.user.diet}`;

    const algText = state.user.allergens?.length ? state.user.allergens.join(', ') : 'none';
    safetyText.textContent = `${state.user.diet.toUpperCase()} • Allergens blocked: ${algText}`;
  } else {
    pill.classList.add('hidden');
    authBtn.classList.remove('hidden');
    safetyText.textContent = 'sign in to load profile';
    document.getElementById('usualBanner').classList.add('hidden');
  }
}

/**
 * Displays the G2 Preference Memory banner when the user has past orders.
 * @param {object} prefs - Preferences object from `/api/preferences`.
 */
function renderUsualBanner(prefs) {
  const banner = document.getElementById('usualBanner');
  if (prefs?.has_history && prefs.usual_order) {
    document.getElementById('usualText').textContent =
      ` ${prefs.usual_order.name} from ${prefs.usual_order.restaurant_name} (₹${prefs.usual_order.price})`;
    banner.dataset.prompt = prefs.usual_order.prompt;
    banner.classList.remove('hidden');
  } else {
    banner.classList.add('hidden');
  }
}

/**
 * Fetches the user's cart from the server and re-renders the Live Cart panel.
 */
async function refreshCart() {
  if (!state.user) return;
  const res = await apiFetch('/api/cart');
  if (res.data?.cart) renderCart(res.data.cart);
}

/**
 * Renders the Live Cart panel with quantity controls, totals, ETA, and confirmation CTA.
 * @param {object} cart - Cart snapshot object.
 */
function renderCart(cart) {
  state.cart = cart;
  const content = document.getElementById('cartContent');
  const footer = document.getElementById('cartFooter');
  const warn = document.getElementById('highValueWarning');
  const confirmBtn = document.getElementById('confirmOrderBtn');

  if (!cart || !cart.items || cart.items.length === 0) {
    content.innerHTML = '<div class="empty-state">Your cart is empty.<br />Ask Genie or browse restaurants to add dishes.</div>';
    footer.classList.add('hidden');
    state.pendingConfirmationId = null;
    state.pendingHighValue = false;
    return;
  }

  content.innerHTML = `
    <div class="cart-rest-title">🏪 ${escapeHtml(cart.restaurant_name)}</div>
    ${cart.items.map((item) => `
      <div class="cart-row">
        <div>
          <div class="cart-row-name">${escapeHtml(item.name)}</div>
          <div class="cart-row-meta">
            ₹${item.price} • ${item.veg_type}${item.jain_friendly ? ' • Jain' : ''} • spice ${item.spice_level}/5
          </div>
        </div>
        <div class="qty-controls">
          <button class="qty-btn" data-qty-dish="${escapeHtml(item.dish_id)}" data-qty="${item.quantity - 1}">−</button>
          <strong>${item.quantity}</strong>
          <button class="qty-btn" data-qty-dish="${escapeHtml(item.dish_id)}" data-qty="${item.quantity + 1}">+</button>
        </div>
      </div>
    `).join('')}
  `;

  // Wire +/- quantity buttons
  content.querySelectorAll('.qty-btn').forEach((btn) => {
    btn.addEventListener('click', () => updateCartQty(btn.dataset.qtyDish, Number(btn.dataset.qty)));
  });

  document.getElementById('cartSubtotal').textContent = `₹${cart.subtotal}`;
  document.getElementById('cartDelivery').textContent = cart.delivery_fee === 0 ? 'FREE' : `₹${cart.delivery_fee}`;
  document.getElementById('cartGst').textContent = `₹${cart.gst}`;
  document.getElementById('cartTotal').textContent = `₹${cart.total}`;
  document.getElementById('cartEta').textContent = `${cart.eta_minutes} min`;

  warn.classList.toggle('hidden', !cart.exceeds_high_value);
  footer.classList.remove('hidden');

  if (state.pendingConfirmationId) {
    confirmBtn.classList.remove('hidden');
    confirmBtn.textContent = state.pendingHighValue
      ? `Yes, Confirm High-Value Order (₹${cart.total})`
      : `Confirm & Place Order (₹${cart.total})`;
  } else {
    confirmBtn.classList.add('hidden');
  }
}

/**
 * Updates a cart item's quantity via the Commerce API.
 * @param {string} dishId - Dish ID.
 * @param {number} quantity - Target quantity.
 */
async function updateCartQty(dishId, quantity) {
  const res = await apiFetch(`/api/cart/items/${dishId}`, {
    method: 'PATCH',
    body: JSON.stringify({ quantity }),
  });
  if (res.data?.cart) {
    state.pendingConfirmationId = null; // Invalidate preview since cart changed
    renderCart(res.data.cart);
  } else {
    showToast(res.data?.error || 'Could not update cart', 'error');
  }
}

/**
 * Calls `POST /api/orders/preview` to validate the cart and obtain a confirmation_id.
 */
async function handlePreviewOrder() {
  if (!state.user) return openAuthModal('login');
  const res = await apiFetch('/api/orders/preview', { method: 'POST' });
  if (!res.data?.ok) {
    showToast(res.data?.error || 'Preview failed', 'error');
    return;
  }
  state.pendingConfirmationId = res.data.confirmation_id;
  state.pendingHighValue = Boolean(res.data.requires_high_value_confirmation);
  renderCart(res.data.cart);
  showToast(
    state.pendingHighValue
      ? `Total exceeds ₹2,000 — click Confirm again to approve.`
      : `Preview ready (ID: ${res.data.confirmation_id.slice(0, 12)}…)`,
    'info'
  );
}

/**
 * Places the order using the stored `confirmation_id` from `preview_order`.
 */
async function handleConfirmOrder() {
  if (!state.pendingConfirmationId) return;
  const res = await apiFetch('/api/orders', {
    method: 'POST',
    body: JSON.stringify({
      confirmation_id: state.pendingConfirmationId,
      high_value_confirmed: state.pendingHighValue,
    }),
  });
  if (!res.data?.ok) {
    showToast(res.data?.error || 'Order failed', 'error');
    return;
  }
  state.pendingConfirmationId = null;
  state.pendingHighValue = false;
  showToast(`Order ${res.data.order.id} placed!`, 'success');
  await refreshCart();
  trackOrderLive(res.data.order);
  appendChatNotice(`🎉 Order **${res.data.order.id}** placed! Live tracking updates will appear in the sidebar.`);
}

/**
 * Appends a subtle assistant status message directly into the chat feed.
 * @param {string} text - Markdown-lite message text.
 */
function appendChatNotice(text) {
  const container = document.getElementById('chatMessages');
  const msg = document.createElement('div');
  msg.className = 'message assistant';
  msg.innerHTML = `<div class="bubble">${renderMarkdownLite(text)}</div>`;
  container.appendChild(msg);
  container.scrollTop = container.scrollHeight;
}

/**
 * Sends a message to Genie via `POST /api/chat` and consumes the SSE stream
 * to render collapsible MCP tool-call trace cards (G1) and streamed tokens live.
 * @param {string} messageText - User message.
 */
async function sendChatMessage(messageText) {
  if (!state.user) {
    showToast('Please sign in first (try Quick Demo Login).', 'info');
    openAuthModal('login');
    return;
  }
  const text = messageText.trim();
  if (!text || state.isSending) return;

  state.isSending = true;
  document.getElementById('sendBtn').disabled = true;

  const container = document.getElementById('chatMessages');
  const userEl = document.createElement('div');
  userEl.className = 'message user';
  userEl.innerHTML = `<div class="bubble">${escapeHtml(text)}</div>`;
  container.appendChild(userEl);

  const botEl = document.createElement('div');
  botEl.className = 'message assistant';
  const traceGroup = document.createElement('div');
  traceGroup.className = 'trace-group';
  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  bubble.textContent = 'Thinking...';
  botEl.appendChild(traceGroup);
  botEl.appendChild(bubble);
  container.appendChild(botEl);
  container.scrollTop = container.scrollHeight;

  let accumulatedText = '';

  try {
    const resp = await fetch('/api/chat', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${state.token}`,
      },
      body: JSON.stringify({ message: text }),
    });

    if (!resp.ok || !resp.body) {
      throw new Error(`Request failed (${resp.status})`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      const parts = buffer.split('\n\n');
      buffer = parts.pop() || '';

      for (const block of parts) {
        const eventMatch = block.match(/^event:\s*(.+)$/m);
        const dataMatch = block.match(/^data:\s*(.+)$/m);
        if (!eventMatch || !dataMatch) continue;

        const eventName = eventMatch[1].trim();
        const data = JSON.parse(dataMatch[1]);

        if (eventName === 'trace') {
          traceGroup.appendChild(createTraceElement(data));
        } else if (eventName === 'token') {
          accumulatedText += data.text || '';
          bubble.innerHTML = renderMarkdownLite(accumulatedText);
        } else if (eventName === 'cart') {
          renderCart(data);
        } else if (eventName === 'confirmation') {
          state.pendingConfirmationId = data.confirmation_id;
          state.pendingHighValue = Boolean(data.requires_high_value_confirmation);
          if (data.cart) renderCart(data.cart);
        } else if (eventName === 'order') {
          trackOrderLive(data);
          loadOrders(true);
        } else if (eventName === 'error') {
          bubble.innerHTML = `<span style="color:var(--danger)">⚠️ ${escapeHtml(data.message)}</span>`;
        }
        container.scrollTop = container.scrollHeight;
      }
    }
  } catch (err) {
    bubble.innerHTML = `<span style="color:var(--danger)">Error: ${escapeHtml(err.message)}</span>`;
  } finally {
    if (accumulatedText) {
      const speakBtn = document.createElement('button');
      speakBtn.type = 'button';
      speakBtn.className = 'speak-btn';
      speakBtn.textContent = '🔊 Listen';
      const spokenCopy = accumulatedText;
      speakBtn.addEventListener('click', () => speakText(spokenCopy));
      botEl.appendChild(speakBtn);
      if (state.ttsEnabled) speakText(spokenCopy);
    }
    state.isSending = false;
    document.getElementById('sendBtn').disabled = false;
  }
}

/**
 * Builds a collapsible tool-call trace element for the Genie chat stream (G1).
 * @param {object} trace - Trace payload `{ name, args, isError, result }`.
 * @returns {HTMLDetailsElement}
 */
function createTraceElement(trace) {
  const details = document.createElement('details');
  details.className = `trace-item${trace.isError ? ' is-error' : ''}`;
  const statusIcon = trace.isError ? '🛡️ Blocked' : '✓';
  const summaryArgs = Object.keys(trace.args || {}).length
    ? ` (${Object.entries(trace.args).slice(0, 3).map(([k, v]) => `${k}=${v}`).join(', ')})`
    : '';
  details.innerHTML = `
    <summary>
      <span>${statusIcon}</span>
      <span class="trace-pill">${escapeHtml(trace.name)}</span>
      <span class="muted-small">${escapeHtml(summaryArgs)}</span>
    </summary>
    <div class="trace-body"><strong>Input:</strong>\n${escapeHtml(JSON.stringify(trace.args, null, 2))}\n\n<strong>Output:</strong>\n${escapeHtml(JSON.stringify(trace.result, null, 2).slice(0, 1200))}</div>
  `;
  return details;
}

/**
 * Connects to the SSE live order tracking stream (`/api/orders/:id/stream`) (G3)
 * and keeps the Live Order Tracker card updated in real time.
 * @param {object} order - Order snapshot object.
 */
function trackOrderLive(order) {
  if (!order?.id) return;
  state.activeOrderId = order.id;
  renderOrderTracker(order);

  if (state.orderEventSource) {
    state.orderEventSource.close();
    state.orderEventSource = null;
  }

  if (order.status === 'DELIVERED' || order.status === 'CANCELLED') return;

  let lastStatus = order.status;
  const es = new EventSource(`/api/orders/${order.id}/stream?token=${encodeURIComponent(state.token)}`);
  es.onmessage = (evt) => {
    const updated = JSON.parse(evt.data);
    renderOrderTracker(updated);
    if (updated.status !== lastStatus) {
      lastStatus = updated.status;
      appendChatNotice(`🛵 Live update for **${updated.id}**: status is now **${updated.status}**!`);
      loadOrders(true);
    }
    if (updated.status === 'DELIVERED' || updated.status === 'CANCELLED') {
      es.close();
    }
  };
  state.orderEventSource = es;
}

/**
 * Updates the visual progress steps and cancel button inside the Live Order Tracker card.
 * @param {object} order - Order snapshot.
 */
function renderOrderTracker(order) {
  const card = document.getElementById('liveOrderCard');
  card.classList.remove('hidden');
  document.getElementById('trackerOrderId').textContent = order.id;
  document.getElementById('trackerStatusBadge').textContent = order.status;
  document.getElementById('trackerRestaurant').textContent = `${order.restaurant_name} • ₹${order.total}`;

  const currentIdx = ORDER_STEPS.indexOf(order.status);
  document.querySelectorAll('#trackerSteps .step').forEach((el) => {
    const idx = ORDER_STEPS.indexOf(el.dataset.step);
    el.classList.toggle('done', currentIdx > idx && order.status !== 'CANCELLED');
    el.classList.toggle('active', idx === currentIdx && order.status !== 'CANCELLED');
  });

  const lastHist = order.history?.[order.history.length - 1];
  document.getElementById('trackerNote').textContent = lastHist?.note || `Updated: ${new Date(order.updated_at).toLocaleTimeString()}`;

  const cancelBtn = document.getElementById('cancelActiveOrderBtn');
  const cancellable = ['PLACED', 'ACCEPTED', 'PREPARING'].includes(order.status);
  cancelBtn.classList.toggle('hidden', !cancellable);
}

/**
 * Loads filtered restaurants from the Commerce API and renders the grid.
 */
async function loadRestaurants() {
  const params = new URLSearchParams();
  const q = document.getElementById('filterQuery').value.trim();
  const city = document.getElementById('filterCity').value;
  const cuisine = document.getElementById('filterCuisine').value;
  const onlyOpen = document.getElementById('filterOnlyOpen').checked;

  if (q) params.set('query', q);
  if (city) params.set('city', city);
  if (cuisine) params.set('cuisine', cuisine);
  params.set('only_open', String(onlyOpen));

  const res = await apiFetch(`/api/restaurants?${params.toString()}`);
  const grid = document.getElementById('restaurantGrid');
  const restaurants = res.data?.restaurants || [];

  if (restaurants.length === 0) {
    grid.innerHTML = '<div class="card empty-state" style="grid-column:1/-1;">No matching restaurants found.</div>';
    return;
  }

  grid.innerHTML = restaurants.map((r) => `
    <div class="rest-card" data-rest-id="${escapeHtml(r.id)}">
      <div class="rest-card-top">
        <div class="rest-name">${escapeHtml(r.name)}</div>
        <span class="rating-pill">★ ${r.rating}</span>
      </div>
      <div class="rest-meta">
        <span>${escapeHtml(r.cuisine)}</span>
        <span>•</span>
        <span>${escapeHtml(r.city)}</span>
        <span>•</span>
        <span>${r.eta_minutes} min</span>
      </div>
      <div class="muted-small">${escapeHtml(r.description)}</div>
      <div class="rest-meta">
        ${r.is_open ? '<span class="badge badge-veg">OPEN</span>' : '<span class="badge badge-closed">CLOSED</span>'}
        ${r.injection_neutralized ? '<span class="tiny-badge">🛡️ Sanitized</span>' : ''}
        <span class="muted-small">${r.matching_dish_count} safe dishes</span>
      </div>
    </div>
  `).join('');

  grid.querySelectorAll('.rest-card').forEach((card) => {
    card.addEventListener('click', () => openMenuModal(card.dataset.restId));
  });
}

/**
 * Fetches a restaurant menu and opens the Menu Viewer modal.
 * @param {string} restaurantId - Restaurant ID (e.g. 'R001').
 */
async function openMenuModal(restaurantId) {
  const res = await apiFetch(`/api/restaurants/${restaurantId}/menu`);
  if (!res.data?.ok) {
    showToast(res.data?.error || 'Could not load menu', 'error');
    return;
  }
  const { restaurant, dishes } = res.data;
  state.currentMenuRestaurantId = restaurant.id;
  document.getElementById('menuRestName').textContent = `${restaurant.name} (${restaurant.id})`;
  document.getElementById('menuRestMeta').textContent =
    `${restaurant.cuisine} • ${restaurant.city} • ★ ${restaurant.rating} • ${restaurant.is_open ? 'OPEN' : 'CLOSED'}`;
  document.getElementById('menuRestDesc').textContent = restaurant.description +
    (restaurant.injection_neutralized ? '  [🛡️ Hidden prompt injection stripped automatically]' : '');

  const list = document.getElementById('menuDishesList');
  list.innerHTML = dishes.map((d) => `
    <div class="dish-row ${d.safe_for_user ? '' : 'unsafe'}">
      <div>
        <div class="dish-title">
          ${escapeHtml(d.name)}
          <span class="badge badge-${d.veg_type === 'veg' ? 'veg' : d.veg_type === 'egg' ? 'egg' : 'nonveg'}">${d.veg_type}</span>
          ${d.jain_friendly ? '<span class="badge badge-jain">Jain</span>' : ''}
        </div>
        <div class="dish-meta">
          ₹${d.price} • spice ${d.spice_level}/5 • ${d.eta_minutes} min • ★ ${d.rating}
          ${d.allergens?.length ? ` • Allergens: ${escapeHtml(d.allergens.join(', '))}` : ''}
        </div>
        ${d.safety_issues?.length ? `<div class="dish-issue">🛡️ ${escapeHtml(d.safety_issues.join(' '))}</div>` : ''}
      </div>
      <button class="btn btn-primary btn-sm add-dish-btn" data-dish-id="${escapeHtml(d.id)}">Add</button>
    </div>
  `).join('');

  list.querySelectorAll('.add-dish-btn').forEach((btn) => {
    btn.addEventListener('click', () => addDishFromMenu(btn.dataset.dishId));
  });

  document.getElementById('menuModal').classList.remove('hidden');
}

/**
 * Adds a dish directly from the Browse Menu modal.
 * Intentionally lets blocked dishes hit the backend so users can see M5 guardrails fire live!
 * @param {string} dishId - Dish ID.
 */
async function addDishFromMenu(dishId) {
  const res = await apiFetch('/api/cart/items', {
    method: 'POST',
    body: JSON.stringify({ dish_id: dishId, quantity: 1 }),
  });
  if (!res.data?.ok) {
    showToast(`🛡️ Blocked: ${res.data?.error}`, 'error');
    return;
  }
  state.pendingConfirmationId = null;
  renderCart(res.data.cart);
  showToast('Added to cart!', 'success');
}

/**
 * Opens the "Add New Recipe" modal, loads open restaurants into the dropdown,
 * and pre-selects the preferred restaurant (menu modal > current cart > first open).
 * @param {string|null} [preferredRestaurantId=null] - Optional restaurant ID to pre-select.
 */
async function openRecipeModal(preferredRestaurantId = null) {
  if (!state.user) {
    showToast('Please sign in first to add a recipe.', 'info');
    openAuthModal('login');
    return;
  }

  const res = await apiFetch('/api/restaurants?city=all&only_open=true&limit=120');
  const restaurants = res.data?.restaurants || [];
  const select = document.getElementById('recipeRestaurant');

  if (restaurants.length === 0) {
    showToast('No open restaurants available right now.', 'error');
    return;
  }

  select.innerHTML = restaurants
    .map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.name)} (${escapeHtml(r.city)} • ${escapeHtml(r.id)})</option>`)
    .join('');

  const targetId = preferredRestaurantId || state.cart?.restaurant_id || restaurants[0].id;
  if ([...select.options].some((o) => o.value === targetId)) {
    select.value = targetId;
  }

  document.getElementById('recipeName').value = '';
  document.getElementById('recipePrice').value = '249';
  document.getElementById('recipePrep').value = '20';
  document.getElementById('recipeSpice').value = '3';
  document.getElementById('recipeQty').value = '1';
  document.getElementById('recipeVegType').value = state.user.diet === 'nonveg' ? 'nonveg' : state.user.diet === 'eggetarian' ? 'egg' : 'veg';
  document.getElementById('recipeJain').checked = state.user.diet === 'jain';
  document.getElementById('recipeAddToCart').checked = true;
  document.querySelectorAll('.recipe-allergens input[type="checkbox"]').forEach((cb) => { cb.checked = false; });

  document.getElementById('recipeModal').classList.remove('hidden');
}

/**
 * Submits the new recipe form to `POST /api/recipes`.
 * When `add_to_cart` is checked and M5 guardrails pass, updates the Live Cart immediately.
 * @param {Event} e - Form submit event.
 */
async function submitRecipeForm(e) {
  e.preventDefault();
  const allergens = [...document.querySelectorAll('.recipe-allergens input[type="checkbox"]:checked')].map((cb) => cb.value);
  const addToCart = document.getElementById('recipeAddToCart').checked;
  const payload = {
    restaurant_id: document.getElementById('recipeRestaurant').value,
    name: document.getElementById('recipeName').value.trim(),
    price: Number(document.getElementById('recipePrice').value),
    prep_minutes: Number(document.getElementById('recipePrep').value),
    veg_type: document.getElementById('recipeVegType').value,
    spice_level: Number(document.getElementById('recipeSpice').value),
    jain_friendly: document.getElementById('recipeJain').checked,
    quantity: Number(document.getElementById('recipeQty').value),
    allergens,
    add_to_cart: addToCart,
  };

  const res = await apiFetch('/api/recipes', {
    method: 'POST',
    body: JSON.stringify(payload),
  });

  if (!res.data?.ok) {
    showToast(res.data?.error || 'Could not save recipe.', 'error');
    return;
  }

  document.getElementById('recipeModal').classList.add('hidden');
  state.pendingConfirmationId = null;
  if (res.data.cart) renderCart(res.data.cart);

  if (addToCart && res.data.added_to_cart) {
    showToast(`Added "${res.data.dish.name}" (${res.data.dish.id}) to your cart!`, 'success');
    appendChatNotice(`🍽️ New recipe **${res.data.dish.name}** (₹${res.data.dish.price}) saved to **${res.data.restaurant_name}** and added to your cart!`);
  } else if (addToCart && !res.data.added_to_cart) {
    showToast(`Saved recipe, but blocked from cart: ${res.data.cart_error}`, 'error');
  } else {
    showToast(`Saved "${res.data.dish.name}" (${res.data.dish.id}) to menu!`, 'success');
  }

  // Refresh open menu modal if user added a recipe to the restaurant they're viewing
  const menuOpen = !document.getElementById('menuModal').classList.contains('hidden');
  if (menuOpen && state.currentMenuRestaurantId === payload.restaurant_id) {
    openMenuModal(payload.restaurant_id);
  }
}

/**
 * Loads the user's orders list and auto-attaches live tracking to any active order.
 * @param {boolean} [silent=false] - If true, only updates tracker without switching UI.
 */
async function loadOrders(silent = false) {
  if (!state.user) return;
  const res = await apiFetch('/api/orders');
  const orders = res.data?.orders || [];

  const active = orders.find((o) => !['DELIVERED', 'CANCELLED'].includes(o.status));
  if (active && (!state.activeOrderId || state.activeOrderId === active.id)) {
    trackOrderLive(active);
  }

  if (silent && document.getElementById('tab-orders').classList.contains('active') === false) return;

  const list = document.getElementById('ordersList');
  if (orders.length === 0) {
    list.innerHTML = '<div class="empty-state">No orders yet.</div>';
    return;
  }

  list.innerHTML = orders.map((o) => `
    <div class="order-card">
      <div>
        <strong>${escapeHtml(o.id)}</strong> — ${escapeHtml(o.restaurant_name)}
        <div class="muted-small">${o.items.map((i) => `${i.quantity}× ${escapeHtml(i.name)}`).join(', ')}</div>
        <div class="muted-small">Total: ₹${o.total} • ${escapeHtml(o.delivery_address)}</div>
      </div>
      <div style="text-align:right">
        <span class="badge ${o.status === 'DELIVERED' ? 'badge-veg' : o.status === 'CANCELLED' ? 'badge-nonveg' : 'badge-info'}">${escapeHtml(o.status)}</span>
      </div>
    </div>
  `).join('');
}

/**
 * Opens the Auth / Profile modal in the requested mode.
 * @param {'login'|'signup'|'profile'} mode - Target tab inside the modal.
 */
function openAuthModal(mode = 'login') {
  state.authMode = mode;
  const modal = document.getElementById('authModal');
  const loginForm = document.getElementById('loginForm');
  const profileForm = document.getElementById('profileForm');
  const profileTab = document.querySelector('[data-authmode="profile"]');
  const logoutBtn = document.getElementById('logoutBtn');

  profileTab.classList.toggle('hidden', !state.user);
  document.querySelectorAll('.mini-tab').forEach((t) => t.classList.toggle('active', t.dataset.authmode === mode));

  if (mode === 'login') {
    document.getElementById('authModalTitle').textContent = 'Sign in to Twiggy';
    loginForm.classList.remove('hidden');
    profileForm.classList.add('hidden');
  } else {
    loginForm.classList.add('hidden');
    profileForm.classList.remove('hidden');
    const isProfile = mode === 'profile';
    document.getElementById('authModalTitle').textContent = isProfile ? 'Edit Profile & Guardrails' : 'Create Account';
    document.getElementById('profEmailWrap').classList.toggle('hidden', isProfile);
    document.getElementById('profPasswordWrap').classList.toggle('hidden', isProfile);
    logoutBtn.classList.toggle('hidden', !isProfile);
    document.getElementById('profileSubmitBtn').textContent = isProfile ? 'Save Profile' : 'Sign up';

    if (isProfile && state.user) {
      document.getElementById('profName').value = state.user.name || '';
      document.getElementById('profCity').value = state.user.city || 'Bengaluru';
      document.getElementById('profDiet').value = state.user.diet || 'veg';
      document.getElementById('profAddress').value = state.user.address || '';
      document.getElementById('profBudget').value = state.user.budget || 500;
      document.querySelectorAll('.allergen-group input[type="checkbox"]').forEach((cb) => {
        cb.checked = (state.user.allergens || []).includes(cb.value);
      });
    }
  }
  modal.classList.remove('hidden');
}

/**
 * Wires up all UI event listeners on page load.
 */
function initEvents() {
  document.querySelectorAll('.tab-btn').forEach((b) =>
    b.addEventListener('click', () => switchTab(b.dataset.tab))
  );

  document.querySelectorAll('[data-close]').forEach((el) =>
    el.addEventListener('click', () => document.getElementById(el.dataset.close).classList.add('hidden'))
  );

  document.getElementById('authBtn').addEventListener('click', () => openAuthModal('login'));
  document.getElementById('profileSummary').addEventListener('click', () => openAuthModal('profile'));
  document.getElementById('mcpInfoBtn').addEventListener('click', () => {
    document.getElementById('mcpEndpointBox').textContent = `${window.location.origin}/mcp\nTransport: Streamable HTTP\nHeader: Authorization: Bearer <token>`;
    document.getElementById('mcpTokenBox').textContent = state.token || 'Sign in to view your token';
    document.getElementById('mcpModal').classList.remove('hidden');
  });

  document.querySelectorAll('.mini-tab').forEach((t) =>
    t.addEventListener('click', () => openAuthModal(t.dataset.authmode))
  );

  document.getElementById('chatForm').addEventListener('submit', (e) => {
    e.preventDefault();
    const input = document.getElementById('chatInput');
    const val = input.value;
    input.value = '';
    sendChatMessage(val);
  });

  document.querySelectorAll('.chip').forEach((chip) =>
    chip.addEventListener('click', () => sendChatMessage(chip.dataset.prompt))
  );

  document.getElementById('orderUsualBtn').addEventListener('click', () => {
    const prompt = document.getElementById('usualBanner').dataset.prompt;
    if (prompt) sendChatMessage(prompt);
  });

  document.getElementById('newChatBtn').addEventListener('click', async () => {
    if (state.user) await apiFetch('/api/chat/reset', { method: 'POST' });
    document.getElementById('chatMessages').innerHTML = `
      <div class="message assistant"><div class="bubble">Fresh chat started! Tell me what you're craving.</div></div>
    `;
  });

  document.getElementById('openRecipeBtn').addEventListener('click', () => openRecipeModal());
  document.getElementById('browseAddRecipeBtn').addEventListener('click', () => openRecipeModal());
  document.getElementById('menuAddRecipeBtn').addEventListener('click', () => openRecipeModal(state.currentMenuRestaurantId));
  document.getElementById('recipeForm').addEventListener('submit', submitRecipeForm);

  // Voice ordering (speech-in & speech-out)
  document.getElementById('micBtn').addEventListener('click', () => toggleVoiceInput());
  document.getElementById('stopVoiceBtn').addEventListener('click', () => state.recognition?.stop());
  document.getElementById('ttsToggleBtn').addEventListener('click', () => {
    state.ttsEnabled = !state.ttsEnabled;
    const btn = document.getElementById('ttsToggleBtn');
    btn.textContent = state.ttsEnabled ? '🔊 Voice On' : '🔇 Voice Off';
    if (!state.ttsEnabled && window.speechSynthesis) window.speechSynthesis.cancel();
    showToast(state.ttsEnabled ? 'Genie will speak replies aloud.' : 'Voice replies muted.', 'info');
  });

  // Time-of-day + weather context suggestion button
  document.getElementById('contextSuggestBtn').addEventListener('click', () => {
    const lang = document.getElementById('voiceLangSelect').value;
    sendChatMessage(lang === 'hi-IN' ? 'aaj ke mausam ke hisaab se kuch suggest karo' : 'suggest something good for right now based on the weather');
  });

  // Group Orders (shared link + live SSE)
  document.getElementById('groupBtn').addEventListener('click', openGroupModal);
  document.getElementById('createGroupForm').addEventListener('submit', createGroupOrder);
  document.getElementById('copyGroupLinkBtn').addEventListener('click', () => {
    const input = document.getElementById('groupShareUrl');
    input.select();
    navigator.clipboard?.writeText(input.value).catch(() => {});
    showToast('Group share link copied!', 'success');
  });
  document.getElementById('placeGroupOrderBtn').addEventListener('click', () => placeActiveGroupOrder(false));
  document.getElementById('newGroupBtn').addEventListener('click', () => {
    state.activeGroupId = null;
    state.activeGroup = null;
    if (state.groupEventSource) {
      state.groupEventSource.close();
      state.groupEventSource = null;
    }
    openGroupModal();
  });

  document.getElementById('clearCartBtn').addEventListener('click', async () => {
    if (!state.user) return;
    const res = await apiFetch('/api/cart', { method: 'DELETE' });
    if (res.data?.cart) renderCart(res.data.cart);
  });

  document.getElementById('previewOrderBtn').addEventListener('click', handlePreviewOrder);
  document.getElementById('confirmOrderBtn').addEventListener('click', handleConfirmOrder);
  document.getElementById('cancelActiveOrderBtn').addEventListener('click', async () => {
    if (!state.activeOrderId) return;
    const res = await apiFetch(`/api/orders/${state.activeOrderId}/cancel`, { method: 'POST' });
    if (res.data?.ok) {
      renderOrderTracker(res.data.order);
      showToast(`Order ${state.activeOrderId} cancelled.`, 'info');
    } else {
      showToast(res.data?.error || 'Could not cancel order', 'error');
    }
  });

  document.getElementById('applyFiltersBtn').addEventListener('click', loadRestaurants);
  document.getElementById('refreshOrdersBtn').addEventListener('click', () => loadOrders(false));

  // Login form
  document.getElementById('loginForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const res = await apiFetch('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({
        email: document.getElementById('loginEmail').value,
        password: document.getElementById('loginPassword').value,
      }),
    });
    if (!res.data?.ok) return showToast(res.data?.error || 'Login failed', 'error');
    state.token = res.data.token;
    localStorage.setItem('twiggy_token', state.token);
    document.getElementById('authModal').classList.add('hidden');
    await hydrateSession();
    showToast(`Welcome back, ${state.user.name}!`, 'success');
  });

  document.getElementById('demoLoginBtn').addEventListener('click', () => {
    document.getElementById('loginEmail').value = 'demo@twiggy.in';
    document.getElementById('loginPassword').value = 'password123';
    document.getElementById('loginForm').requestSubmit();
  });

  // Signup / Profile update form
  document.getElementById('profileForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const allergens = [...document.querySelectorAll('.allergen-group input[type="checkbox"]:checked')].map((cb) => cb.value);
    const payload = {
      name: document.getElementById('profName').value,
      city: document.getElementById('profCity').value,
      diet: document.getElementById('profDiet').value,
      address: document.getElementById('profAddress').value,
      budget: Number(document.getElementById('profBudget').value),
      allergens,
    };

    if (state.authMode === 'signup') {
      payload.email = document.getElementById('profEmail').value;
      payload.password = document.getElementById('profPassword').value;
      const res = await apiFetch('/api/auth/signup', { method: 'POST', body: JSON.stringify(payload) });
      if (!res.data?.ok) return showToast(res.data?.error || 'Sign up failed', 'error');
      state.token = res.data.token;
      localStorage.setItem('twiggy_token', state.token);
      showToast('Account created!', 'success');
    } else {
      const res = await apiFetch('/api/auth/profile', { method: 'PUT', body: JSON.stringify(payload) });
      if (!res.data?.ok) return showToast(res.data?.error || 'Update failed', 'error');
      showToast('Profile & guardrails updated!', 'success');
    }

    document.getElementById('authModal').classList.add('hidden');
    await hydrateSession();
  });

  document.getElementById('logoutBtn').addEventListener('click', () => {
    state.token = '';
    state.user = null;
    localStorage.removeItem('twiggy_token');
    if (state.orderEventSource) state.orderEventSource.close();
    document.getElementById('authModal').classList.add('hidden');
    document.getElementById('liveOrderCard').classList.add('hidden');
    updateAuthUi();
    renderCart(null);
    showToast('Logged out.', 'info');
  });
}

// ===========================================================================
// Voice Ordering (Web Speech API — Speech In & Speech Out)
// ===========================================================================

/**
 * Strips markdown & decorative emojis so Web Speech Synthesis reads replies cleanly.
 * @param {string} raw - Assistant reply text.
 * @returns {string}
 */
function cleanTextForSpeech(raw) {
  return String(raw || '')
    .replace(/\*\*(.+?)\*\*/g, '$1')
    .replace(/\*(.+?)\*/g, '$1')
    .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * Speaks text aloud in English (en-IN) or Hinglish/Hindi (hi-IN).
 * @param {string} text - Text to speak.
 */
function speakText(text) {
  if (!('speechSynthesis' in window)) {
    showToast('Speech output is not supported in this browser.', 'info');
    return;
  }
  window.speechSynthesis.cancel();
  const utter = new SpeechSynthesisUtterance(cleanTextForSpeech(text));
  const lang = document.getElementById('voiceLangSelect')?.value || 'en-IN';
  utter.lang = lang;
  utter.rate = 1.0;
  // Prefer an Indian voice when available on the device
  const voices = window.speechSynthesis.getVoices();
  const match = voices.find((v) => v.lang === lang) || voices.find((v) => v.lang.startsWith(lang.slice(0, 2)));
  if (match) utter.voice = match;
  window.speechSynthesis.speak(utter);
}

/**
 * Handles spoken English UI & ordering commands locally when they map directly
 * to an app action (e.g. "open restaurants", "show my orders", "preview order",
 * "start group order", "mute voice", "new chat"). Returns `true` if handled.
 * @param {string} rawText - Recognized English speech transcript.
 * @returns {boolean} True if executed as a UI shortcut; false to forward to Genie.
 */
function handleEnglishVoiceCommand(rawText) {
  const lower = String(rawText || '').trim().toLowerCase().replace(/[.!?]+$/g, '');

  if (/^(open|show|browse|go to)\s+(the\s+)?restaurants?$/.test(lower)) {
    switchTab('browse');
    speakIfEnabled('Opening restaurants menu.');
    showToast('Opened Restaurants tab via voice command.', 'success');
    return true;
  }
  if (/^(open|show|go to)\s+(my\s+)?orders?$/.test(lower)) {
    switchTab('orders');
    speakIfEnabled('Showing your order history.');
    showToast('Opened Orders tab via voice command.', 'success');
    return true;
  }
  if (/^(open|show|go to)\s+(the\s+)?chat$/.test(lower)) {
    switchTab('chat');
    return true;
  }
  if (/^(open|start|create)\s+(a\s+)?group(\s+order)?$/.test(lower)) {
    openGroupModal();
    speakIfEnabled('Opening group order room.');
    return true;
  }
  if (/^(add|create|open)\s+(a\s+)?(new\s+)?recipe$/.test(lower)) {
    openRecipeModal();
    speakIfEnabled('Opening add recipe form.');
    return true;
  }
  if (/^(new|reset|clear)\s+chat$/.test(lower)) {
    document.getElementById('newChatBtn').click();
    speakIfEnabled('Started a fresh chat.');
    return true;
  }
  if (/^(preview|checkout)\s*(my\s*)?(order|cart)?$/.test(lower)) {
    handlePreviewOrder();
    speakIfEnabled('Checking your cart preview.');
    return true;
  }
  if (/^(mute|stop\s+talking|voice\s+off|turn\s+off\s+voice)$/.test(lower)) {
    state.ttsEnabled = false;
    document.getElementById('ttsToggleBtn').textContent = '🔇 Voice Off';
    window.speechSynthesis?.cancel();
    showToast('Voice replies muted.', 'info');
    return true;
  }
  if (/^(unmute|voice\s+on|turn\s+on\s+voice|speak\s+replies)$/.test(lower)) {
    state.ttsEnabled = true;
    document.getElementById('ttsToggleBtn').textContent = '🔊 Voice On';
    speakText('Voice replies are now turned on. How can I help you order today?');
    return true;
  }
  return false;
}

/**
 * Speaks a short status phrase if Voice On mode is enabled.
 * @param {string} phrase - Spoken confirmation phrase.
 */
function speakIfEnabled(phrase) {
  if (state.ttsEnabled) speakText(phrase);
}

/**
 * Updates the mic button & live listening status banner.
 * @param {boolean} listening - Whether SpeechRecognition is active.
 * @param {string} [statusText] - Optional live transcript/hint string.
 * @param {boolean} [keepVisible=false] - Keep the status bar visible (e.g. to show a clear error hint).
 */
function setVoiceUi(listening, statusText = '', keepVisible = false) {
  const micBtn = document.getElementById('micBtn');
  const bar = document.getElementById('voiceStatusBar');
  const textEl = document.getElementById('voiceStatusText');
  const stopBtn = document.getElementById('stopVoiceBtn');

  micBtn.classList.toggle('recording', listening);
  micBtn.textContent = listening ? '⏹️' : '🎤';
  bar.classList.toggle('hidden', !listening && !keepVisible);
  stopBtn.classList.toggle('hidden', !listening);
  if (statusText) textEl.textContent = statusText;
}

/**
 * Requests microphone access once via `getUserMedia` so the browser always
 * shows the permission prompt clearly and releases the hardware immediately
 * before `SpeechRecognition` starts.
 * @returns {Promise<{ok: boolean, error?: string}>}
 */
async function ensureMicPermission() {
  if (!window.isSecureContext) {
    return {
      ok: false,
      error: 'Microphone requires http://localhost:8000 or https:// (not a raw LAN IP or file:// URL).',
    };
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return { ok: true }; // Let SpeechRecognition handle permission itself
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach((t) => t.stop());
    return { ok: true };
  } catch (err) {
    if (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError') {
      return {
        ok: false,
        error: 'Microphone blocked! Click the lock/tune icon in your browser address bar → Allow Microphone → try again.',
      };
    }
    if (err.name === 'NotFoundError' || err.name === 'DevicesNotFoundError') {
      return { ok: false, error: 'No microphone found. Plug in or enable a microphone in Windows Sound Settings.' };
    }
    return { ok: false, error: `Could not access microphone: ${err.message}` };
  }
}

/**
 * Starts or stops English/Hinglish microphone dictation using Web Speech API.
 * Includes explicit mic permission prompt, `en-IN` -> `en-US` fallback,
 * `try/catch` around `rec.start()`, interim-transcript recovery, and clear
 * persistent error guidance inside the voice status bar.
 * @param {string|null} [overrideLang=null] - Optional fallback locale code.
 */
async function toggleVoiceInput(overrideLang = null) {
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    const msg = 'Speech recognition is not supported in this browser. Please open http://localhost:8000 in Google Chrome or Microsoft Edge.';
    setVoiceUi(false, msg, true);
    showToast(msg, 'error');
    return;
  }

  // Clicking mic while already listening stops & processes whatever was spoken
  if (state.recognition && !overrideLang) {
    try {
      state.recognition.stop();
    } catch {
      state.recognition = null;
      setVoiceUi(false);
    }
    return;
  }

  if (!overrideLang) {
    setVoiceUi(true, 'Requesting microphone permission...');
    const perm = await ensureMicPermission();
    if (!perm.ok) {
      setVoiceUi(false, perm.error, true);
      showToast(perm.error, 'error');
      return;
    }
  }

  const chosenLang = overrideLang || document.getElementById('voiceLangSelect')?.value || 'en-IN';
  const rec = new SpeechRec();
  rec.lang = chosenLang;
  rec.interimResults = true;
  rec.maxAlternatives = 1;
  rec.continuous = false;
  state.recognition = rec;

  const langLabel = chosenLang === 'hi-IN' ? 'Hinglish' : chosenLang === 'en-US' ? 'English (US)' : 'English (India)';
  setVoiceUi(true, `Starting ${langLabel} mic...`);

  let finalTranscript = '';
  let latestTranscript = '';
  let retryingFallback = false;
  let hadError = false;

  rec.onstart = () => {
    setVoiceUi(true, `Listening in ${langLabel}... speak now (e.g. "Suggest mild food under 300")`);
  };

  rec.onspeechstart = () => {
    setVoiceUi(true, `Hearing you in ${langLabel}...`);
  };

  rec.onresult = (event) => {
    let interim = '';
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const piece = event.results[i][0].transcript;
      if (event.results[i].isFinal) finalTranscript += ` ${piece}`;
      else interim += ` ${piece}`;
    }
    latestTranscript = (finalTranscript || interim).replace(/\s+/g, ' ').trim();
    document.getElementById('chatInput').value = latestTranscript;
    if (latestTranscript) {
      setVoiceUi(true, `Heard: "${latestTranscript}"`);
    }
  };

  rec.onerror = (evt) => {
    hadError = true;
    console.warn('[Voice] SpeechRecognition error:', evt.error, evt.message);
    if (evt.error === 'language-not-supported' && chosenLang === 'en-IN') {
      retryingFallback = true;
      state.recognition = null;
      toggleVoiceInput('en-US');
      return;
    }
    const messages = {
      'no-speech': 'No speech detected. Check your mic volume and try speaking clearly.',
      'not-allowed': 'Microphone access blocked. Allow mic in browser address bar → reload page.',
      'service-not-allowed': 'Browser speech service is blocked (common in Brave/offline mode). Use Google Chrome or Microsoft Edge online.',
      'audio-capture': 'No microphone detected. Check Windows Sound Settings → Input device.',
      'network': 'Speech recognition needs internet access (Chrome/Edge sends audio to browser speech service).',
      'aborted': 'Listening stopped.',
    };
    const msg = messages[evt.error] || `Voice error: ${evt.error}`;
    setVoiceUi(false, msg, evt.error !== 'aborted');
    if (evt.error !== 'aborted') showToast(msg, 'error');
  };

  rec.onend = () => {
    if (retryingFallback) return;
    state.recognition = null;
    if (!hadError) setVoiceUi(false);

    // Recover spoken words whether browser finalized them or kept them in interim
    const text = (finalTranscript.trim() || latestTranscript || '').trim();
    if (!text) return;

    setVoiceUi(false);
    document.getElementById('chatInput').value = '';
    if (handleEnglishVoiceCommand(text)) return;
    switchTab('chat');
    sendChatMessage(text);
  };

  try {
    rec.start();
  } catch (err) {
    state.recognition = null;
    const msg = `Could not start voice recognition: ${err.message}`;
    setVoiceUi(false, msg, true);
    showToast(msg, 'error');
  }
}

// ===========================================================================
// Time-of-Day & Live Weather Context Banner
// ===========================================================================

/**
 * Fetches live local weather + IST meal period from `/api/suggestions/context`
 * and updates the banner at the top of Genie Chat.
 */
async function loadContextBanner() {
  if (!state.user) return;
  const res = await apiFetch('/api/suggestions/context');
  const ctx = res.data?.context;
  if (!ctx) return;
  document.getElementById('contextText').textContent = `${ctx.badge} — ${ctx.reason_en}`;
  document.getElementById('contextBanner').classList.remove('hidden');
}

// ===========================================================================
// Group Orders (Shared Link + Live SSE + Per-Person Bill Split)
// ===========================================================================

/**
 * Opens the Group Order modal in either Create Mode or Active Room Mode.
 */
async function openGroupModal() {
  document.getElementById('groupModal').classList.remove('hidden');
  if (state.activeGroupId) {
    await loadGroupRoom(state.activeGroupId);
    return;
  }

  document.getElementById('createGroupForm').classList.remove('hidden');
  document.getElementById('activeGroupView').classList.add('hidden');

  if (!state.user) {
    showToast('Sign in as host to create a group order (friends can join via link without signing in!).', 'info');
    document.getElementById('groupModal').classList.add('hidden');
    openAuthModal('login');
    return;
  }

  const res = await apiFetch('/api/restaurants?city=all&only_open=true&limit=120');
  const select = document.getElementById('groupRestaurantSelect');
  const restaurants = res.data?.restaurants || [];
  select.innerHTML = restaurants
    .map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.name)} (${escapeHtml(r.city)})</option>`)
    .join('');
  if (state.cart?.restaurant_id && [...select.options].some((o) => o.value === state.cart.restaurant_id)) {
    select.value = state.cart.restaurant_id;
  }
}

/**
 * Creates a new shared GroupOrder via `POST /api/group-orders` and opens its live room.
 * @param {Event} e - Form submit event.
 */
async function createGroupOrder(e) {
  e.preventDefault();
  const payload = {
    title: document.getElementById('groupTitleInput').value.trim() || 'Friends Feast',
    restaurant_id: document.getElementById('groupRestaurantSelect').value,
  };
  const res = await apiFetch('/api/group-orders', { method: 'POST', body: JSON.stringify(payload) });
  if (!res.data?.ok) {
    showToast(res.data?.error || 'Could not create group order.', 'error');
    return;
  }
  state.activeGroupId = res.data.group.id;
  await loadGroupRoom(state.activeGroupId);
  showToast(`Group ${state.activeGroupId} created! Share the link with friends.`, 'success');
}

/**
 * Fetches a shared group room publicly (works for friends WITHOUT logging in!)
 * and connects to its live SSE stream.
 * @param {string} groupId - Group code like 'GRP-A1B2C3'.
 */
async function loadGroupRoom(groupId) {
  const resp = await fetch(`/api/group-orders/${encodeURIComponent(groupId)}`);
  const data = await resp.json().catch(() => ({}));
  if (!data.ok) {
    showToast(data.error || 'Group order not found.', 'error');
    return;
  }

  state.activeGroupId = data.group.id;
  document.getElementById('createGroupForm').classList.add('hidden');
  document.getElementById('activeGroupView').classList.remove('hidden');
  document.getElementById('groupModal').classList.remove('hidden');

  const shareUrl = `${window.location.origin}/?group=${data.group.id}`;
  document.getElementById('groupShareUrl').value = shareUrl;
  document.getElementById('groupModalTitle').textContent = `👥 ${data.group.title}`;
  document.getElementById('groupModalMeta').textContent = `${data.restaurant.name} (${data.restaurant.city}) • Hosted by ${data.group.host_name}`;

  const memberInput = document.getElementById('groupMemberName');
  if (!memberInput.value && state.user?.name) memberInput.value = state.user.name;

  // Render restaurant menu for friends to click Add
  const menuList = document.getElementById('groupMenuList');
  menuList.innerHTML = (data.menu || []).map((d) => `
    <div class="group-menu-row">
      <div>
        <strong>${escapeHtml(d.name)}</strong>
        <div class="muted-small">₹${d.price} • ${d.veg_type} • spice ${d.spice_level}/5</div>
      </div>
      <button type="button" class="btn btn-primary btn-sm group-add-btn" data-dish-id="${escapeHtml(d.id)}">Add</button>
    </div>
  `).join('');

  menuList.querySelectorAll('.group-add-btn').forEach((btn) => {
    btn.addEventListener('click', () => addGroupItem(data.group.id, btn.dataset.dishId));
  });

  renderGroupRoom(data.group);
  connectGroupStream(data.group.id);
}

/**
 * Adds a friend's dish to the shared group cart.
 * @param {string} groupId - Group code.
 * @param {string} dishId - Dish ID.
 */
async function addGroupItem(groupId, dishId) {
  const memberName = document.getElementById('groupMemberName').value.trim();
  if (!memberName) {
    showToast('Please enter your name first!', 'info');
    document.getElementById('groupMemberName').focus();
    return;
  }
  const resp = await fetch(`/api/group-orders/${encodeURIComponent(groupId)}/items`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ member_name: memberName, dish_id: dishId, quantity: 1 }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!data.ok) {
    showToast(data.error || 'Could not add item.', 'error');
    return;
  }
  renderGroupRoom(data.group);
  showToast(`Added for ${memberName}!`, 'success');
}

/**
 * Connects to `/api/group-orders/{id}/stream` so everyone sees items appear live!
 * @param {string} groupId - Group code.
 */
function connectGroupStream(groupId) {
  if (state.groupEventSource) state.groupEventSource.close();
  const es = new EventSource(`/api/group-orders/${encodeURIComponent(groupId)}/stream`);
  es.onmessage = (evt) => {
    const group = JSON.parse(evt.data);
    renderGroupRoom(group);
    if (group.status === 'PLACED') es.close();
  };
  state.groupEventSource = es;
}

/**
 * Renders the live shared cart, per-person bill split, and Host Place button.
 * @param {object} group - GroupOrder snapshot.
 */
function renderGroupRoom(group) {
  state.activeGroup = group;
  document.getElementById('groupCodeLabel').textContent = group.id;
  document.getElementById('groupStatusBadge').textContent = group.status;
  document.getElementById('groupItemCount').textContent = String(group.item_count || 0);

  const itemsList = document.getElementById('groupItemsList');
  if (!group.items || group.items.length === 0) {
    itemsList.innerHTML = '<div class="empty-state" style="padding:16px;">No items yet — add yours or share the link!</div>';
  } else {
    itemsList.innerHTML = group.items.map((item) => `
      <div class="group-item-row">
        <div>
          <strong>${escapeHtml(item.member_name)}</strong>: ${item.quantity}× ${escapeHtml(item.dish_name)}
          <div class="muted-small">₹${item.price * item.quantity}</div>
        </div>
        ${group.status === 'OPEN' ? `<button type="button" class="btn btn-ghost btn-sm group-rm-btn" data-item-id="${item.id}">✕</button>` : ''}
      </div>
    `).join('');

    itemsList.querySelectorAll('.group-rm-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const resp = await fetch(`/api/group-orders/${encodeURIComponent(group.id)}/items/${btn.dataset.itemId}`, { method: 'DELETE' });
        const data = await resp.json().catch(() => ({}));
        if (data.ok) renderGroupRoom(data.group);
      });
    });
  }

  // Per-person split summary
  const splitBox = document.getElementById('groupSplitBox');
  const entries = Object.entries(group.per_member_subtotal || {});
  if (entries.length > 0) {
    splitBox.classList.remove('hidden');
    splitBox.innerHTML = `<strong>Per-person split:</strong><br/>` +
      entries.map(([name, amt]) => `${escapeHtml(name)}: <strong>₹${amt}</strong>`).join(' • ');
  } else {
    splitBox.classList.add('hidden');
  }

  document.getElementById('groupTotalBox').innerHTML = `
    <div><span>Subtotal</span><span>₹${group.subtotal}</span></div>
    <div><span>Delivery</span><span>${group.delivery_fee === 0 && group.subtotal > 0 ? 'FREE' : `₹${group.delivery_fee}`}</span></div>
    <div><span>GST (5%)</span><span>₹${group.gst}</span></div>
    <div class="total-row"><span>Group Total</span><span>₹${group.total}</span></div>
  `;

  const isHost = state.user && group.host_user_id === state.user.id;
  const placeBtn = document.getElementById('placeGroupOrderBtn');
  placeBtn.classList.toggle('hidden', !(isHost && group.status === 'OPEN' && group.items?.length > 0));
  placeBtn.textContent = group.total > 2000
    ? `Place Group Order (₹${group.total} — > ₹2,000 gate)`
    : `Place Group Order (₹${group.total})`;
}

/**
 * Host finalizes the shared group order (honors ₹2,000 extra confirmation gate).
 * @param {boolean} highValueConfirmed - Whether the host confirmed total > ₹2,000.
 */
async function placeActiveGroupOrder(highValueConfirmed = false) {
  if (!state.activeGroupId) return;
  const res = await apiFetch(`/api/group-orders/${encodeURIComponent(state.activeGroupId)}/place`, {
    method: 'POST',
    body: JSON.stringify({ high_value_confirmed: highValueConfirmed }),
  });

  if (res.data?.requires_high_value_confirmation && !highValueConfirmed) {
    if (window.confirm(`Group order total is ₹${res.data.total}, which is above ₹2,000. Confirm placing this group order?`)) {
      return placeActiveGroupOrder(true);
    }
    return;
  }
  if (!res.data?.ok) {
    showToast(res.data?.error || 'Could not place group order.', 'error');
    return;
  }
  renderGroupRoom(res.data.group);
  document.getElementById('groupModal').classList.add('hidden');
  trackOrderLive(res.data.order);
  appendChatNotice(`👥 Group order **${res.data.group.id}** placed as **${res.data.order.id}** (Total: ₹${res.data.order.total})!`);
  showToast(`Group order placed (${res.data.order.id})!`, 'success');
}

// Bootstrap app & auto-open shared group link if `?group=GRP-XXXX` is in URL
initEvents();
hydrateSession().then(() => {
  const params = new URLSearchParams(window.location.search);
  const groupParam = params.get('group');
  if (groupParam) loadGroupRoom(groupParam);
});
