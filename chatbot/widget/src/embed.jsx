/**
 * Script-tag build. Add ONE line before </body> on any page:
 *
 *   <script src="https://chat-api.caryanams.com/widget/caryanams-chat.js"
 *           data-api="https://chat-api.caryanams.com"
 *           data-logo="https://caryanams.com/path/to/logo.png" defer></script>
 *
 * The widget renders inside a Shadow DOM, so the site's CSS and the widget's CSS
 * can never affect each other, and it ships its own copy of React (no conflicts
 * with whatever the site already uses).
 */
import React from 'react';
import { createRoot } from 'react-dom/client';
import ChatWidget from './components/ChatWidget.jsx';
import css from './styles/chatbot.css?inline';

const HOST_ID = 'caryanams-chat-host';

function readConfig(script) {
  const d = (script && script.dataset) || {};
  const globalCfg = window.CaryanamsChatConfig || {};
  const apiFromSrc = script && script.src ? new URL(script.src, window.location.href).origin : '';
  return {
    apiBase: globalCfg.apiBase || d.api || apiFromSrc,
    logoUrl: globalCfg.logoUrl || d.logo || undefined,
    title: globalCfg.title || d.title || undefined,
    position: globalCfg.position || d.position || 'right',
    openOnLoad: globalCfg.openOnLoad ?? d.open === 'true',
    greeting: globalCfg.greeting ?? (d.greeting !== undefined ? d.greeting : undefined),
    zIndex: globalCfg.zIndex || (d.zIndex ? Number(d.zIndex) : undefined),
  };
}

function mount(cfg) {
  if (document.getElementById(HOST_ID)) return; // already mounted
  const host = document.createElement('div');
  host.id = HOST_ID;
  host.style.all = 'initial';
  document.body.appendChild(host);
  const shadow = host.attachShadow({ mode: 'open' });
  const style = document.createElement('style');
  style.textContent = css;
  shadow.appendChild(style);
  const container = document.createElement('div');
  shadow.appendChild(container);
  const props = Object.fromEntries(Object.entries(cfg).filter(([, v]) => v !== undefined));
  createRoot(container).render(<ChatWidget {...props} />);
}

const currentScript = document.currentScript;
const cfg = readConfig(currentScript);
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => mount(cfg));
else mount(cfg);

export { mount };
