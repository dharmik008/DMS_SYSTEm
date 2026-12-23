import React from 'react';

const base = { width: 20, height: 20, viewBox: '0 0 24 24', fill: 'none', 'aria-hidden': true, focusable: 'false' };

export const ChatIcon = (p) => (
  <svg {...base} {...p}>
    <path d="M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H10l-4.2 3.6c-.5.4-1.3.1-1.3-.6V16A2.5 2.5 0 0 1 4 13.5v-8Z" fill="currentColor" />
    <circle cx="8.5" cy="9.5" r="1.2" fill="#fff" />
    <circle cx="12" cy="9.5" r="1.2" fill="#fff" />
    <circle cx="15.5" cy="9.5" r="1.2" fill="#fff" />
  </svg>
);

export const CloseIcon = (p) => (
  <svg {...base} {...p}>
    <path d="M6 6l12 12M18 6L6 18" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
  </svg>
);

export const MinimizeIcon = (p) => (
  <svg {...base} {...p}>
    <path d="M6 12h12" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
  </svg>
);

export const RestartIcon = (p) => (
  <svg {...base} {...p}>
    <path d="M4 12a8 8 0 1 0 2.4-5.7M4 4v4.5h4.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

export const SendIcon = (p) => (
  <svg {...base} {...p}>
    <path d="M4.5 12 3 4.5l18 7.5-18 7.5L4.5 12Zm0 0H12" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
  </svg>
);

export const PhoneIcon = (p) => (
  <svg {...base} {...p}>
    <path d="M6.6 3.5 9 3l1.5 4-2 1.3a11 11 0 0 0 7.2 7.2L17 13.5l4 1.5-.5 2.4A2.4 2.4 0 0 1 18.2 19 15.5 15.5 0 0 1 5 5.8a2.4 2.4 0 0 1 1.6-2.3Z" fill="currentColor" />
  </svg>
);

export const MessageIcon = (p) => (
  <svg {...base} {...p}>
    <path d="M12 3a9 9 0 0 0-7.8 13.5L3 21l4.6-1.2A9 9 0 1 0 12 3Z" stroke="currentColor" strokeWidth="1.9" strokeLinejoin="round" />
    <path d="M8.5 10.5h7M8.5 13.5h4.5" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" />
  </svg>
);

export const MailIcon = (p) => (
  <svg {...base} {...p}>
    <rect x="3" y="5" width="18" height="14" rx="2.5" stroke="currentColor" strokeWidth="1.9" />
    <path d="m4 7 8 6 8-6" stroke="currentColor" strokeWidth="1.9" strokeLinejoin="round" />
  </svg>
);

export const TicksIcon = (p) => (
  <svg width="16" height="11" viewBox="0 0 16 11" fill="none" aria-hidden="true" {...p}>
    <path d="M1 5.5 4 8.5 10 1.5M6.5 8.5l.6.6L14.5 1.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

export const FuelIcon = (p) => (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true" {...p}>
    <path d="M5 21V5a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v16M3 21h14M15 9h2a2 2 0 0 1 2 2v5a1.5 1.5 0 0 0 3 0V8l-3-3M8 7h4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

export const GearIcon = (p) => (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true" {...p}>
    <path d="M6 4v16M12 4v16M18 4v8M6 12h12" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
  </svg>
);

export const CalendarIcon = (p) => (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true" {...p}>
    <rect x="3.5" y="5" width="17" height="15" rx="2" stroke="currentColor" strokeWidth="1.8" />
    <path d="M3.5 10h17M8 3v4M16 3v4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
  </svg>
);

export const CarPlaceholder = (p) => (
  <svg viewBox="0 0 120 60" fill="none" aria-hidden="true" {...p}>
    <path d="M14 40c0-4 2-6 6-7l14-3 12-11c3-2 6-3 10-3h20c4 0 7 1 10 4l10 10 10 2c4 1 6 3 6 7v4c0 2-1 3-3 3H17c-2 0-3-1-3-3v-3Z" fill="currentColor" opacity=".25" />
    <circle cx="36" cy="46" r="7" fill="currentColor" opacity=".45" />
    <circle cx="88" cy="46" r="7" fill="currentColor" opacity=".45" />
  </svg>
);

/** Original Caryanams-style monogram used when no logo URL is provided. */
export const Monogram = ({ size = 40 }) => (
  <svg width={size} height={size} viewBox="0 0 40 40" aria-hidden="true">
    <rect width="40" height="40" rx="11" fill="#b9322b" />
    <path d="M27.2 13.6A9.2 9.2 0 1 0 27.2 26.4" stroke="#fff" strokeWidth="4.4" fill="none" strokeLinecap="round" />
    <circle cx="29.5" cy="20" r="2.6" fill="#c5a04b" />
  </svg>
);
