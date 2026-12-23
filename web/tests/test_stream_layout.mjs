// Messages reading continuity on isolated fixture bytes; every permission POST stays intercepted.
import {openTab} from "../tools/cdp.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8917/web/index.html?fixtures=1";
const port = Number(process.argv[3] || CDP_PORT);
if (!/[?&]fixtures=1\b/.test(base) || port === 9222) throw new Error("Isolated fixture URL and own Chrome required");
const tab = await openTab(port);
const ev = async (expression) => {
  const out = await tab.send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
const wait = (ms) => new Promise((yes) => setTimeout(yes, ms));
const results = {};
try {
  await tab.send("Network.enable"); await tab.send("Network.setCacheDisabled", {cacheDisabled:true});
  await tab.send("Page.navigate", {url: base});
  for (let i = 0; i < 80; i++) {
    if (await ev("(async()=>{const {room}=await import('/web/room.js');return !!room.state && !!room.bootId})()")) break;
    await wait(100);
  }
  Object.assign(results, await ev(`(async () => {
    const {room, api, store} = await import('/web/room.js');
    const {mount} = await import('/web/panels/stream.js');
    const original = {get: api.get, post: api.post, storeGet: store.get};
    const kept = [['stream.filters',store.get('stream.filters',{})],['stream.lastLooked',store.get('stream.lastLooked',0)],
      ['stream.signalsDefault',store.get('stream.signalsDefault',false)]];
    store.set('stream.filters', {tab:'all', quiet:false}); store.set('stream.signalsDefault', true);
    store.set('stream.lastLooked', 0);
    const mk = (n, text = 'Reading message ' + n + '. ' + 'An ordinary message stays in its reading column. '.repeat(4)) => ({
      id:'room:'+(950000+n), seq:950000+n, arc:room.arc, from:'jake', to:['room'], kind:'say',
      ts:new Date(Date.UTC(2026,0,1,0,0,n)).toISOString(), body:text, read_by:[]});
    const head = Array.from({length:30}, (_,i)=>mk(i+20));
    head[4] = {...head[4], kind:'tool_call', body:'A collapsed tool body'};
    head[5] = {...head[5], body:'A needle https://example.test/path?q=needle stays literal.'};
    const requests = []; let olderCalls = 0;
    api.get = async function(path, ...rest) {
      if (!path.startsWith('/api/stream?')) return original.get.call(this,path,...rest);
      const q = new URL(path, location.origin).searchParams; requests.push(Object.fromEntries(q));
      if (q.has('id')) return {event:head[0]};
      if (q.get('q')) return {boot_id:room.bootId,events:[head[5]],cursor:0,more:false};
      if (q.get('before') === '700') { olderCalls++; return {boot_id:room.bootId, events:Array.from({length:10},(_,i)=>mk(i)),cursor:300,more:true}; }
      if (q.get('before') === '300') { olderCalls++; return {boot_id:room.bootId,events:[],cursor:0,more:false}; }
      return {boot_id:room.bootId,events:structuredClone(head),cursor:700,more:true};
    };
    const digest = 'a'.repeat(64), permission = {...mk(90), kind:'system', from:'room',
      meta:{event:'approval',decision:'deny',chair:'fixture',call_sha256:digest},body:'Fixture permission denied'};
    api.post = async (path, body) => {
      if (path !== '/api/approvals/preview') throw new Error('Fixture refused unexpected POST');
      return {approval:body.approval,call_sha256:digest,state:'denied',mode:'retry',available:true,call:{tool:'Edit',path:'fixture.txt'}};
    };
    const panel = document.createElement('section'); panel.className='panel';
    panel.style.cssText='position:fixed;inset:20px;z-index:100000;height:calc(100vh - 40px)';
    const body=document.createElement('div'); body.className='body'; panel.append(body); document.body.append(panel);
    mount(body); room.emit('state',room.state);
    window.messagesLayout={room,api,store,original,kept,head,mk,permission,requests,panel,body,get olderCalls(){return olderCalls}};
    return {pageScopedRoot:body.classList.contains('messages-panel')};
  })()`));
  await wait(400);
  for (const width of [3440, 1100, 430]) {
    await tab.send("Emulation.setDeviceMetricsOverride", {width, height:900, deviceScaleFactor:1, mobile:false});
    await wait(100);
    results[`bounds${width}`] = await ev(`(() => {
      const {body}=messagesLayout, reading=body.querySelector('.messages-reading'), toolbar=body.querySelector('.toolbar');
      const controls=[...toolbar.querySelectorAll('input,select,button')].filter(e=>e.getClientRects().length);
      const scroll=body.querySelector('.scroll'), style=getComputedStyle(scroll);
      const available=scroll.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
      return !!reading && reading.getBoundingClientRect().width>0 && Math.abs(reading.getBoundingClientRect().width-available)<=1
        && body.scrollWidth<=body.clientWidth+1 && controls.every(e=>e.getBoundingClientRect().right<=body.getBoundingClientRect().right+1);
    })()`);
  }
  await tab.send("Emulation.setDeviceMetricsOverride", {width:1100, height:900, deviceScaleFactor:1, mobile:false});
  Object.assign(results, await ev(`(async () => {
    const {room,body,mk,head}=messagesLayout, wait=ms=>new Promise(r=>setTimeout(r,ms));
    const scroll=body.querySelector('.scroll'), row=id=>[...scroll.querySelectorAll('.ev')].find(e=>e.dataset.id===id);
    const tool=row(head[4].id), disclosure=tool.querySelector('.line'); disclosure.click(); disclosure.focus();
    const wasFocused=document.activeElement===disclosure;
    room.emit('append',{...head[4],seq:head[4].seq+100,read_by:['fixture-reader']}); await wait(40);
    const toolAfter=row(head[4].id);
    const out={toolKeyboard:disclosure.tagName==='BUTTON' || disclosure.tagName==='SUMMARY',
      sameIdKeepsToolAndFocus:wasFocused && toolAfter===tool && toolAfter.classList.contains('open') && document.activeElement===disclosure};
    const text=row(head[0].id).querySelector('.md').querySelector('p').firstChild;
    const range=document.createRange();range.setStart(text,0);range.setEnd(text,7);
    const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
    const selected=selection.toString(), node=selection.anchorNode;
    const meta=row(head[0].id).querySelector('.meta'), metaChild=meta.firstChild, metaWrites=[];
    const observer=new MutationObserver(records=>metaWrites.push(...records));
    observer.observe(meta,{childList:true,subtree:true,characterData:true});
    room.emit('append',mk(70)); await wait(40);
    out.arrivalPreservesSelection=selection.toString()===selected && selection.anchorNode===node && node.isConnected;
    selection.removeAllRanges();room.flushHeld();await wait(60);
    out.arrivalKeepsExistingRow=row(head[0].id).contains(text);
    out.unchangedMetaNotRewritten=row(head[0].id).querySelector('.meta')===meta && meta.firstChild===metaChild
      && metaWrites.length===0 && observer.takeRecords().length===0;
    observer.disconnect();
    scroll.scrollTop=180;scroll.dispatchEvent(new Event('scroll'));await wait(40);
    const top=e=>e.getBoundingClientRect().top-scroll.getBoundingClientRect().top;
    const anchor=[...scroll.querySelectorAll('.ev')].find(e=>top(e)+e.offsetHeight>0), was=top(anchor), id=anchor.dataset.id;
    scroll.querySelector('[data-older]').click();await wait(200);
    out.prependKeepsReader=Math.abs(top(row(id))-was)<scroll.clientHeight;
    room.emit('state',room.state);await wait(200);
    out.refreshKeepsOlderRows=!!row('room:950000');
    scroll.querySelector('[data-older]')?.click();await wait(100);
    out.refreshKeepsServerCursor=messagesLayout.requests.some(q=>q.before==='300') && messagesLayout.olderCalls===2;
    return out;
  })()`));
  Object.assign(results, await ev(`(async () => {
    const {room,body,head,permission,mk}=messagesLayout, wait=ms=>new Promise(r=>setTimeout(r,ms));
    head.push(permission);room.emit('append',permission);await wait(50);
    const find=()=>[...body.querySelectorAll('.ev')].find(e=>e.dataset.id===permission.id);
    find().querySelector('[data-overrule-preview]').click();await wait(80);
    const field=find().querySelector('[data-overrule-word]');field.value='draft only';field.focus();
    room.emit('append',mk(95));room.emit('state',room.state);await wait(200);
    const out={unrelatedArrivalKeepsPermission:field.isConnected && find().contains(field) && field.value==='draft only' && document.activeElement===field};
    room.emit('append',{...mk(100),kind:'system',meta:{approval:permission.id,state:'consumed',mode:'retry'}});await wait(80);
    out.permissionTransitionDoesNotWaitForBlur=!!find() && /consumed/i.test(find().textContent)
      && !find().querySelector('[data-overrule-issue],[data-overrule-reply],[data-dismiss]') && !field.isConnected;
    return out;
  })()`));
  Object.assign(results, await ev(`(async () => {
    const {body,store,original}=messagesLayout, wait=ms=>new Promise(r=>setTimeout(r,ms));
    const expected=Number(body.querySelector('.count').textContent.match(/up to #(\\d+)/)?.[1]||0);
    body.querySelector('[data-mark]').click();await wait(40);
    const out={markerReadBackConfirmed:expected>0 && store.get('stream.lastLooked',-1)===expected
      && /saved|looked/i.test(body.querySelector('[data-look-result]')?.textContent||'')};
    store.get=function(key,...rest){return key==='stream.lastLooked' ? -1 : original.storeGet.call(this,key,...rest)};
    body.querySelector('[data-mark]').click();await wait(40);
    out.markerReadBackFailureVisible=/not|could|unable|fail|confirm/i.test(body.querySelector('[data-look-result]')?.textContent||'');
    store.get=original.storeGet;
    const q=body.querySelector('[data-f="q"]');q.value='needle';q.dispatchEvent(new Event('input',{bubbles:true}));await wait(450);
    const link=body.querySelector('.md a');
    out.textHighlightKeepsLinks=!!body.querySelector('.md mark') && link?.href==='https://example.test/path?q=needle'
      && link.textContent==='https://example.test/path?q=needle' && body.querySelector('.md').textContent==='A needle https://example.test/path?q=needle stays literal.';
    return out;
  })()`));
  results.noPageExceptions=tab.errors.length===0;
  for (const [name,ok] of Object.entries(results)) console.log(`${ok ? "PASS" : "FAIL"} ${name}`);
  if (tab.errors.length) console.error(tab.errors.join("\n"));
  process.exitCode=Object.values(results).every(Boolean)?0:1;
} finally {
  await ev(`(() => {const rig=window.messagesLayout;if(!rig)return;
    rig.api.get=rig.original.get;rig.api.post=rig.original.post;rig.store.get=rig.original.storeGet;
    for(const [k,v] of rig.kept)rig.store.set(k,v);rig.panel.remove();delete window.messagesLayout;})()`).catch(()=>{});
  await tab.close();
}
