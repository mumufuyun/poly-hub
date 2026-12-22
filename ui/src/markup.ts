import {shortNames, type Engine} from "./model";
import {html,type Fragment} from "./html";
export {html} from "./html";
export {markdown,userText} from "./markdown";

export function byId<T extends HTMLElement = HTMLElement>(id: string) {
  return document.getElementById(id) as T;
}

// Polls update read-only regions, never a form or an ancestor of an editor.
const previous = new WeakMap<HTMLElement, string>();
export function paint(id: string, content: Fragment, mutable=false) {
  const region = byId(id);
  if(mutable)previous.delete(region);
  else {
    if (previous.get(region) === content.value) return;
    previous.set(region, content.value);
  }
  const focused = document.activeElement;
  const button = focused instanceof HTMLButtonElement && region.contains(focused) ? focused : null;
  region.innerHTML = content.value;
  if (button) {
    const same = Array.from(region.querySelectorAll("button")).find(b =>
      b.dataset.action === button.dataset.action && b.dataset.id === button.dataset.id);
    same?.focus({ preventScroll: true });
  }
}

const paths = {
  external: "M14 4h6v6m0-6L10 14M10 5H5a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1v-5",
  layers: "m12 3 10 5-10 5L2 8l10-5Zm-10 9 10 5 10-5M2 16l10 5 10-5",
  plus: "M12 5v14M5 12h14",
  down: "m6 9 6 6 6-6",
  right: "m9 6 6 6-6 6",
  close: "M6 6l12 12M6 18 18 6",
  reply: "M9 5 3 11l6 6M3 11h9a8 8 0 0 1 8 8",
  check: "m4 12 5 5L20 6",
  refresh: "M20 11a8 8 0 1 0-2 6M20 5v6h-6",
  folder: "M2.5 7V6a2 2 0 0 1 2-2h5l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2V7ZM3 9h18",
  inbox: "M3 14 6 5h12l3 9v5H3zM3 14h5l2 3h4l2-3h5",
  edit: "M4 16 16 4a2.8 2.8 0 0 1 4 4L8 20l-5 1 1-5Zm10-10 4 4",
  pin: "M7 3h10l-2 3v5l3 3v1H6v-1l3-3V6L7 3ZM12 15v7",
  search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 5.5 5 5",
  scan: "M3 8V4a1 1 0 0 1 1-1h4m8 0h4a1 1 0 0 1 1 1v4M3 16v4a1 1 0 0 0 1 1h4m13-5v4a1 1 0 0 1-1 1h-4M3 12h18",
  settings: "m10 3 .5-1h3L14 4l2 .9 2.3-.7 2 2-1 2.5.8 2 2 .7v3l-2 .6-.9 2 .8 2-2 2-2.6-.9-2 .8-.6 1.6h-3L9 20l-2-.8-2 .8-2-2 .9-2.6-.8-2L1.5 13v-3L4 9l.8-2L4 5l2-2 2.5 1L10 3ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0Z",
  sessions: "M20 13a3 3 0 0 1-3 3H9l-5 4V6a3 3 0 0 1 3-3h10a3 3 0 0 1 3 3zM8 8h8m-8 4h5",
  tasks: "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM8 7v7m4-7v10m4-10v4",
  handoff: "M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8zM14 3v5h5M9 12h6m-6 4h4",
  swap: "M3 7h17l-4-4M21 17H4l4 4",
  play: "M6 4v16l13-8z",
  pause:"M8 5v14M16 5v14",
  stop: "M6 6h12v12H6z",
  log: "M4 5h16v14H4zM8 9l3 3-3 3m5 0h3",
  filter: "M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm6 10a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
  dots: "M5 12h.01M12 12h.01M19 12h.01M5 11a1 1 0 1 1 0 2 1 1 0 1 1 0-2Zm7 0a1 1 0 1 1 0 2 1 1 0 1 1 0-2Zm7 0a1 1 0 1 1 0 2 1 1 0 1 1 0-2Z",
  side: "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM9 4v16M14 9.5l2.5 2.5-2.5 2.5",
  sideClose: "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM9 4v16M16 9.5 13.5 12l2.5 2.5",
  up: "M12 20V4m-7 7 7-7 7 7",
  save: "M5 5q0-2 2-2h10q2 0 2 2v16l-7-4.5L5 21Z",
  terminal: "m4 6 6 6-6 6m8 0h8",
  archive: "M3 4h18v5H3zM5 9v11h14V9M10 13h4",
  trash: "M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v5l3 2",
  branch: "M6 3v10q0 4 4 4h9m-4-4 4 4-4 4",
  pulse: "M2 12h5l3-8 4 16 3-8h5",
};
export type Icon = keyof typeof paths;
export function icon(name: Icon, size = 16) {
  return html`<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="${name === "play" || name === "stop" ? "currentColor" : "none"}" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
}

export const brand = html`<svg class="mark" width="32" height="32" viewBox="0 0 64 64" fill="none" aria-hidden="true">
  <defs>
    <linearGradient id="poly-bg" x1="6" y1="4" x2="58" y2="60" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#0F172A"/>
      <stop offset="1" stop-color="#090D16"/>
    </linearGradient>
    <radialGradient id="poly-core" cx="0" cy="0" r="1" gradientUnits="userSpaceOnUse" gradientTransform="translate(32 32) rotate(90) scale(20)">
      <stop offset="0" stop-color="#FFFFFF" stop-opacity="0.65"/>
      <stop offset="0.45" stop-color="#38BDF8" stop-opacity="0.35"/>
      <stop offset="1" stop-color="#090D16" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="poly-t" x1="18" y1="10" x2="46" y2="27" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#67E8F9"/>
      <stop offset="1" stop-color="#3B82F6"/>
    </linearGradient>
    <linearGradient id="poly-l" x1="12" y1="24" x2="29" y2="52" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#34D399"/>
      <stop offset="1" stop-color="#0284C7"/>
    </linearGradient>
    <linearGradient id="poly-r" x1="35" y1="24" x2="52" y2="52" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#E879F9"/>
      <stop offset="1" stop-color="#7C3AED"/>
    </linearGradient>
  </defs>
  <rect x="2" y="2" width="60" height="60" rx="15" fill="url(#poly-bg)" stroke="#1E293B" stroke-width="1.5"/>
  <circle cx="32" cy="32" r="22" fill="url(#poly-core)"/>
  <polygon points="32,10 49,19.5 32,28 15,19.5" fill="url(#poly-t)" stroke="#E0F2FE" stroke-width="1.2" stroke-linejoin="round"/>
  <polygon points="13,24.5 29,33.5 29,52.5 13,43" fill="url(#poly-l)" stroke="#A7F3D0" stroke-width="1.2" stroke-linejoin="round"/>
  <polygon points="51,24.5 35,33.5 35,52.5 51,43" fill="url(#poly-r)" stroke="#F5D0FE" stroke-width="1.2" stroke-linejoin="round"/>
  <polygon points="32,27 37,32 32,37 27,32" fill="#FFFFFF"/>
</svg>`;

const marks = {
  agy: html`<path fill="currentColor" d="M1 19C6 18 6 3 12 3s6 15 11 16v2c-7 0-9-11-11-11S8 21 1 21z"/>`,
  codex: html`<path d="M9 19H7a6 6 0 0 1-1.6-11.8A7.4 7.4 0 0 1 19 9a5.1 5.1 0 0 1-1 10h-5M9 10l3 3-3 3m5 0h2" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2"/>`,
  kimi: html`<path fill="currentColor" d="M4 4h4v7c5 0 7-3 7-7h4c0 4-1 7-5 9l6 7h-5l-5-6H8v6H4z"/><circle cx="21" cy="3" r="1.8" fill="#5493ff"/>`,
  deepseek: html`<path fill="currentColor" d="M2 10q4-6 10 0l5 4c2-2 0-4-1-6 3 1 4 0 6-2 1 3 0 5-2 6 1 6-5 9-11 7-3-1-6-4-7-9Zm4 1q5 9 10 6l-5-3q-3-3-5-3Z"/>`,
};
export function engineIcon(engine: Engine, size = 16) {
  if (!(engine in marks)) return icon("sessions",size);
  const mark=marks[engine as keyof typeof marks];
  return html`<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24">${mark}</svg>`;
}
export function badge(engine: Engine) {
  return html`<span class="badge ${engine}">${engineIcon(engine)}${shortNames[engine]}</span>`;
}
export function iconButton(action: string, label: string, glyph: Icon, id = "") {
  return html`<button type="button" class="icon-btn" data-action="${action}" data-id="${id}" aria-label="${label}" title="${label}">${icon(glyph, 17)}</button>`;
}
