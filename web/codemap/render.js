// Code map canvas: cards as HTML, wires as SVG, one camera. Everything is built with textContent, so a hostile label is text.
// The canvas owns its listeners and observer; dispose() removes them all.
const NS = "http://www.w3.org/2000/svg";
export const CARD = {w: 216, h: 104, boundaryW: 160, boundaryH: 64};
export const ZOOM = {min: 0.1, readable: 0.65, max: 2.5, stageMax: 1600};

const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
const svg = (tag, attrs) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); return n; };
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

export function createCanvas(host, {onSelect, onDrill, onEdge, onClear}) {
  const stage = el("div", "cmx-stage"), world = el("div", "cmx-world");
  stage.tabIndex = 0;
  stage.setAttribute("role", "application");
  stage.setAttribute("aria-label", "Code map diagram. Arrow keys move between parts, Enter opens a part, Escape goes back.");
  const scale = el("div", "cmx-scale"), readout = el("span"), reset = el("button", null, "100%");
  reset.type = "button";
  scale.append(readout, reset);
  stage.append(world, scale);
  host.append(stage);
  const ctl = new AbortController(), on = (t, type, fn, opt) => t.addEventListener(type, fn, {...opt, signal: ctl.signal});
  let cam = {x: 0, y: 0, k: 1}, size = {width: 0, height: 0}, drag = null, frame = 0, ids = [], onResize = null;

  // The scale chip is the camera's one honest readout: the percent, why it is small, and when part of the diagram is outside the pane.
  const cue = () => {
    const cropped = size.width * cam.k > stage.clientWidth + 1 || size.height * cam.k > stage.clientHeight + 1;
    readout.textContent = `${Math.round(cam.k * 100)}%${cam.k < ZOOM.readable ? " · fitted to the pane, zoom in to read" : ""}${cropped ? " · drag to pan" : ""}`;
    reset.hidden = Math.abs(cam.k - 1) < 0.005;
  };
  const apply = () => { world.style.transform = `translate(${cam.x}px,${cam.y}px) scale(${cam.k})`; cue(); };
  const fitCam = () => {
    stage.style.height = "";      // measure the stylesheet's height, then grow only as far as the fitted diagram needs
    const w = stage.clientWidth;
    let h = stage.clientHeight;
    if (!w || !h || !size.width) return cam;
    const need = Math.ceil(size.height * clamp(Math.min(1.1, w / size.width), ZOOM.min, ZOOM.max)) + 4;
    if (need > h) { h = Math.min(need, ZOOM.stageMax); stage.style.height = h + "px"; }      // a tall level grows the pane, so nothing is cropped
    // Fit frames every card and boundary connector; below READABLE the chip says so (codemapcx A review 741592, B 742506).
    const k = clamp(Math.min(1.1, w / size.width, h / size.height), ZOOM.min, ZOOM.max);
    const place = (room, content) => (content <= room ? (room - content) / 2 : 0);      // overflow starts at the top-left, boundaries first
    return {k, x: place(w, size.width * k), y: place(h, size.height * k)};
  };

  // Pointer-centred zoom: the point under the pointer stays under the pointer.
  on(stage, "wheel", (ev) => {
    ev.preventDefault();
    const r = stage.getBoundingClientRect(), px = ev.clientX - r.left, py = ev.clientY - r.top, k1 = clamp(cam.k * Math.exp(-ev.deltaY * 0.0015), ZOOM.min, ZOOM.max);
    cam = {k: k1, x: px - (px - cam.x) * (k1 / cam.k), y: py - (py - cam.y) * (k1 / cam.k)};
    apply();
  }, {passive: false});
  // Dragging empty canvas pans; a press on a card, wire hit, or the text inside one never starts a pan.
  on(stage, "pointerdown", (ev) => {
    if (ev.button !== 0 || ev.target.closest(".cmx-card, .cmx-hit, .cmx-scale")) return;
    drag = {x: ev.clientX - cam.x, y: ev.clientY - cam.y, moved: false};
    stage.setPointerCapture(ev.pointerId);
    stage.classList.add("panning");
  });
  on(stage, "pointermove", (ev) => {
    if (!drag) return;
    const nx = ev.clientX - drag.x, ny = ev.clientY - drag.y;
    if (Math.abs(nx - cam.x) + Math.abs(ny - cam.y) > 2) drag.moved = true;
    cam = {...cam, x: nx, y: ny}; apply();
  });
  const release = () => { if (drag) { stage.classList.remove("panning"); if (!drag.moved) onClear(); } drag = null; };
  on(stage, "pointerup", release);
  on(stage, "pointercancel", release);
  on(stage, "keydown", (ev) => {
    if (ev.target !== stage && !ev.target.closest(".cmx-card")) return;
    const at = ids.indexOf(document.activeElement?.dataset?.id);
    if (["ArrowRight", "ArrowDown"].includes(ev.key) && ids.length) { ev.preventDefault(); focus(ids[(at + 1) % ids.length]); }
    else if (["ArrowLeft", "ArrowUp"].includes(ev.key) && ids.length) { ev.preventDefault(); focus(ids[(at <= 0 ? ids.length : at) - 1]); }
  });
  const observer = new ResizeObserver(() => { cancelAnimationFrame(frame); frame = requestAnimationFrame(() => { cue(); if (onResize) onResize(); }); });      // a kept camera in a resized pane must say it now crops
  observer.observe(stage);

  on(reset, "click", () => {      // back to 100% around the pane's centre
    const px = stage.clientWidth / 2, py = stage.clientHeight / 2;
    cam = {k: 1, x: px - (px - cam.x) / cam.k, y: py - (py - cam.y) / cam.k};
    apply();
  });
  function focus(id) { world.querySelector(`.cmx-card[data-id="${CSS.escape(id)}"]`)?.focus(); }

  // scene: {layout, cards: [{id, label, summary, ident, drill, status, change, internal, selected, dim, hit}], edges: [{key, id, kind, provenance, label, on, dim}],
  //         boundary: [{id, side, label, note}]}
  function draw(scene) {
    world.replaceChildren();
    size = {width: scene.layout.width, height: scene.layout.height};
    world.style.width = size.width + "px"; world.style.height = size.height + "px";
    const wires = svg("svg", {class: "cmx-wires", width: size.width, height: size.height, "aria-hidden": "true"});
    const defs = svg("defs", {}), mk = svg("marker", {id: "cmx-arrow", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto"});
    mk.append(svg("path", {d: "M0,0 L10,5 L0,10 z", fill: "currentColor"}));
    defs.append(mk); wires.append(defs);
    for (const e of scene.edges) {
      const d = scene.layout.routes.get(e.key);
      if (!d) continue;
      const cls = `cmx-wire ${e.provenance}${e.on ? " on" : ""}${e.dim ? " dim" : ""}`;
      wires.append(svg("path", {d, class: cls, "marker-end": "url(#cmx-arrow)", "data-kind": e.kind}));
      if (e.inert) continue;      // a boundary wire is context; its connector card is what you click
      const hit = svg("path", {d, class: "cmx-hit", "data-edge": e.id});
      const title = svg("title", {}); title.textContent = e.label;
      hit.append(title);
      hit.addEventListener("click", (ev) => { ev.stopPropagation(); onEdge(e.id); });
      wires.append(hit);
    }
    world.append(wires);
    ids = [];
    for (const c of scene.cards) {
      const p = scene.layout.positions.get(c.id);
      if (!p) continue;
      ids.push(c.id);
      const n = el("div", "cmx-card"), kids = [el("h3", null, c.label)];
      n.dataset.id = c.id; n.tabIndex = 0; n.setAttribute("role", "button");
      n.style.cssText = `left:${p.x}px;top:${p.y}px;width:${p.w}px;min-height:${p.h}px`;
      if (c.summary) kids.push(el("p", null, c.summary));
      kids.push(el("code", null, c.ident));
      const tags = el("div", "cmx-tags");
      if (c.change) tags.append(el("span", "cmx-tag change", c.change));
      if (c.status && c.status !== "present") tags.append(el("span", "cmx-tag status", c.status));
      if (c.internal) tags.append(el("span", "cmx-tag", `${c.internal} inside`));
      if (c.drill) tags.append(el("span", "cmx-tag drill", "Open"));
      if (tags.childElementCount) kids.push(tags);
      n.append(...kids);
      n.title = c.ident;
      n.setAttribute("aria-label", `${c.label}. ${c.summary || c.ident}.${c.drill ? " Enter opens it." : ""}`);
      n.setAttribute("aria-pressed", String(!!c.selected));
      for (const k of ["selected", "dim", "hit"]) if (c[k]) n.classList.add(k);
      if (c.change) n.classList.add("changed");
      n.addEventListener("click", (ev) => { ev.stopPropagation(); onSelect(c.id); });
      n.addEventListener("dblclick", () => { if (c.drill) onDrill(c.id); });
      n.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); if (c.drill) onDrill(c.id); else onSelect(c.id); } });
      world.append(n);
    }
    for (const b of scene.boundary) {
      const p = scene.layout.positions.get(b.id);
      if (!p) continue;
      const n = el("div", `cmx-card boundary ${b.side}`);
      n.style.cssText = `left:${p.x}px;top:${p.y}px;width:${p.w}px;min-height:${p.h}px`;
      n.append(el("h3", null, b.label), el("p", null, b.note));
      n.setAttribute("aria-label", `Boundary connection ${b.side === "in" ? "from" : "to"} ${b.label}`);
      if (b.target) { n.tabIndex = 0; n.setAttribute("role", "button"); n.addEventListener("click", (ev) => { ev.stopPropagation(); b.target(); }); }
      world.append(n);
    }
    apply();
  }

  return {
    draw,
    camera: () => ({...cam}),
    setCamera(next) { cam = {...next}; apply(); },
    fit() { cam = fitCam(); apply(); return {...cam}; },
    focus,
    stage,
    onResize(fn) { onResize = fn; },
    dispose() { ctl.abort(); observer.disconnect(); cancelAnimationFrame(frame); stage.remove(); },
  };
}
