// P39-10: the default center pane contains both lanes and usable composer controls.
// Fixtures only; sends are intercepted. Run through run_page.mjs.
import {writeFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: conversation geometry requires fixtures=1");
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl), pending = new Map(), errors = [];
let nextId = 0;
ws.addEventListener("message", ({data}) => {
  const item = JSON.parse(data);
  if (pending.has(item.id)) {
    const call = pending.get(item.id); pending.delete(item.id);
    item.error ? call.reject(new Error(item.error.message)) : call.resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
const js = async (expression) => {
  const result = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  return result.result.value;
};
const rows = [];
try {
  await send("Runtime.enable"); await send("Page.enable");
  await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
  // This runner owns a disposable Chrome profile. Each page starts with the product's saved-layout defaults.
  await send("Page.addScriptToEvaluateOnNewDocument", {source: "localStorage.clear();"});
  for (const [width, height] of [[1501, 1000], [1920, 1080], [2240, 1000]]) {
    await send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: false});
    await send("Page.navigate", {url: base});
    await js(`(async () => {
      const end = performance.now() + 5000;
      while (performance.now() < end) {
        const lane = document.querySelector('.oc-panel .conversation-lane');
        if (lane?.querySelector('.empty') && !lane.querySelector('[data-send]').disabled
          && !lane.querySelector('[data-target]').hidden) return;
        await new Promise((r) => setTimeout(r, 50));
      }
      throw new Error('Prerequisite failed: default OC Conversation and composer ready');
    })()`);
    for (const variant of ["orchestrator", "huddle"]) {
      if (variant === "huddle") await js(`(async () => {
        document.querySelector('[data-center-tab="huddle"]').click();
        const end = performance.now() + 5000;
        while (performance.now() < end) {
          if (document.querySelector('.huddle [data-conversation] .empty')) return;
          await new Promise((r) => setTimeout(r, 50));
        }
        throw new Error('Prerequisite failed: Huddle Conversation ready');
      })()`);
      const row = await js(`(async () => {
        const {api} = await import('/web/room.js');
        const {bubble} = await import('/web/panels/chair.js');
        const host = document.querySelector('.oc-panel > .body');
        const split = host.querySelector(${JSON.stringify(variant === "huddle" ? ".huddle .chair-split" : ":scope > .chair-split")});
        const lane = split.querySelector('.conversation-lane'), feed = lane.querySelector('[data-conversation]');
        const box = (el) => { const b = el.getBoundingClientRect(); return {left:b.left,right:b.right,top:b.top,bottom:b.bottom,width:b.width,height:b.height}; };
        const within = (a,b) => a.width > 0 && a.height > 0 && a.left >= b.left - 1 && a.right <= b.right + 1 && a.top >= b.top - 1 && a.bottom <= b.bottom + 1;
        const rect = box(lane), splitBox = box(split), header = lane.querySelector('header');
        const range = document.createRange();
        const textRects = (el) => { range.selectNodeContents(el); return [...range.getClientRects()].map((b) => ({left:b.left,right:b.right,top:b.top,bottom:b.bottom,width:b.width,height:b.height})); };
        const original = [...feed.childNodes], oldGet = api.get, oldPost = api.post;
        const input = lane.querySelector('[data-msg]'), button = lane.querySelector('[data-send]');
        const oldValue = input.value, oldResult = lane.querySelector('.result').textContent;
        const empty = feed.querySelector('.empty');
        const emptyRects = empty ? textRects(empty) : [];
        const checks = {
          lanes: [...split.querySelectorAll('.transcript-lane')].every((el) => within(box(el), splitBox)),
          header: within(box(header), rect) && textRects(header).every((r) => within(r, rect)),
          headerWordWhole: textRects(header.querySelector('span')).length === 1,
          empty: emptyRects.length > 0 && emptyRects.every((r) => within(r, rect)),
          textarea: within(box(input), rect),
          send: within(box(button), rect),
          noOverflow: lane.scrollWidth <= lane.clientWidth + 1 && feed.scrollWidth <= feed.clientWidth + 1,
          defaultSplit: split.style.getPropertyValue('--activity-size') === '44%',
          // The default pane keeps the lanes side by side; a pane forced to 240 px (a saved narrow layout) stacks them, then goes back.
          stacking: (() => { const edge = () => split.getBoundingClientRect().left, was = host.style.cssText;      // the Activity lane is always at the edge; the Conversation lane is beside it or under it
            const apart = lane.getBoundingClientRect().left - edge() > 1;
            host.style.cssText = was + ';flex:none;width:240px;max-width:240px';
            const stacked = Math.abs(lane.getBoundingClientRect().left - edge()) < 1;
            host.style.cssText = was; return apart && stacked; })(),
        };
        const posts = [];
        try {
          api.post = async (path, payload) => { posts.push({path,payload}); return {seq:1,kind:payload.kind,to:[payload.chair]}; };
          api.get = async (path) => path.startsWith('/api/chair/') ? {lines:[],cursor:0,total:0} : oldGet(path);
          const long = bubble({from:'jake', body:'A long Conversation message must wrap inside the narrow default pane. '.repeat(2)});
          feed.replaceChildren(long);
          const lines = textRects(long.querySelector('p'));
          checks.longBubble = within(box(long), rect) && lines.length > 1 && lines.every((r) => within(r, rect))
            && feed.scrollWidth <= feed.clientWidth + 1;
          if (${JSON.stringify(variant)} === 'orchestrator') {
            input.value = 'P39 geometry fixture'; input.dispatchEvent(new Event('input', {bubbles:true}));
            const b = box(button), hit = document.elementFromPoint((b.left+b.right)/2,(b.top+b.bottom)/2);
            checks.sendUsable = !button.disabled && (hit === button || button.contains(hit));
            button.click();
            await new Promise((r) => setTimeout(r, 50));
            checks.sendIntercepted = posts.length === 1 && posts[0].path === '/api/say' && posts[0].payload.body === 'P39 geometry fixture';
          }
          const divider = split.querySelector('[data-transcript-divider]'), before = Number(divider.getAttribute('aria-valuenow'));
          divider.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight',bubbles:true}));
          checks.divider = Number(divider.getAttribute('aria-valuenow')) === before + 3
            && [...split.querySelectorAll('.transcript-lane')].every((el) => within(box(el), splitBox));
          divider.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowLeft',bubbles:true}));
          return {checks, lane:rect, split:splitBox, header:box(header), textarea:box(input), send:box(button)};
        } finally {
          api.get = oldGet; api.post = oldPost;
          feed.replaceChildren(...original); input.value = oldValue;
          input.dispatchEvent(new Event('input', {bubbles:true}));
          lane.querySelector('.result').textContent = oldResult;
        }
      })()`);
      rows.push({width, variant, ...row});
      if (variant === "orchestrator" && width !== 2240) {
        const shot = await send("Page.captureScreenshot", {format:"png"});
        writeFileSync(fileURLToPath(new URL(`../../shot_conversation_${width}.png`, import.meta.url)), Buffer.from(shot.data, "base64"));
      }
    }
  }
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
  await new Promise((resolve) => { ws.addEventListener("close", resolve, {once:true}); if (ws.readyState === WebSocket.CLOSED) resolve(); else setTimeout(resolve, 1000); });
}
const ok = rows.length === 6 && rows.every((row) => Object.values(row.checks).every(Boolean)) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} default Conversation containment :: ${JSON.stringify({rows,errors})}`);
process.exitCode = ok ? 0 : 1;
