/* Engine page (templates/credits/engine.html): tabs, the report dialog and live credits.
 *
 * The Engine app runs in the iframe and charges credits through its own server,
 * so this page asks the DMS for the latest state (GET ?format=json — read only)
 * every few seconds while it is visible, and at once when the Engine app posts
 * {source: 'caryanams-engine'} from its own origin. Nothing here charges credits.
 */
(function () {
  'use strict';

  var FAST_MS = 4000;      // while a request is running
  var SLOW_MS = 20000;
  var stateEl = document.getElementById('engineState');
  if (!stateEl) return;
  var state = JSON.parse(stateEl.textContent);
  var known = {};
  (state.recent || []).forEach(function (r) { known[r.id] = r.status; });

  // ── tabs ──────────────────────────────────────────────────────────────────
  var tabs = document.querySelectorAll('.en-tabs [role="tab"]');
  function showTab(name, updateUrl) {
    tabs.forEach(function (tab) {
      var on = tab.id === 't-' + name;
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
      document.getElementById(tab.getAttribute('aria-controls')).hidden = !on;
    });
    var frame = document.getElementById('engineFrame');
    if (name === 'engine' && frame && !frame.getAttribute('src') && frame.dataset.src) {
      frame.setAttribute('src', frame.dataset.src);      // load the Engine app only when it is shown
    }
    if (updateUrl && window.history.replaceState) {
      var url = new URL(window.location.href);
      if (name === 'history') url.searchParams.set('tab', 'history'); else url.search = '';
      window.history.replaceState(null, '', url);
    }
  }
  tabs.forEach(function (tab) {
    tab.addEventListener('click', function () { showTab(tab.id.slice(2), true); });
  });
  document.querySelectorAll('[data-open-tab]').forEach(function (link) {
    link.addEventListener('click', function (event) {
      event.preventDefault();
      showTab(link.dataset.openTab, true);
    });
  });

  // ── report dialog ─────────────────────────────────────────────────────────
  var dialog = document.getElementById('engineReport');
  if (dialog) {
    var closeDialog = function (event) {
      if (event) event.preventDefault();
      dialog.classList.remove('open');
      if (window.history.replaceState) window.history.replaceState(null, '', dialog.dataset.closeUrl);
    };
    dialog.querySelectorAll('[data-close-report]').forEach(function (el) { el.addEventListener('click', closeDialog); });
    dialog.addEventListener('click', function (event) { if (event.target === dialog) closeDialog(event); });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && dialog.classList.contains('open')) closeDialog(event);
    });
    var closeLink = dialog.querySelector('.modal-close');
    if (closeLink) closeLink.focus();
  }

  // ── live credits and latest requests ──────────────────────────────────────
  function setText(id, value) {
    var el = document.getElementById(id);
    if (el && value !== undefined && value !== null) el.textContent = value;
  }

  function badge(status, label) {
    var span = document.createElement('span');
    span.className = 'badge ' + ({success: 'badge-success', failed: 'badge-danger'}[status] || 'badge-warning');
    span.textContent = label;
    return span;
  }

  function creditsText(r) {
    if (r.status === 'processing') return r.credits_reserved + ' held';
    return r.credits_consumed + ' credit' + (r.credits_consumed === 1 ? '' : 's');
  }

  function renderRecent(items) {
    var box = document.getElementById('engineRecent');
    if (!box) return;
    box.textContent = '';
    if (!items.length) {
      var empty = document.createElement('div');
      empty.className = 'wl-empty';
      empty.textContent = 'No Engine requests yet. Each request appears here with the credits it used.';
      box.appendChild(empty);
      return;
    }
    items.forEach(function (r) {
      var row = document.createElement('a');
      row.className = 'en-recent-row';
      row.href = '?tab=history&report=' + encodeURIComponent(r.id);
      var main = document.createElement('span');
      main.className = 'en-recent-main';
      var title = document.createElement('b');
      title.textContent = r.title;
      var meta = document.createElement('small');
      meta.textContent = r.id + ' · ' + r.model + ' · ' + r.created_at;
      main.appendChild(title);
      main.appendChild(meta);
      var credits = document.createElement('span');
      credits.className = 'en-credits';
      credits.textContent = creditsText(r);
      row.appendChild(main);
      row.appendChild(badge(r.status, r.status_label));
      row.appendChild(credits);
      box.appendChild(row);
    });
  }

  function finishedSince(items) {
    return items.some(function (r) {
      return r.status !== 'processing' && known[r.id] !== r.status && (known[r.id] === 'processing' || known[r.id] === undefined);
    });
  }

  function announce(items, balance) {
    items.forEach(function (r) {
      var before = known[r.id];
      if (before === r.status || r.status === 'processing') return;
      if (!window.creditsToast) return;
      if (r.status === 'success') {
        window.creditsToast(r.id + ' · ' + r.operation + ': ' + r.credits_consumed + ' credit' +
                            (r.credits_consumed === 1 ? '' : 's') + ' used · balance ' + balance);
      } else {
        window.creditsToast(r.id + ' failed' + (r.credits_refunded ? ' — ' + r.credits_refunded + ' credits refunded' : ''), true);
      }
    });
    known = {};
    items.forEach(function (r) { known[r.id] = r.status; });
  }

  function apply(data) {
    setText('engineBalance', data.balance);
    setText('engineReserved', data.reserved);
    setText('engineUsed', data.totals.credits);
    setText('engineReports', data.totals.reports);
    setText('engineSuccess', data.totals.success);
    setText('engineFailed', data.totals.failed);
    setText('engineReportCount', data.totals.reports);
    var low = document.getElementById('engineLow');
    if (low) low.hidden = data.balance >= state.minRate;
    if (window.creditsSetBalance) window.creditsSetBalance(data.balance);
    if (state.reloadOnFinish && finishedSince(data.recent)) {     // combined report: show the new result
      setTimeout(function () { window.location.reload(); }, 1200);
    }
    announce(data.recent, data.balance);
    renderRecent(data.recent);
    return data.recent.some(function (r) { return r.status === 'processing'; });
  }

  var timer = null;
  var busy = false;
  function schedule(running) {
    clearTimeout(timer);
    timer = setTimeout(refresh, running ? FAST_MS : SLOW_MS);
  }
  function refresh() {
    if (busy) return;
    if (document.visibilityState === 'hidden') { schedule(false); return; }
    busy = true;
    fetch(window.location.pathname + '?format=json', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) { busy = false; schedule(data ? apply(data) : false); })
      .catch(function () { busy = false; schedule(false); });
  }

  schedule((state.recent || []).some(function (r) { return r.status === 'processing'; }));
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') refresh();
  });
  // The Engine app may tell the page a request started or finished.
  window.addEventListener('message', function (event) {
    if (!state.frameOrigin || event.origin !== state.frameOrigin) return;
    if (!event.data || event.data.source !== 'caryanams-engine') return;
    refresh();
    setTimeout(refresh, 1500);    // its result call to the DMS may land just after the message
  });
})();
