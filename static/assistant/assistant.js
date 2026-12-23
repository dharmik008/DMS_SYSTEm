/* Caryanams AI Search Assistant — chat panel.
 *
 * Loaded by templates/assistant/_widget.html, which only renders it for
 * accounts the assistant is switched on for. Settings come from the
 * #cya-config JSON block. The conversation is kept in sessionStorage, so it
 * survives moving between DMS pages and is gone when the tab is closed.
 *
 * Text from the server is only ever inserted with textContent; the only markup
 * built from strings is the fixed icon set below.
 *
 * Each question carries the page the dealer is on (location.pathname) so the
 * answer can use it ("what can I do here?", "this car"); the server matches it
 * against its own routes and still checks every record against the signed-in
 * account. A change is only ever made after the dealer presses Confirm on its
 * preview; the button posts the preview's one-time id to config.confirmEndpoint.
 */
(function () {
  'use strict';

  var configNode = document.getElementById('cya-config');
  if (!configNode || window.__caryanamsAssistant) return;
  window.__caryanamsAssistant = true;

  var config;
  try {
    config = JSON.parse(configNode.textContent);
  } catch (err) {
    return;
  }

  var MAX_HISTORY = 40;
  var MAX_LENGTH = 300;
  var NAVIGATE_DELAY_MS = 650;
  var PREFILL_TTL_MS = 10 * 60 * 1000;

  var ICONS = {
    spark: '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2.5l1.9 5.2a2 2 0 0 0 1.2 1.2l5.2 1.9-5.2 1.9a2 2 0 0 0-1.2 1.2L12 19.1l-1.9-5.2a2 2 0 0 0-1.2-1.2L3.7 10.8l5.2-1.9a2 2 0 0 0 1.2-1.2z"/><path d="M19 15.5l.8 2.1 2.2.9-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.9z" opacity=".7"/></svg>',
    // Launcher emblem: glowing sphere with a crystal inside and a tilted orbit ring.
    orb: '<svg width="32" height="32" viewBox="0 0 32 32" fill="none" aria-hidden="true">' +
      '<defs>' +
      '<radialGradient id="cya-orb-core" cx="50%" cy="45%" r="55%"><stop offset="0" stop-color="#ffffff"/><stop offset=".45" stop-color="#ff6fbd"/><stop offset="1" stop-color="#7a0848"/></radialGradient>' +
      '<linearGradient id="cya-orb-ring" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#ffc2e2"/></linearGradient>' +
      '</defs>' +
      '<circle class="cya-orb-outer" cx="16" cy="16" r="14.2" stroke="url(#cya-orb-ring)" stroke-width=".8" opacity=".75"/>' +
      '<circle cx="6.5" cy="7.5" r="1.1" fill="#ffffff"/><circle cx="25.8" cy="24.5" r="1.1" fill="#ffe4f2"/>' +
      '<circle cx="16" cy="16" r="9.6" fill="url(#cya-orb-core)" stroke="#ffffff" stroke-width="1.3"/>' +
      '<g stroke="#ffffff" stroke-width=".9" stroke-linejoin="round">' +
      '<path d="M16 10.2l5 2.9v5.8l-5 2.9-5-2.9v-5.8z" fill="#ffffff" fill-opacity=".3"/>' +
      '<path d="M11 13.1l5 2.9 5-2.9M16 16v5.8" opacity=".8"/>' +
      '</g>' +
      '<g class="cya-orb-orbit">' +
      '<ellipse cx="16" cy="16" rx="15" ry="4.6" transform="rotate(-14 16 16)" stroke="url(#cya-orb-ring)" stroke-width="1.3"/>' +
      '<circle cx="7.6" cy="19.4" r="1.3" fill="#ffffff"/><circle cx="24.6" cy="12.8" r="1.3" fill="#ffffff"/>' +
      '</g></svg>',
    close: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>',
    clear: '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/></svg>',
    send: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h13M13 6l6 6-6 6"/></svg>',
    lock: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>',
    flask: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 3h6M10 3v6L4.5 18.5A2 2 0 0 0 6.2 21.5h11.6a2 2 0 0 0 1.7-3L14 9V3"/></svg>',
    car: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 17h14M5 17a2 2 0 1 0 4 0M15 17a2 2 0 1 0 4 0M3 17v-4l2-5h14l2 5v4"/></svg>',
    phone: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8 9.8a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2z"/></svg>'
  };

  // ── State ──────────────────────────────────────────────────────────────
  var state = loadState();
  var busy = false;

  function loadState() {
    try {
      var saved = JSON.parse(window.sessionStorage.getItem(config.storageKey) || 'null');
      if (saved && Array.isArray(saved.messages)) return { open: !!saved.open, messages: saved.messages };
    } catch (err) { /* private mode or corrupt entry: start fresh */ }
    return { open: false, messages: [] };
  }

  function saveState() {
    state.messages = state.messages.slice(-MAX_HISTORY);
    try {
      window.sessionStorage.setItem(config.storageKey, JSON.stringify(state));
    } catch (err) { /* storage full or blocked: the chat still works for this page */ }
  }

  // ── DOM helpers ────────────────────────────────────────────────────────
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function icon(name) {
    var holder = document.createElement('span');
    holder.innerHTML = ICONS[name];
    return holder.firstChild;
  }

  function isLocalUrl(url) {
    return typeof url === 'string' && url.charAt(0) === '/' && url.charAt(1) !== '/' && url.charAt(1) !== '\\';
  }

  function pill(status) {
    if (!status || !status.label) return null;
    return el('span', 'cya-pill cya-tone-' + (status.tone || 'neutral'), status.label);
  }

  function appendAll(parent, children) {
    children.forEach(function (child) { if (child) parent.appendChild(child); });
    return parent;
  }

  // ── Shell ──────────────────────────────────────────────────────────────
  var root = el('div', 'cya');
  root.setAttribute('data-theme', config.theme === 'dark' ? 'dark' : 'light');

  var launcher = el('button', 'cya-launcher');
  launcher.type = 'button';
  launcher.setAttribute('aria-label', 'Open the Caryanams AI assistant');
  launcher.setAttribute('aria-expanded', 'false');
  var orb = icon('orb');
  orb.setAttribute('class', 'cya-orb');
  launcher.title = 'Ask AI';
  appendAll(launcher, [orb, el('span', 'cya-launcher-dot')]);

  // A div, not a section: the DMS pads every <section> on phones (responsive.css).
  var panel = el('div', 'cya-panel');
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-label', 'Caryanams AI assistant');
  panel.hidden = true;

  var head = el('header', 'cya-head');
  var avatar = el('span', 'cya-avatar');
  avatar.appendChild(icon('spark'));
  var sub = el('div', 'cya-sub');
  appendAll(sub, [el('span', 'cya-live'), el('span', 'cya-sub-text', 'Inventory · Leads · Customers · Sales')]);
  if (config.sandbox) sub.appendChild(el('span', 'cya-badge', 'Test data'));
  var titleBlock = appendAll(el('div'), [el('div', 'cya-title', 'Caryanams Assistant'), sub]);
  var clearButton = el('button', 'cya-icon-btn');
  clearButton.type = 'button';
  clearButton.title = 'Clear chat';
  clearButton.setAttribute('aria-label', 'Clear chat');
  clearButton.appendChild(icon('clear'));
  var closeButton = el('button', 'cya-icon-btn');
  closeButton.type = 'button';
  closeButton.title = 'Close';
  closeButton.setAttribute('aria-label', 'Close assistant');
  closeButton.appendChild(icon('close'));
  appendAll(head, [
    appendAll(el('div', 'cya-head-id'), [avatar, titleBlock]),
    appendAll(el('div', 'cya-head-actions'), [clearButton, closeButton])
  ]);

  var log = el('div', 'cya-log');
  log.setAttribute('role', 'log');
  log.setAttribute('aria-live', 'polite');

  var form = el('form', 'cya-form');
  form.setAttribute('autocomplete', 'off');
  var input = el('input', 'cya-input');
  input.type = 'text';
  input.maxLength = MAX_LENGTH;
  input.placeholder = config.writes ? 'Search, ask how, or make a change…' : 'Ask about cars, leads, customers or deals…';
  input.setAttribute('aria-label', 'Message the assistant');
  var sendButton = el('button', 'cya-send');
  sendButton.type = 'submit';
  sendButton.setAttribute('aria-label', 'Send');
  sendButton.appendChild(icon('send'));
  appendAll(form, [input, sendButton]);

  var foot = el('div', 'cya-foot');
  appendAll(foot, [icon('lock'), el('span', null, config.writes
    ? 'Nothing changes until you press Confirm · answers come from your DMS records'
    : 'Read-only · answers come from your DMS records')]);

  appendAll(panel, [head, log, form, foot]);
  appendAll(root, [launcher, panel]);
  document.body.appendChild(root);

  // ── Rendering ──────────────────────────────────────────────────────────
  function scrollToEnd() {
    log.scrollTop = log.scrollHeight;
  }

  function renderWelcome() {
    if (config.sandbox) {
      var banner = el('div', 'cya-banner');
      appendAll(banner, [icon('flask'), el('span', null,
        'Test mode: answers use dummy records, never your live customers, cars or deals.')]);
      log.appendChild(banner);
    }
    var msg = el('div', 'cya-msg cya-msg--bot is-restored');
    var bubble = el('div', 'cya-bubble');
    var hello = config.name ? 'Hi ' + config.name + ', how can I help?' : 'How can I help?';
    appendAll(bubble, [
      el('p', 'cya-welcome-title', hello),
      el('p', 'cya-text', config.writes
        ? 'Ask in plain words — I’ll search your records, explain a page, open it, or prepare a change for you to confirm.'
        : 'Ask in plain words — I’ll search your records, explain a page or open the right one.')
    ]);
    msg.appendChild(bubble);
    if (config.suggestions && config.suggestions.length) msg.appendChild(renderSuggestions(config.suggestions));
    log.appendChild(msg);
  }

  function renderSuggestions(items) {
    var row = el('div', 'cya-suggestions');
    items.forEach(function (text) {
      var chip = el('button', 'cya-suggestion', text);
      chip.type = 'button';
      chip.addEventListener('click', function () { ask(text); });
      row.appendChild(chip);
    });
    return row;
  }

  function renderUnderstood(items) {
    var row = el('div', 'cya-understood');
    row.setAttribute('aria-label', 'What I understood');
    items.forEach(function (item) {
      var chip = el('span', 'cya-chip');
      appendAll(chip, [el('span', null, item.label), el('b', null, item.value)]);
      row.appendChild(chip);
    });
    return row;
  }

  function renderLinks(links) {
    var row = el('div', 'cya-links');
    var preview = null;
    (links || []).forEach(function (link, index) {
      var button;
      var className = 'cya-btn' + (index === 0 ? ' cya-btn--solid' : '');
      if (isLocalUrl(link.url)) {
        button = el('a', className, link.label);
        button.href = link.url;
      } else if (link.preview) {
        button = el('button', className, link.label);
        button.type = 'button';
        button.title = 'Test record';
        button.addEventListener('click', function () {
          if (!preview) {
            preview = el('div', 'cya-preview');
            row.parentNode.appendChild(preview);
          }
          preview.textContent = '';
          appendAll(preview, [
            el('span', null, 'Test record — in live mode “' + link.label + '” opens '),
            el('code', null, link.preview)
          ]);
        });
      }
      if (button) row.appendChild(button);
    });
    return row.childNodes.length ? row : null;
  }

  function specs(values) {
    var row = el('div', 'cya-specs');
    values.forEach(function (value) { if (value) row.appendChild(el('span', null, value)); });
    return row.childNodes.length ? row : null;
  }

  function vehicleCard(card) {
    var node = el('article', 'cya-card');
    var media = el('div', 'cya-card-media');
    var img = el('img');
    img.loading = 'lazy';
    img.alt = [card.year, card.title].filter(Boolean).join(' ');
    img.src = isLocalUrl(card.image) ? card.image : (config.fallbackImage || '');
    img.addEventListener('error', function onError() {
      img.removeEventListener('error', onError);
      if (config.fallbackImage) img.src = config.fallbackImage;
    });
    media.appendChild(img);

    var body = el('div', 'cya-card-body');
    var top = el('div', 'cya-card-top');
    appendAll(top, [el('h4', 'cya-card-title', [card.year, card.title].filter(Boolean).join(' ')), pill(card.status)]);
    body.appendChild(top);
    var subline = [card.variant, card.color, card.condition].filter(Boolean).join(' · ');
    if (subline) body.appendChild(el('div', 'cya-card-sub', subline));
    if (card.price) body.appendChild(el('div', 'cya-price', card.price));
    appendAll(body, [specs([card.km, card.fuel, card.transmission])]);
    if (card.registration) body.appendChild(el('span', 'cya-reg', card.registration));
    if (card.extras && card.extras.length) body.appendChild(el('div', 'cya-meta', card.extras.join(' · ')));
    if (card.dealer) body.appendChild(el('div', 'cya-owner', 'Dealer: ' + card.dealer));

    node.appendChild(appendAll(el('div', 'cya-card-row'), [media, body]));
    appendAll(node, [renderLinks(card.links)]);
    return node;
  }

  function personHeader(initialText, title, subtitle, status) {
    var top = el('div', 'cya-card-top');
    var person = el('div', 'cya-person');
    var text = el('div');
    appendAll(text, [el('h4', 'cya-card-title', title), subtitle ? el('div', 'cya-card-sub', subtitle) : null]);
    appendAll(person, [el('span', 'cya-initial', (initialText || '?').charAt(0).toUpperCase()), text]);
    return appendAll(top, [person, pill(status)]);
  }

  function lineWithIcon(iconName, text) {
    var row = el('div', 'cya-specs');
    var span = el('span');
    appendAll(span, [icon(iconName), document.createTextNode(text)]);
    row.appendChild(span);
    return row;
  }

  function leadCard(card) {
    var node = el('article', 'cya-card');
    node.appendChild(personHeader(card.name, card.name, card.created, card.stage));
    if (card.vehicle) node.appendChild(lineWithIcon('car', card.vehicle));
    if (card.phone) node.appendChild(lineWithIcon('phone', card.phone));
    var meta = [card.source && 'Source: ' + card.source, card.agent ? 'Agent: ' + card.agent : 'Unassigned',
      card.budget && 'Budget ' + card.budget, card.city].filter(Boolean).join(' · ');
    node.appendChild(el('div', 'cya-meta', meta));
    if (card.follow_up) {
      node.appendChild(el('div', 'cya-meta' + (card.overdue ? ' cya-overdue' : ''),
        (card.overdue ? 'Follow-up overdue: ' : 'Follow-up: ') + card.follow_up));
    }
    if (card.note) node.appendChild(el('div', 'cya-quote', card.note));
    if (card.dealer) node.appendChild(el('div', 'cya-owner', 'Dealer: ' + card.dealer));
    appendAll(node, [renderLinks(card.links)]);
    return node;
  }

  function dealCard(card) {
    var node = el('article', 'cya-card');
    node.appendChild(personHeader(card.customer, card.customer, (card.is_sale ? 'Sale ' : 'Deal ') + card.ref + (card.date ? ' · ' + card.date : ''), card.status));
    if (card.vehicle) node.appendChild(lineWithIcon('car', card.vehicle));
    if (card.amount) {
      var price = el('div', 'cya-price', card.amount);
      if (card.total) price.appendChild(el('small', null, card.total + ' with GST'));
      node.appendChild(price);
    }
    if (card.balance) node.appendChild(el('div', 'cya-meta', 'Booking ' + card.booking + ' · balance ' + card.balance));
    var row = specs([card.payment, card.agent && 'Agent: ' + card.agent, card.delivered && 'Delivered ' + card.delivered]);
    if (card.documents && card.documents.label) {
      row = row || el('div', 'cya-specs');
      var docs = el('span');
      appendAll(docs, [document.createTextNode('Documents '), pill(card.documents)]);
      row.appendChild(docs);
    }
    appendAll(node, [row]);
    if (card.phone) node.appendChild(lineWithIcon('phone', card.phone));
    if (card.dealer) node.appendChild(el('div', 'cya-owner', 'Dealer: ' + card.dealer));
    appendAll(node, [renderLinks(card.links)]);
    return node;
  }

  function rowsTable(rows) {
    var table = el('dl', 'cya-rows');
    (rows || []).forEach(function (row) {
      appendAll(table, [el('dt', null, row.label), el('dd', null, row.value)]);
    });
    return table;
  }

  function list(items, ordered) {
    var node = el(ordered ? 'ol' : 'ul', 'cya-list');
    items.forEach(function (item) { node.appendChild(el('li', null, item)); });
    return node;
  }

  function customerCard(card) {
    var node = el('article', 'cya-card');
    node.appendChild(personHeader(card.name, card.name, card.city || null, null));
    if (card.phone) node.appendChild(lineWithIcon('phone', card.phone + (card.email ? ' · ' + card.email : '')));
    if (card.tags && card.tags.length) appendAll(node, [specs(card.tags)]);
    if (card.lines && card.lines.length) node.appendChild(list(card.lines, false));
    if (card.dealer) node.appendChild(el('div', 'cya-owner', 'Dealer: ' + card.dealer));
    appendAll(node, [renderLinks(card.links)]);
    return node;
  }

  function detailsCard(card) {
    var node = el('article', 'cya-card cya-card--details');
    var top = el('div', 'cya-card-top');
    appendAll(top, [el('h4', 'cya-card-title', card.title), pill(card.status)]);
    node.appendChild(top);
    if (isLocalUrl(card.image)) {
      var img = el('img', 'cya-details-img');
      img.loading = 'lazy';
      img.alt = card.title;
      img.src = card.image;
      node.appendChild(img);
    }
    (card.sections || []).forEach(function (section) {
      var block = el('section', 'cya-section');
      appendAll(block, [el('h5', null, section.title), rowsTable(section.rows)]);
      node.appendChild(block);
    });
    appendAll(node, [renderLinks(card.links)]);
    return node;
  }

  function guideCard(card) {
    var node = el('article', 'cya-card cya-card--guide');
    node.appendChild(el('h4', 'cya-card-title', card.title));
    if (card.subtitle) node.appendChild(el('div', 'cya-card-sub', card.subtitle));
    if (card.text) node.appendChild(el('p', 'cya-text', card.text));
    if (card.steps && card.steps.length) node.appendChild(list(card.steps, true));
    if (card.items && card.items.length) {
      if (card.heading) node.appendChild(el('h5', 'cya-heading', card.heading));
      node.appendChild(list(card.items, false));
    }
    if (card.next && card.next.length) {
      node.appendChild(el('h5', 'cya-heading', 'Then'));
      node.appendChild(list(card.next, false));
    }
    (card.notes || []).forEach(function (note) { node.appendChild(el('div', 'cya-quote', note)); });
    return node;
  }

  function previewCard(card) {
    var node = el('article', 'cya-card cya-card--preview');
    node.appendChild(el('h4', 'cya-card-title', card.title));
    node.appendChild(rowsTable(card.rows));
    (card.warnings || []).forEach(function (warning) { node.appendChild(el('div', 'cya-warning', warning)); });
    appendAll(node, [renderLinks(card.links)]);
    return node;
  }

  var CARD_RENDERERS = {
    vehicle: vehicleCard, lead: leadCard, deal: dealCard, customer: customerCard,
    details: detailsCard, guide: guideCard, preview: previewCard
  };

  function renderCards(cards) {
    var list = el('div', 'cya-cards');
    cards.forEach(function (card) {
      var render = CARD_RENDERERS[card.type];
      if (render) list.appendChild(render(card));
    });
    return list;
  }

  function renderActions(actions, prefill) {
    var row = el('div', 'cya-actions');
    actions.forEach(function (action) {
      if (!isLocalUrl(action.url)) return;
      var link = el('a', 'cya-action' + (action.kind === 'secondary' ? ' cya-action--secondary' : ''), action.label);
      link.href = action.url;
      if (prefill && prefill.url === action.url) {
        link.addEventListener('click', function () { storePrefill(prefill); });
      }
      row.appendChild(link);
    });
    return row.childNodes.length ? row : null;
  }

  // ── Confirm / Cancel on a previewed change ─────────────────────────────
  function renderConfirm(entry) {
    var confirm = entry.data.confirm;
    var row = el('div', 'cya-confirm');
    if (confirm.done) {
      row.appendChild(el('span', 'cya-confirm-done', confirm.done));
      return row;
    }
    var yes = el('button', 'cya-btn cya-btn--solid', confirm.button || 'Confirm');
    var no = el('button', 'cya-btn', confirm.cancel || 'Cancel');
    yes.type = no.type = 'button';
    function decide(decision) {
      if (busy || !config.confirmEndpoint) return;
      yes.disabled = no.disabled = true;
      sendDecision(entry, decision);
    }
    yes.addEventListener('click', function () { decide('confirm'); });
    no.addEventListener('click', function () { decide('cancel'); });
    appendAll(row, [yes, no]);
    return row;
  }

  function sendDecision(entry, decision) {
    setBusy(true);
    var typing = showTyping(decision === 'confirm' ? 'Saving…' : 'Cancelling…');
    post(config.confirmEndpoint, { id: entry.data.confirm.id, decision: decision })
      .then(function (result) {
        typing.remove();
        setBusy(false);
        // The preview can be used once, whatever happened.
        entry.data.confirm.done = result.role === 'bot'
          ? (decision === 'confirm' ? 'Confirmed' : 'Cancelled')
          : 'Not saved';
        state.messages.push(result);
        saveState();
        renderAll();
        finish(result);
      });
  }

  function renderMessage(entry, restored) {
    var msg = el('div', 'cya-msg cya-msg--' + (entry.role === 'user' ? 'user' : entry.role === 'error' ? 'error' : 'bot'));
    if (restored) msg.classList.add('is-restored');
    var bubble = el('div', 'cya-bubble');
    msg.appendChild(bubble);

    if (entry.role === 'user' || entry.role === 'error') {
      bubble.textContent = entry.text;
      if (entry.role === 'error' && entry.link && isLocalUrl(entry.link.url)) {
        var links = el('div', 'cya-links');
        var button = el('a', 'cya-btn cya-btn--solid', entry.link.label);
        button.href = entry.link.url;
        links.appendChild(button);
        bubble.appendChild(links);
      }
    } else {
      var data = entry.data || {};
      bubble.appendChild(el('p', 'cya-text', data.text));
      if (data.note) bubble.appendChild(el('p', 'cya-note', data.note));
      if (data.understood && data.understood.length) bubble.appendChild(renderUnderstood(data.understood));
      if (data.cards && data.cards.length) msg.appendChild(renderCards(data.cards));
      if (data.confirm && data.confirm.id) msg.appendChild(renderConfirm(entry));
      if (data.actions && data.actions.length) appendAll(msg, [renderActions(data.actions, data.prefill)]);
      if (data.suggestions && data.suggestions.length) msg.appendChild(renderSuggestions(data.suggestions));
    }
    log.appendChild(msg);
    return msg;
  }

  function renderAll() {
    log.textContent = '';
    renderWelcome();
    state.messages.forEach(function (entry) { renderMessage(entry, true); });
    scrollToEnd();
  }

  function showTyping(label) {
    var msg = el('div', 'cya-msg cya-msg--bot');
    var bubble = el('div', 'cya-bubble');
    var typing = el('span', 'cya-typing');
    var dots = el('span', 'cya-dots');
    appendAll(dots, [el('i'), el('i'), el('i')]);
    appendAll(typing, [dots, el('span', null, label || 'Searching your records…')]);
    bubble.appendChild(typing);
    msg.appendChild(bubble);
    log.appendChild(msg);
    scrollToEnd();
    return msg;
  }

  function setBusy(value) {
    busy = value;
    sendButton.disabled = value;
    input.setAttribute('aria-busy', value ? 'true' : 'false');
    Array.prototype.forEach.call(log.querySelectorAll('.cya-suggestion'), function (chip) { chip.disabled = value; });
  }

  // ── Talking to the server ──────────────────────────────────────────────
  function errorEntry(text, link) {
    return { role: 'error', text: text, link: link || null };
  }

  function readResponse(response) {
    var type = response.headers.get('Content-Type') || '';
    if (type.indexOf('application/json') === -1) {
      // A sign-in redirect lands on an HTML page.
      return Promise.resolve(errorEntry('Your session has ended. Please sign in again.',
        { label: 'Reload page', url: window.location.pathname + window.location.search }));
    }
    return response.json().then(function (data) {
      if (response.ok && data && data.ok) return { role: 'bot', data: data };
      if (response.status === 404) return errorEntry('The assistant is switched off right now.');
      var text = (data && (data.message || data.error)) || 'Something went wrong. Please try again.';
      return errorEntry(text, data && data.redirect ? { label: 'Continue', url: data.redirect } : null);
    });
  }

  function ask(rawText) {
    var text = String(rawText || '').trim().slice(0, MAX_LENGTH);
    if (!text || busy) return;
    input.value = '';
    var userEntry = { role: 'user', text: text };
    state.messages.push(userEntry);
    saveState();
    var questionNode = renderMessage(userEntry, false);
    setBusy(true);
    var typing = showTyping();

    post(config.endpoint, { message: text, page: window.location.pathname })
      .then(function (entry) {
        typing.remove();
        setBusy(false);
        state.messages.push(entry);
        saveState();
        renderMessage(entry, false);
        // Show the answer from its start: the question at the top, cards below.
        log.scrollTop = Math.max(0, questionNode.offsetTop - 12);
        finish(entry);
      });
  }

  function post(url, body) {
    return window.fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'X-Requested-With': 'XMLHttpRequest'
      },
      body: JSON.stringify(body)
    })
      .then(readResponse)
      .catch(function () {
        return errorEntry('I can’t reach the server. Check your connection and try again.');
      });
  }

  function finish(entry) {
    var data = entry.role === 'bot' ? entry.data : null;
    var target = data && data.navigate && data.navigate.url;
    if (data && data.prefill && isLocalUrl(target)) storePrefill({ url: target, fields: data.prefill });
    if (isLocalUrl(target)) {
      window.setTimeout(function () { window.location.assign(target); }, NAVIGATE_DELAY_MS);
    } else {
      input.focus();
    }
  }

  // ── Filling in an existing DMS form (Add Vehicle) ──────────────────────
  // Only empty fields are filled; the dealer checks the form and saves it there.
  function storePrefill(prefill) {
    if (!prefill || !isLocalUrl(prefill.url) || !prefill.fields) return;
    try {
      window.sessionStorage.setItem(config.prefillKey, JSON.stringify({
        url: prefill.url, fields: prefill.fields, expires: Date.now() + PREFILL_TTL_MS
      }));
    } catch (err) { /* storage blocked: the form just opens empty */ }
  }

  function applyPrefill() {
    var saved;
    try {
      saved = JSON.parse(window.sessionStorage.getItem(config.prefillKey) || 'null');
    } catch (err) { return; }
    if (!saved || saved.url !== window.location.pathname) return;
    window.sessionStorage.removeItem(config.prefillKey);
    if (!saved.expires || saved.expires < Date.now() || typeof saved.fields !== 'object') return;
    var filled = [];
    Object.keys(saved.fields).forEach(function (name) {
      var field = document.querySelector('form [name="' + name.replace(/[^a-z_]/gi, '') + '"]');
      if (!field || field.type === 'file' || field.type === 'hidden') return;
      var value = String(saved.fields[name]);
      if (field.tagName === 'SELECT') {
        if (field.value) return;
        var wanted = value.toLowerCase();
        var match = Array.prototype.find.call(field.options, function (option) {
          return option.value.toLowerCase() === wanted || option.text.trim().toLowerCase() === wanted;
        });
        if (!match) return;
        field.value = match.value;
      } else {
        if (field.value && field.value !== '0') return;
        field.value = value;
      }
      field.dispatchEvent(new Event('input', { bubbles: true }));
      field.dispatchEvent(new Event('change', { bubbles: true }));
      filled.push(name.replace(/_/g, ' '));
    });
    if (!filled.length) return;
    state.messages.push({ role: 'bot', data: {
      text: 'I filled in: ' + filled.join(', ') + '. Check the form, add the 7 photos and press Save — nothing is saved until you do.'
    } });
    saveState();
  }

  // ── Open / close ───────────────────────────────────────────────────────
  function setOpen(open, focus) {
    state.open = open;
    saveState();
    panel.hidden = !open;
    root.classList.toggle('is-open', open);
    document.documentElement.classList.toggle('cya-lock', open);
    launcher.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      scrollToEnd();
      if (focus) input.focus();
    } else if (focus) {
      launcher.focus();
    }
  }

  launcher.addEventListener('click', function () { setOpen(true, true); });
  closeButton.addEventListener('click', function () { setOpen(false, true); });
  clearButton.addEventListener('click', function () {
    state.messages = [];
    saveState();
    renderAll();
    input.focus();
  });
  form.addEventListener('submit', function (event) {
    event.preventDefault();
    ask(input.value);
  });
  panel.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') setOpen(false, true);
  });

  applyPrefill();
  renderAll();
  if (state.open) setOpen(true, false);
})();
