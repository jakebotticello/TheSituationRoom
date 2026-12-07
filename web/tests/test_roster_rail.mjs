// Folded Roster: the padded summary and top-end controls fit the rail at the owner's window widths.
// Fixtures only; run through run_page.mjs.
import {writeFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) throw new Error("REFUSED: roster rail requires fixtures=1");
const target = await (await fetch("http://127.0.0.1:"+port+"/json/new?about:blank", {method:"PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl), pending = new Map(), errors = [];
let nextId = 0;
ws.addEventListener("message", ({data}) => {
  const item = JSON.parse(data), call = pending.get(item.id);
  if (call) { pending.delete(item.id); item.error ? call.reject(new Error(item.error.message)) : call.resolve(item.result); }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise(resolve => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve,reject) => {
  const id = ++nextId; pending.set(id,{resolve,reject}); ws.send(JSON.stringify({id,method,params}));
});
const js = async expression => {
  const result = await send("Runtime.evaluate", {expression,returnByValue:true,awaitPromise:true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  return result.result.value;
};
const rows = [];
try {
  await send("Runtime.enable"); await send("Page.enable");
  await send("Page.addScriptToEvaluateOnNewDocument", {source:"if(location.protocol==='http:')localStorage.clear();"});
  for (const width of [3840,1920,1501]) {
    await send("Emulation.setDeviceMetricsOverride", {width,height:1009,deviceScaleFactor:1,mobile:false});
    await send("Page.navigate", {url:"about:blank"});
    await js(`(async()=>{const end=performance.now()+8000;while(performance.now()<end){if(location.href==='about:blank'&&!document.querySelector('.team-count'))return;await new Promise(r=>setTimeout(r,50));}throw new Error('Previous document did not leave');})()`);
    await send("Page.navigate", {url:base});
    await js(`(async()=>{const end=performance.now()+8000;while(performance.now()<end){if(document.querySelector('.team-count')&&document.querySelector('.pane-toggle[data-pane=left]'))break;await new Promise(r=>setTimeout(r,50));}
      const {room}=await import('/web/room.js');
      while(performance.now()<end){if(room.state&&room.arc===room.state.room_arc)return;await new Promise(r=>setTimeout(r,50));}
      throw new Error('Fixture workspace not ready');})()`);
    await js("if(!document.querySelector('.region[data-region=left]').classList.contains('folded'))document.querySelector('.pane-toggle[data-pane=left]').click()");
    await js("document.fonts.ready"); await new Promise(resolve=>setTimeout(resolve,200));
    for (const sample of ["fixture","owner"]) {
      if (sample === "owner") await js("document.querySelector('.team-count').textContent='11 seats · 1 busy · 10 idle'");
      const row = await js(`(() => {
        const pane=document.querySelector('.region[data-region=left] > .team-pulse'), head=pane.querySelector('.overview-head');
        const pill=head.querySelector('.team-count'), title=head.querySelector('strong'), buttons=Array.from(head.querySelectorAll('button'));
        const box=e=>{const r=e.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height};};
        const within=(a,b)=>a.width>0&&a.height>0&&a.left>=b.left-1&&a.right<=b.right+1&&a.top>=b.top-1&&a.bottom<=b.bottom+1;
        const text=e=>{const r=document.createRange();r.selectNodeContents(e);return Array.from(r.getClientRects(),b=>({left:b.left,right:b.right,top:b.top,bottom:b.bottom,width:b.width,height:b.height}));};
        const p=box(pill),h=box(head),outer=box(pane),style=getComputedStyle(pill),controlBoxes=[box(title),p].concat(buttons.map(box));
        const intersects=(a,b)=>Math.min(a.right,b.right)-Math.max(a.left,b.left)>1&&Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>1;
        const glyphs=text(pill), cards=Array.from(pane.querySelectorAll('.team-card'));
        const scroll=box(pane.querySelector('.team-scroll'));
        const checks={
          folded:pane.closest('.region').classList.contains('folded')&&getComputedStyle(head).writingMode==='vertical-rl',
          readable:parseFloat(style.fontSize)>=parseFloat(getComputedStyle(title).fontSize),
          padded:['paddingTop','paddingRight','paddingBottom','paddingLeft'].every(k=>parseFloat(style[k])>0),
          pillContained:within(p,h)&&within(p,outer),
          textContained:glyphs.length>0&&glyphs.every(r=>within(r,h)&&within(r,p)&&within(r,outer)),
          controlsContained:controlBoxes.every(r=>within(r,h)&&within(r,outer)),
          noOverlap:controlBoxes.every((a,i)=>controlBoxes.slice(i+1).every(b=>!intersects(a,b))),
          buttonsAtTop:buttons.length===2&&Math.abs(Math.min(...buttons.map(b=>box(b).top))-h.top)<=parseFloat(style.paddingTop)+1
            &&buttons.every(b=>box(b).bottom<=p.top+1),
          cardsFit:cards.length>0&&cards.every(c=>{const r=box(c);return r.left>=scroll.left-1&&r.right<=scroll.right+1&&c.scrollWidth<=c.clientWidth+1;}),
          noSideScroll:document.documentElement.scrollWidth<=innerWidth,
        };
        return {checks,summary:pill.textContent,font:style.fontSize,titleFont:getComputedStyle(title).fontSize,padding:style.padding,pill:p,head:h,pane:outer,controls:controlBoxes};
      })()`);
      rows.push({width,height:1009,sample,...row});
      const shot=await send("Page.captureScreenshot",{format:"png",captureBeyondViewport:false});
      writeFileSync(fileURLToPath(new URL("../../_scratch/p39_12_after_"+width+"_"+sample+".png",import.meta.url)),Buffer.from(shot.data,"base64"));
    }
  }
} finally {
  await fetch("http://127.0.0.1:"+port+"/json/close/"+target.id);
  await new Promise(resolve=>{if(ws.readyState===WebSocket.CLOSED)resolve();else{ws.addEventListener("close",resolve,{once:true});setTimeout(resolve,1000);}});
}
writeFileSync(fileURLToPath(new URL("../../_scratch/p39_12_after.json",import.meta.url)),JSON.stringify({rows,errors},null,2));
const ok=rows.length===6&&rows.every(row=>Object.values(row.checks).every(Boolean))&&!errors.length;
console.log((ok?"PASS":"FAIL")+" Roster rail :: "+JSON.stringify({rows,errors}));
process.exitCode=ok?0:1;

