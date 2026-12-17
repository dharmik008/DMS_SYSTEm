/*
 * Dashboard → Credit Usage History.
 * Reads the dealer's credit ledger from the existing history page
 * (/dealer/credits/?format=json): the same entries, balances and statuses as
 * Credit Wallet → Credit usage. Text is inserted with textContent only.
 */
(function () {
  'use strict';

  const root = document.getElementById('creditUsage');
  if (!root) return;

  const PER_PAGE = 5;                // dashboard shows the last 5; 'View all details' opens the full history
  const STATUS_BADGE = { completed: 'badge-success', reserved: 'badge-warning', refunded: 'badge-info',
                         partly_refunded: 'badge-info' };
  const part = (name) => root.querySelector(`[data-cu="${name}"]`);
  const rowsBox = part('rows');
  const feature = part('feature');
  const allLink = part('all');
  const allBase = allLink.getAttribute('href');
  const seen = new Set();
  let request = 0;               // only the newest request may update the list
  let featuresFilled = false;

  function show(state) {
    ['loading', 'empty', 'error', 'list'].forEach((name) => { part(name).hidden = name !== state; });
  }

  function add(parent, tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    parent.appendChild(node);
    return node;
  }

  function cell(row, className, label) {
    const td = add(row, 'td', className);
    td.dataset.label = label;
    return td;
  }

  function rowFor(item) {
    const tr = document.createElement('tr');
    const [day, time] = item.date.split(', ');
    const when = add(cell(tr, 'cu-when', 'Date & time'), 'time');
    when.dateTime = item.datetime;
    add(when, 'span', 'cu-day', day);
    add(when, 'span', 'cu-time', time || '');

    const what = cell(tr, 'cu-what', 'Description');
    add(what, 'strong', '', item.description);
    add(what, 'small', 'cu-meta', item.note ? `${item.type_label} — ${item.note}` : item.type_label);

    add(cell(tr, 'cu-feature', 'Feature'), 'span', 'cu-chip', item.feature);

    const credits = cell(tr, 'cu-num cu-credits', 'Credits');
    credits.classList.add(item.added ? 'is-plus' : item.deducted ? 'is-minus' : 'is-held');
    credits.textContent = item.credits_text;

    cell(tr, 'cu-num cu-balance', 'Balance after').textContent =
      item.balance_after === null ? '—' : item.balance_after.toLocaleString('en-IN');

    add(cell(tr, 'cu-status', 'Status'), 'span', `badge ${STATUS_BADGE[item.status] || 'badge-info'}`, item.status_label);
    return tr;
  }

  function fillFeatures(modules) {
    if (featuresFilled || !Array.isArray(modules)) return;
    modules.forEach(([key, label]) => add(feature, 'option', '', label).value = key);
    featuresFilled = true;
  }

  function summary(data) {
    const available = `${data.balance.toLocaleString('en-IN')} credit${data.balance === 1 ? '' : 's'} available`;
    return data.reserved ? `${available} · ${data.reserved.toLocaleString('en-IN')} on hold for running operations` : available;
  }

  async function load() {
    const mine = ++request;
    seen.clear();
    rowsBox.replaceChildren();
    show('loading');
    const params = new URLSearchParams({ format: 'json', page: '1', per_page: String(PER_PAGE) });
    if (feature.value) params.set('module', feature.value);
    allLink.href = feature.value ? `${allBase}?module=${encodeURIComponent(feature.value)}` : allBase;

    let data;
    try {
      const response = await fetch(`${root.dataset.url}?${params}`, {
        headers: { Accept: 'application/json' }, credentials: 'same-origin',
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      data = await response.json();
    } catch (err) {
      if (mine === request) show('error');
      return;
    }
    if (mine !== request) return;

    fillFeatures(data.modules);
    part('summary').textContent = summary(data);
    data.items.slice(0, PER_PAGE).forEach((item) => {
      if (seen.has(item.id)) return;
      seen.add(item.id);
      rowsBox.appendChild(rowFor(item));
    });

    if (!seen.size) {
      const label = feature.value ? feature.selectedOptions[0].textContent : '';
      part('emptyTitle').textContent = label ? `No ${label} credit activity yet` : 'No credit activity yet';
      show('empty');
      return;
    }
    show('list');
    part('count').textContent = `Showing latest ${seen.size} of ${data.total.toLocaleString('en-IN')}`;
    allLink.hidden = false;
  }

  feature.addEventListener('change', load);
  part('retry').addEventListener('click', load);
  load();
})();
