/**
 * Thin client for the Caryanams chatbot API.
 * No secrets live in the browser — the OpenAI key and DB credentials stay on the server.
 */
const STORAGE_KEY = 'caryanams_chat_session';

function storage() {
  try {
    const k = '__cy_test__';
    window.localStorage.setItem(k, '1');
    window.localStorage.removeItem(k);
    return window.localStorage;
  } catch {
    return null; // private mode / blocked storage → session lives in memory only
  }
}

export function createChatApi(apiBase) {
  const base = String(apiBase || '').replace(/\/$/, '');
  const store = storage();
  let memorySession = null;

  async function call(path, body, { timeoutMs = 20000 } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(`${base}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const err = new Error(data.error || `Request failed (${res.status})`);
        err.status = res.status;
        err.code = data.code;
        throw err;
      }
      return data;
    } catch (e) {
      if (e.name === 'AbortError') {
        const err = new Error('The request took too long. Please try again.');
        err.status = 0;
        throw err;
      }
      throw e;
    } finally {
      clearTimeout(timer);
    }
  }

  return {
    getSessionId() {
      return (store && store.getItem(STORAGE_KEY)) || memorySession;
    },
    setSessionId(id) {
      memorySession = id;
      if (store) store.setItem(STORAGE_KEY, id);
    },
    clearSession() {
      memorySession = null;
      if (store) store.removeItem(STORAGE_KEY);
    },
    async startSession() {
      const data = await call('/api/chat/session', {
        sessionId: this.getSessionId() || undefined,
        pageUrl: typeof window !== 'undefined' ? window.location.href.slice(0, 500) : undefined,
      });
      this.setSessionId(data.sessionId);
      return data;
    },
    async send({ text, payload, label }) {
      return call('/api/chat/message', { sessionId: this.getSessionId(), text, payload, label });
    },
  };
}
