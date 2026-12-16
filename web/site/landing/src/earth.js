// The demo page's overhead figure: how basis measures a house from the outside, step by step. The
// card starts empty; an address goes in; the public aerial photo of the house comes up with a pin
// on it; the public laser scan of the house arrives as dots coloured by height ("Lidar"), drawn on
// dark the way the engine's own pictures show them; everything that is not roof turns grey and the
// roof's dots turn orange; the roof's edge (blue) and the walls (white) draw themselves around
// them; the scan tips onto its side to show the wall and roof heights; and the photo comes back
// with the outline on it and the readings the engine drafted from it (roof, gutters, wall height,
// wall perimeter, siding). In the side view the ground, the top of the walls and the ridge are
// drawn across the house with their heights. Each loop starts empty again and types the address
// again. Every dot, line and height is the product's own (src/data/earth.json, written by
// tools/earth_measure.py, which runs basis.geo.shell on the house's public USGS points under the
// product's settings and places the result on the picture the way the app does). Nothing here is
// drawn by hand: the numbers shown are the engine's (d.readings, d.side), converted to feet.
// It plays when the card comes into view and loops while it stays there (resting on the finished
// picture while a form field has focus). Transform, opacity, stroke and one canvas, in a card whose
// height is set by its width, so nothing moves the page. Reduced motion: the finished picture,
// still. If the photo is not there (it is not in the repository; see web/README.md), the card is
// hidden.
//
// This is the demo page's figure. demo.html?figure=street shows the earlier street-level porch
// figure in its place (this module is imported before street.js, so the swap happens before
// either mounts).
if (new URLSearchParams(location.search).get('figure') === 'street') {
  document.querySelectorAll('[data-earth]').forEach((b) => { b.removeAttribute('data-earth'); b.setAttribute('data-street', ''); });
}
const SVGNS = 'http://www.w3.org/2000/svg';
const reduce = matchMedia('(prefers-reduced-motion: reduce)');
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const svgEl = (tag, attrs) => { const n = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); return n; };
const loaded = (img) => new Promise((ok, no) => { if (img.complete && img.naturalWidth) ok(); else { img.addEventListener('load', ok, { once: true }); img.addEventListener('error', no, { once: true }); } });
const clamp = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
// the landing page's easing, cubic-bezier(.22,.61,.36,1), as a function of time for the canvas
export function ease(t) {
  if (t <= 0) return 0; if (t >= 1) return 1;
  const bx = (u) => 3 * (1 - u) * (1 - u) * u * 0.22 + 3 * (1 - u) * u * u * 0.36 + u * u * u;
  const by = (u) => 3 * (1 - u) * (1 - u) * u * 0.61 + 3 * (1 - u) * u * u + u * u * u;
  let lo = 0, hi = 1, u = t;
  for (let i = 0; i < 24; i++) { u = (lo + hi) / 2; if (bx(u) < t) lo = u; else hi = u; }
  return by(u);
}
const EASE = 'cubic-bezier(.22,.61,.36,1)';

// The steps, in the order the card plays them: what the step strip names, and what the label in
// the picture's corner says while it plays.
export const STEPS = [
  { id: 'picture', name: 'Picture', say: 'The aerial photo of the house', label: 'Aerial photo' },
  { id: 'scan', name: 'Laser dots', say: 'The laser scan arrives as dots, coloured by height', label: 'Lidar' },
  { id: 'roof', name: 'Roof dots', say: 'Only the roof dots are kept; the ground and the trees go grey', label: 'Lidar' },
  { id: 'outline', name: 'Outline', say: 'The roof edge and the walls are drawn around the roof dots', label: 'Lidar' },
  { id: 'side', name: 'Side view', say: 'From the side: the walls and the roof', label: 'Lidar, from the side' },
];
const GROUND = 0, NOT_ROOF = 1, ROOF = 2, THIS_ROOF = 3;

