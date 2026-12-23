import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createChatApi } from '../services/chatApi.js';
import { ChatIcon, CloseIcon, MinimizeIcon, RestartIcon, SendIcon, Monogram } from './Icons.jsx';
import { Bubble, QuickReplies, VehicleCards, ContactCard, TypingIndicator } from './MessageParts.jsx';

const MAX_LEN = 1000;
const MIN_TYPING_MS = 550;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let localId = 0;
const uid = () => `local-${Date.now()}-${++localId}`;

/**
 * Caryanams floating chat widget.
 *
 * @param {object}  props
 * @param {string}  props.apiBase        Base URL of the chatbot API, e.g. "https://chat-api.caryanams.com"
 * @param {string}  [props.logoUrl]      Caryanams logo (square works best). Falls back to a monogram.
 * @param {string}  [props.title]        Header title
 * @param {string}  [props.subtitle]     Header subtitle (shown under the title next to the online dot)
 * @param {'right'|'left'} [props.position]
 * @param {boolean} [props.openOnLoad]
 * @param {string}  [props.greeting]     Small teaser bubble next to the launcher ('' to disable)
 * @param {number}  [props.zIndex]
 */
export default function ChatWidget({
  apiBase = '',
  logoUrl,
  title = 'Caryanams Assistant',
  subtitle = 'Online',
  position = 'right',
  openOnLoad = false,
  greeting = 'Hi! Need help finding a car? 👋',
  zIndex = 2147483000,
}) {
  const api = useMemo(() => createChatApi(apiBase), [apiBase]);
  const [open, setOpen] = useState(false);
  const [mounted, setMounted] = useState(false); // panel in DOM (for close animation)
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [typing, setTyping] = useState(false);
  const [busy, setBusy] = useState(false);
  const [booted, setBooted] = useState(false);
  const [bootError, setBootError] = useState('');
  const [showTeaser, setShowTeaser] = useState(false);
  const [unread, setUnread] = useState(0);
  const listRef = useRef(null);
  const inputRef = useRef(null);
  const launcherRef = useRef(null);
  const lastPending = useRef(null);

  /* ── open / close ── */
  const openChat = useCallback(() => {
    setMounted(true);
    requestAnimationFrame(() => setOpen(true));
    setShowTeaser(false);
    setUnread(0);
  }, []);
  const closeChat = useCallback(() => {
    setOpen(false);
    setTimeout(() => setMounted(false), 260);
    launcherRef.current?.focus();
  }, []);

  useEffect(() => {
    if (openOnLoad) openChat();
    else if (greeting) {
      const t = setTimeout(() => setShowTeaser(true), 4000);
      return () => clearTimeout(t);
    }
    return undefined;
  }, [openOnLoad, greeting, openChat]);

  /* ── start or resume the session on first open ── */
  const boot = useCallback(async () => {
    setBootError('');
    setTyping(true);
    try {
      const [data] = await Promise.all([api.startSession(), wait(MIN_TYPING_MS)]);
      setMessages(data.messages || []);
      setBooted(true);
    } catch (e) {
      setBootError("We couldn't connect to the chat right now. Please try again.");
    } finally {
      setTyping(false);
    }
  }, [api]);

  useEffect(() => {
    if (open && !booted && !typing && !bootError) boot();
  }, [open, booted, typing, bootError, boot]);

  /* ── auto-scroll & focus ── */
  useEffect(() => {
    const el = listRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
  }, [messages, typing]);
  useEffect(() => {
    if (open && booted && window.matchMedia && !window.matchMedia('(max-width: 576px)').matches) inputRef.current?.focus();
  }, [open, booted]);

  /* ── Esc closes ── */
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => e.key === 'Escape' && closeChat();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, closeChat]);

  /* ── sending ── */
  const send = useCallback(
    async ({ text, payload, label }) => {
      if (busy) return;
      const shown = (label || text || '').trim();
      if (!shown && !payload) return;
      const userMsg = { id: uid(), from: 'user', type: 'text', text: shown, createdAt: new Date().toISOString() };
      setMessages((m) => [...m.filter((x) => !x.error), userMsg]);
      setBusy(true);
      setTyping(true);
      lastPending.current = { text, payload, label };
      try {
        let data;
        try {
          [data] = await Promise.all([api.send({ text, payload, label }), wait(MIN_TYPING_MS)]);
        } catch (e) {
          if (e.status === 404 && e.code === 'SESSION_NOT_FOUND') {
            api.clearSession();
            await api.startSession();
            data = await api.send({ text, payload, label });
          } else throw e;
        }
        const replies = data.messages || [];
        // Reveal multiple bot messages one by one for a natural feel
        for (let i = 0; i < replies.length; i++) {
          if (i > 0) {
            setTyping(true);
            await wait(Math.min(900, 250 + (replies[i].text || '').length * 4));
          }
          setTyping(false);
          setMessages((m) => [...m, replies[i]]);
        }
        if (!open) setUnread((u) => u + replies.length);
      } catch (e) {
        setMessages((m) => [
          ...m,
          {
            id: uid(),
            from: 'bot',
            type: 'text',
            error: true,
            text: e.status === 429 ? e.message : "Sorry, I couldn't send that. Please check your connection and try again.",
            createdAt: new Date().toISOString(),
            options: [{ label: 'Retry', value: '__retry__' }],
          },
        ]);
      } finally {
        setTyping(false);
        setBusy(false);
      }
    },
    [api, busy, open]
  );

  const onSubmit = (e) => {
    e.preventDefault();
    const text = input.trim().slice(0, MAX_LEN);
    if (!text) return;
    setInput('');
    if (inputRef.current) inputRef.current.style.height = '';
    send({ text });
  };

  const onPick = (o) => {
    if (o.value === '__retry__' && lastPending.current) {
      setMessages((m) => m.filter((x) => !x.error).slice(0, -1));
      send(lastPending.current);
      return;
    }
    send({ payload: o.value, label: o.label });
  };

  const restart = () => send({ payload: 'restart', label: 'Main menu' });

  const onInputKey = (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) onSubmit(e);
  };
  const autoSize = (e) => {
    const el = e.target;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 110)}px`;
  };

  const lastBotIndex = (() => {
    for (let i = messages.length - 1; i >= 0; i--) if (messages[i].from === 'bot') return i;
    return -1;
  })();
  const lastIsBot = lastBotIndex === messages.length - 1;

  return (
    <div className={`cy-root cy-pos-${position === 'left' ? 'left' : 'right'}`} style={{ zIndex }}>
      {mounted && (
        <section
          className={`cy-panel ${open ? 'cy-panel--open' : ''}`}
          role="dialog"
          aria-modal="false"
          aria-label="Caryanams chat"
        >
          <header className="cy-header">
            <div className="cy-header__brand">
              <div className="cy-avatar">
                {logoUrl ? <img src={logoUrl} alt="Caryanams" /> : <Monogram size={40} />}
                <span className="cy-avatar__dot" aria-hidden="true" />
              </div>
              <div className="cy-header__text">
                <strong>{title}</strong>
                <span className="cy-status">
                  {typing ? (
                    'typing…'
                  ) : (
                    <>
                      <i className="cy-status__dot" aria-hidden="true" /> {subtitle}
                    </>
                  )}
                </span>
              </div>
            </div>
            <div className="cy-header__actions">
              <button type="button" className="cy-icon-btn" onClick={restart} disabled={busy || !booted} aria-label="Back to main menu" title="Main menu">
                <RestartIcon />
              </button>
              <button type="button" className="cy-icon-btn cy-hide-mobile" onClick={closeChat} aria-label="Minimise chat" title="Minimise">
                <MinimizeIcon />
              </button>
              <button type="button" className="cy-icon-btn" onClick={closeChat} aria-label="Close chat" title="Close">
                <CloseIcon />
              </button>
            </div>
          </header>
          <div className="cy-tagline">
            Driven by Trust <span aria-hidden="true">•</span> Typically replies instantly
          </div>

          <div className="cy-body" ref={listRef} role="log" aria-live="polite" aria-relevant="additions">
            <div className="cy-daychip">Today</div>
            {messages.map((m, i) => {
              const first = i === 0 || messages[i - 1].from !== m.from;
              return (
                <React.Fragment key={m.id || i}>
                  <Bubble msg={m} first={first}>
                    {m.type === 'vehicles' && <VehicleCards vehicles={m.vehicles} />}
                    {m.type === 'contact' && <ContactCard contact={m.contact} />}
                  </Bubble>
                  {i === lastBotIndex && lastIsBot && !typing && <QuickReplies options={m.options} onPick={onPick} disabled={busy} />}
                </React.Fragment>
              );
            })}
            {typing && <TypingIndicator />}
            {bootError && (
              <div className="cy-boot-error">
                <p>{bootError}</p>
                <button type="button" className="cy-btn cy-btn--primary" onClick={() => boot()}>
                  Try again
                </button>
              </div>
            )}
          </div>

          <form className="cy-composer" onSubmit={onSubmit}>
            <label htmlFor="cy-input" className="cy-sr-only">
              Type your message
            </label>
            <textarea
              id="cy-input"
              ref={inputRef}
              rows={1}
              value={input}
              maxLength={MAX_LEN}
              placeholder="Type a message…"
              onChange={(e) => {
                setInput(e.target.value);
                autoSize(e);
              }}
              onKeyDown={onInputKey}
              disabled={!booted}
              autoComplete="off"
            />
            <button type="submit" className="cy-send" disabled={!input.trim() || busy || !booted} aria-label="Send message">
              <SendIcon />
            </button>
          </form>
          <div className="cy-footnote">
            Your details are used only to respond to your enquiry.{' '}
            <a href="https://caryanams.com/privacypolicy" target="_blank" rel="noopener noreferrer">
              Privacy Policy
            </a>
          </div>
        </section>
      )}

      {!open && showTeaser && greeting && (
        <button type="button" className="cy-teaser" onClick={openChat}>
          {greeting}
          <span
            className="cy-teaser__close"
            role="button"
            aria-label="Dismiss"
            tabIndex={0}
            onClick={(e) => {
              e.stopPropagation();
              setShowTeaser(false);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.stopPropagation();
                setShowTeaser(false);
              }
            }}
          >
            ×
          </span>
        </button>
      )}

      <button
        type="button"
        ref={launcherRef}
        className={`cy-launcher ${open ? 'cy-launcher--open' : ''}`}
        onClick={open ? closeChat : openChat}
        aria-label={open ? 'Close chat' : 'Chat with Caryanams'}
        aria-expanded={open}
      >
        <span className="cy-launcher__icon cy-launcher__icon--chat">
          <ChatIcon width={28} height={28} />
        </span>
        <span className="cy-launcher__icon cy-launcher__icon--close">
          <CloseIcon width={26} height={26} />
        </span>
        {unread > 0 && !open && <span className="cy-badge">{unread > 9 ? '9+' : unread}</span>}
      </button>
    </div>
  );
}
