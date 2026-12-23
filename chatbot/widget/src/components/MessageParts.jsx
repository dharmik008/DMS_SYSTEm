import React from 'react';
import { TicksIcon, FuelIcon, GearIcon, CalendarIcon, CarPlaceholder, PhoneIcon, MessageIcon, MailIcon } from './Icons.jsx';

export function formatTime(d) {
  try {
    return new Date(d).toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit' });
  } catch {
    return '';
  }
}

export function formatPrice(n) {
  if (!n && n !== 0) return 'Price on request';
  const v = Number(n);
  if (v >= 1e7) return `₹${+(v / 1e7).toFixed(2)} Crore`;
  if (v >= 1e5) return `₹${+(v / 1e5).toFixed(2)} Lakh`;
  return `₹${v.toLocaleString('en-IN')}`;
}

const URL_RE = /((?:https?:\/\/)?(?:www\.)?caryanams\.com[^\s)]*|https?:\/\/[^\s)]+)/gi;

/** Render text with line breaks and safe clickable links (no innerHTML). */
export function RichText({ text }) {
  const lines = String(text || '').split('\n');
  return lines.map((line, i) => {
    const parts = [];
    let last = 0;
    line.replace(URL_RE, (match, _g, offset) => {
      if (offset > last) parts.push(line.slice(last, offset));
      const clean = match.replace(/[.,;:!?]+$/, '');
      const trail = match.slice(clean.length);
      const href = /^https?:\/\//i.test(clean) ? clean : `https://${clean}`;
      parts.push(
        <a key={`${i}-${offset}`} href={href} target="_blank" rel="noopener noreferrer">
          {clean}
        </a>
      );
      if (trail) parts.push(trail);
      last = offset + match.length;
      return match;
    });
    if (last < line.length) parts.push(line.slice(last));
    return (
      <React.Fragment key={i}>
        {parts}
        {i < lines.length - 1 && <br />}
      </React.Fragment>
    );
  });
}

export function Bubble({ msg, children, first }) {
  const mine = msg.from === 'user';
  return (
    <div className={`cy-row ${mine ? 'cy-row--me' : 'cy-row--bot'} ${first ? 'cy-row--first' : ''}`}>
      <div className={`cy-bubble ${mine ? 'cy-bubble--me' : 'cy-bubble--bot'} ${msg.error ? 'cy-bubble--error' : ''}`}>
        {msg.text ? (
          <div className="cy-text">
            <RichText text={msg.text} />
          </div>
        ) : null}
        {children}
        <span className="cy-meta">
          {formatTime(msg.createdAt)}
          {mine && <TicksIcon className="cy-ticks" />}
        </span>
      </div>
    </div>
  );
}

export function QuickReplies({ options, onPick, disabled }) {
  if (!options || !options.length) return null;
  return (
    <div className="cy-quick" role="group" aria-label="Quick replies">
      {options.map((o) => (
        <button key={o.value + o.label} type="button" className="cy-chip" disabled={disabled} onClick={() => onPick(o)}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function VehicleCards({ vehicles }) {
  if (!vehicles || !vehicles.length) return null;
  return (
    <div className="cy-cars" role="list">
      {vehicles.map((v, i) => (
        <article className="cy-car" role="listitem" key={v.id || i}>
          <div className="cy-car__img">
            {v.image ? (
              <img
                src={v.image}
                alt={v.name}
                loading="lazy"
                onError={(e) => {
                  e.currentTarget.style.display = 'none';
                  e.currentTarget.nextSibling.style.display = 'block';
                }}
              />
            ) : null}
            <CarPlaceholder className="cy-car__ph" style={{ display: v.image ? 'none' : 'block' }} />
          </div>
          <div className="cy-car__body">
            <h4 className="cy-car__name" title={v.name}>
              {v.name}
            </h4>
            <div className="cy-car__price">{formatPrice(v.price)}</div>
            <ul className="cy-car__specs">
              {v.year ? (
                <li>
                  <CalendarIcon /> {v.year}
                </li>
              ) : null}
              {v.fuelType ? (
                <li>
                  <FuelIcon /> {v.fuelType}
                </li>
              ) : null}
              {v.transmission ? (
                <li>
                  <GearIcon /> {v.transmission}
                </li>
              ) : null}
            </ul>
            {v.url ? (
              <a className="cy-btn cy-btn--primary cy-car__cta" href={v.url} target="_blank" rel="noopener noreferrer">
                View Details
              </a>
            ) : null}
          </div>
        </article>
      ))}
    </div>
  );
}

export function ContactCard({ contact }) {
  if (!contact) return null;
  const wa = String(contact.whatsapp || '').replace(/\D/g, '');
  const prettyWa = wa.length === 12 ? `+${wa.slice(0, 2)} ${wa.slice(2, 7)} ${wa.slice(7)}` : contact.whatsapp;
  return (
    <div className="cy-contact">
      {contact.phone && (
        <a className="cy-contact__item" href={`tel:${contact.phone}`}>
          <span className="cy-contact__icon cy-contact__icon--call">
            <PhoneIcon width={18} height={18} />
          </span>
          <span>
            <small>Call us</small>
            <b>{contact.phone}</b>
          </span>
        </a>
      )}
      {wa && (
        <a className="cy-contact__item" href={`https://wa.me/${wa}`} target="_blank" rel="noopener noreferrer">
          <span className="cy-contact__icon cy-contact__icon--wa">
            <MessageIcon width={18} height={18} />
          </span>
          <span>
            <small>WhatsApp</small>
            <b>{prettyWa}</b>
          </span>
        </a>
      )}
      {contact.email && (
        <a className="cy-contact__item" href={`mailto:${contact.email}`}>
          <span className="cy-contact__icon cy-contact__icon--mail">
            <MailIcon width={18} height={18} />
          </span>
          <span>
            <small>Email</small>
            <b>{contact.email}</b>
          </span>
        </a>
      )}
      {contact.phone && (
        <a className="cy-btn cy-btn--primary cy-contact__cta" href={`tel:${contact.phone}`}>
          Contact our team
        </a>
      )}
    </div>
  );
}

export function TypingIndicator() {
  return (
    <div className="cy-row cy-row--bot" aria-label="Assistant is typing">
      <div className="cy-bubble cy-bubble--bot cy-typing">
        <span />
        <span />
        <span />
      </div>
    </div>
  );
}
