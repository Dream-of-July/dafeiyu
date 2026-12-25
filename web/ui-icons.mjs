// Line icons on a 20 grid, one stroke weight.
import {raw} from './ui-dom.mjs';

const PATHS = {
  home: '<path d="M3.2 9.2 10 3.4l6.8 5.8"/><path d="M5 8v8.2h10V8"/><path d="M8.3 16.2v-4.4h3.4v4.4"/>',
  chat: '<path d="M10 3.6c4.2 0 7.2 2.6 7.2 6s-3 6-7.2 6c-.8 0-1.6-.1-2.3-.3L4 16.8l.9-3C3.6 12.8 2.8 11.3 2.8 9.6c0-3.4 3-6 7.2-6Z"/>',
  person: '<circle cx="10" cy="7" r="3.1"/><path d="M3.9 16.6c.7-3 3-4.7 6.1-4.7s5.4 1.7 6.1 4.7"/>',
  people: '<circle cx="7.6" cy="7.4" r="2.6"/><path d="M2.6 15.8c.5-2.6 2.4-4 5-4s4.5 1.4 5 4"/><path d="M12.6 5.1a2.5 2.5 0 0 1 .4 4.7M14.2 12.2c1.7.5 2.8 1.8 3.2 3.6"/>',
  face: '<circle cx="10" cy="10" r="7"/><path d="M7.2 12.2c1.5 1.7 4.1 1.7 5.6 0"/><path d="M7.7 8v.1M12.3 8v.1" stroke-width="2.2"/>',
  voice: '<path d="M3.5 8.3v3.4M6.8 5.8v8.4M10 3.6v12.8M13.2 6.6v6.8M16.5 8.5v3"/>',
  clock: '<circle cx="10" cy="10" r="7"/><path d="M10 6v4.3l2.8 1.7"/>',
  book: '<path d="M4.2 4.4c2.2-.6 4.2-.3 5.8.9 1.6-1.2 3.6-1.5 5.8-.9v11c-2.2-.6-4.2-.3-5.8.9-1.6-1.2-3.6-1.5-5.8-.9Z"/><path d="M10 5.3v11"/>',
  picture: '<rect x="3" y="4" width="14" height="12" rx="2.6"/><circle cx="7.3" cy="8.2" r="1.3"/><path d="m3.6 14.4 3.7-3.3 2.5 2.1 3.3-3.3 3.6 3.4"/>',
  star: '<path d="m10 3.3 2 4.3 4.7.6-3.4 3.2.8 4.7L10 13.8l-4.1 2.3.8-4.7-3.4-3.2 4.7-.6Z"/>',
  tool: '<path d="M12.9 3.6a4 4 0 0 0-4 5.3L3.7 14a1.6 1.6 0 0 0 2.3 2.3l5.2-5.2a4 4 0 0 0 5.1-5l-2.4 2.3-2-.5-.5-2Z"/>',
  gauge: '<path d="M4.3 15.2a7.4 7.4 0 1 1 11.4 0"/><path d="m10 11.3 3-3.8"/><circle cx="10" cy="11.5" r=".9"/>',
  chip: '<rect x="5.2" y="5.2" width="9.6" height="9.6" rx="2"/><path d="M8 2.9v2.3M12 2.9v2.3M8 14.8v2.3M12 14.8v2.3M2.9 8h2.3M2.9 12h2.3M14.8 8h2.3M14.8 12h2.3"/>',
  shield: '<path d="M10 3 4.3 5.1v4.3c0 3.6 2.3 6.1 5.7 7.6 3.4-1.5 5.7-4 5.7-7.6V5.1Z"/>',
  gear: '<circle cx="10" cy="10" r="2.5"/><path d="M10 3v2.2M10 14.8V17M3 10h2.2M14.8 10H17M5.1 5.1l1.5 1.5M13.4 13.4l1.5 1.5M14.9 5.1l-1.5 1.5M6.6 13.4l-1.5 1.5"/>',
  phone: '<rect x="5.8" y="2.8" width="8.4" height="14.4" rx="2.3"/><path d="M8.9 14.7h2.2"/>',
  moon: '<path d="M15.9 12.1A6.6 6.6 0 0 1 7.9 4.1a6.6 6.6 0 1 0 8 8Z"/>',
  pause: '<path d="M7.2 5v10M12.8 5v10" stroke-width="2.2"/>',
  play: '<path d="M7 4.8v10.4l8.3-5.2Z"/>',
  at: '<circle cx="10" cy="10" r="2.7"/><path d="M12.7 7.5v3.4c0 2.7 3.9 2.2 3.9-1A6.6 6.6 0 1 0 14 15.3"/>',
  search: '<circle cx="8.8" cy="8.8" r="5"/><path d="m12.6 12.6 4 4"/>',
  up: '<path d="M10 16V4.4M5.2 9.2 10 4.4l4.8 4.8" stroke-width="2"/>',
  back: '<path d="M12.3 4.5 6.8 10l5.5 5.5"/>', go: '<path d="M7.7 4.5 13.2 10l-5.5 5.5"/>', down: '<path d="m4.5 7.5 5.5 5.5 5.5-5.5"/>',
  close: '<path d="m5.5 5.5 9 9M14.5 5.5l-9 9"/>', plus: '<path d="M10 4.3v11.4M4.3 10h11.4"/>', check: '<path d="m4.6 10.6 3.6 3.6 7.2-8"/>',
  info: '<circle cx="10" cy="10" r="7"/><path d="M10 9.3v4M10 6.7v.1" stroke-width="1.8"/>',
  warn: '<path d="M10 3.6 17.2 16H2.8Z"/><path d="M10 8.3v3.5M10 13.9v.1" stroke-width="1.7"/>',
  file: '<path d="M5.5 3.2h5.8l3.5 3.5v10.1H5.5Z"/><path d="M11 3.4v3.5h3.6"/>', link: '<path d="m8.4 11.6 3.2-3.2M9 6l1.4-1.4a3.5 3.5 0 0 1 5 5L14 11M11 14l-1.4 1.4a3.5 3.5 0 0 1-5-5L6 9"/>',
  bubble: '<path d="M10 4.2c3.9 0 6.8 2.4 6.8 5.5s-2.9 5.5-6.8 5.5l-3.7 1.7.6-2.3C4.7 13.7 3.2 11.9 3.2 9.7 3.2 6.6 6.1 4.2 10 4.2Z"/><path d="M7 8.7h6M7 11.1h3.8"/>',
};
export const icon = (name, cls = '') => raw(`<svg class="ic ${cls}" viewBox="0 0 20 20" aria-hidden="true">${PATHS[name] || ''}</svg>`);
