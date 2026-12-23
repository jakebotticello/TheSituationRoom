// Workspace geometry on fixture data; installed appearance has its own design review.
import {writeFile} from "node:fs/promises";
import {openTab} from "../tools/cdp.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2] || "http://127.0.0.1:8817/web/index.html?fixtures=1&timers=0";
const port = Number(process.argv[3] || CDP_PORT);
if (!isFixturesUrl(base) || port === 9222) throw new Error("Isolated fixture page required");
const tab = await openTab(port), checks = [], matrix = [];
const ev = async (fn, arg = null) => {
  const out = await tab.send("Runtime.evaluate", {expression:`(${fn})(${JSON.stringify(arg)})`, awaitPromise:true, returnByValue:true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
const check = (id, ok, detail) => checks.push({id, ok, detail});
const views = {
  desk: [[".toolbar", ".desk-panel"], [".desk-reading", ".desk-stage > .scroll"]],
  stream: [[".messages-toolbar", ".messages-panel", 30], [".messages-reading", ".messages-panel > .scroll"]],
  board: [[".bp-head", ".board-panel"], ["#bp-list", ".bp-scroll"]],
  tests: [[".toolbar", ".tests-panel"], [".tgrid", ".tests"]],
  broadcast: [[".bc", ".broadcast-panel"]],
  settings: [[".settings-shell", ".settings-view"]],
  away: [[".detail-host > .panel", ".detail-host"]],
};
const viewports = [[771,521],[1366,1009],[1920,1009],[2560,1440],[3440,1000],[3840,1009],[5120,1440]];
try {
  await tab.send("Page.enable");
  await tab.send("Network.enable");
  await tab.send("Network.setCacheDisabled", {cacheDisabled:true});
  await tab.send("Page.navigate", {url:base});
  await ev(async () => {
    const end = performance.now() + 10000;
    while (performance.now() < end) {
      if (document.querySelector('#view-desk .desk-panel')) {
        const {room} = await import('/web/room.js');
        if (room.state && room.arc) return;
      }
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    throw new Error('Fixture did not mount');
  });
  await ev(async () => {
    const {room, api} = await import('/web/room.js');
    room.setArc('HARNESS_tsar');
    window.workspaceWidthRig = {api, get:api.get};
    api.get = function(path, ...rest) {
      if (!path.startsWith('/api/away?')) return workspaceWidthRig.get.call(this,path,...rest);
      const stamp = new Date().toISOString();
      return Promise.resolve({since:{at:stamp},watermark:{rowid:999,at:stamp},kinds:Object.fromEntries(
        ['desk','tests','board','failures'].map(kind => [kind,{count:2,lines:[1,2].map(n => ({id:kind+n,ts:stamp,text:'An ordinary update '+n,go:kind==='failures'?'roster':kind}))}]))});
    };
    const stamp = new Date().toISOString();
    const longQuestion = ['Review this operational proposal before choosing its disposition.',
      ...Array.from({length:12},(_,i) => `Section ${i+1}: Check that the page remains readable while normal work arrives. The complete question, its rationale and its actions must remain available without losing a typed reply or moving another request.`)].join('\n\n');
    workspaceWidthRig.longQuestion = longQuestion;
    const asks = Array.from({length:15},(_,n) => ({id:'room:width-'+n,ask:'room:width-'+n,arc:room.arc,from:'lead2',
      file:'width-request-'+n+'.md',written_at:stamp,age_s:n+1,items:[{tag:n%2?'A1':'D1',state:'open',
        text:n===14?longQuestion:'Review the page layout and confirm that its controls remain easy to read.',...(n%2?{}:{options:['Accept','Discuss']})}]}));
    room.state.desk = asks; room.emit('desk',asks);
    const board = {boards:[{arc:room.arc,instance:'lead2',items:Array.from({length:15},(_,n) => ({key:'width#'+n,id:String(n),
      section:'tobuild',lede:'Page layout '+n,summary:'A short ordinary build item.',owner:'engi7'}))}]};
    room.state.board = board; room.emit('board',board);
    document.querySelector('.nav-item[data-go="settings"]').click();
    document.querySelector('[data-settings-section="display"]').click();
    await document.fonts.ready;
  });
  for (const [width,height] of viewports) {
    await tab.send("Emulation.setDeviceMetricsOverride", {width,height,deviceScaleFactor:1,mobile:false});
    for (const theme of ["light","dark"]) for (const [view, surfaces] of Object.entries(views)) {
      await ev(async ({view,theme}) => {
        document.documentElement.dataset.theme = theme;
        document.querySelector('.nav-item[data-go="'+view+'"]').click();
        const end = performance.now() + 5000;
        while (performance.now() < end) {
          if (view !== 'away' || document.querySelector('#view-away .away-kind')) break;
          await new Promise(resolve => setTimeout(resolve,50));
        }
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const root = document.querySelector('.view[data-view="'+view+'"]');
        root.scrollTop = 0;
        root.querySelectorAll('.scroll').forEach(el => { el.scrollTop = 0; });
      }, {view,theme});
      const row = await ev(({view,surfaces}) => {
        const root = document.querySelector('.view[data-view="'+view+'"]');
        const bounds = el => { const r=el.getBoundingClientRect(); return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height}; };
        const fits = (el,parent,inset=0) => {
          if (!el || !parent) return {missing:true};
          const style=getComputedStyle(parent), available=parent.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight)-inset;
          return {actual:bounds(el).width,available,ok:available>0 && Math.abs(bounds(el).width-available)<=1};
        };
        const measurements=surfaces.map(([selector,parent,inset]) => ({selector,...fits(root.querySelector(selector),root.matches(parent)?root:root.querySelector(parent),inset)}));
        const cards = [...root.querySelectorAll(view==='desk'?'.desk-list > .ask':view==='board'?'[data-item]':view==='settings'?'#settings-display > .settings-card':view==='away'?'.away-kind':'.trow')];
        const columns=new Set(cards.map(el=>Math.round(bounds(el).left))).size;
        const scroll=root.querySelector('.desk-stage > .scroll');
        const controls=[...root.querySelectorAll('input,select,button')].filter(el=>el.getClientRects().length);
        const completeCards=scroll?cards.filter(el=>{const r=bounds(el),p=bounds(scroll);return r.top>=p.top-1&&r.bottom<=p.bottom+1&&r.left>=p.left-1&&r.right<=p.right+1;}).length:0;
        const rem=parseFloat(getComputedStyle(document.documentElement).fontSize);
        const composer=root.querySelector('.bc-card'), textarea=root.querySelector('textarea'), send=root.querySelector('.bc-send button');
        const note=root.querySelector('[data-away-note]');
        const ctx=document.createElement('canvas').getContext('2d');
        if(note){const style=getComputedStyle(note);ctx.font=style.fontSize+' '+style.fontFamily;}
        return {measurements,columns,cards:cards.length,completeCards,viewport:{width:innerWidth,height:innerHeight},rootWidth:root.scrollWidth,clientWidth:root.clientWidth,
          controlsFit:controls.every(el=>{const owner=el.closest('.settings-card,.ask,.trow')||root;
            return bounds(el).left>=bounds(owner).left-1 && bounds(el).right<=bounds(owner).right+1;}),
          openActions:cards.length===15&&cards.every(el=>el.querySelectorAll('.item:not(.closed) .reply button,.item:not(.closed) .reply input,.item:not(.closed) .reply select').length>=2),
          composer:composer&&{width:bounds(composer).width,available:root.querySelector('.bc').clientWidth,cap:45*rem,
            aligned:Math.abs(bounds(textarea).left-bounds(send).left)<=1&&bounds(send).right<=bounds(composer).right+1},
          note:note&&{width:bounds(note).width,cap:ctx.measureText('0').width*72,characters:note.textContent.length}};
      }, {view,surfaces});
      const id=`${width}x${height}.${theme}.${view}`;
      check(id+'.workspace',row.measurements.every(m=>m.ok),row.measurements);
      check(id+'.horizontal',row.rootWidth<=row.clientWidth+1 && row.controlsFit,row);
      if (width>=1366&&(['desk','board','away'].includes(view)||view==='settings'&&width>=1920)) check(id+'.columns',row.columns>1,row.columns);
      if (view==='desk') check(id+'.viewport',row.viewport.width===width&&row.viewport.height===height,row.viewport);
      if (view==='desk'&&[3440,3840,5120].includes(width)) check(id+'.fifteenVisible',row.completeCards===15&&row.openActions,row);
      if (view==='desk'&&[3440,5120].includes(width)) {
        const focused=await ev(()=>{
          const summary=document.querySelector('#view-desk .desk-question > summary');
          summary?.focus(); return !!summary&&document.activeElement===summary;
        });
        await tab.send('Input.dispatchKeyEvent',{type:'keyDown',key:'Enter',code:'Enter',windowsVirtualKeyCode:13,text:'\r'});
        await tab.send('Input.dispatchKeyEvent',{type:'keyUp',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
        const fullQuestion=await ev(async()=>{
          await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
          const details=document.querySelector('#view-desk .desk-question'), full=details?.querySelector('.desk-question-full');
          const r=full?.getBoundingClientRect(), pane=document.querySelector('#view-desk .desk-stage > .scroll').getBoundingClientRect();
          const result={focused:!!details&&document.activeElement===details.querySelector('summary'),open:!!details?.open,
            exactText:full?.textContent===workspaceWidthRig.longQuestion,height:r?.height||0,
            visibleHeight:r?Math.max(0,Math.min(r.bottom,pane.bottom)-Math.max(r.top,pane.top)):0};
          if(details) details.open=false;
          document.querySelector('#view-desk .desk-stage > .scroll').scrollTop=0;
          document.activeElement?.blur();
          return result;
        });
        check(id+'.fullQuestionKeyboard',focused&&fullQuestion.focused&&fullQuestion.open&&fullQuestion.exactText&&fullQuestion.height>0&&fullQuestion.visibleHeight>0,fullQuestion);
      }
      if (height===521&&['stream','board'].includes(view)) {
        row.shortHeight=await ev(async view=>{
          const root=document.querySelector('.view[data-view="'+view+'"]');
          const body=root.querySelector('.panel > .body'), pane=root.querySelector(view==='stream'?'.messages-panel > .scroll':'.bp-scroll');
          const toolbar=root.querySelector(view==='stream'?'.messages-toolbar':'.bp-head');
          const target=[...toolbar.querySelectorAll('button,input,select')].filter(el=>el.getClientRects().length).at(-1);
          target.focus();
          await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
          const p=pane.getBoundingClientRect(),b=body.getBoundingClientRect(),t=toolbar.getBoundingClientRect(),f=target.getBoundingClientRect();
          const out={height:pane.clientHeight,visible:Math.max(0,Math.min(p.bottom,b.bottom,innerHeight)-Math.max(p.top,b.top,0)),
            controlsReachable:document.activeElement===target&&f.top>=t.top-1&&f.bottom<=t.bottom+1};
          target.blur(); return out;
        },view);
        check(id+'.usableHeight',row.shortHeight.height>=96&&row.shortHeight.visible>=96,row.shortHeight);
        check(id+'.controlsReachable',row.shortHeight.controlsReachable,row.shortHeight);
      }
      if(view==='broadcast') check(id+'.composition',Math.abs(row.composer.width-Math.min(row.composer.available,row.composer.cap))<=1&&row.composer.aligned,row.composer);
      if(view==='away') check(id+'.noteMeasure',row.note.characters>=100&&row.note.width<=row.note.cap+1,row.note);
      if(view==='settings') {
        row.sections=[];
        for(const section of ['accounts','access']) {
          const geometry=await ev(async section=>{
            document.querySelector('[data-settings-section="'+section+'"]').click();
            await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
            const root=document.querySelector('#settings-'+section);
            const cards=[...root.querySelectorAll(section==='accounts'?'.settings-account-grid > .settings-card':':scope > .settings-card:not(#pairCard)')];
            const boxes=cards.map(el=>el.getBoundingClientRect());
            return {cards:cards.length,columns:new Set(boxes.map(r=>Math.round(r.left))).size,
              sameRow:boxes.every(r=>Math.abs(r.top-boxes[0].top)<=1),
              controlsFit:cards.every(card=>[...card.querySelectorAll('button,input,select,iframe')].filter(el=>el.getClientRects().length).every(el=>{
                const c=card.getBoundingClientRect(),r=el.getBoundingClientRect();return r.left>=c.left-1&&r.right<=c.right+1;
              }))};
          },section);
          const expected=section==='accounts'?(width>=2560?3:width>=1920?2:1):(width>=1920?2:1);
          check(id+'.'+section+'.columns',geometry.columns===expected&&geometry.cards===(section==='accounts'?3:2),geometry);
          check(id+'.'+section+'.controls',geometry.controlsFit&&(expected!==geometry.cards||geometry.sameRow),geometry);
          row.sections.push({section,...geometry});
          if(width===2560){const shot=await tab.send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
            await writeFile(new URL(`../../_scratch/workspace-settings-${section}-${width}x${height}-${theme}.png`,import.meta.url),Buffer.from(shot.data,'base64'));}
        }
        await ev(()=>document.querySelector('[data-settings-section="display"]').click());
      }
      matrix.push({width,height,theme,view,...row});
      if (view==='desk'||height===521&&['stream','board'].includes(view)||view==='broadcast'&&width===2560) {
        const shot=await tab.send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
        await writeFile(new URL(`../../_scratch/workspace-${view}-${width}x${height}-${theme}.png`,import.meta.url),Buffer.from(shot.data,'base64'));
      }
    }
  }
  // Destructive requests keep their complete context visible beside Approve/Deny.
  await ev(async () => {
    const {room} = await import('/web/room.js');
    document.querySelector('.nav-item[data-go="desk"]').click();
    const asks = [{id:'room:width-delete', ask:'room:width-delete', arc:room.arc, from:'desk',
      file:'width-delete.md', written_at:new Date().toISOString(), age_s:1, approvable:true,
      items:[{tag:'A1', state:'open', text:workspaceWidthRig.longQuestion}]}];
    room.state.desk = asks; room.emit('desk', asks);
  });
  for (const [width,height] of [[3440,1000],[5120,1440]]) {
    await tab.send("Emulation.setDeviceMetricsOverride", {width,height,deviceScaleFactor:1,mobile:false});
    const row = await ev(async () => {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const ask=document.querySelector('#view-desk [data-ask="room:width-delete"]'), text=ask.querySelector('.q .txt');
      return {fullText:text.textContent===workspaceWidthRig.longQuestion, disclosure:!!text.querySelector('details'),
        rendered:text.getBoundingClientRect().height>0&&text.scrollHeight<=text.clientHeight+1,
        actions:[...ask.querySelectorAll('[data-choice]')].filter(el=>el.getClientRects().length).map(el=>el.dataset.choice).join(',')};
    });
    check(`${width}x${height}.desk.approvableFullText`,row.fullText&&!row.disclosure&&row.rendered&&row.actions==='approve,deny',row);
  }
  // A 72-chair Full Roster: every text cell is one line, ordinary names and row actions stay whole.
  await ev(async () => {
    const {room} = await import('/web/room.js');
    document.querySelector('.nav-item[data-go="roster"]').click();
    const one = {arc:room.arc, role:'ENG', seat:'CC next', origin:'room', declared:true, generation:7,
      context:{pct:37,window:100000}, team:'p53', team_label:'G151 Cockpit design, live Roster density and complete labels across every supported installed viewport', lead:'lead2'};
    workspaceWidthRig.longNameChair = 'engi100';
    workspaceWidthRig.rosterLongNote = 'The saved session "retained" is still finishing its current tool call; recovery waits until the room confirms its process and handoff state.';
    workspaceWidthRig.rosterRows = Array.from({length:72}, (_,n) => ({...one, chair:'engi'+(100+n), instance:'engi'+(100+n), session_id:'width-'+n,
      display_name:n===0?'Reviewer for the distribution installer, shared project room and every installed cockpit acceptance check':'Seat '+(100+n),
      vendor:n%2?'codex':'claude', model:n%2?'gpt-6.1-terra long launched model label':'claude-sonnet-5-5[1m]',
      ...(n%3===0?{recover:{blocked:workspaceWidthRig.rosterLongNote,generation:7}}:n%3===1?{handoff:{phase:'waiting',candidate_generation:8}}:{idle_suspended:true}),
      state:n<6?'busy':n<16?'idle':'vacant', unread:n%9?2:123456, last_event_age_s:n%2?52020:840, can:n<16?[]:['resume']}));
    room.state.roster = workspaceWidthRig.rosterRows;
    room.emit('roster', room.state.roster);
  });
  for (const [width,height] of [[3440,1000],[2560,1440]]) {
    await tab.send("Emulation.setDeviceMetricsOverride", {width,height,deviceScaleFactor:1,mobile:false});
    for (const theme of ['light','dark']) {
      const row = await ev(async theme => {
        document.documentElement.dataset.theme=theme;
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const scroll=document.querySelector('.view[data-view="roster"] .scroll'), pane=scroll.getBoundingClientRect();
        const rows=[...scroll.querySelectorAll('.chair-row')], box=el=>el.getBoundingClientRect();
        const normal=s=>s.replace(/\s+/g,' ').trim();
        const text=rows.flatMap(el=>{
          const source=workspaceWidthRig.rosterRows.find(r=>el.dataset.key===r.arc+'|'+r.instance);
          return [...el.children].filter(cell=>!cell.matches('.row-actions')&&cell.getClientRects().length&&normal(cell.textContent)).map(cell=>{
            const walker=document.createTreeWalker(cell,NodeFilter.SHOW_TEXT), rects=[];
            while(walker.nextNode()) {
              if(!normal(walker.currentNode.textContent)) continue;
              const range=document.createRange(); range.selectNodeContents(walker.currentNode);
              rects.push(...[...range.getClientRects()].filter(r=>r.width>0&&r.height>0));
            }
            const clipped=[cell,...cell.querySelectorAll('*')].filter(n=>n.clientWidth>0&&n.scrollWidth>n.clientWidth+1);
            const p=box(cell), controls=[...cell.querySelectorAll('a,button,input,select,summary')].filter(n=>n.getClientRects().length);
            return {key:el.dataset.key,cell:cell.dataset.label||cell.tagName,text:normal(cell.textContent),
              singleLine:rects.length>0&&Math.max(...rects.map(r=>r.top))<Math.min(...rects.map(r=>r.bottom)),
              clipped:clipped.length>0,
              titles:cell.title===normal(cell.textContent)&&clipped.every(n=>!n.hasAttribute('title')||normal(n.title).includes(normal(n.textContent))||n.title==='Launched model: '+source?.model),
              controlsWhole:controls.every(n=>{const r=box(n);return r.width>0&&r.height>0&&r.left>=p.left-1&&r.right<=p.right+1&&r.top>=p.top-1&&r.bottom<=p.bottom+1;})};
          });
        });
        const rawModelTitles=rows.every(el=>{const source=workspaceWidthRig.rosterRows.find(r=>el.dataset.key===r.arc+'|'+r.instance);
          return !!source&&el.querySelector('.team-model-pill:last-child').title==='Launched model: '+source.model;});
        const longName=rows.find(el=>el.dataset.key.endsWith('|'+workspaceWidthRig.longNameChair))?.querySelector('.roster-name');
        return {rows:rows.length, visible:rows.filter(el=>box(el).top>=pane.top-1 && box(el).bottom<=pane.bottom+1).length,
          oneLine:rows.every(el=>{const cells=[...el.children].map(box).filter(r=>r.height);
            return Math.max(...cells.map(r=>r.top))<Math.min(...cells.map(r=>r.bottom));}),
          whole:rows.every(el=>{const name=el.querySelector('.roster-name');
            const nameWhole=el.dataset.key.endsWith('|'+workspaceWidthRig.longNameChair)
              ? name.clientWidth>0&&name.title.includes(name.textContent)&&name.title.includes('look over') : name.scrollWidth<=name.clientWidth;
            return nameWhole && [...el.querySelectorAll('a,button')].every(c=>box(c).width>0 && box(c).left>=box(el).left-1 && box(c).right<=box(el).right+1);}),
          columns:new Set(rows.map(el=>Math.round(box(el).left))).size, tallest:Math.max(...rows.map(el=>box(el).height)),
          side:scroll.scrollWidth-scroll.clientWidth, over:scroll.scrollHeight-scroll.clientHeight,
          guests:scroll.querySelectorAll('.roster-guests tr').length, pane:{width:pane.width,height:pane.height},
          text:{cells:text.length,titles:text.every(r=>r.titles),singleLine:text.every(r=>r.singleLine),controlsWhole:text.every(r=>r.controlsWhole),
            failed:text.filter(r=>!r.titles||!r.singleLine||!r.controlsWhole),clipped:text.filter(r=>r.clipped).length,
            rawModelTitles,observedAge:text.some(r=>r.text==='14m ago'),longNameCharacters:longName?.textContent.length||0,
            teamTitles:rows.every(el=>{const chip=el.querySelector('.team-chip');return chip.title.includes(chip.textContent);}),
            clippedTeams:rows.filter(el=>{const chip=el.querySelector('.team-chip');return chip.clientWidth>0&&chip.scrollWidth>chip.clientWidth+1;}).length,
            noteCharacters:workspaceWidthRig.rosterLongNote.length,
            modelCharacters:[...new Set(workspaceWidthRig.rosterRows.map(r=>r.model.length))]}};
      },theme);
      check(`${width}x${height}.${theme}.roster.visible`, row.rows===72 && row.visible===72 && row.guests>0 && row.over<=0, row);
      check(`${width}x${height}.${theme}.roster.oneLine`, row.oneLine && row.whole && row.side<=0, row);
      check(`${width}x${height}.${theme}.roster.longText`,row.text.cells>0&&row.text.titles&&row.text.singleLine&&row.text.controlsWhole&&row.text.clipped>0&&row.text.rawModelTitles&&row.text.observedAge&&row.text.longNameCharacters>80&&row.text.teamTitles&&row.text.clippedTeams>0&&row.text.noteCharacters>=100&&Math.max(...row.text.modelCharacters)>=20,row.text);
      const shot=await tab.send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
      await writeFile(new URL(`../../_scratch/workspace-roster-${width}-${theme}.png`,import.meta.url),Buffer.from(shot.data,'base64'));
    }
  }
  check('noPageErrors',tab.errors.length===0,tab.errors);
  await writeFile(new URL('../../_scratch/workspace-widths.json',import.meta.url),JSON.stringify({checks,matrix},null,2));
  for (const row of checks) console.log(`${row.ok?'PASS':'FAIL'} ${row.id}${row.ok?'':' '+JSON.stringify(row.detail)}`);
  console.log(JSON.stringify({passed:checks.filter(row=>row.ok).length,total:checks.length,matrix:matrix.length,failed:checks.filter(row=>!row.ok).map(row=>row.id)}));
  process.exitCode=checks.every(row=>row.ok)?0:1;
} finally {
  await ev(() => { if (window.workspaceWidthRig) { workspaceWidthRig.api.get=workspaceWidthRig.get; delete window.workspaceWidthRig; } }).catch(()=>{});
  await tab.close();
}
