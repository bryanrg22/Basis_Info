// The demo page's figure: an address goes in, the street-level picture of the building comes up,
// and the porch front's dimensions draw themselves on it, each one reading out as its line lands.
// The picture is one street-level capture of a house on public ground (a 1915 bungalow in a
// national historic site); the dimensions are src/data/street.json, written by
// tools/street_measure.py, which reads the scale off the porch's brick coursing and checks the
// readings against the house's published measured drawings. Nothing here is typed in by hand: the
// numbers, the lines' positions, the address and the note all come from that file.
// Played once when the card comes into view, and again from Replay. Transform, opacity, stroke and
// text only, in a card whose height is set by its width, so nothing moves the page. Reduced motion:
// the finished state, still. If the picture is not there (it is not in the repository; see
// web/README.md), the card is hidden.
const SVGNS = 'http://www.w3.org/2000/svg';
const EASE = 'cubic-bezier(.22,.61,.36,1)';
const reduce = matchMedia('(prefers-reduced-motion: reduce)');
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const svgEl = (tag, attrs) => { const n = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); return n; };
const PRIME = String.fromCharCode(0x2032), DPRIME = String.fromCharCode(0x2033);
export const feetInches = (inches) => { const n = Math.round(inches); return `${Math.floor(n / 12)}${PRIME} ${n % 12}${DPRIME}`; };
const loaded = (img) => new Promise((ok, no) => { if (img.complete && img.naturalWidth) ok(); else { img.addEventListener('load', ok, { once: true }); img.addEventListener('error', no, { once: true }); } });

