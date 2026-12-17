/*
 * Website customization editor.
 * Every change is validated by the server and saved as a draft (~0.6 s after
 * typing stops); the preview frame then reloads with the draft. Publish makes
 * the draft live. No settings are trusted from the browser: the server checks all.
 */
(function () {
  'use strict';

  const root = document.getElementById('czEditor');
  if (!root) return;

  const SAVE_DELAY_MS = 600;
  const COLOUR_SAVE_DELAY_MS = 350;     // colours refresh the preview a little sooner
  const HEX6 = /^#[0-9a-fA-F]{6}$/;
  const CONFIRM_WINDOW_MS = 4000;
  const actionUrl = (action) => root.dataset.actionUrl.replace('ACTION', action);
  const csrf = root.dataset.csrf;
  const frame = document.getElementById('czFrame');
  const saveState = document.getElementById('czSaveState');
  const toastBox = document.getElementById('czToast');
  let saveTimer = null;
  let saving = null;          // promise of the save in flight
  let dirty = false;

  // ── Small helpers ──────────────────────────────────────────────────────────
  function toast(message, isError) {
    toastBox.textContent = message;
    toastBox.classList.toggle('err', Boolean(isError));
    toastBox.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { toastBox.hidden = true; }, isError ? 6000 : 3000);
  }

  function setSaveState(text, isError) {
    saveState.textContent = text;
    saveState.classList.toggle('err', Boolean(isError));
  }

  async function post(action, body, isForm) {
    const headers = { 'X-CSRF-Token': csrf, 'X-Requested-With': 'XMLHttpRequest' };
    if (!isForm) headers['Content-Type'] = 'application/json';
    let response;
    try {
      response = await fetch(actionUrl(action), {
        method: 'POST', headers, credentials: 'same-origin',
        body: isForm ? body : JSON.stringify(body || {}),
      });
    } catch (err) {
      return { ok: false, message: 'Network error. Check your connection and try again.' };
    }
    let data = {};
    try { data = await response.json(); } catch (err) { data = { ok: false, message: `Server error (${response.status}).` }; }
    if (!response.ok && data.ok === undefined) data.ok = false;
    return data;
  }

  // ── Read the form into a settings document ────────────────────────────────
  function setPath(target, path, value) {
    const [section, name] = path.split('.');
    target[section] = target[section] || {};
    target[section][name] = value;
  }

  function readRow(row, kind) {
    const item = {};
    if (kind === 'menu') item.key = row.dataset.key;
    row.querySelectorAll('[data-item]').forEach((input) => {
      item[input.dataset.item] = input.type === 'checkbox' ? input.checked : input.value;
    });
    return item;
  }

  function collect() {
    const settings = {};
    root.querySelectorAll('[data-path]').forEach((input) => {
      let value = input.value;
      if (input.dataset.kind === 'bool') value = input.checked;
      else if (input.dataset.kind === 'int') value = parseInt(input.value, 10);
      else if (input.classList.contains('cz-hex')) value = normaliseHex(input.value) || input.value.trim();
      setPath(settings, input.dataset.path, value);
    });
    root.querySelectorAll('[data-list]').forEach((list) => {
      const kind = list.dataset.listKind;
      const rows = [...list.querySelectorAll(':scope > .cz-row')];
      setPath(settings, list.dataset.list, rows.map((row) => (kind === 'order' ? row.dataset.key : readRow(row, kind))));
    });
    return settings;
  }

  // ── Colours: swatch + visual picker + HEX code, kept in step ──────────────
  // "1a73e8", "#1A73E8" and "#1ae" are all accepted and become "#1a73e8".
  function normaliseHex(text) {
    let value = String(text || '').trim();
    if (!value) return '';
    if (value[0] !== '#') value = `#${value}`;
    if (/^#[0-9a-fA-F]{3}$/.test(value)) value = `#${value.slice(1).split('').map((c) => c + c).join('')}`;
    return HEX6.test(value) ? value.toLowerCase() : '';
  }

  function paintColour(text) {
    const box = text.closest('.cz-color');
    const picker = box.querySelector('input[type=color]');
    const value = normaliseHex(text.value);
    const isDefault = !text.value.trim();
    const shown = value || (isDefault ? picker.dataset.fallback || '#000000' : null);
    if (shown) {
      picker.value = shown;
      box.querySelector('.cz-swatch').style.setProperty('--swatch', shown);
    }
    box.classList.toggle('is-default', isDefault);
    const state = box.querySelector('.cz-color-state');
    if (state && box.querySelector('[data-clear]')) state.textContent = isDefault ? 'Default' : '';
    const reset = box.querySelector('[data-clear]');
    if (reset) reset.hidden = isDefault;
  }

  // ── Errors next to fields ──────────────────────────────────────────────────
  function clearErrors() {
    root.querySelectorAll('[data-error-for]').forEach((box) => { box.textContent = ''; });
    root.querySelectorAll('.cz-invalid').forEach((el) => el.classList.remove('cz-invalid'));
  }

  function showErrors(errors) {
    let firstTab = null;
    Object.entries(errors || {}).forEach(([path, message]) => {
      const parts = path.split('.');
      const fieldPath = parts.slice(0, 2).join('.');
      const box = root.querySelector(`[data-error-for="${CSS.escape(fieldPath)}"]`);
      if (box) box.textContent = box.textContent ? `${box.textContent} ${message}` : message;
      const input = root.querySelector(`[data-path="${CSS.escape(fieldPath)}"]`);
      if (input) input.classList.add('cz-invalid');
      if (parts.length >= 3) {   // list row: section.name.index[.field]
        const list = root.querySelector(`[data-list="${CSS.escape(fieldPath)}"]`);
        const row = list && list.querySelectorAll(':scope > .cz-row')[Number(parts[2])];
        const cell = row && (parts[3] ? row.querySelector(`[data-item="${CSS.escape(parts[3])}"]`) : row);
        if (cell) cell.classList.add('cz-invalid');
      }
      if (!firstTab) firstTab = parts[0];
    });
    if (firstTab) showTab(firstTab);
  }

  // ── Save draft + refresh preview ───────────────────────────────────────────
  function scheduleSave(delay) {
    dirty = true;
    setSaveState('Unsaved changes…');
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveDraft, delay || SAVE_DELAY_MS);
  }

  async function saveDraft() {
    clearTimeout(saveTimer);
    if (saving) await saving;
    if (!dirty) return true;
    dirty = false;
    setSaveState('Saving…');
    saving = post('draft', { settings: collect() });
    const result = await saving;
    saving = null;
    clearErrors();
    if (!result.ok) {
      dirty = true;
      showErrors(result.errors);
      setSaveState(result.message || 'Not saved', true);
      return false;
    }
    setSaveState('Draft saved');
    markUnpublished();
    reloadPreview();
    return true;
  }

  function markUnpublished() {
    const status = document.getElementById('czStatus');
    if (!status.querySelector('b')) status.insertAdjacentHTML('beforeend', ' · <b>unpublished changes</b>');
  }

  function reloadPreview() {
    let scrollY = 0;
    try { scrollY = frame.contentWindow.scrollY; } catch (err) { scrollY = 0; }
    frame.addEventListener('load', function restore() {
      frame.removeEventListener('load', restore);
      try { frame.contentWindow.scrollTo(0, scrollY); } catch (err) { /* other origin */ }
    });
    frame.src = frame.src;
  }

  // ── Tabs, preview page and device size ────────────────────────────────────
  function showTab(key) {
    root.querySelectorAll('.cz-tab').forEach((tab) => {
      const on = tab.dataset.tab === key;
      tab.classList.toggle('on', on);
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    root.querySelectorAll('.cz-section').forEach((section) => { section.hidden = section.dataset.section !== key; });
    // Show the page the tab is about; other tabs leave a site page as it is.
    const page = document.getElementById('czPage');
    const current = page.selectedOptions[0] ? page.selectedOptions[0].text : '';
    let wanted = TAB_PAGES[key];
    if (!wanted && (current === PANEL_PAGE || !current)) wanted = 'Home';
    const option = wanted && [...page.options].find((o) => o.text === wanted);
    pendingSpot = TAB_SPOTS[key] || null;
    if (option && option.text !== current) {
      page.value = option.value;
      page.dispatchEvent(new Event('change'));      // the spot is shown when the page has loaded
    } else {
      goToSpot();
    }
  }

  const PANEL_PAGE = 'Dealer panel & dashboard';
  const TAB_PAGES = { hero: 'Home', home: 'Home', about: 'About', contact: 'Contact',
                      listing: 'Inventory', sidebar: PANEL_PAGE, panel: PANEL_PAGE, dashboard: PANEL_PAGE };
  // Part of the page a tab changes, scrolled into view in the preview.
  const TAB_SPOTS = { header: 'top', hero: 'top', footer: '.ms-footer' };
  let pendingSpot = null;

  function goToSpot() {
    const spot = pendingSpot;
    pendingSpot = null;
    if (!spot) return;
    try {
      if (spot === 'top') {
        frame.contentWindow.scrollTo({ top: 0, behavior: 'smooth' });
      } else {
        const target = frame.contentDocument.querySelector(spot);
        if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    } catch (err) { /* page not loaded yet */ }
  }

  // Links and filters inside the mini-website preview keep showing the draft.
  const PREVIEW_PARAM = 'cz_preview';
  function keepPreviewLinks() {
    let doc;
    try { doc = frame.contentDocument; } catch (err) { return; }
    if (!doc || !doc.location || !doc.location.pathname.startsWith('/caryanams/')) return;
    const token = new URL(doc.location.href).searchParams.get(PREVIEW_PARAM);
    if (!token) return;
    const site = doc.location.pathname.split('/').slice(0, 4).join('/');     // /caryanams/<dealer>/<site>
    doc.querySelectorAll('a[href]').forEach((link) => {
      const url = new URL(link.getAttribute('href'), doc.location.href);
      if (url.origin !== location.origin || !url.pathname.startsWith(site) || url.searchParams.has(PREVIEW_PARAM)) return;
      url.searchParams.set(PREVIEW_PARAM, token);
      link.setAttribute('href', url.pathname + url.search + url.hash);
    });
    doc.querySelectorAll('form').forEach((form) => {
      if ((form.getAttribute('method') || 'get').toLowerCase() !== 'get' || form.querySelector(`[name="${PREVIEW_PARAM}"]`)) return;
      const input = doc.createElement('input');
      input.type = 'hidden';
      input.name = PREVIEW_PARAM;
      input.value = token;
      form.appendChild(input);
    });
  }

  frame.addEventListener('load', () => {
    keepPreviewLinks();
    goToSpot();
  });

  root.querySelectorAll('.cz-tab').forEach((tab) => tab.addEventListener('click', () => showTab(tab.dataset.tab)));

  document.getElementById('czPage').addEventListener('change', (event) => {
    frame.src = event.target.value;
    document.getElementById('czOpen').href = event.target.value;
  });

  root.querySelectorAll('[data-device]').forEach((button) => {
    button.addEventListener('click', () => {
      root.querySelectorAll('[data-device]').forEach((b) => b.classList.toggle('on', b === button));
      frame.style.width = button.dataset.device;
    });
  });

  // ── Inputs ─────────────────────────────────────────────────────────────────
  root.addEventListener('input', (event) => {
    const target = event.target;
    if (target.matches('[data-color-for]')) {            // visual picker → HEX code and swatch, at once
      const text = document.getElementById(target.dataset.colorFor);
      text.value = target.value.toUpperCase();
      text.classList.remove('cz-invalid');
      paintColour(text);
      scheduleSave(COLOUR_SAVE_DELAY_MS);
      return;
    } else if (target.matches('.cz-hex')) {               // typed HEX code → swatch, at once
      paintColour(target);
      const typed = target.value.trim();
      if (typed && !normaliseHex(typed)) return;          // wait until the code is complete
      scheduleSave(COLOUR_SAVE_DELAY_MS);
      return;
    } else if (target.matches('input[type=range]')) {
      target.nextElementSibling.textContent = target.value;
    } else if (target.matches('.cz-icon-input input')) {
      const preview = root.querySelector(`[data-icon-preview="${target.id}"]`);
      preview.className = `fas ${target.value}`;
    }
    if (target.matches('[data-path], [data-item], [data-color-for]')) scheduleSave();
  });
  root.addEventListener('change', (event) => {
    if (event.target.matches('select[data-path], select[data-item], input[type=checkbox]')) scheduleSave();
  });
  // Tidy a typed HEX code when leaving the field: "1ae" → "#11AAEE".
  root.addEventListener('focusout', (event) => {
    const target = event.target;
    if (!target.matches('.cz-hex')) return;
    const value = normaliseHex(target.value);
    if (value) target.value = value.toUpperCase();
    else if (target.value.trim()) target.classList.add('cz-invalid');
    paintColour(target);
  });

  root.addEventListener('click', (event) => {
    const clear = event.target.closest('[data-clear]');
    if (clear) {                                          // back to the default look
      const text = document.getElementById(clear.dataset.clear);
      text.value = '';
      text.classList.remove('cz-invalid');
      paintColour(text);
      scheduleSave(COLOUR_SAVE_DELAY_MS);
      return;
    }
    const move = event.target.closest('[data-move]');
    if (move) {
      const row = move.closest('.cz-row');
      const sibling = move.dataset.move === '-1' ? row.previousElementSibling : row.nextElementSibling;
      if (sibling) {
        if (move.dataset.move === '-1') sibling.before(row); else sibling.after(row);
        scheduleSave();
      }
      return;
    }
    const del = event.target.closest('[data-delete-row]');
    if (del) { del.closest('.cz-row').remove(); scheduleSave(); return; }
    const add = event.target.closest('[data-add-to]');
    if (add) { addRow(add.dataset.addTo); return; }
    const removeImage = event.target.closest('[data-remove-image]');
    if (removeImage) {
      const hidden = document.getElementById(removeImage.dataset.removeImage);
      hidden.value = '';
      hidden.parentElement.querySelector('.cz-image-thumb').innerHTML = '<span>No image</span>';
      removeImage.hidden = true;
      scheduleSave();
    }
  });

  function addRow(path) {
    const list = root.querySelector(`[data-list="${CSS.escape(path)}"]`);
    const kind = list.dataset.listKind;
    const templateId = kind === 'social' ? 'czSocialRow' : (list.dataset.icons === 'yes' ? 'czMenuRowIcons' : 'czMenuRow');
    const row = document.getElementById(templateId).content.firstElementChild.cloneNode(true);
    if (kind === 'social') {   // pick a network not used yet
      const used = [...list.querySelectorAll('[data-item="network"]')].map((s) => s.value);
      const select = row.querySelector('[data-item="network"]');
      const free = [...select.options].find((o) => !used.includes(o.value));
      if (!free) { toast('All social networks are already listed.', true); return; }
      select.value = free.value;
    }
    list.appendChild(row);
    row.querySelector('input[type=text]').focus();
  }

  // ── Image uploads ──────────────────────────────────────────────────────────
  root.addEventListener('change', async (event) => {
    const input = event.target;
    if (!input.matches('[data-upload-for]') || !input.files.length) return;
    const form = new FormData();
    form.append('kind', input.dataset.kind);
    form.append('file', input.files[0]);
    setSaveState('Uploading…');
    const result = await post('upload', form, true);
    input.value = '';
    if (!result.ok) { setSaveState('Upload failed', true); toast(result.message || 'Upload failed.', true); return; }
    const hidden = document.getElementById(input.dataset.uploadFor);
    hidden.value = result.value;
    const slot = hidden.closest('.cz-image');
    const img = document.createElement('img');
    img.src = result.url; img.alt = '';
    slot.querySelector('.cz-image-thumb').replaceChildren(img);
    slot.querySelector('[data-remove-image]').hidden = false;
    scheduleSave();
  });

  // ── Publish / discard / reset ──────────────────────────────────────────────
  const CONFIRM_TEXT = { discard: 'Click again to discard', reset: 'Click again to reset' };

  root.querySelectorAll('[data-action]').forEach((button) => {
    const original = button.innerHTML;
    button.addEventListener('click', async () => {
      const action = button.dataset.action;
      if (CONFIRM_TEXT[action] && !button.dataset.armed) {   // two-step confirm, no browser dialog
        button.dataset.armed = '1';
        button.textContent = CONFIRM_TEXT[action];
        setTimeout(() => { delete button.dataset.armed; button.innerHTML = original; }, CONFIRM_WINDOW_MS);
        return;
      }
      delete button.dataset.armed;
      button.disabled = true;
      if (action === 'publish' && !(await saveDraft())) {
        button.disabled = false;
        button.innerHTML = original;
        toast('Fix the highlighted values before publishing.', true);
        return;
      }
      const result = await post(action);
      button.disabled = false;
      button.innerHTML = original;
      toast(result.message || (result.ok ? 'Done.' : 'Something went wrong.'), !result.ok);
      if (!result.ok) return;
      if (result.reload) { setTimeout(() => window.location.reload(), 600); return; }
      if (action === 'publish') {
        document.getElementById('czStatus').textContent = `Live: version ${result.version} · published just now`;
        setSaveState('Published');
      }
    });
  });

  window.addEventListener('beforeunload', (event) => {
    if (dirty) { event.preventDefault(); event.returnValue = ''; }
  });
})();