// height above the ground (m) to a colour, as the engine's own pictures draw the scan: the ground
// grey; above it red low to yellow high (ten metres and up)
export function heightColour(h, kind) {
  if (kind === GROUND || h < 1) return 'rgb(95,95,100)';
  const t = Math.min(h / 10, 1);
  return `rgb(${Math.round(200 + 55 * t)},${Math.round(60 + 180 * t)},${Math.round(40 + 20 * t)})`;
}
// the roof step: roof dots orange, everything else dark grey
export const ROOF_COLOUR = 'rgb(255,150,40)', OTHER_COLOUR = 'rgb(45,45,52)';
const DOT_M = 0.24; // a dot's width on the ground (m), as the engine's pictures draw them

async function mount(box) {
  const d = await (await fetch(new URL('data/earth.json', import.meta.url))).json();
  const W = d.photo.width, H = d.photo.height, side = d.side, MPP = side.metres_per_px;
  box.setAttribute('aria-label', 'An address typed into basis; the aerial photo of the house from above; the public laser scan of it as dots coloured by height; the ground and the trees greyed out, leaving the roof; the roof edge and the walls drawn around it; a side view of the walls and the roof with the heights of the walls and the ridge; and the picture with the outline on it and the measurements basis drafted.');

  const bar = el('div', 'msr-bar');
  const addr = el('span', 'msr-addr');
  const typed = el('span', 'msr-typed', d.address);
  addr.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 14.5s4.5-4.1 4.5-7.7a4.5 4.5 0 0 0-9 0c0 3.6 4.5 7.7 4.5 7.7z"/><circle cx="8" cy="6.7" r="1.6"/></svg>';
  addr.append(typed, el('i', 'msr-caret'));
  const state = el('span', 'msr-state');
  const logo = el('img', 'msr-logo');
  logo.src = new URL('../../assets/basis-mark.png', document.baseURI).href; logo.alt = ''; logo.width = 22; logo.height = 22;
  const brand = el('span', 'msr-brand');
  brand.append(logo, el('span', 'wm', 'basis'));
  bar.append(brand, addr, state);

  const stage = el('div', 'msr-stage');
  stage.style.aspectRatio = `${W} / ${H}`;
  const photo = el('img', 'msr-photo');
  photo.alt = ''; photo.width = W; photo.height = H; photo.decoding = 'async';
  photo.src = new URL(d.photo.src, document.baseURI).href;
  const shade = el('div', 'msr-shade'); // darkens the picture under the dots
  const canvas = el('canvas', 'msr-dots');
  canvas.setAttribute('aria-hidden', 'true');
  const svg = svgEl('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none', class: 'msr-svg', 'aria-hidden': 'true' });
  const line = (cls) => { const g = svgEl('g', { class: `msr-dim ${cls}` }); const halo = svgEl('path', { class: 'msr-halo', pathLength: '1' }), ink = svgEl('path', { class: 'msr-ink', pathLength: '1' }); g.append(halo, ink); svg.append(g); return { g, paths: [halo, ink] }; };
  const prism = line('is-walls'), walls = line('is-wall'), outline = line('is-roof'), profile = line('is-profile');
  // the pin keeps its own size at any width (a point on the picture, placed by fractions)
  const pin = el('span', 'msr-pin');
  pin.innerHTML = '<svg viewBox="-10 -28 20 29" aria-hidden="true"><path d="M0 0c-1.8-6-9-10.5-9-17.5a9 9 0 0 1 18 0C9-10.5 1.8-6 0 0z"/><circle cx="0" cy="-17.5" r="3.4"/></svg>';
  pin.style.left = `${(d.pin[0] / W) * 100}%`; pin.style.top = `${(d.pin[1] / H) * 100}%`;
  const src = el('span', 'msr-src', STEPS[0].label);
  const credit = el('span', 'msr-credit', `Photo: ${d.photo.credit_short} ${String.fromCharCode(0xb7)} Lidar: USGS`);
  // the side view's heights: the ground, the top of the walls and the ridge, across the house
  const FT = 3.28084, SQFT = 10.7639;
  const feet = (m) => `${(m * FT).toFixed(1)} ft`;
  const heights = el('div', 'msr-heights');
  heights.setAttribute('aria-hidden', 'true');
  const hline = (cls, text) => { const h = el('span', `msr-h ${cls}`); h.append(el('b', null, text)); heights.append(h); return h; };
  const hRidge = hline('is-ridge', `Ridge ${feet(side.ridge_m)}`), hWall = hline('is-wall', `Wall top ${feet(side.eave_m)}`), hGround = hline('is-ground', 'Ground');
  // what basis drafted, shown on the finished picture
  const r = d.readings;
  const read = el('dl', 'msr-read');
  for (const [k, v] of [
    ['Roof (sloped surface)', `${Math.round(r.roof_surface_m2 * SQFT).toLocaleString('en-US')} sq ft`],
    ['Gutters', `${Math.round(r.gutters_m * FT).toLocaleString('en-US')} ft`],
    ['Wall height', feet(r.wall_height_m)],
    ['Wall perimeter', `${Math.round(r.wall_perimeter_m * FT).toLocaleString('en-US')} ft`],
    ['Siding (before windows)', `${Math.round(r.siding_m2 * SQFT).toLocaleString('en-US')} sq ft`],
  ]) { read.append(el('dt', null, k), el('dd', null, v)); }
  // each wall's length, beside its side of the outline, as the step-by-step walk labels them
  const sides = el('div', 'msr-sides');
  sides.setAttribute('aria-hidden', 'true');
  for (const [x, y, m] of d.sides || []) { const t = el('span', null, `${Math.round(m * FT)} ft`); t.style.left = `${(x / W) * 100}%`; t.style.top = `${(y / H) * 100}%`; sides.append(t); }
  stage.append(photo, shade, canvas, svg, pin, heights, sides, read, src, credit);

  const steps = el('ol', 'msr-steps');
  steps.setAttribute('aria-hidden', 'true');
  const cells = STEPS.map((s) => { const li = el('li'); li.dataset.step = s.id; li.append(el('i'), el('span', null, s.name)); steps.append(li); return li; });
  const say = el('p', 'msr-say'); // a phone shows the playing step's sentence under the strip
  say.setAttribute('aria-hidden', 'true');
  const note = el('p', 'msr-note');
  note.append(el('span', null, d.note));

  await loaded(photo);
  box.classList.add('is-earth');
  box.replaceChildren(bar, stage, steps, say, note);

  // ---------------------------------------------------------------- the scene
  // Positions are in the picture's own units (W x H, d.photo); a height in metres is MPP-scaled
  // to the same units, so the side view is drawn to the picture's scale. The tilt turns the scan
  // about the east-west line through the house's middle, as seen from the south, and zooms on it.
  const rows = d.dots.rows;
  const N = rows.length;
  const rx = d.roof.map((p) => p[0]), ry = d.roof.map((p) => p[1]);
  const C = [(Math.min(...rx) + Math.max(...rx)) / 2, (Math.min(...ry) + Math.max(...ry)) / 2];
  const ZOOM = 2.1;
  const order = new Float32Array(N), jitter = new Float32Array(N);
  let seed = 7; const rand = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  for (let i = 0; i < N; i++) { jitter[i] = rand(); order[i] = 0.8 * (rows[i][1] / H) + 0.2 * jitter[i]; } // north to south, a little ragged, as a strip is flown
  const colours = rows.map((r) => heightColour(r[2], r[3]));
  const roofish = rows.map((r) => r[3] >= ROOF);
  const v = { arrive: 0, cull: 0, others: 0, tilt: 0, gone: 0, shade: 0, side: 0 }; // the scene's state, 0 to 1 each

  function project(x, y, h) {
    const t = ease(v.tilt), a = (t * Math.PI) / 2, z = 1 + (ZOOM - 1) * t;
    const ridge = side.ridge_m / MPP, oy = t * (z * ridge / 2 + (H / 2 - C[1]) - 6);
    return [C[0] + z * (x - C[0]), C[1] + oy + z * ((y - C[1]) * Math.cos(a) - (h / MPP) * Math.sin(a))];
  }
  const ringPath = (pts, h) => `M${pts.map((p) => project(p[0], p[1], h).map((n) => n.toFixed(1)).join(' ')).join('L')}Z`;
  function shapes() {
    outline.paths.forEach((p) => p.setAttribute('d', ringPath(d.roof, side.eave_m)));
    walls.paths.forEach((p) => p.setAttribute('d', ringPath(d.walls, side.eave_m)));
    if (v.tilt > 0) {
      const top = ringPath(d.walls, side.eave_m), base = ringPath(d.walls, 0);
      const posts = d.walls.map((p) => { const a = project(p[0], p[1], 0), b = project(p[0], p[1], side.eave_m); return `M${a[0].toFixed(1)} ${a[1].toFixed(1)}L${b[0].toFixed(1)} ${b[1].toFixed(1)}`; }).join('');
      prism.paths.forEach((p) => p.setAttribute('d', base + top + posts));
    }
    const g = (x, h) => project(x, C[1], h).map((n) => n.toFixed(1)).join(' ');
    const [w0, w1] = side.walls_x, [r0, r1] = side.roof_x;
    const reach = (r1 - r0) * 0.45; // the ground runs a little past the roof's edges
    const dpath = `M${g(r0 - reach, 0)}L${g(w0, 0)}L${g(w0, side.eave_m)}L${g(r0, side.eave_m)}L${g(side.ridge_x, side.ridge_m)}L${g(r1, side.eave_m)}L${g(w1, side.eave_m)}L${g(w1, 0)}L${g(r1 + reach, 0)}`;
    profile.paths.forEach((p) => p.setAttribute('d', dpath));
  }

  function placeHeights() { // at the full tilt: each height's line across the stage, by fraction
    const y = (h) => `${(project(C[0], C[1], h)[1] / H) * 100}%`;
    const keep = v.tilt; v.tilt = 1;
    hRidge.style.top = y(side.ridge_m); hWall.style.top = y(side.eave_m); hGround.style.top = y(0);
    v.tilt = keep;
  }
  const ctx = canvas.getContext('2d');
  let scale = 1, dpr = 1;
  function size() {
    const r = stage.getBoundingClientRect();
    if (!r.width) return;
    dpr = Math.min(2, devicePixelRatio || 1);
    canvas.width = Math.round(r.width * dpr); canvas.height = Math.round(r.height * dpr);
    scale = r.width / W;
    draw();
  }
  function draw() {
    shade.style.opacity = String(v.shade);
    // the walls show as a box while the scan turns, and leave the finished side view to the profile
    prism.g.style.opacity = String(Math.min(1, 3 * Math.sin(Math.PI * clamp(v.tilt)) ** 2));
    // only while the scan is on its side: otherwise the stylesheet decides (the empty card hides the photo)
    photo.style.opacity = credit.style.opacity = v.side ? String(1 - 0.92 * v.side) : '';
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (v.arrive <= 0 || v.gone >= 1) return;
    const k = scale * dpr, zoom = 1 + (ZOOM - 1) * ease(v.tilt);
    const half = Math.max(DOT_M / MPP / 2, 0.75 / k); // never under a device pixel and a half
    ctx.setTransform(k, 0, 0, k, 0, 0);
    const c = v.cull;
    for (let i = 0; i < N; i++) {
      const [x, y, h, kind] = rows[i];
      let a = clamp((v.arrive * 1.25 - order[i]) / 0.25);
      if (!a) continue;
      if (kind !== THIS_ROOF) a *= 1 - v.others;
      a *= 1 - v.gone;
      if (a <= 0.01) continue;
      const [px, py] = v.tilt ? project(x, y, h) : [x, y];
      const r = half * (kind === THIS_ROOF ? Math.sqrt(zoom) : 1) * (1 + 0.8 * (1 - clamp(a * 1.4)));
      // the scan's colours, crossing to the roof step's (roof orange, the rest grey) as c goes to 1
      if (c < 1) { ctx.globalAlpha = a * (1 - c); ctx.fillStyle = colours[i]; ctx.fillRect(px - r, py - r, 2 * r, 2 * r); }
      if (c > 0) { ctx.globalAlpha = a * c; ctx.fillStyle = roofish[i] ? ROOF_COLOUR : OTHER_COLOUR; ctx.fillRect(px - r, py - r, 2 * r, 2 * r); }
    }
    ctx.globalAlpha = 1;
  }
  new ResizeObserver(size).observe(stage);

  // ---------------------------------------------------------------- the sequence
  const STATES = { wait: 'Enter an address', find: 'Finding the property', measure: 'Measuring', done: 'Drafted' };
  const status = (k) => { state.textContent = STATES[k]; state.classList.toggle('is-done', k === 'done'); state.classList.toggle('is-busy', k === 'find' || k === 'measure'); };
  function step(id) { // the strip: steps before are done, this one plays
    const at = STEPS.findIndex((s) => s.id === id);
    cells.forEach((li, i) => { li.classList.toggle('is-done', id === 'all' || i < at); li.classList.toggle('is-now', i === at); });
    const s = STEPS[at];
    say.textContent = s ? s.say : id === 'all' ? 'Drafted: the roof outline on the picture' : '';
    src.textContent = s ? s.label : STEPS[0].label;
  }
  const show = (g, on) => { g.g.style.visibility = on ? '' : 'hidden'; };
  function setState(start) {
    box.classList.toggle('is-hold', start);
    typed.textContent = start ? '' : d.address;
    addr.classList.remove('is-typing');
    Object.assign(v, { arrive: 0, cull: 0, others: 0, tilt: 0, gone: 0, shade: 0, side: 0 });
    show(outline, !start); show(walls, !start); show(prism, false); show(profile, false);
    pin.style.visibility = 'hidden';
    note.classList.toggle('is-on', !start);
    read.classList.toggle('is-on', !start); sides.classList.toggle('is-on', !start); heights.classList.remove('is-on');
    step(start ? null : 'all');
    if (!start) cells.forEach((li) => li.classList.add('is-done'));
    status(start ? 'wait' : 'done');
    shapes(); draw();
  }

  let run = 0;
  const live = [];
  const stale = () => new Error('stale');
  const wait = (ms, token) => new Promise((ok, no) => setTimeout(() => (token === run ? ok() : no(stale())), ms));
  const anim = (node, frames, opts) => { const a = node.animate(frames, { easing: EASE, fill: 'backwards', ...opts }); live.push(a); return a.finished; };
  // a canvas tween: moves the named state values to their targets over ms, drawing every frame
  const tween = (to, ms, token) => new Promise((ok, no) => {
    const from = {}; for (const k in to) from[k] = v[k];
    const t0 = performance.now();
    const tick = (t) => {
      if (token !== run) return no(stale());
      const k = Math.min(1, (t - t0) / ms), e = ease(k);
      for (const key in to) v[key] = key === 'tilt' || key === 'arrive' ? from[key] + (to[key] - from[key]) * k : from[key] + (to[key] - from[key]) * e;
      if ('tilt' in to) shapes();
      draw();
      if (k < 1) requestAnimationFrame(tick); else ok();
    };
    requestAnimationFrame(tick);
  });
  const trace = (g, ms) => { show(g, true); return Promise.all(g.paths.map((p) => anim(p, [{ strokeDasharray: 1, strokeDashoffset: 1 }, { strokeDasharray: 1, strokeDashoffset: 0 }], { duration: ms }))); };

  async function play(first) {
    const token = ++run;
    live.splice(0).forEach((a) => a.cancel());
    if (first) setState(true);
    try {
      if (!first) {
        // the loop: the finished photo and its outline fade to the empty card, which starts again
        box.classList.add('is-hold');
        read.classList.remove('is-on'); sides.classList.remove('is-on');
        await Promise.all([photo, credit, src, ...outline.paths, ...walls.paths].map((n) => anim(n, [{ opacity: 1 }, { opacity: 0 }], { duration: 600, fill: 'forwards' })));
        live.splice(0).forEach((a) => a.cancel());
        setState(true);
      }
      await wait(first ? 500 : 700, token);
      addr.classList.add('is-typing');
      for (let i = 1; i <= d.address.length; i++) { typed.textContent = d.address.slice(0, i); await wait(d.address[i - 1] === ' ' ? 70 : 34 + (i % 3) * 9, token); }
      await wait(380, token);
      addr.classList.remove('is-typing');
      status('find');
      await wait(700, token);
      box.classList.remove('is-hold');
      step('picture');
      await anim(photo, [{ opacity: 0, transform: 'scale(1.05)' }, { opacity: 1, transform: 'none' }], { duration: 800 });
      // 1. the pin lands on the house
      status('measure');
      pin.style.visibility = 'visible';
      await anim(pin, [{ opacity: 0, transform: 'translateY(-18px)' }, { opacity: 1, transform: 'none' }], { duration: 520, easing: 'cubic-bezier(.3,1.4,.5,1)' });
      await wait(700, token);
      // 2. the laser scan arrives over the picture, coloured by height
      step('scan');
      anim(src, [{ opacity: 0 }, { opacity: 1 }], { duration: 300 });
      anim(pin, [{ opacity: 1 }, { opacity: 0 }], { duration: 400, fill: 'forwards' });
      await Promise.all([tween({ shade: 1 }, 700, token), wait(150, token).then(() => tween({ arrive: 1 }, 1900, token))]);
      pin.style.visibility = 'hidden';
      await wait(900, token);
      // 3. only the roof dots are kept: the roofs turn orange, everything else grey
      step('roof');
      await tween({ cull: 1 }, 1000, token);
      await wait(800, token);
      // 4. the roof's edge (blue) and the walls inside it (white) are drawn around this roof
      step('outline');
      await trace(outline, 1100);
      await trace(walls, 700);
      sides.classList.add('is-on');
      await wait(1800, token);
      // 5. from the side: the scan tips over, the walls rise, the roof's profile is drawn
      step('side');
      sides.classList.remove('is-on');
      anim(src, [{ opacity: 0 }, { opacity: 1 }], { duration: 300 });
      await tween({ others: 1, side: 1 }, 450, token);
      show(prism, true);
      await tween({ tilt: 1 }, 1400, token);
      await trace(profile, 900);
      placeHeights(); heights.classList.add('is-on');
      await wait(2600, token);
      heights.classList.remove('is-on');
      anim(profile.g, [{ opacity: 1 }, { opacity: 0 }], { duration: 400 });
      await tween({ tilt: 0, side: 0 }, 1200, token);
      show(profile, false); show(prism, false);
      await wait(300, token);
      // 6. the dots go; the picture stays, with the outline on it
      step('all');
      anim(src, [{ opacity: 0 }, { opacity: 1 }], { duration: 300 });
      await tween({ gone: 1, shade: 0 }, 900, token);
      status('done');
      note.classList.add('is-on');
      read.classList.add('is-on'); sides.classList.add('is-on');
      await wait(5200, token);
      next(token);
    } catch { /* replaced by a newer run */ }
  }
  function settle() { run++; live.splice(0).forEach((a) => a.cancel()); setState(false); }

  // The loop runs while the card is on screen and no form field is being filled in; otherwise it
  // rests on the finished picture and starts again from the picture when both are true.
  let inView = false, started = false, waiting = false;
  const form = document.querySelector('[data-demo]');
  const busy = () => !!(form && form.contains(document.activeElement));
  function next(token) {
    if (token !== run) return;
    if (inView && !busy() && !document.hidden) play(false); else waiting = true;
  }
  const resume = () => { if (waiting && inView && !busy() && !document.hidden && !reduce.matches) { waiting = false; play(false); } };

  setState(false);
  if (reduce.matches || !('IntersectionObserver' in window) || !box.animate) return;
  setState(true);
  new IntersectionObserver(([e]) => {
    inView = e.isIntersecting;
    if (inView && !started) { started = true; play(true); } else resume();
  }, { threshold: 0.35 }).observe(box);
  form?.addEventListener('focusout', () => setTimeout(resume, 0));
  document.addEventListener('visibilitychange', resume);
  reduce.addEventListener('change', () => { if (reduce.matches) { waiting = false; settle(); } });
}

document.querySelectorAll('[data-earth]').forEach((box) => mount(box).catch(() => { box.hidden = true; }));