async function mount(box) {
  const d = await (await fetch(new URL('data/street.json', import.meta.url))).json();
  const W = d.photo.width, H = d.photo.height;

  const bar = el('div', 'msr-bar');
  const addr = el('span', 'msr-addr');
  const typed = el('span', 'msr-typed', d.address);
  addr.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 14.5s4.5-4.1 4.5-7.7a4.5 4.5 0 0 0-9 0c0 3.6 4.5 7.7 4.5 7.7z"/><circle cx="8" cy="6.7" r="1.6"/></svg>';
  addr.append(typed, el('i', 'msr-caret'));
  const state = el('span', 'msr-state');
  bar.append(el('span', 'wm', 'basis'), addr, state);

  const stage = el('div', 'msr-stage');
  stage.style.aspectRatio = `${W} / ${H}`;
  const photo = el('img', 'msr-photo');
  photo.alt = ''; photo.width = W; photo.height = H; photo.decoding = 'async';
  photo.src = new URL(d.photo.src, document.baseURI).href;
  const svg = svgEl('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none', class: 'msr-svg', 'aria-hidden': 'true' });
  const chips = el('div', 'msr-chips');
  chips.setAttribute('aria-hidden', 'true');
  const seg = (a, b) => `M${a[0]} ${a[1]}L${b[0]} ${b[1]}`;
  const lines = d.lines.map((l) => {
    const g = svgEl('g', { class: 'msr-dim', 'data-line': l.id });
    // the end ticks: short strokes across the line at each end
    const dx = l.to[0] - l.from[0], dy = l.to[1] - l.from[1], len = Math.hypot(dx, dy), nx = (-dy / len) * 7, ny = (dx / len) * 7;
    const ticks = [l.from, l.to].map((p) => seg([p[0] - nx, p[1] - ny], [p[0] + nx, p[1] + ny])).join('');
    const reach = l.reach.map(([a, b]) => seg(a, b)).join('');
    const parts = [];
    for (const cls of ['msr-halo', 'msr-ink']) {
      const r = svgEl('path', { d: reach + ticks, class: `${cls} msr-ends` });
      const p = svgEl('path', { d: seg(l.from, l.to), class: cls, pathLength: '1' });
      g.append(r, p); parts.push({ r, p });
    }
    svg.append(g);
    const chip = el('span', 'msr-chip', l.text);
    chip.style.left = `${((l.from[0] + l.to[0]) / 2 / W) * 100}%`;
    chip.style.top = `${((l.from[1] + l.to[1]) / 2 / H) * 100}%`;
    chips.append(chip);
    return { ...l, g, parts, chip };
  });
  const src = el('span', 'msr-src', `Street View ${String.fromCharCode(0xb7)} ${d.photo.captured}`);
  const credit = el('span', 'msr-credit', `${String.fromCharCode(0xa9)} Google`);
  const replay = el('button', 'msr-replay', 'Replay');
  replay.type = 'button'; replay.hidden = true;
  stage.append(photo, svg, chips, src, credit, replay);

  const rows = el('ol', 'msr-rows');
  const cells = d.lines.map((r) => {
    const li = el('li'); const v = el('b', null, r.text);
    li.append(el('span', null, r.name), v); rows.append(li);
    return { id: r.id, li, v };
  });
  const note = el('p', 'msr-note');
  note.append(el('span', null, d.note));

  await loaded(photo);
  box.replaceChildren(bar, stage, rows, note);

  const STATES = { wait: 'Enter an address', find: 'Finding the street view', measure: 'Measuring', done: 'Measured' };
  const say = (k) => { state.textContent = STATES[k]; state.classList.toggle('is-done', k === 'done'); state.classList.toggle('is-busy', k === 'find' || k === 'measure'); };
  function setState(start) {
    box.classList.toggle('is-hold', start);
    typed.textContent = start ? '' : d.address;
    addr.classList.toggle('is-typing', false);
    for (const l of lines) { l.g.style.visibility = start ? 'hidden' : ''; l.chip.classList.toggle('is-on', !start); l.chip.textContent = l.text; }
    for (const c of cells) c.li.classList.toggle('is-on', !start);
    note.classList.toggle('is-on', !start);
    say(start ? 'wait' : 'done');
  }

  let run = 0;
  const wait = (ms, token) => new Promise((ok, no) => setTimeout(() => (token === run ? ok() : no(new Error('stale'))), ms));
  const live = [];
  const anim = (node, frames, opts) => { const a = node.animate(frames, { easing: EASE, fill: 'backwards', ...opts }); live.push(a); return a.finished; };
  function count(l, ms, token) {  // the label counts up to its reading as the line lands
    const t0 = performance.now();
    return new Promise((ok) => {
      const tick = (t) => {
        if (token !== run) return ok();
        const k = Math.min(1, (t - t0) / ms);
        l.chip.textContent = k >= 1 ? l.text : feetInches(l.inches * (1 - Math.pow(1 - k, 3)));
        if (k < 1) requestAnimationFrame(tick); else ok();
      };
      requestAnimationFrame(tick);
    });
  }
  async function play() {
    const token = ++run;
    replay.hidden = true;
    live.splice(0).forEach((a) => a.cancel());
    setState(true);
    try {
      await wait(500, token);
      addr.classList.add('is-typing');
      for (let i = 1; i <= d.address.length; i++) { typed.textContent = d.address.slice(0, i); await wait(d.address[i - 1] === ' ' ? 70 : 34 + (i % 3) * 9, token); }
      await wait(380, token);
      addr.classList.remove('is-typing');
      say('find');
      await wait(700, token);
      box.classList.remove('is-hold');
      await anim(photo, [{ opacity: 0, transform: 'scale(1.05)' }, { opacity: 1, transform: 'none' }], { duration: 800 });
      anim(src, [{ opacity: 0 }, { opacity: 1 }], { duration: 400 });
      await wait(500, token);
      say('measure');
      for (const l of lines) {
        l.g.style.visibility = '';
        for (const { r } of l.parts) anim(r, [{ opacity: 0 }, { opacity: 1 }], { duration: 220 });
        const cell = cells.find((c) => c.id === l.id);
        l.chip.textContent = feetInches(0); l.chip.classList.add('is-on');
        anim(l.chip, [{ opacity: 0, scale: .9 }, { opacity: 1, scale: 1 }], { duration: 260 });
        await Promise.all([
          ...l.parts.map(({ p }) => anim(p, [{ strokeDasharray: 1, strokeDashoffset: 1 }, { strokeDasharray: 1, strokeDashoffset: 0 }], { duration: 760 })),
          count(l, 760, token),
        ]);
        cell.li.classList.add('is-on');
        anim(cell.v, [{ opacity: 0, transform: 'translateY(4px)' }, { opacity: 1, transform: 'none' }], { duration: 320 });
        await wait(420, token);
      }
      say('done');
      note.classList.add('is-on');
      replay.hidden = false;
    } catch { /* replaced by a newer run */ }
  }
  function settle() { run++; live.splice(0).forEach((a) => a.cancel()); setState(false); }

  replay.addEventListener('click', () => play());
  setState(false);
  if (reduce.matches || !('IntersectionObserver' in window) || !box.animate) return;
  setState(true);
  const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) { io.disconnect(); play(); } }, { threshold: 0.35 });
  io.observe(box);
  reduce.addEventListener('change', () => { if (reduce.matches) { io.disconnect(); settle(); replay.hidden = true; } });
}

document.querySelectorAll('[data-street]').forEach((box) => mount(box).catch(() => { box.hidden = true; }));
