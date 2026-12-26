// Mounted only after the authenticated beta endpoint returns this module.
// Use the Mini App's own playback state, track rows, actions and data sources.
const paths={home:'M3 10 12 3 21 10V21H15V14H9V21H3Z',find:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',lib:'M4 4v16M9 4v16M14 5l5 15M17 4l5 15',play:'M6 4L20 12 6 20Z',pause:'M6 4h4v16H6zM14 4h4v16h-4z',next:'M4 5l11 7-11 7zM18 5v14',prev:'M20 5 9 12l11 7zM6 5v14',back:'M15 5l-7 7 7 7',down:'M4 8l8 8 8-8',heart:'M12 21 3 12C-2 4 7 0 12 6c5-6 14-2 9 6Z',more:'M5 12h.2M12 12h.2M19 12h.2',shuffle:'M3 6h3c5 0 7 12 12 12h3m-3-3 3 3-3 3M3 18h3q2 0 4-3m4-6q2-3 4-3h3m-3-3 3 3-3 3',repeat:'M3 11V9q0-4 4-4h13l-3-3m3 3-3 3M21 13v2q0 4-4 4H4l3 3m-3-3 3-3',add:'M12 4v16M4 12h16',queue:'M3 6h18M3 12h18M3 18h9m4-2 5 3-5 3Z',time:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2',user:'M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21q0-7 8-7t8 7',disc:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',wave:'M2 10v4m4-9v14m4-17v20m4-15v10m4-13v16m4-11v6',settings:'M3 7h5m4 0h9M3 17h10m4 0h4M8 4v6h4V4zM13 14v6h4v-6Z',close:'M5 5l14 14M19 5 5 19'};
function icon(k){return '<svg viewBox="0 0 24 24" fill="'+(['play','pause','next','prev'].includes(k)?'currentColor':'none')+'" stroke="currentColor" stroke-width="'+(k=='more'?3.5:1.7)+'" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[k]+'"/></svg>'}

export const BUILD = 'tide-bonus-avatar-20261221';

export function mount(){
  const $=s=>document.querySelector(s), body=document.body, reduced=matchMedia('(prefers-reduced-motion: reduce)');
  const nodes=[],life=new AbortController(),signal=life.signal;
  const on=(el,event,handler,capture=false)=>el.addEventListener(event,handler,{signal,capture});
  // The browser may retarget a fat-finger click from the list gap onto a
  // nearby button. Remember the *actual* geometric hit at touch start/end.
  // Never synthesize a click and leave all pointer defaults/scrolling alone.
  const rowAction='.track-item > .track-main,.track-item > .track-actions > button';
  const hitAction=e=>document.elementFromPoint(e.clientX,e.clientY)?.closest(rowAction);
  let rowTouch,recentGesture=null,recentDeferred=false,recentAfterGesture=0;
  // Keep the native target and its queue intact through click dispatch.
  // Only the touched catalog is locked. Coalesce refreshes to the newest one.
  let releaseCatalog, catalogTimer;
  function unlockCatalog(delay){
    clearTimeout(catalogTimer);
    if(releaseCatalog)catalogTimer=setTimeout(()=>releaseCatalog?.(),delay);
  }
  function holdCatalog(action){
    const row=action?.closest('.track-item[data-catalog-key]');
    const list=row?.parentElement;
    if(list && list.deferTideRender){unlockCatalog(1800);return}
    releaseCatalog?.();
    if(!list)return;
    let pending;
    list.deferTideRender=render=>{
      if(row.parentElement!==list){releaseCatalog();return false}
      pending=render;
      return true;
    };
    releaseCatalog=()=>{
      clearTimeout(catalogTimer);
      releaseCatalog=null;
      delete list.deferTideRender;
      if(!signal.aborted && row.isConnected && row.parentElement===list)pending?.();
    };
    unlockCatalog(1800);
  }
  signal.addEventListener('abort',()=>releaseCatalog?.(),{once:true});
  on(window,'blur',()=>unlockCatalog(0));
  function flushRecentAfter(delay){
    clearTimeout(recentAfterGesture);
    recentAfterGesture=setTimeout(()=>{
      recentAfterGesture=0;
      recentGesture=null;
      if(recentDeferred&&!signal.aborted){recentDeferred=false;recent()}
    },delay);
  }
  signal.addEventListener('abort',()=>clearTimeout(recentAfterGesture),{once:true});
  on(window,'blur',()=>flushRecentAfter(0));
  on(document,'pointerdown',e=>{
    if(!e.isTrusted||!e.isPrimary)return;
    const start=e.pointerType==='touch'?hitAction(e):null;
    holdCatalog(start);
    rowTouch=e.pointerType==='touch'?{id:e.pointerId,start,end:null,until:0}:null;
    if(start?.closest('#recent-list')){
      // A server/history refresh can reorder a row between down and up.
      recentGesture=e.pointerId;
      flushRecentAfter(1500);
    }else if(recentGesture!==null)flushRecentAfter(0);
  },true);
  on(document,'pointerup',e=>{
    if(rowTouch?.id!==e.pointerId)return;
    rowTouch.end=hitAction(e);
    unlockCatalog(450);
    rowTouch.until=performance.now()+450;
    if(recentGesture===e.pointerId)flushRecentAfter(450);
  },true);
  on(document,'pointercancel',e=>{
    if(rowTouch?.id!==e.pointerId)return;
    rowTouch.end=null;
    unlockCatalog(0);
    rowTouch.until=performance.now()+450;
    if(recentGesture===e.pointerId)flushRecentAfter(0);
  },true);
  on(document,'click',e=>{
    // Keyboard/assistive clicks have no touch gesture. Keep them native.
    if(!e.isTrusted||e.detail===0||!(e.target instanceof Element))return;
    const action=e.target.closest(rowAction), tap=rowTouch;
    if(tap)unlockCatalog(0);
    rowTouch=null;
    // Do not reorder synchronously in capture, before the row callback runs.
    if(tap&&recentGesture===tap.id)flushRecentAfter(0);
    if(!action||!tap||performance.now()>tap.until)return;
    if(tap.start===action&&tap.end===action)return;
    noteTouchCancel('row_guard');
    e.preventDefault();
    e.stopImmediatePropagation();
  },true);

  // Commit a touch once, at release. Keep mouse, keyboard and accessibility
  // activation native. Nested artist links and menus have independent targets.
  const tapSelector='.td-grid button,.new-playlist-card,.new-playlist-card-menu,'+
    '.track-main,.track-item button,.track-item a,.track-item [role=button]';
  const tapAt=e=>document.elementFromPoint(e.clientX,e.clientY)?.closest(tapSelector);
  let press=null, consumed=false;
  function abandonPress(){press=null}
  on(window,'pointerdown',e=>{
    if(!e.isTrusted)return;
    consumed=false;
    press=null;
    if(!e.isPrimary||e.pointerType!=='touch'||e.button!==0)return;
    const el=tapAt(e);
    if(!el||el!==e.target.closest(tapSelector)||el.matches('a,:disabled')||
       el.closest('#player-bar,#full-player,#tide-nav')||e.target.closest('input,textarea,select,a'))return;
    press={el,id:e.pointerId,x:e.clientX,y:e.clientY,time:performance.now()};
  },true);
  on(window,'scroll',abandonPress,true);
  on(window,'blur',abandonPress);
  on(window,'pointercancel',abandonPress,true);
  on(window,'contextmenu',abandonPress,true);
  on(window,'pointermove',e=>{
    if(press&&Math.hypot(e.clientX-press.x,e.clientY-press.y)>10)press.moved=true;
  },true);
  on(document,'pointerup',e=>{
    const p=press;
    if(!p||p.id!==e.pointerId||!e.isTrusted)return;
    press=null;
    consumed=performance.now()+750;
    if(p.moved||performance.now()-p.time>650||Math.hypot(e.clientX-p.x,e.clientY-p.y)>10||
       !p.el.isConnected||p.el!==tapAt(e)||p.el.matches(':disabled')||
       (rowTouch?.start && rowTouch.start!==rowTouch.end))return;
    unlockCatalog(0);
    if(recentGesture===p.id)flushRecentAfter(0);
    const activation=new MouseEvent('click',{bubbles:true,cancelable:true,composed:true,
      view:window,clientX:e.clientX,clientY:e.clientY,detail:1});
    activation.tideRelease=true;
    p.el.dispatchEvent(activation);
  },true);
  // A compatibility click can land on the newly opened sheet. The next
  // physical press resets this flag even for rapid consecutive taps.
  on(window,'click',e=>{
    if(performance.now()>consumed||!e.isTrusted||e.detail===0)return;
    consumed=false;
    e.preventDefault();
    e.stopImmediatePropagation();
  },true);
  // Opt-in dev trace: local in memory, no requests, titles, IDs or token values.
  if((isAdmin||location.hostname==='127.0.0.1')&&new URLSearchParams(location.search).get('tapdebug')==='1'){
    const trace=[];
    window.__tideTapTrace=trace;
    const label=el=>el instanceof Element
      ? [el.localName,el.id,...Array.from(el.classList).slice(0,4)].filter(Boolean).join(':') : '';
    const interactive='button,a,summary,.track-main,[role="button"],input';
    const bounds=el=>{
      const r=el?.getBoundingClientRect();
      return r?[r.left,r.top,r.right,r.bottom].map(n=>Math.round(n*10)/10):null;
    };
    for(const name of ['pointerdown','pointerup','pointercancel','click'])on(document,name,event=>{
      if(!event.isTrusted||!(event.target instanceof Element))return;
      const element=event.target;
      const target=element.closest(interactive);
      trace.push({event:name,x:event.clientX,y:event.clientY,pointer:event.pointerType||'',
        target:label(element),action:label(target),bounds:bounds(target),row:bounds(element.closest('.track-item')),
        chain:event.composedPath().slice(0,8).map(label),hit:label(document.elementFromPoint(event.clientX,event.clientY))});
      if(trace.length>120)trace.shift();
    },true);
    signal.addEventListener('abort',()=>{if(window.__tideTapTrace===trace)delete window.__tideTapTrace},{once:true});
  }
  const oldDesign=body.dataset.design;
  const betaBar=$('#beta-bar'),anchor=document.createComment('beta-bar');
  betaBar.before(anchor);
  $('#tab-profile').append(betaBar);
  const placeholder="data:image/svg+xml,"+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><rect width="100" height="100" fill="#163456"/><path stroke="#80cfff" stroke-width="6" stroke-linecap="round" d="M25 42v16m13-27v38m13-48v58m13-42v26m13-20v14"/></svg>');
  const fallback=e=>{
    const img=e.target;
    if(!(img instanceof HTMLImageElement)||img.src===placeholder)return;
    if(!img.closest('.tab-content,#player-bar,#full-player,.modal-content,dialog'))return;
    if(img.src===catalogPlaceholder||(!img.onerror&&img.matches('.new-artist-card img,.new-market-card img,.track-sheet-cover'))){
      img.onerror=null;img.src=placeholder;
    }
  };
  document.addEventListener('error',fallback,{capture:true,signal});
  const style=document.createElement('style');
  style.textContent=`body.tide {
 --bg-color:#070e1c;--text-main:#f6f9ff;--text-muted:#a5b6ce;--card-bg:#12233b;--card-hover:#203954;
 --blue:#459bff;--frost:linear-gradient(110deg,#3b608154,transparent 58%),#08182fcf;
 --rim:inset 0 1px #dcf4ff35,inset 0 -1px #bfdfff14,0 8px 25px #0004;
 color-scheme:dark;background:radial-gradient(ellipse at 75% 0%,#102644,transparent 58%) fixed,#070e1c;
 padding-inline:5%;padding-bottom:calc(205px + var(--bottom-inset));font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;
}
html:has(body.tide .td-under),body.tide:has(.td-under){overflow-x:clip}
body.tide .tab-content {max-width:970px;margin:auto}
body.tide .bottom-nav,body.tide .app-design-brand,body.tide #wave-btn{display:none!important}
body.tide #tab-home.active{display:block}
body.tide :is(h1,h2,h3){letter-spacing:-.04em}
body.tide :is(.glass-panel,.track-item,.new-search-input-wrap,.new-level-card,.new-playlist-card,.admin-card,.market-card-wb,.playlist-row-item){background:#b3daff0a;border-color:#cdebff12;box-shadow:none}
body.tide :is(.track-item,.playlist-row-item){border:0;background:transparent;padding:7px 0;gap:6px;min-height:60px;border-radius:12px}
body.tide .track-main{gap:12px}
body.tide #search-results .track-artist[data-catalog-source]::after{content:" · " attr(data-catalog-source);font-size:11px;opacity:.76;pointer-events:none}
body.tide .track-title{color:#f4f8ff;font-size:15px;letter-spacing:-.02em}
body.tide .current-track .track-title{color:#79d4ff}
body.tide .track-cover{width:46px;height:46px;border-radius:11px}
body.tide :is(.track-artist,.track-badge){font-size:12px}
body.tide :is(.new-settings-modal,.modal-content,.track-sheet,.eq-dialog){background:#0e2038;color:white;border:1px solid #ffffff19}
body.tide :is(.player-bar,#tide-nav,.fp-controls){background:var(--frost);backdrop-filter:blur(24px) saturate(155%);-webkit-backdrop-filter:blur(24px) saturate(155%);box-shadow:var(--rim);border:0}
body.tide :is(.player-bar,#tide-nav){position:fixed;left:0;right:0;margin:auto;width:min(95%,630px);box-sizing:border-box}
body.tide #player-bar{bottom:calc(84px + var(--bottom-inset));padding:10px 12px 7px;border-radius:24px}
body.tide .player-top{gap:9px}
body.tide .player-info{min-width:0}
body.tide .player-cover{width:42px;height:42px;border-radius:11px}
body.tide .player-controls{gap:2px}
body.tide .player-progress-container{margin-top:5px}
body.tide :is(.btn-play-pause,.fp-btn-play){background:#def4ff}
body.tide :is(.btn-play-pause,.fp-btn-play) svg{fill:#07192d}
body.tide .full-player{background-color:#07152a!important}
body.tide .fp-controls{padding:9px;border-radius:44px;box-sizing:border-box;gap:6px;justify-content:space-around}
body.tide .fp-cover{border-radius:24px}
body.tide .fp-cover-container,body.tide .fp-header{touch-action:none}
body.tide #fp-more{flex:none}
body.tide #tide-nav{z-index:1000;bottom:calc(10px + var(--bottom-inset));display:flex;padding:5px;height:67px;border-radius:40px;touch-action:none;user-select:none;-webkit-user-select:none}
#tide-nav button{z-index:1;flex:1;display:grid;place-content:center;justify-items:center;gap:3px;color:#acbdd2;font-size:11px;font-weight:550;touch-action:none;transition:color .15s,transform .2s}
#tide-lens{position:absolute;inset:5px auto 5px 5px;width:calc((100% - 10px)/3);border-radius:36px;background:linear-gradient(130deg,#9eeaff40,#68bbff19 55%,#90ceff2e);box-shadow:inset 0 1px 1px #eeffff80,inset 0 -1px 1px #b4e8ff40,inset 1px 0 2px #e3ffff45,0 3px 14px #0002;will-change:transform;pointer-events:none}
#tide-nav.drag #tide-lens{background:radial-gradient(ellipse at var(--x,30%) 0,#e6ffff55,transparent 66%),#81caff2b;box-shadow:inset 0 1px 2px #fff9,inset 0 -1px #aee4ff70,0 3px 24px #48aaff36}
.td button,button.td{font-family:inherit;cursor:pointer;border:none;background:none;color:inherit;padding:0;transition:scale .18s}
.td button:active,button.td:active{scale:.95}
.td svg,button.td svg{width:22px;height:22px;display:block;flex:none}
.td header,.td .flex,.td .tools,.td.line,.td.links{display:flex;align-items:center;gap:10px}
.td header,.td.line{justify-content:space-between}
.td .logo{font-size:clamp(14px,4.35vw,19px);font-weight:750;letter-spacing:-.05em;gap:5px}
.td .logo svg{color:#79d4ff;width:24px;height:29px}
.td .round,.td .big,.td .pill,.td.links button,button.td.round{display:inline-flex;justify-content:center;align-items:center;background:#b4d7ff13;border:1px solid #d5eeff12;border-radius:100px;height:43px;min-width:43px;gap:7px}
.td .big{background:#dff5ff;color:#07192d;width:55px;height:55px}
.td .pill,.td.links button{padding:0 15px;font-size:13px;font-weight:600}
.td .hero{position:relative;isolation:isolate;border-radius:28px;overflow:hidden;margin:20px 0;padding:24px;background:linear-gradient(120deg,#0e294e,#115296 60%,#07204a);min-height:245px;box-sizing:border-box;display:flex;flex-direction:column;justify-content:center;box-shadow:inset 0 1px #ffffff20}
.td .hero h1{font-size:clamp(46px,8vw,82px);line-height:.91;margin:16px 0 26px;color:white}
.td .hero .pill{background:#061a3d70;backdrop-filter:blur(16px)}
.td .hero img{position:absolute;width:52%;height:100%;object-fit:cover;object-position:center 25%;right:0;top:0;mask-image:linear-gradient(90deg,transparent,#000 65%);z-index:-2;mix-blend-mode:luminosity}
.td .hero>svg{position:absolute;width:112%;height:87%;right:-10%;bottom:-10%;z-index:-1;opacity:.73;animation:tideFlow 7.6s ease-in-out infinite alternate}
@keyframes tideFlow{to{transform:translate(1%,6%) scaleY(1.13)}}
.td .tag{font-weight:650;font-size:10px;letter-spacing:.18em;color:#aedfff}
.td.line{margin:24px 0 10px}
.td.line h2{margin:0;font-size:22px}
.td.line button{color:#79d4ff;font-size:13px}
.td.links{margin:14px 0;flex-wrap:wrap}
.td.rail{display:flex;overflow:auto;gap:13px;padding:4px 0 13px;scrollbar-width:none}
.td.rail button{flex:none;width:clamp(88px,25vw,132px);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px}
.td.rail img{width:100%;aspect-ratio:1;object-fit:cover;border-radius:50%;display:block;margin-bottom:8px}
#tide-dialog{margin:auto auto 0;border:none;color:white;width:min(100%,520px);box-sizing:border-box;max-height:80dvh;padding:20px 20px max(24px,var(--bottom-inset));background:linear-gradient(155deg,#1d3550,#0a172a 80%);border-radius:30px 30px 0 0}
#tide-dialog::backdrop{background:#010710aa;backdrop-filter:blur(4px)}
#tide-dialog input{box-sizing:border-box;color:white}
#tide-dialog .td-action{width:100%;text-align:left;padding:14px 0;display:flex;gap:12px;align-items:center}
#tide-dialog p{color:#b4c7df;font-size:14px}
#tide-dialog .round{float:right}
#tide-dialog h2{margin:5px 0 20px}
body.tide #artist-profile-container .artist-header{position:relative;isolation:isolate;display:flex;flex-direction:column;align-items:flex-start;justify-content:flex-end;text-align:left;min-height:clamp(280px,40vh,440px);padding:20px;margin-top:8px;background:linear-gradient(135deg,#224370,transparent);border-radius:24px;overflow:hidden}
body.tide #artist-profile-img{position:absolute;inset:0;width:100%;height:100%;max-width:none;object-fit:cover;object-position:50% 30%;border-radius:0;mask-image:linear-gradient(#000 30%,transparent 100%);z-index:-1;border:none}
body.tide #artist-profile-name{font-size:clamp(32px,8vw,54px);line-height:1.04;text-shadow:0 3px 14px #000b;text-align:left;overflow-wrap:anywhere;margin:0 0 10px}
body.tide #artist-cover-button{font-size:12px;padding:7px 12px}
body.tide #artist-profile-container .artist-tabs{margin-top:15px}
body.tide #tide-artist-play{position:absolute;right:16px;bottom:16px;background:#dff5ff;color:#07192d}
body.tide .app-design-options input:checked+span{color:inherit;border-color:var(--card-hover)}
body.tide #future-design{outline:1px solid #80cfff}
body.tide.solid :is(#player-bar,#tide-nav,.fp-controls){background:#132940;backdrop-filter:none}
body.tide.less *{animation:none!important;transition:none!important}
@media(max-width:500px){
body.tide #player-bar .player-controls{gap:0}
body.tide #player-bar .player-controls button{padding:3px;min-width:28px}
body.tide #player-bar .player-controls button:not(.btn-play-pause) svg{width:19px;height:19px}
body.tide #mini-like-btn{display:none}
body.tide .fp-controls{padding:7px;gap:2px}
}
@media(max-width:355px){body.tide #player-bar .player-controls button[onclick="playPrevTrack()"]{display:none}}
@media(min-width:760px){.td .hero{padding:40px}.td-columns{display:grid;grid-template-columns:1.2fr 1fr;gap:32px}.td-columns>*{min-width:0}}
@media(prefers-reduced-motion:reduce){.td *{animation:none!important;transition:none!important}}


body.tide .tide-album-art{display:block;width:min(60vw,270px);aspect-ratio:1;object-fit:cover;margin:12px auto 24px;border-radius:22px;box-shadow:0 12px 40px #0006}
body.tide #artist-album-heading{text-align:center}
body.tide #artist-album-heading+.artist-album-meta{text-align:center}
body.tide #home-playlists img{border-radius:16px}
body.tide .track-info{min-width:0}
body.tide .td.rail img{display:block;min-height:64px;background:#102646}
body.tide #recent-list .track-actions{flex-shrink:0}
body.tide #tide-dialog input{width:100%}
body.tide .artist-track-duration{font-size:12px}
body.tide .artist-album-card{border:0;background:transparent}
body.tide .artist-album-art{border-radius:15px}

body.tide[data-theme="light"]{--bg-color:#edf6ff;--text-main:#102844;--text-muted:#475f7b;--card-bg:#f9fcff;--card-hover:#dbeafa;background:#edf6ff;color:#102844}
body.tide[data-theme="light"] :is(.track-title,.new-settings-modal,.modal-content,.eq-dialog){color:#102844}
body.tide[data-theme="light"] :is(.new-settings-modal,.modal-content,.eq-dialog){background:#f4f9ff}
body.tide[data-theme="light"] :is(#player-bar,#full-player,.td .hero,#artist-profile-name,#artist-profile-stats){color:#f6f9ff}
body.tide[data-theme="light"] .td.line button{color:#005d9e}
body.tide[data-theme="light"] #player-bar{background:#102944f5}
body.tide #tide-dialog input{color:white}
body.tide #tide-nav{box-sizing:border-box}
body.tide #player-bar .player-info{flex:1}
body.tide #home-artists:empty{display:none}
#support{display:flex;align-items:center;justify-content:center;gap:5px;border:1px solid #ffebac88;border-radius:22px;background:linear-gradient(115deg,#ffe9a4,#f6bb4b 78%,#ffda80);color:#322106;font-size:12px;line-height:1.04;font-weight:700;padding:0 12px;height:39px;box-shadow:inset 0 1px #fff8,0 4px 19px #edac3124;text-align:left}
#support svg{width:18px;height:18px}#support span{max-width:72px}header:has(#support){gap:5px}
@media(max-width:405px){.td .logo{font-size:clamp(14px,4.35vw,18px);gap:4px}.td .logo svg{width:23px}#support{padding:0 8px;font-size:11px;gap:4px}#support span{max-width:66px}}
@media(max-width:349px){#support span{display:none}#support{width:40px}}
#gift input{display:block;width:100%;margin:16px 0;border-radius:16px;border:1px solid #ffc95d70;padding:14px;font-size:22px;background:#081628}
#gift .pill{flex:1;padding:0 6px}#gift .gold{background:#ffcf68;width:100%;color:#302109;font-weight:700;margin:18px 0 8px}#gift :disabled{opacity:.6}
#gift p{line-height:1.5}#notice{min-height:22px;color:#ffdc91}

/* Shared surfaces. Use live blur on floating layers, static glass on long lists. */
body.tide{
 --ice:#98dcff;--shine:#cceaff24;--line:#c3e3ff18;
 --pane:linear-gradient(123deg,#b2dfff12,#a1ccff05 60%),#10223bab;
 --raised:linear-gradient(145deg,#30537791,#10233ced 48%,#0a1a31f5);
 --control:#acd5ff10;--inner:inset 0 1px 0 #e1f3ff12;
 --ink:#f4f9ff;--sub:#adc0d6;--tween:cubic-bezier(.18,.8,.24,1);
 --negative:#ff899b;--warm:#ffda8b;
 background:radial-gradient(ellipse at 92% -12%,#18385d,transparent 58%),radial-gradient(ellipse at -15% 74%,#0c2543,transparent 58%),#070e1c;
 background-attachment:fixed;color:var(--ink)
}
body.tide[data-theme="blue"]{--pane:linear-gradient(125deg,#215d9177,#0b315054),#0b2440b8;--ice:#80eeff;--raised:linear-gradient(140deg,#16466de8,#061931f5)}
body.tide[data-theme="light"]{
 --ice:#05679c;--shine:#2459862e;--line:#204e741a;--control:#1c629912;
 --pane:linear-gradient(125deg,#ffffffda,#e1f0ff9c);--raised:linear-gradient(145deg,#ffffffed,#e4f2fffa);
 --ink:#102844;--sub:#425d76;--inner:inset 0 1px white;--negative:#af2141;--warm:#915318
}
body.tide.solid{--pane:#122941;--raised:#10233c}
body.tide.solid[data-theme=light]{--pane:#fafcff;--raised:#f3f9ff}
body.tide .tab-content :is(h1,h2,h3){font-family:inherit;line-height:1.13}
body.tide .tab-content :is(.header-title,.new-search-header,.new-playlists-header,.new-market-header){
 display:flex;align-items:center;justify-content:space-between;margin:0 0 22px;gap:8px;max-width:none
}
body.tide :is(.header-title,.new-search-header,.new-playlists-header,.new-market-header) h1{
 font-size:clamp(26px,7.8vw,40px);font-weight:730;letter-spacing:-.05em;color:var(--ink);margin:0
}
body.tide .td .hero h1{line-height:.91}
body.tide :is(.tab-content,.modal-content,.ui-dialog,.new-settings-modal,.eq-dialog) :is(button,input,textarea,select){font-family:inherit}
body.tide :is(button,summary,.tactile-btn,.track-main){-webkit-tap-highlight-color:transparent}
body.tide :is(.ui-button,.icon-link,.text-button,.action-btn-modal,.sheet-action-btn,.market-card-link,.new-playlist-card,.track-main,.new-theme-card,.btn-back,.new-search-btn,.fp-btn,.fp-btn-play,.icon-btn){
 transition:background-color .2s,color .2s,box-shadow .25s,border-color .2s,scale .2s var(--tween)
}
body.tide :is(button,.new-playlist-card,summary):active{scale:.972}
body.tide :is(.icon-link,.modal-close-btn,.eq-close,.btn-back,.artist-album-back,.ui-button,.playlist-back,.home-screen-action,.new-levels-btn,.new-daily-btn,.eq-settings-entry,.new-market-balance,.td.links button){
 border-radius:17px;border:1px solid var(--line);background:var(--control);box-shadow:var(--inner);color:var(--ink);font-weight:600;min-height:42px
}
body.tide :is(.icon-link,.eq-close,.modal-close-btn,.new-market-balance){border-radius:100px}
body.tide :is(.icon-link,.eq-close,.modal-close-btn){width:42px;min-width:42px;height:42px;display:grid;place-items:center}
body.tide .text-button{color:var(--ice)}
body.tide :is(.ui-button.primary,.new-search-btn,.btn-search:not(.playlist-back),.new-market-buy-btn,.preview-play[aria-pressed=true]){
 background:linear-gradient(113deg,#dff5ff,#91d9ff);color:#082443;border-color:transparent;box-shadow:0 5px 20px #1773be24,inset 0 1px #fff8;border-radius:18px;font-weight:680
}
body.tide :is(button:disabled,.ui-button:disabled){opacity:.52;cursor:default}
body.tide :is(.ui-field,.new-search-input-wrap,.track-report-form input,.track-report-form textarea,.album-contribution input,.admin-section input,.admin-section select,.ui-dialog input:not([type=radio],[type=checkbox],[type=range],[type=file]),.ui-dialog select,.ui-dialog textarea,#playback-diagnostics textarea){
 background:var(--control);color:var(--ink);border:1px solid var(--shine);border-radius:16px;box-shadow:var(--inner);font-size:16px;transition:border-color .22s,box-shadow .22s;max-width:100%;min-width:0
}
body.tide :is(.ui-field,.admin-section input,.admin-section select,.album-contribution input,.track-report-form input,.track-report-form textarea){padding:12px}
body.tide :is(.ui-field,.new-search-input-wrap,.track-report-form textarea,.ui-dialog input,.admin-section input):focus-within{border-color:var(--ice);box-shadow:0 0 0 3px #68caff1a}
body.tide :is(select option){background:var(--card-bg);color:var(--ink)}
body.tide :is(input[type=checkbox],input[type=range],input[type=radio]){accent-color:var(--ice)}
body.tide :is(.new-profile-header,.new-level-card,#levels-container,.admin-card,.new-market-card,.new-playlist-card,.profile-playlist-card,.playlist-sync-card,.stat-card,.album-contribution,.import-strip,.new-settings-loop-card,.playlist-sync-help,.market-detail-hero,.track-report-form,.preview-choice,.beta-import-queue,.playlist-sync-details,.premium-countdown-unit,.beta-bar,.decoration-try-on){
 background:var(--pane);border:1px solid var(--line);border-radius:22px;box-shadow:var(--inner);color:var(--ink);min-width:0
}
body.tide .glass-panel{backdrop-filter:none;-webkit-backdrop-filter:none}
body.tide :is(.new-profile-header,.new-level-card,.playlist-sync-card,.market-detail-hero,.new-search-input-wrap){
 -webkit-backdrop-filter:blur(16px) saturate(135%);backdrop-filter:blur(16px) saturate(135%)
}
body.tide :is(.track-item,.playlist-row-item){color:var(--ink)}
body.tide :is(.track-item.current-track,.track-item:hover){background:var(--control)}
body.tide .track-item.current-track .track-title{color:var(--ice)}
body.tide .track-actions{border-left:0;margin:0;padding:0;gap:0}
body.tide .track-main{padding:0;gap:10px}
body.tide .track-info{flex:1}
body.tide .track-badge{color:var(--sub);font-size:10px;font-weight:500;line-height:1.25}
body.tide .track-badge:empty{display:none}
body.tide .icon-btn.liked svg{fill:#ff7897}
body.tide .icon-btn.liked{color:#ff7897}
body.tide :is(.new-settings-loop-hint,.new-playlist-card-sub,.new-market-card-stats,.market-empty,.artist-message,.new-level-xp-text,.track-sheet-artist,.new-level-label,.admin-source-state,.server-health-notes,.playlist-sync-note){color:var(--sub)}
/* Profile */
body.tide #tab-profile .new-profile-header{
 display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:16px;padding:20px;margin:0 0 12px;
 background:radial-gradient(circle at 12% 10%,#55c9ff1e,transparent 54%),var(--pane);border-radius:28px
}
body.tide #tab-profile .new-profile-header:has([data-item=cassette]){grid-template-columns:1fr;justify-items:center}
body.tide .new-username-row{margin:0;justify-content:flex-start;overflow-wrap:anywhere;letter-spacing:-.045em;font-size:clamp(21px,6.6vw,32px);text-align:left}
body.tide .profile-actions{grid-column:1/-1;display:grid;grid-template-columns:1fr 1fr;gap:8px}
body.tide #user-points-btn{grid-column:1/-1;justify-content:flex-start;background:#6cbaff0e}
body.tide #user-points-btn .app-design-statistics{display:inline;margin-left:auto;color:var(--ice);font-size:12px}
body.tide #daily-bonus-btn{margin:0;font-size:13px;width:100%;padding:7px;min-height:44px;color:var(--warm);background:#ffd46c0c;border:1px solid #ffc76029;box-shadow:none}
body.tide #tab-profile>.td.links{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:0 0 16px}
body.tide #tab-profile>.td.links button{display:flex;flex-direction:column;gap:6px;padding:9px 2px;height:73px;font-size:12px;font-weight:570;background:var(--pane);border-radius:20px}
body.tide #tab-profile>.td.links svg{color:var(--ice)}
body.tide #tab-profile #to-stars svg{color:var(--warm)}
body.tide #profile-usage{margin:0 0 12px;padding:14px 16px;font-size:13px}
body.tide #profile-usage dl{margin:0}
body.tide #profile-usage dd{color:var(--ice);font-size:16px}
body.tide #profile-level-card{padding:17px}
body.tide .new-level-badge{color:var(--ice);background:var(--control);border:1px solid var(--line);border-radius:20px}
body.tide .new-progress-bar-wrap{background:var(--control);height:6px}
body.tide .new-progress-bar-fill{background:linear-gradient(95deg,#3b86ff,#8ae2ff);box-shadow:0 0 12px #63c4ff40;transition:width .5s var(--tween)}
body.tide #levels-container{background:var(--pane)!important}
body.tide :is(#premium-status,#premium-benefits){color:var(--ink);background:linear-gradient(114deg,#ffcd6414,transparent 80%),var(--pane);border:1px solid #ffdc8629;border-radius:22px;box-shadow:var(--inner)}
body.tide :is(.new-premium-title,.premium-status-title,.new-market-balance,.market-price,.premium-countdown-value){color:var(--warm)}
body.tide :is(.new-premium-sub,.premium-benefits-list p,.premium-benefits-content){color:var(--sub)}
body.tide .profile-playlist-card{padding:10px 12px;margin-bottom:8px;border-radius:17px}
body.tide .beta-bar{padding:14px 16px;margin-top:22px}
body.tide .beta-bar-actions{background:transparent;box-shadow:none;border:0;padding:0;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
body.tide .beta-bar-actions .beta-maintenance{width:100%;order:-1;text-align:left;color:var(--sub);font-size:13px}
body.tide .beta-bar-actions button{background:var(--control);color:var(--ice);border-radius:14px;font-size:12px;text-align:center;padding:10px;flex:1;min-height:42px}
body.tide .beta-bar-title{color:var(--ink);font-size:16px;text-align:left}
/* Search, artist and release */
body.tide .new-search-bar{display:flex;gap:9px}
body.tide .new-search-input-wrap{display:flex;flex:1;gap:9px;padding:0 14px;min-height:50px}
body.tide .new-search-input-wrap input{min-width:0;background:transparent;color:var(--ink);font-size:16px}
body.tide .new-search-input-wrap span svg{width:19px;color:var(--sub)}
body.tide .new-search-btn{padding:0 16px;min-height:50px;flex:none}
body.tide #tide-suggestions:empty{display:none}
body.tide #settings-modal{display:block;visibility:hidden;pointer-events:none;transform:translateY(105%);opacity:0;transition:opacity .26s,transform .33s var(--tween),visibility 0s .33s}
body.tide #settings-modal.show{visibility:visible;transform:none;opacity:1;pointer-events:auto;transition-delay:0s;animation:none}
body.tide #settings-modal .new-settings-loop-card{height:auto;min-height:78px;flex-shrink:0}
body.tide #settings-modal .eq-settings-entry{margin-top:4px;position:static}
body.tide .td-question .ui-button.danger{color:#fff;background:#b63250}
body.tide #tide-suggestions:empty{display:none}
body.tide #tide-suggestions{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none}
body.tide #tide-suggestions button{white-space:nowrap;min-width:max-content;border-radius:24px;padding:0 14px}
body.tide .new-artists-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(92px,1fr));gap:13px 10px}
body.tide .new-artist-card .new-artist-avatar-wrap{width:100%;max-width:116px}
body.tide .new-artist-card .new-artist-avatar{border-radius:50%;border:1px solid var(--shine);box-shadow:0 6px 20px #030e202c}
body.tide .new-artist-name-wrap{align-items:center;min-height:26px}
body.tide .new-artist-name{color:var(--ink);font-size:13px;text-align:center}
body.tide :is(.artist-tabs,.market-filters){display:flex;background:var(--pane);border:1px solid var(--line);border-radius:26px;padding:4px;box-shadow:var(--inner);flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;gap:2px}
body.tide :is(.artist-tabs,.market-filters) button.ui-button{background:none;box-shadow:none;border:1px solid transparent;white-space:nowrap;border-radius:24px;min-height:39px;flex:1;padding:7px 10px;color:var(--sub)}
body.tide :is(.artist-tabs,.market-filters) button.ui-button[aria-pressed=true]{color:var(--ink);background:linear-gradient(135deg,#a4e0ff36,#489fff18);border:1px solid var(--shine);box-shadow:inset 0 1px #dff9ff35}
body.tide #artist-profile-container .btn-back,body.tide .artist-album-back{padding:0 16px;border-radius:24px;color:var(--ice)}
body.tide .artist-album-card.ui-button{padding:0;border:0;border-radius:18px;background:none;box-shadow:none}
body.tide .artist-album-art{box-shadow:inset 0 1px #fff2,0 6px 23px #06112440;border:1px solid var(--line)}
body.tide .album-contribution{padding:15px;margin:16px 0}
body.tide .album-contribution summary{color:var(--ice);font-weight:600}
body.tide .album-contribution input{margin:8px 0;width:100%}
body.tide .tide-album-art{box-shadow:0 20px 50px #01081180,0 0 70px #3489ec33}
/* Library */
body.tide .playlist-sync-card{margin:0 0 18px;padding:16px}
body.tide .playlist-sync-badge{background:#ffcf7412;color:var(--warm);border:1px solid #ffd07636;border-radius:20px}
body.tide .new-playlists-grid,body.tide .new-market-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:13px}
body.tide #playlist-actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;grid-column:1/-1;order:-1}
body.tide #playlist-controls[hidden]~.new-playlists-grid #playlist-actions{display:none}
body.tide .new-playlist-card,body.tide .new-market-card{padding:9px;border-radius:23px;gap:9px;min-width:0}
body.tide .new-playlist-card-cover-wrap,body.tide .new-market-card-cover-wrap{border-radius:16px;background:var(--control)}
body.tide .new-playlist-card-menu{width:35px;height:35px;border-radius:50%;top:15px;right:15px;background:#071325b8;backdrop-filter:blur(10px);color:white;display:grid;place-items:center;line-height:1;box-shadow:inset 0 1px #fff3}
body.tide :is(.new-playlist-card-title,.new-market-card-title){color:var(--ink);font-size:15px;font-weight:650;letter-spacing:-.02em}
body.tide .new-playlist-card-title{padding-inline:3px}
body.tide .new-playlist-card-sub{font-size:12px;padding:3px}
body.tide .new-playlist-card-play{background:#e2f6ffdd;box-shadow:0 3px 14px #0003}
body.tide #playlist-actions button{display:flex;flex-direction:row;align-items:center;gap:7px;padding:12px 9px;border-radius:18px}
body.tide #playlist-actions .new-playlist-card-cover-wrap{flex:none;width:30px;height:30px;border-radius:50%;background:#83d7ff21;color:var(--ice);font-size:21px}
body.tide #playlist-actions .new-playlist-card-title{font-size:13px;overflow-wrap:anywhere;padding:0}
body.tide .liked-playlist-cover{background:radial-gradient(circle at 25% 10%,#ff91ae,transparent 60%),linear-gradient(140deg,#eb5479,#662d76 65%,#1d224d)!important}
body.tide .liked-playlist-cover>span{font-size:0!important}
body.tide .liked-playlist-cover>span:after{content:'♥';font-size:68px;color:#fff4fb;text-shadow:0 6px 26px #b51c5d66}
body.tide .playlist-back{background:var(--raised)!important;border-color:var(--shine)!important;color:var(--ink)!important;border-radius:20px!important;padding:13px 16px!important;backdrop-filter:blur(20px)}
body.tide #playlists-list>div:has(#pl-tracks){min-width:0}
body.tide #playlists-list>div>div:has([data-owned-playlist-title]){padding:13px;background:var(--pane);border-radius:23px;border:1px solid var(--shine)}
body.tide #playlists-list>div>h2{color:var(--ink)!important}
body.tide #owned-preview-editor{font-size:13px}
body.tide :is(.import-strip,.playlist-sync-help,.playlist-sync-details,.playlist-import-counts,.preview-choice,.beta-import-queue){padding:13px;border-radius:17px}
body.tide .import-strip progress{accent-color:var(--ice)}
body.tide .playlist-import-form{gap:14px}
body.tide .playlist-sync-help>summary{color:var(--ice)}
body.tide .playlist-import-form :is(label,p),body.tide .ui-dialog-body p{line-height:1.5}
/* Market */
body.tide .new-market-balance{padding:7px 12px;font-size:14px;min-height:36px}
body.tide .market-card-link{padding:0 0 5px}
body.tide .decoration-card-preview{background:radial-gradient(ellipse at 50% 40%,#4bbaff29,transparent 70%),var(--control);border-radius:16px}
body.tide .market-price{width:max-content;padding:5px 10px;border-radius:20px;background:#ffca700f}
body.tide .market-detail-hero{padding:16px}
body.tide .preview-cover{border-radius:18px;box-shadow:0 8px 22px #0003}
body.tide .preview-play{background:var(--control);border:1px solid var(--line);border-radius:15px;min-height:46px;color:var(--ink)}
body.tide .decoration-try-on{margin:6px 0 12px;padding:18px}
@media(min-width:640px){body.tide .new-playlists-grid,body.tide .new-market-grid{grid-template-columns:repeat(auto-fill,minmax(175px,1fr))}}
@media(max-width:365px){body.tide #playlist-actions button{flex-direction:column;align-items:flex-start}body.tide .new-artists-grid{grid-template-columns:repeat(3,minmax(0,1fr))}body.tide .new-market-header h1{font-size:23px}}


/* Floating surfaces and sheets */

body.tide .modal-overlay{background:#01071088;backdrop-filter:blur(7px);-webkit-backdrop-filter:blur(7px);transition:opacity .24s;visibility:hidden}
body.tide .modal-overlay.show{visibility:visible}
body.tide .modal-overlay{transition:opacity .26s,visibility 0s .27s}
body.tide .modal-overlay.show{transition-delay:0s}
body.tide :is(.ui-dialog,.eq-dialog,#tide-dialog,.td-question)::backdrop{background:#01091691;-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px)}
body.tide :is(.new-settings-modal,.modal-content,dialog.ui-dialog,dialog.eq-dialog,dialog#tide-dialog,dialog.td-question){
 background:var(--raised);border:1px solid var(--shine);box-shadow:inset 0 1px #effaff26,0 -10px 60px #01081138;
 color:var(--ink);-webkit-backdrop-filter:blur(30px) saturate(155%);backdrop-filter:blur(30px) saturate(155%);
 overscroll-behavior:contain;box-sizing:border-box;scrollbar-width:thin;max-height:calc(100dvh - var(--content-top) - 14px)
}
body.tide :is(.new-settings-modal,.modal-content,dialog#tide-dialog){
 width:min(100%,560px);margin-inline:auto;border-radius:30px 30px 0 0;padding:16px 18px max(22px,calc(var(--bottom-inset) + 10px))
}
body.tide :is(dialog.ui-dialog,dialog.eq-dialog,dialog.td-question){border-radius:26px;padding:20px;max-width:calc(100vw - 24px)}
body.tide .ui-dialog-head{gap:12px;align-items:center}
body.tide :is(.new-settings-title,#ui-dialog-title,.eq-heading h2,#action-title,.modal-content>h3){font-size:22px;font-weight:710;line-height:1.15;letter-spacing:-.04em}
body.tide .modal-content>h3{padding:10px 38px;overflow-wrap:anywhere}
body.tide .modal-content{transition:transform .34s var(--tween)}
body.tide .td-grip,body.tide .new-settings-handle{display:grid;place-items:center;touch-action:none;width:100%!important;height:25px!important;background:transparent!important;margin:-10px auto 10px!important;cursor:grab}
body.tide :is(.td-grip,.new-settings-handle):after{content:'';height:4px;width:42px;border-radius:9px;background:var(--sub);opacity:.37}
body.tide .modal-close-btn{z-index:2;right:17px;top:17px}
body.tide .modal-close-btn svg{width:18px;height:18px;stroke:var(--ink)}
body.tide .track-sheet-header{margin:0 40px 18px 0;gap:12px}
body.tide .track-sheet-cover{width:56px;height:56px;border-radius:15px;box-shadow:0 7px 20px #0003}
body.tide .track-sheet-title{color:var(--ink);font-size:18px;letter-spacing:-.03em}
body.tide .sheet-actions-row{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px;margin:12px 0}
body.tide .sheet-action-btn{border:1px solid var(--line);border-radius:17px;background:var(--control);box-shadow:var(--inner);padding:12px 2px;font-size:12px;font-weight:550;line-height:1.3;color:var(--ink);width:100%;min-width:0;gap:7px}
body.tide .sheet-action-btn span{font-size:clamp(10px,2.95vw,13px)}
body.tide .sheet-action-icon{background:transparent;box-shadow:none;width:26px;height:26px;color:var(--ice)}
body.tide .sheet-action-icon svg{width:22px;height:22px}
body.tide .action-menu{gap:3px;margin:12px 0}
body.tide .action-btn-modal{background:transparent;border-radius:13px;font-size:15px;padding:13px 10px;gap:12px;font-weight:530;min-height:46px;color:var(--ink)}
body.tide .action-btn-modal svg{fill:currentColor!important;flex:none;color:var(--ice)}
body.tide .action-btn-modal.warning{color:var(--warm);background:#ffd2640c}
body.tide .action-btn-modal.danger{color:var(--negative);background:#ff61780d}
body.tide .action-btn-modal.danger svg{color:inherit}
body.tide .action-btn-modal:active,body.tide .td-action:active{background:var(--control)}
body.tide .stat-card{padding:17px 9px}
body.tide .stat-value{font-variant-numeric:tabular-nums;font-weight:700;font-size:23px}
body.tide .stat-label{color:var(--sub)}
body.tide .track-report-form{padding:14px}
body.tide .new-settings-loop-card{padding:14px;margin-bottom:12px}
body.tide .new-settings-loop-title{color:var(--ink);font-size:15px;font-weight:610}
body.tide .new-settings-loop-hint{margin-top:5px;line-height:1.45}
body.tide .new-settings-loop-icon svg{width:22px;color:var(--ice)}
body.tide .toggle-switch .slider{background-color:#93b7d632;border:1px solid var(--shine)}
body.tide .toggle-switch input:checked+.slider{background:linear-gradient(100deg,#2479e2,#3daee1)}
body.tide .eq-settings-entry{background:var(--control);color:var(--ink);border:1px solid var(--shine)}
body.tide .eq-dialog{--eq-accent:var(--ice);--eq-muted:var(--sub);--eq-border:var(--shine);--eq-control:var(--control);--eq-panel:var(--card-bg)}
body.tide .eq-bands{background:var(--control);border-radius:20px;border:1px solid var(--line)}
body.tide .eq-options :is(select,button){border-radius:16px;color:var(--ink)}
body.tide .new-settings-themes-row{gap:9px}
body.tide #theme-grid .new-theme-card{box-shadow:var(--inner);border:1px solid var(--line);border-radius:20px;background:var(--control)!important;padding:12px 5px}
body.tide #theme-grid .new-theme-card.active{border-color:var(--ice);box-shadow:inset 0 0 24px #87dbff14}
body.tide #theme-grid .new-theme-name{color:var(--ink)}
body.tide .app-design-options label span{border-radius:16px;background:var(--control);color:var(--sub)}
body.tide #future-design{background:linear-gradient(125deg,#174169,#124271)!important;color:#d9f6ff!important}
body.tide .app-design-picker .td.links button{flex:1;padding:8px;height:auto;min-width:95px}
body.tide #settings-modal>button:last-child{background:var(--control)!important;border-color:var(--line)!important;border-radius:18px!important;color:var(--ink)!important}
body.tide #tide-dialog p{color:var(--sub)}
body.tide #tide-dialog #notice{color:var(--warm)}
body.tide .td-question{width:min(410px,92vw);margin:auto}
body.tide .td-question p{color:var(--sub);font-size:15px;line-height:1.5;margin:12px 0 22px}
body.tide .td-question .flex{margin-top:18px}
body.tide .td-question .ui-button{flex:1;min-height:46px}
body.tide .td-question .danger{color:#fff;background:#b63250}
body.tide .toast{background:var(--raised);border:1px solid var(--shine);color:var(--ink);box-shadow:0 10px 30px #04091940}
body.tide .toast.error{color:#ffe7eb;background:#70243ae8}
/* Moderation */
body.tide #tab-admin :is(section,form,details,.admin-card,.admin-row,.admin-metrics,.admin-section){min-width:0;overflow-wrap:anywhere}
body.tide #tab-admin .admin-card{padding:16px;gap:13px}
body.tide #tab-admin .admin-metrics{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
body.tide #tab-admin .admin-metric{text-align:left;align-content:start;gap:7px}
body.tide #tab-admin .admin-metric strong{color:var(--ice);letter-spacing:-.045em;font-size:clamp(20px,5.5vw,28px);font-variant-numeric:tabular-nums}
body.tide #tab-admin .admin-metric .server-warning{color:var(--negative)}
body.tide #tab-admin .admin-metric progress{height:6px;accent-color:var(--ice);border-radius:12px}
body.tide #tab-admin .admin-row+.admin-row{border-top:1px solid var(--line);padding-top:10px}
body.tide #tab-admin summary{color:var(--ink);font-size:16px;font-weight:640;cursor:pointer;min-height:36px;align-content:center}
body.tide #tab-admin :is(.admin-row,.server-health-notes,.admin-source-state,.playback-speed-note){font-size:13px;line-height:1.45}
body.tide .td-jump{display:flex;gap:7px;overflow-x:auto;margin:0 0 18px;scrollbar-width:none}
body.tide .td-jump button{flex:none;padding:0 14px;color:var(--ice);border-radius:22px}
body.tide #tab-admin [id]{scroll-margin-top:var(--content-top)}
body.tide .admin-proxy{display:grid;gap:8px}
body.tide .admin-proxy label{min-width:0;display:grid;gap:5px}
body.tide .admin-proxy input{min-width:0}
body.tide .admin-proxy-error{color:var(--negative)}
@media(min-width:740px){body.tide #tab-admin .admin-metrics{grid-template-columns:repeat(auto-fit,minmax(145px,1fr))}}
/* Motion */
@keyframes td-arrive{from{opacity:0;transform:translate3d(var(--td-shift,0px),8px,0)}to{opacity:1;transform:none}}
@keyframes td-panel{from{opacity:.2;transform:translate3d(0,44px,0) scale(.978)}to{opacity:1;transform:none}}
@keyframes td-soft{from{opacity:0}to{opacity:1}}
@keyframes td-pop{0%{scale:.85}60%{scale:1.15}100%{scale:1}}
body.tide:not(.less) .tab-content.active{animation:td-arrive .32s var(--tween)}
body.tide:not(.less) :is(.new-settings-modal.show,.ui-dialog[open],.eq-dialog[open],.td-question[open]){animation:td-panel .32s var(--tween)}
body.tide:not(.less) dialog[open]::backdrop{animation:td-soft .22s}
body.tide:not(.less) :is(.new-market-card,.new-playlist-card,.playlist-back,#pl-tracks,.market-detail-content,.artist-album-card,.search-catalog-card,.new-artist-card,.preview-choice,.ui-dialog-body>form,.track-report-form,.stat-card,.track-sheet-header,details[open]>:not(summary),.artist-tab-open){
 --td-shift:0px;animation:td-arrive .28s var(--tween) backwards
}
body.tide:not(.less) :is(.new-market-card,.new-playlist-card,.artist-album-card,.new-artist-card):nth-child(2){animation-delay:35ms}
body.tide:not(.less) :is(.new-market-card,.new-playlist-card,.artist-album-card,.new-artist-card):nth-child(3){animation-delay:60ms}
body.tide:not(.less) :is(.new-market-card,.new-playlist-card,.artist-album-card,.new-artist-card):nth-child(4){animation-delay:80ms}
body.tide:not(.less) .td-pulse{animation:td-pop .32s var(--tween)}
body.tide.solid :is(.new-profile-header,.new-level-card,.market-detail-hero,.playlist-sync-card,.modal-content,.new-settings-modal,dialog,.new-search-input-wrap,.fp-controls,#player-bar,#tide-nav){backdrop-filter:none;-webkit-backdrop-filter:none}
@media(prefers-reduced-motion:reduce){body.tide *,body.tide *::backdrop{animation:none!important;transition:none!important}}

/* Tide overview */
body.tide .fade-in-item{opacity:1}
body.tide #tab-search:has(#artist-profile-container[style*="block"])>:is(.new-search-header,.new-search-bar,#tide-suggestions,#wave-btn){display:none!important}
body.tide #artist-profile-container{position:relative}
body.tide #artist-profile-container .artist-header{margin:0 -5.5556%;padding:20px 5%;border-radius:0;min-height:clamp(300px,82vw,475px);background:linear-gradient(180deg,#172e4b,#081321);color:white}
body.tide #artist-profile-img{mask-image:none;object-position:center 32%;border-radius:0;z-index:-2}
body.tide .artist-header:after{content:'';position:absolute;inset:0;background:linear-gradient(0deg,#070e1c 0%,#070e1ca8 29%,transparent 75%),linear-gradient(85deg,#050c1b66,transparent);z-index:-1}
body.tide #artist-profile-name{font-size:clamp(32px,8.5vw,56px);letter-spacing:-.055em;margin-bottom:5px;color:white}
body.tide #artist-profile-container .btn-back,body.tide #playlists-list .playlist-back,body.tide .artist-album-back{border-radius:50%!important;padding:0!important;display:grid;place-items:center;min-height:40px;height:40px;width:40px!important;background:#0b1c33bb!important;border:1px solid var(--shine)!important;color:#d9efff!important}
body.tide #artist-profile-container .btn-back{position:absolute;top:17px;left:0;z-index:2}
body.tide #artist-profile-container .btn-back svg{width:21px}
body.tide #artist-cover-button{position:absolute;right:5%;top:17px;margin:0;color:white;background:#091831b3;min-height:38px;border-radius:22px}
body.tide .td-count{order:1;color:#c7d6e8;font-size:13px}
body.tide .td-controls{display:flex;order:2;gap:10px;margin-top:21px;align-items:center;height:53px}
body.tide .td-controls button:first-child{color:#8fdbff}
body.tide .td-controls [aria-pressed=true] svg{fill:#8fdbff}
body.tide #tide-artist-play{width:53px;height:53px;right:5%;bottom:20px;box-shadow:0 6px 25px #459bff38}
body.tide #artist-profile-container :is(.artist-tabs,#artist-profile-stats,#tide-popular .line),body.tide .td-all #tide-popular,body.tide #artist-profile-container:not(.td-all) #artist-tracks-more,body.tide #artist-profile-container:not(.td-all) #artist-tracks-list>:nth-child(n+6),body.tide #artist-profile-container:not(.td-all) #tide-popular:not([hidden])~:is(#artist-tracks-list,#artist-tracks-status){display:none!important}
body.tide #artist-tracks-panel,body.tide #artist-albums-panel{display:block!important}
body.tide #artist-albums-panel{display:flex!important;overflow:auto;gap:14px;scrollbar-width:none;align-items:flex-start;margin:0 -5.5556%;padding:0 5.5556% 14px}
body.tide #artist-albums-panel .artist-album-group{display:contents}
body.tide #artist-albums-panel :is(h3,.artist-album-meta){display:none}
body.tide #artist-albums-panel .artist-album-card{width:clamp(138px,37vw,215px);flex:none;display:flex;flex-direction:column;align-items:stretch;gap:4px;text-align:left}
body.tide .artist-album-art{aspect-ratio:1;width:100%;margin-bottom:4px;overflow:hidden}
body.tide #artist-albums-panel :is(.artist-album-title,.td-meta){white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:block;font-size:14px}
body.tide #artist-albums-panel .td-meta{color:var(--sub);font-size:12px;font-weight:450}
body.tide .td-pop{scroll-margin-top:var(--content-top)}
body.tide .td.line h2{letter-spacing:-.045em;font-size:21px}
body.tide #search-btn{display:none}
body.tide .new-search-input-wrap{align-items:center}
body.tide .new-search-input-wrap input{flex:1}
body.tide .new-search-input-wrap button{color:var(--sub);width:35px;height:42px;display:grid;place-items:center}
body.tide #tide-suggestions{display:block}
body.tide #tide-suggestions:empty{display:none}
body.tide #tide-suggestions>button{width:100%;justify-content:flex-start;background:none;border:0;box-shadow:none;padding:0;gap:14px;font-weight:450;font-size:15px}
body.tide #tide-suggestions>button svg{width:18px}
body.tide #trending-artists-container{display:flex;overflow:auto;gap:14px;scrollbar-width:none;padding-bottom:12px}
body.tide #trending-artists-container .new-artist-card{width:clamp(90px,25vw,132px);flex:none}
body.tide #trending-artists-container img{border-radius:50%;object-fit:cover}
body.tide #trending-title{font-size:21px;letter-spacing:-.04em}
body.tide #tab-playlists{flex-direction:column}
body.tide #tab-playlists.active{display:flex}
body.tide #tab-playlists #playlist-controls{order:5}
body.tide #tab-playlists .playlist-sync-card{order:6}
body.tide #tab-playlists:has(#playlist-controls[hidden]) :is(.new-playlists-header,.td-pl,.td-grid){display:none}
body.tide .td-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
body.tide .td-grid button{display:flex;text-align:left;align-items:center;gap:10px;border:1px solid var(--shine);box-shadow:var(--inner);border-radius:19px;background:var(--pane);min-height:64px;padding:12px;font-size:14px;font-weight:600;letter-spacing:-.025em}
body.tide :is(.td-grid button,.new-playlist-card){touch-action:manipulation;user-select:none;-webkit-user-select:none}
body.tide :is(.td-grid button,.new-playlist-card):is(:active,.pressed){transform:none!important;scale:1}
body.tide .td-grid svg{color:var(--ice)}
body.tide #tab-playlists .new-playlists-grid{display:block}
body.tide #tab-playlists #playlists-list{display:block}
body.tide #playlists-list>.new-playlist-card{display:flex;flex-direction:row;align-items:center;padding:8px 48px 8px 0;gap:14px;border:0;background:none;box-shadow:none;position:relative;min-height:66px}
body.tide #playlists-list .new-playlist-card-cover-wrap{width:52px;height:52px;flex:none;margin:0;border-radius:13px;overflow:hidden}
body.tide #playlists-list .new-playlist-card-cover-wrap+div{min-width:0;text-align:left}
body.tide #playlists-list .new-playlist-card-title{font-size:16px;margin:0 0 3px;padding:0}
body.tide #playlists-list .new-playlist-card-menu{top:50%;transform:translateY(-50%);right:0;width:42px;height:42px;display:grid;place-items:center;color:var(--sub);background:var(--control)}
body.tide #playlists-list .liked-playlist-cover>span:after{font-size:28px}
body.tide #playlists-list .new-playlist-card-play{display:none}
body.tide #playlist-controls:not([hidden])~.new-playlists-grid #playlist-actions{display:block;margin:18px 0 12px}
body.tide #tab-playlists #playlist-actions button.create{display:none}
body.tide #playlist-actions button:first-child{width:100%;align-items:center;flex-direction:row}
body.tide #playlists-list .playlist-back,body.tide .artist-album-back{font-size:0!important}
body.tide #playlists-list .playlist-back:before,body.tide .artist-album-back:before{content:'';width:10px;height:10px;border-left:2px solid;border-bottom:2px solid;transform:translateX(2px) rotate(45deg)}
body.tide #playlists-list>div>div:has([data-owned-playlist-title]){background:none;border:none;padding:0;flex-direction:column}
body.tide #playlists-list>div>div:has([data-owned-playlist-title]) img{width:min(55vw,254px)!important;height:auto!important;aspect-ratio:1;border-radius:24px!important}
body.tide #playlists-list [data-owned-playlist-title]{text-align:left;letter-spacing:-.04em;align-self:stretch}
body.tide .td-pl-tools{display:flex;align-items:center;gap:12px;justify-content:space-between;order:-1}
body.tide #playlists-list>div:has(#pl-tracks)>:is(.playlist-back,div:has([data-owned-playlist-title]),h2){order:-2}
body.tide #playlists-list #pl-tracks .track-badge{display:none}
body.tide #artist-albums-panel .artist-album-card.ui-button{background:none;border:none;box-shadow:none;padding:0}
body.tide #artist-profile-container .track-badge{display:none}
body.tide #artist-profile-container .track-actions [data-track-like]{display:none}
body.tide #artist-profile-container .track-item{min-height:60px}
body.tide #artist-profile-container .track-title{font-size:15px}
body.tide .td-count:empty{display:none}
body.tide #artist-cover-button{font-size:0;width:40px;height:40px;min-width:40px;padding:0;border-radius:50%}
body.tide #artist-cover-button:after{content:'✎';font-size:21px}
body.tide #tide-suggestions .line button{background:none;border:none;box-shadow:none;min-height:0;padding:0;color:var(--ice)}
body.tide #tide-suggestions .line{margin:0 0 8px}
body.tide #tab-playlists .td-pl-tools{margin:0}
body.tide #artist-profile-container .track-item .track-actions .icon-btn:last-child{display:grid}
body.tide #artist-profile-container .td-pop{margin-top:22px}

/* Tide 2 — controls stay in the document flow while art dissolves underneath. */
html.tide-lock,html.tide-lock body.tide{overflow:hidden!important;overscroll-behavior:none}
body.tide .modal-content,body.tide dialog,body.tide #settings-modal{overscroll-behavior:contain}
body.tide #profile-playlists,body.tide #tab-profile .section-header:has(+ #profile-playlists),body.tide .td-keyboard #player-bar,body.tide.td-keyboard :is(#tide-nav,#player-bar),body.tide #tab-search:not(.td-charts) #yandex-trends-panel,body.tide #similar-artists-container{display:none!important}
body.tide .new-levels-btn{padding-inline:16px!important;min-width:100px;flex-shrink:0}
body.tide #to-stars svg{color:#ffdc81;fill:currentColor}
body.tide .td-news:not([hidden]){display:block;width:100%;margin:0 0 15px;border-radius:20px;overflow:hidden;background:linear-gradient(100deg,#49acff14,#67d6ff07);color:var(--ice);font-size:12px;padding:7px;line-height:1.45}
.td-news span{display:inline-block;white-space:nowrap;animation:td-news 18s linear infinite}
@keyframes td-news{from{transform:translateX(65%)}to{transform:translateX(-100%)}}
body.tide.less .td-news span{animation:none;white-space:normal}
@media(prefers-reduced-motion:reduce){.td-news span{white-space:normal}}
body.tide #player-bar{bottom:calc(77px + var(--bottom-inset));touch-action:pan-y;overflow:hidden;padding:9px 13px 10px 10px;border-radius:25px 25px 14px 14px;min-height:0}
body.tide #player-bar .player-top{gap:11px;margin:0}
body.tide #player-bar .player-controls{display:flex;align-items:center;gap:7px}
body.tide #player-bar .player-controls>:not(#mini-like-btn,#btn-play-pause),body.tide #player-bar :is(.player-time,.player-progress-thumb){display:none!important}
body.tide #player-bar #mini-like-btn{display:grid!important;place-items:center;width:39px;height:40px}
body.tide #player-bar #mini-like-btn svg{width:24px;height:24px}
body.tide:has(#player-bar.show) #tide-nav{border-top-left-radius:14px;border-top-right-radius:14px}
body.tide #player-bar .player-progress-container,body.tide #player-bar .player-progress-container *{pointer-events:none!important}
body.tide .td-slide-window{flex:1;min-width:0;overflow:hidden;position:relative}
body.tide .td-slide-row{display:flex;align-items:center;gap:11px}
body.tide #player-bar .player-progress-container{position:absolute;bottom:0;left:13px;right:13px;height:7px;min-height:0;align-items:end}
body.tide #player-bar .player-progress-bar{height:2px;min-height:0;padding:0}
body.tide #player-bar .player-progress-fill{height:2px;background:#95e3ff}
body.tide .td-peek{display:flex;box-sizing:border-box;overflow:hidden;white-space:nowrap;position:absolute;inset-block:0;width:100%;align-items:center;gap:12px;padding:10px;font-weight:650}
.td-peek img{width:42px;height:42px;border-radius:12px}
body.tide .track-item.current-track{outline:0!important;border:none!important;box-shadow:0 0 0 1px #85d8ff52!important;background:#68caff14!important}
body.tide .track-list .track-item{--td-track-inline-pad:7px;padding-inline:var(--td-track-inline-pad);margin-inline:0;box-sizing:border-box}
/* Keep the visible track body, including its in-row gutters, in one hit target.
   The negative margins transfer padding to the control, not the artwork.
   Extra controls and the list's inter-row gap remain independent. */
body.tide .track-item{--td-track-block-pad:7px;padding-block:var(--td-track-block-pad)}
body.tide .track-item:not(.artist-track-unavailable)>.track-main{
 align-self:stretch;height:auto;touch-action:manipulation;
 margin-block:calc(-1 * var(--td-track-block-pad));padding-block:var(--td-track-block-pad);
 margin-inline-start:calc(-1 * var(--td-track-inline-pad, 0px));padding-inline-start:var(--td-track-inline-pad, 0px)
}
body.tide .track-item:has(>.external-playback-status:not(:empty))>.track-main{
 margin-block-end:0;padding-block-end:0
}
body.tide .track-item:is(:active,.pressed),
body.tide .track-item>.track-main:is(:active,.pressed),
body.tide .track-item>.track-actions>button:is(:active,.pressed){scale:1;transform:none!important}
body.tide .track-item>.track-main:active{opacity:.82}
body.tide .track-item>.track-main:focus-visible{outline:2px solid var(--ice);outline-offset:-2px}
body.tide .track-item>.track-actions>button{touch-action:manipulation}
body.tide .track-item>.track-actions>button:active{scale:1}
body.tide #full-player{background:radial-gradient(ellipse at 70% 8%,#25456855,transparent 70%),#051122!important}
body.tide #fp-bg{opacity:.42;filter:blur(58px) saturate(130%);mask-image:linear-gradient(black 25%,#0004)}
body.tide #full-player .fp-controls{background:none;box-shadow:none;backdrop-filter:none;padding:0 5px}
body.tide #full-player .td-text-key{flex:none;width:44px;height:44px;padding:0;place-items:center;color:#fff;cursor:pointer}
body.tide #full-player .td-text-key:disabled{opacity:.28;cursor:default}
body.tide #full-player .td-text-key svg{width:23px;height:23px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
body.tide #full-player .td-text-key[aria-pressed=true]{color:#102339;background:#daf4ff;border-radius:50%}
body.tide #full-player .fp-controls:has(.td-text-key){gap:clamp(0px,.5vw,7px)}
@media(min-width:769px) and (hover:hover) and (pointer:fine){
 body.tide #full-player .fp-controls{grid-template-columns:repeat(3,minmax(0,1fr)) auto repeat(4,minmax(0,1fr))}
 body.tide #full-player .td-text-key.fp-eq-desktop{display:grid}
 body.tide #full-player .fp-controls .td-text-key[aria-pressed=true] svg{color:#102339;stroke:#102339}
}
body.tide #full-player .fp-header:has(.td-text-key) .fp-header-title{flex:1;text-align:center}
body.tide #full-player .fp-cover-container.td-reading{touch-action:pan-y}
body.tide #full-player #fp-cover{transition:opacity .32s ease,scale .38s var(--tween)}
body.tide #full-player .td-reading #fp-cover{opacity:0;scale:.94}
body.tide .td-lyrics{
 position:absolute;inset:0 -4%;overflow-y:auto;overscroll-behavior:contain;touch-action:pan-y;
 opacity:0;transform:translateY(9px);pointer-events:none;transition:opacity .32s ease,transform .38s var(--tween);
 scrollbar-width:none;mask-image:linear-gradient(transparent,#000 13%,#000 87%,transparent);
 -webkit-mask-image:linear-gradient(transparent,#000 13%,#000 87%,transparent)}
body.tide .td-lyrics::-webkit-scrollbar{display:none}
body.tide .td-reading .td-lyrics{opacity:1;transform:none;pointer-events:auto}
body.tide .td-lyrics :is(button,p){display:block;width:100%;margin:0;box-sizing:border-box;padding:7px 5%;border:none;background:none;text-align:center;
 font:700 clamp(19px,5vw,27px)/1.23 system-ui;color:#fff;white-space:pre-wrap;overflow-wrap:anywhere;letter-spacing:-.025em}
body.tide .td-lyrics button{opacity:.48;transition:opacity .32s ease,transform .32s ease;transform-origin:center;cursor:pointer;touch-action:manipulation}
body.tide .td-lyrics button.current{opacity:1;transform:scale(1.035)}
body.tide .td-lyrics .td-status{display:grid;place-items:center;height:100%;text-align:center;font-size:17px;font-weight:550}
body.tide .td-lyrics.timed::before,body.tide .td-lyrics.timed::after{content:'';display:block;height:50%}
body.tide .td-lyrics:not(.timed) p{padding-block:15%}
@media (prefers-reduced-motion:reduce){body.tide #full-player :is(#fp-cover,.td-lyrics,.td-lyrics button){transition:none}}
body.tide .fp-cover-container{overflow:visible;box-shadow:none}
body.tide .fp-cover-container img{pointer-events:none;box-shadow:0 10px 30px #0005;border-radius:26px}
body.tide .td-neighbor{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
body.tide #fp-cover{border-radius:26px;transition:scale .38s var(--tween);scale:.94}
body.tide.td-playing #fp-cover{scale:1}
body.tide #fp-more{font-size:0}
body.tide #fp-more:after{content:'•••';font-size:17px;letter-spacing:1px}
body.tide .td-artist-trends-off{display:none!important}
body.tide .td-trend{display:flex;width:100%;padding:16px 18px;font-size:16px;font-weight:650;justify-content:space-between;border-radius:18px;background:var(--pane);border:1px solid var(--shine);margin-top:20px}
.td-trend[aria-expanded=true] span{transform:rotate(180deg)}
body.tide #yandex-trends-heading{display:none}
body.tide #trending-container:has([aria-expanded=true]#trending-more) #trending-artists-container{display:grid;grid-template-columns:repeat(auto-fill,minmax(88px,1fr));gap:16px 10px}
body.tide #trending-container:has(#trending-more[aria-expanded=true]) .new-artist-card{width:100%}
body.tide #tide-suggestions>button{padding-inline:4px;line-height:1.35;height:auto;min-height:41px;text-align:left}
body.tide .td-entities .td.rail{gap:14px}
body.tide .td-entities .td.rail button,body.tide .td-covers button.search-catalog-result{display:flex;flex-direction:column;align-items:stretch;gap:0;min-height:0;min-width:0;background:none;box-shadow:none;border:0;padding:0;text-align:center;border-radius:0}
body.tide .td.rail .search-catalog-result img{height:auto;aspect-ratio:1;width:100%;border-radius:50%}
body.tide .td.rail .search-catalog-result :is(span,strong,small){overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:block;font-size:13px}
body.tide .td.rail .search-catalog-result small{display:none}
body.tide .td.rail.td-covers button.search-catalog-result{width:clamp(136px,38vw,180px);text-align:left}
body.tide .td.rail.td-covers .search-catalog-result img{border-radius:16px}
body.tide .td.rail.td-covers .search-catalog-result small{display:block;color:var(--sub);font-size:12px}
body.tide #search-results:not(.td-full) .td-hits-list>:nth-child(n+6),body.tide #search-results.td-full :is(.td-hits,.td-entities),body.tide #search-results:not(:has(.track-item)) .td-hits,body.tide #search-results:not(.td-full)~#search-more:not(.td-retry),body.tide #search-results:not(:has(.track-item:nth-child(6))):has(+ #search-status) .td-hits button:not(.td-more){display:none}
body.tide #tab-search.td-focus>:is(.new-search-header,.new-search-bar,#tide-suggestions),body.tide #artist-profile-container:is(.td-all,.td-albums)>:not(#artist-tracks-panel,#artist-albums-panel),body.tide #artist-profile-container.td-all #artist-albums-panel,body.tide #artist-profile-container.td-albums #artist-tracks-panel,body.tide .td-all .td-pop,body.tide #artist-profile-container:not(.td-albums) #artist-albums-panel .artist-album-card:nth-child(n+7),body.tide #artist-profile-container:not(.td-albums) #artist-albums-panel>button{display:none!important}
body.tide #artist-profile-container.td-albums #artist-albums-panel{display:grid!important;grid-template-columns:repeat(auto-fill,minmax(138px,1fr));gap:16px 12px}
body.tide #artist-profile-container.td-albums .artist-album-card{width:100%}
body.tide #artist-profile-container .artist-header{padding-top:calc(65px + var(--content-top));margin-top:calc(-1 * var(--content-top));min-height:calc(clamp(300px,85vw,480px) + var(--content-top))}
body.tide #artist-profile-img{object-position:center 13%}
body.tide #artist-cover-button{top:calc(17px + var(--content-top))}
body.tide .td-subbar:not([hidden]),body.tide .td-stick{display:flex;align-items:center;gap:8px;position:sticky;top:var(--content-top);z-index:6;border-radius:26px;margin:0 0 12px;padding:4px}
body.tide .td-stick strong,.td-subbar strong{flex:1;min-width:0;text-align:left;text-overflow:ellipsis;overflow:hidden;white-space:nowrap;font-size:16px}
body.tide .td-stick strong{opacity:clamp(0,calc((var(--fold,0) - .56)*3),1)}
body.tide .td-stick{transition:background .22s,box-shadow .22s}
body.tide .td-stick.compact,body.tide .td-subbar:not([hidden]),body.tide .td-filter .td-stick{background:var(--frost);box-shadow:var(--rim);backdrop-filter:blur(22px);-webkit-backdrop-filter:blur(22px)}
body.tide .td-stick .round{height:40px;width:40px;min-width:40px}
body.tide .td-stick.compact .round{background:none;border:0}
body.tide #artist-album-screen:has(.td-stick)>.artist-album-back,body.tide #playlists-list:has(.td-stick) .playlist-back{display:none!important}
body.tide .td-art{text-align:center;isolation:isolate;position:relative;margin:0 auto 24px}
body.tide .td-art>img{width:min(61vw,285px);aspect-ratio:1;object-fit:cover;border-radius:23px;box-shadow:0 12px 45px #01081177}
body.tide .td-art .artist-album-heading{font-size:clamp(24px,6.6vw,36px);letter-spacing:-.04em;margin:15px 0 4px;overflow-wrap:anywhere}
body.tide .td-art>button{font-weight:550;font-size:15px;color:var(--sub)}
body.tide .td-art:before{content:'';position:absolute;inset:-10% 0 0;z-index:-1;background:var(--art,linear-gradient(150deg,#d34586,#483659)) center/cover;filter:blur(48px);opacity:.37;mask-image:linear-gradient(black,transparent)}
body.tide .td-buttons{display:flex;justify-content:center;gap:13px;margin:19px auto 0}
body.tide .td-buttons .round{height:50px;min-width:50px}
body.tide .td-buttons .td-primary-listen{padding:0 18px;background:#d6f1ff;color:#07172c;font-size:16px;font-weight:650}
body.tide #tab-search:not(.td-focus):not(:has(#artist-profile-container[style*="block"],#artist-album-screen:not([hidden]))) .new-search-header{
 display:block;margin:0 0 7px
}
body.tide #tab-search:not(.td-focus):not(:has(#artist-profile-container[style*="block"],#artist-album-screen:not([hidden]))) .new-search-header h1{
 margin:0;padding:0;text-align:left
}
body.tide #tab-search:not(.td-focus):not(:has(#artist-profile-container[style*="block"],#artist-album-screen:not([hidden]))) .new-search-bar{
 position:sticky;top:var(--content-top);z-index:5;background:transparent;padding:4px 0;margin-top:0
}
body.tide #tab-search .new-search-input-wrap{border-radius:16px;overflow:hidden;background-clip:padding-box}
body.tide #tab-search .new-search-input-wrap input{appearance:none;-webkit-appearance:none;background:transparent;border:none;box-shadow:none;outline:none
}
body.tide[data-theme="light"]{background:#fff;--bg-color:#fff;--text-main:#102844;--text-muted:#425d76;--frost:#f6fafef5}
body.tide[data-theme="light"] #playlists-list :is(.new-playlist-card-title,.track-title),
body.tide[data-theme="light"] .td :is(.td-stick strong,.td-subbar strong),
body.tide[data-theme="light"] #tide-dialog input{color:#102844}
body.tide[data-theme="light"] .td-stable-list .td-stick.compact{background:#f4f8fc}
body.tide[data-theme="light"] .td-stable-list:before{opacity:.21}
body.tide[data-theme="light"] .td-stick.compact .round{color:#174a71}
body.tide .td-art{text-align:left}
body.tide .td-art>img{display:block;margin:auto}
body.tide .td-buttons{justify-content:flex-start}
body.tide .td-pl-tools{justify-content:flex-start}
body.tide .td-pl-tools .big{min-width:110px;width:auto;gap:6px;padding:0 14px}
body.tide .td-pl-tools .big svg{flex:none}
body.tide .td-controls-compact{display:none;align-items:center;gap:1px}
body.tide .td-stick.compact .td-controls-compact{display:flex}
/* Keep actionable targets spatially fixed while the hero fades or folds. */
body.tide .td-art,body.tide #playlists-list>div:has(.td-stick)>.td-pl-tools{transform:none!important}
body.tide .td-stick.compact+.td-art .td-buttons,
body.tide #playlists-list>div:has(.td-stick.compact) .td-pl-tools{visibility:hidden}
body.tide #playlist-controls{width:100%;margin-block:10px 20px}
body.tide .td-library-search{margin:11px 0 2px}
body.tide #tab-playlists:has(#playlist-controls[hidden]) :is(.td-library-search,.td-list-empty){display:none}
body.tide #library-playlist-search{min-height:44px;width:100%;border:1px solid var(--shine);border-radius:17px;padding:8px 13px;background:var(--raised);color:var(--ink)}
body.tide #library-playlist-search::placeholder{color:var(--sub)}
body.tide #playlists-list>.new-playlist-card.td-list-filtered{display:none!important}
body.tide .td-list-empty{color:var(--sub);padding:10px 0}
body.tide #library-import-label,body.tide #library-import-errors{margin:8px 0 3px;color:var(--sub)}
body.tide #library-import-errors:not([hidden]){color:var(--ink)}
body.tide :is(#library-import-progress,.playlist-import-live-progress):not([hidden]){display:block;width:100%;accent-color:var(--ice)}
body.tide.td-unified-back :is(.btn-back,.playlist-back,.td-subbar>button,.td-stick>.td-inline-back){display:none!important}
body.tide.td-native-back #full-player .fp-close{display:none!important}
body.tide #td-web-back:not([hidden]){
 display:grid;place-items:center;position:fixed;top:var(--content-top);left:max(5px,env(safe-area-inset-left));
 z-index:12;min-width:44px;width:44px;height:44px;background:var(--raised);border:1px solid var(--shine);color:var(--ink)
}
body.tide.td-web-back :is(.td-stick,.td-subbar,.artist-header){padding-inline-start:54px}
body.tide.td-web-back #artist-profile-container .artist-header{padding-inline-start:max(54px,8%)}
body.tide.td-web-back #tab-search:not(.td-focus) .new-search-header{padding-inline-start:50px}
body.tide .td-buttons [aria-pressed=true] svg{fill:#ff739a;color:#ff739a}
body.tide #playlists-list>div:has(.td-stick){position:relative;isolation:isolate}
/* Keep the Likes tint independent of list height. A filtered layer sized to the
   entire list can become much taller than the viewport and lose tiles on mobile. */
body.tide #playlists-list>div.td-stable-list:before{
 content:'';position:absolute;left:50%;width:100vw;transform:translateX(-50%);z-index:-1;pointer-events:none;
 top:calc(-1 * var(--content-top) - 100px);height:calc(min(530px,85vh) + var(--content-top) + 100px);
 background:radial-gradient(ellipse 82% 55% at 43% 43%,#c9498070,transparent 100%),
 linear-gradient(180deg,#49334f85 0%,#49334f52 44%,transparent 100%);
}
body.tide:not(.less) #tab-playlists.active:has(.td-stable-list),
body.tide:not(.less) .td-stable-list #pl-tracks{animation:none}
body.tide .td-stable-list .td-stick.compact{
 background:linear-gradient(125deg,#20364a,#17283c);
 -webkit-backdrop-filter:none;backdrop-filter:none
}
body.tide .td-stable-list #pl-tracks .track-cover{
 width:46px;height:46px;aspect-ratio:1;object-fit:cover;
}
body.tide .td-stable-list :is(.track-main,.track-actions button){scroll-margin-block:85px 175px}
body.tide .td-stable-list :is(.track-main,.track-actions button):focus-visible{
 outline:2px solid var(--ice);outline-offset:3px;
}
body.tide .td-heart{display:grid;place-items:center;height:clamp(172px,54vw,266px);filter:drop-shadow(0 13px 34px #ff5a9060)}
/* Reserve space for the first song and dock even before playback starts,
   so showing the mini player cannot move a row under an active touch. */
body.tide .td-heart{max-height:max(72px,calc(100dvh - var(--content-top) - var(--bottom-inset) - 508px));grid-template-rows:minmax(0,1fr)}
body.tide .td-heart svg{height:95%;width:100%;fill:url(#td-heart-paint);stroke:none;transform:rotate(-9deg)}
body.tide #playlists-list:has(.td-stick)>div>h2{font-size:27px;letter-spacing:-.04em}
body.tide #playlists-list .td-stick input[type=search]{flex:1;min-width:0;width:0;margin:0;font-size:16px;order:0}
body.tide #playlists-list .td-stick input[hidden],body.tide #playlists-list.td-filter .td-stick :is(strong,.td-controls-compact){display:none!important}
body.tide #playlists-list .td-stick,body.tide #playlists-list .td-stick.compact,body.tide #playlists-list.td-filter .td-stick{
 isolation:isolate;border-radius:0;box-shadow:none;background:none;backdrop-filter:none;-webkit-backdrop-filter:none;transition:none}
body.tide #playlists-list .td-stick::before{
 content:"";position:absolute;z-index:-1;left:50%;width:100vw;transform:translateX(-50%);top:calc(-1 * var(--content-top) - 6px);bottom:-3px;
 background:#17283c;opacity:var(--veil,0);pointer-events:auto}
body.tide #playlists-list:not(.td-filter) .td-stick::after{
 content:"";position:absolute;z-index:-1;pointer-events:none;left:50%;width:100vw;transform:translateX(-50%);
 top:calc(100% + 3px);height:clamp(0px,calc(280px - var(--fold,0) * 340px),150px);
 background:linear-gradient(to bottom,#17283c,#17283cbb 30%,#17283c00);opacity:var(--veil,0)}
body.tide[data-theme="light"] #playlists-list:not(.td-filter) .td-stick::after{background:linear-gradient(#f4f8fc,#f4f8fc00)}
body.tide #playlists-list.td-filter .td-stick::before{opacity:1}
body.tide[data-theme="light"] #playlists-list .td-stick::before{background:#f4f8fc}
body.tide #playlists-list .td-heart{transform:none;opacity:var(--heart-alpha,1)}
body.tide #playlists-list .td-stick .td-controls-compact{
 display:flex;overflow:hidden;max-width:0;opacity:0;pointer-events:none;visibility:hidden;
 transition:max-width .2s ease,opacity .18s ease,visibility 0s .2s}
body.tide #playlists-list .td-stick.compact .td-controls-compact{
 max-width:110px;visibility:visible;pointer-events:auto;opacity:1;transition-delay:0s}
body.tide #playlists-list .td-controls-compact .round{flex-shrink:0}
@media(prefers-reduced-motion:reduce){body.tide #playlists-list .td-stick .td-controls-compact{transition:none}}
body.tide .td-back-progress{position:fixed;left:0;z-index:1100;pointer-events:none;background:var(--raised);color:var(--ice);border-radius:50%;width:44px;height:44px;display:grid;place-items:center;box-shadow:var(--rim)}
body.tide .td-back-progress svg{width:24px;height:24px}
body.tide :is(.td-art,.td-heart),body.tide #playlists-list>div:has(.td-stick)>:is(h2,.td-pl-tools,div:has([data-owned-playlist-title])){opacity:calc(1 - var(--fold,0));transform:scale(calc(1 - var(--fold,0)*.12));transform-origin:center top}
body.tide .td-releases h2{font-size:clamp(17px,5vw,22px)}
body.tide .td-releases button{white-space:nowrap}
@media(max-width:365px){body.tide .td-releases button{font-size:11px}body.tide .new-levels-btn{min-width:88px;padding-inline:9px!important}}

/* Liquid Glass is limited to the floating navigation and sliding selection. */
body.tide:not(.solid) :is(#tide-nav,#tide-lens) > .td-optical{
 position:absolute;inset:0;overflow:hidden;border-radius:inherit;pointer-events:none;z-index:0;contain:strict;
}
body.tide:not(.solid) :is(#tide-nav,#tide-lens).td-optical-ready{
 background:#10264066!important;-webkit-backdrop-filter:none!important;backdrop-filter:none!important;
}
body.tide :is(#tide-nav,#tide-lens) > .td-optical::after{
 content:'';position:absolute;inset:0;pointer-events:none;border-radius:inherit;
 background:linear-gradient(155deg,#b8deff20,#10284455 40%,#03132972);
 box-shadow:inset 0 1px 2px #e7f7ff35,inset 0 -2px 6px #05152a55;
}
body.tide #tide-nav.td-optical-ready #tide-lens{z-index:1}
body.tide #tide-lens.td-optical-ready > .td-optical::after{background:linear-gradient(145deg,#d9f4ff29,#bde8ff10 40%,#07234236)}
body.tide #tide-nav.td-optical-ready button{z-index:2;position:relative;text-shadow:0 1px 5px #061124b0}
body.tide[data-theme=light] :is(#tide-nav,#tide-lens) > .td-optical::after{background:linear-gradient(145deg,#173e67a8,#071a33c4)}
body.tide.solid .td-optical{display:none}
/* A bounded CSS lens replaces live list clones on the constrained path. */
body.tide.td-optical-lite:not(.solid) #tide-nav{
 background:linear-gradient(160deg,#253b55f5,#142338f5);
 -webkit-backdrop-filter:none;backdrop-filter:none;
}
body.tide.td-optical-lite:not(.solid) #tide-lens{
 background:linear-gradient(130deg,#b4e8ff48,#68bbff24 55%,#90ceff38);
}
body.tide.td-optical-lite:not(.solid) #tide-nav.drag #tide-lens{
 background:radial-gradient(ellipse at var(--x,30%) 0,#e6ffff55,transparent 66%),#81caff2b;
}
body.tide.td-optical-lite:not(.solid):has(.td-stable-list) #player-bar{
 background:linear-gradient(145deg,#293d56,#16253a);
 -webkit-backdrop-filter:none;backdrop-filter:none;
}

`;
  function put(parent,html,where='beforeend'){
    parent.insertAdjacentHTML(where,html);
    const el=where==='beforebegin'?parent.previousElementSibling:where==='afterend'?parent.nextElementSibling:where==='afterbegin'?parent.firstElementChild:parent.lastElementChild;
    nodes.push(el);return el;
  }
  function motion(el,key,d=330){
    if(!reduced.matches&&!body.classList.contains('less'))el.animate(key,{duration:d,easing:'cubic-bezier(.18,.8,.24,1)'});
  }
  const main=put(body,'<section id="tab-home" class="tab-content"></section>');
  const nav=put(body,'<nav id="tide-nav" class="td" aria-label="Навигация"><span id="tide-lens"></span></nav>');
  const lens=$('#tide-lens'),modal=put(body,'<dialog class="td" id="tide-dialog"></dialog>');
  put($('.bottom-nav'),'<span hidden id="nav-home"></span>');
  const supportMarkup="<button id=support aria-label=\"Поддержать проект\"><svg viewBox=\"0 0 24 24\"><path fill=\"currentColor\" d=\"M12 1 15.4 8 23 9.1 17.4 14.5 18.8 22 12 18.4 5.2 22 6.6 14.5 1 9.1 8.6 8Z\"/></svg><span>Поддержать проект</span></button>";
  const waves=Array.from({length:39},(_,i)=>'<path d="M0 '+(122+i*3)+' C170 '+(380-i*4)+' 302 '+(-135+i*6)+' 500 '+(105+i*3)+'" stroke="#8eefff" stroke-width=".9" fill="none"/>').join('');
  main.innerHTML='<div class="td"><header><div class="flex logo">'+icon('wave')+'FreeDom Music</div>'+supportMarkup+
    '<button class="round" id="tide-user" aria-label="Профиль">'+icon('user')+'</button></header>'+
    '<div class="hero"><img alt="" hidden><svg viewBox="0 0 500 240" preserveAspectRatio="none">'+waves+'</svg><div class="tag">FREEDOM · MIX</div><h1>Моя<br>волна</h1><div class="tools">'+
    '<button class="big" id="tide-wave" aria-label="Моя волна">'+icon('play')+'</button><button class="pill" id="tide-tune">'+icon('settings')+'Настроить</button></div></div></div>'+
    '<div class="td-columns"><section><div class="td line"><h2>Недавно слушали</h2><button id="recent-more" hidden>Все ›</button></div><p id="recent-status" class="artist-message" data-fm-loading>Загрузка…</p><div id="recent-list" class="track-list"></div></section>'+
    '<section><div class="td line"><h2>Исполнители</h2><button onclick="switchTab(\'search\',null,true)">Все ›</button></div><div class="td rail" id="home-artists"></div>'+
    '<div class="td line"><h2>Мои плейлисты</h2><button onclick="switchTab(\'playlists\',null,true)">Все ›</button></div><div id="home-playlists" class="td rail" data-fm-loading></div></section></div>';
  put($('#tab-profile .header-title'),'<div class="td links"><button id="to-market">Маркет</button><button id="to-admin">Админка</button><button id="to-stars">Поддержать проект</button></div>','afterend');
  $('#to-market').onclick=()=>switchTab('market');
  $('#to-admin').onclick=()=>switchTab('admin');
  $('#to-stars').onclick=support;
  put($('.app-design-picker'),'<div class="td links"><button id="motion-mode"></button><button id="glass-mode"></button></div>');
  const modeKey=tideKey()+':appearance';
  function modes(){
    $('#motion-mode').textContent=body.classList.contains('less')?'Меньше движения':'Плавные анимации';
    $('#glass-mode').textContent=body.classList.contains('solid')?'Плотные панели':'Стекло';
    try{localStorage.setItem(modeKey,JSON.stringify(['less','solid'].filter(x=>body.classList.contains(x))))}catch{}
  }
  try{const values=JSON.parse(localStorage.getItem(modeKey)||'[]');for(const k of ['less','solid'])body.classList.toggle(k,values.includes(k))}catch{}
  modes();
  $('#motion-mode').onclick=()=>{body.classList.toggle('less');modes()};
  $('#glass-mode').onclick=()=>{body.classList.toggle('solid');modes()};
  const popular=put($('#artist-tracks-panel'),'<section id="tide-popular" hidden><div class="td line"><h2>Популярное</h2></div><div class="track-list"></div><div class="td line"><h2>Все треки</h2></div></section>','afterbegin');
  async function loadPopular(view){
    popular.hidden=true;
    const list=popular.querySelector('.track-list');
    list.replaceChildren();
    await view.initialLocalRequest;
    if(signal.aborted||view!==currentArtistView||!externalSearchEnabled||!view.artistId)return;
    try{
      const data=await checkedApi(artistCatalogEndpoint(view,'popular',0),{signal});
      if(signal.aborted||view!==currentArtistView||!data.items?.length)return;
      const tracks=new Map(data.items.slice(0,5).map(t=>[catalogTrackKey(t),t]));
      renderCatalogTracks(list,unique(tracks.values()),(arr,i)=>playArtistQueue(arr,i),true,true);
      popular.hidden=false;
    }catch{/* The full catalog stays available even if popular tracks are unavailable. */}
  }
  const artistPlay=put($('.artist-header'),'<button id="tide-artist-play" class="td round" aria-label="Слушать">'+icon('play')+'</button>');
  artistPlay.onclick=()=>{
    const first=popular.querySelector('.track-item')||[...$('#artist-tracks-list').children].find(r=>r.playbackTrack);
    if(first)first.querySelector('.track-main').click();
    else showToast('Дождитесь загрузки треков');
  };
  const cover=$('.fp-cover-container'),audio=()=>$('#audio-element');
  const queueEntry=put($('#sheet-release-btn'),'<button type="button" class="action-btn-modal" id="td-order">Очередь и таймер</button>','afterend');
  queueEntry.onclick=()=>{closeTrackSheet();order()};
  let wake=0,rate=1;
  function sheet(title){
    modal.innerHTML='<button class="round" aria-label="Закрыть">'+icon('close')+'</button><h2></h2>';
    modal.querySelector('button').onclick=()=>modal.close();
    modal.querySelector('h2').textContent=title;
    if(!modal.open)modal.showModal();
    modal.scrollTop=0;motion(modal,[{transform:'translateY(45px)',opacity:.5},{transform:'none',opacity:1}]);
  }
  modal.onclick=e=>{if(e.target===modal&&e.clientY<modal.getBoundingClientRect().top)modal.close()};
  function action(label,fn,k='play'){
    const b=document.createElement('button');b.className='td-action';b.innerHTML=icon(k);
    b.append(document.createTextNode(label));b.onclick=fn;modal.append(b);
  }
  function order(){
    sheet('Очередь');
    action('Таймер сна'+(wake?' · включён':''),sleep,'time');
    if(!soundCloudPlayback)action('Скорость · '+rate+'×',speed,'settings');
    const original=audioQueue;
    original.forEach((t,i)=>action(t.title+' — '+t.artist,()=>{
      modal.close();
      if(original!==audioQueue||audioQueue[i]!==t)return showToast('Очередь обновилась');
      if(i===currentAudioIndex)return togglePlay();
      currentAudioIndex=i;playCurrentTrack();
    },i===currentAudioIndex?'wave':'play'));
  }
  function speed(){
    sheet('Скорость');
    for(const n of [.75,1,1.25,1.5,2])action(n+'×',()=>{audio().playbackRate=n;rate=n;modal.close()},n===rate?'wave':'play');
  }
  function sleep(){
    sheet('Таймер сна');
    for(const n of [15,30,45,60,0])action(n?n+' мин':'Отключить',()=>{
      clearTimeout(wake);wake=n?setTimeout(()=>{wake=0;if(isPlaying)togglePlay()},n*60000):0;
      modal.close();showToast(n?'Таймер установлен':'Таймер выключен');
    },'time');
  }
  let busy=false;
  async function support(){
    if(busy)return;
    sheet('Поддержать проект');
    modal.insertAdjacentHTML('beforeend','<div id="gift"><p>Разовая поддержка FreeDom Music без подписки и бонусов. Укажите сумму в Telegram Stars от 1 ⭐.</p><input aria-label="Сумма в звёздах" inputmode="numeric" value="50"><div class="flex">'+[1,50,100,500].map(n=>'<button class="pill" data-amount="'+n+'">'+n+' ★</button>').join('')+'</div><button class="pill gold"></button><p role="status" id="notice"></p></div>');
    const input=$('#gift input'),pay=$('#gift .gold'),notice=$('#notice');
    function update(){
      let n=Number(input.value);
      pay.disabled=busy||!/^\d+$/.test(input.value)||n<1||n>2147483647;
      pay.textContent=busy?'Ожидаем Telegram…':pay.disabled?'Проверьте сумму':'Перейти к оплате · '+n+' ⭐';
    }
    input.oninput=update;update();
    modal.querySelectorAll('[data-amount]').forEach(b=>b.onclick=()=>{input.value=b.dataset.amount;update()});
    pay.onclick=async()=>{
      if(pay.disabled||busy)return;
      const stars=Number(input.value);busy=true;update();input.disabled=true;
      try{
        if(!tg.openInvoice)throw Error('Обновите Telegram для оплаты.');
        const {link}=await checkedApi('/api/admin/tide/support',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({stars})});
        if(signal.aborted||!modal.open||!pay.isConnected)return;
        const status=await new Promise(done=>tg.openInvoice(link,done));
        notice.textContent=({paid:'Спасибо за поддержку!',cancelled:'Оплата отменена.',pending:'Ожидаем подтверждения Telegram.'})[status]||'Оплата не прошла.';
      }catch(e){notice.textContent=e.message}
      finally{busy=false;input.disabled=false;update()}
    };
  }
  $('#support').onclick=support;
  $('#tide-user').onclick=()=>switchTab('profile');
  $('#tide-wave').onclick=()=>startWave();
  syncWaveHome();
  $('#tide-tune').onclick=()=>{
    sheet('Моя волна');
    modal.insertAdjacentHTML('beforeend','<p>Рекомендации учитывают ваши лайки и прослушивания.</p>');
    action(({playing:'Пауза Волны',waiting:'Отменить запуск Волны'})[$('#tide-wave').dataset.waveState] || 'Слушать мою волну',()=>{modal.close();startWave()},'wave');
    action('Любимые треки',()=>{modal.close();switchTab('playlists');viewLikedTracks()},'heart');
    action('Эквалайзер',()=>{modal.close();openEqualizer($('#tide-tune'))},'settings');
    action('Настройки приложения',()=>{modal.close();openSettings()},'settings');
  };
  let tab=0;
nav.insertAdjacentHTML('beforeend',['Главная','Поиск','Библиотека'].map((n,i)=>'<button>'+icon(['home','find','lib'][i])+n+'</button>').join(''));
const tabs=[...nav.querySelectorAll('button')],clamp=(n,a,b)=>Math.max(a,Math.min(b,n)),width=()=>(nav.getBoundingClientRect().width-10)/3;
let drag=null,pos=0,frame=0;
function paint(x){const w=width();pos=x;lens.style.transform='translate3d('+x+'px,0,0)';scheduleOptical();tabs.forEach((b,i)=>{let near=Math.max(0,1-Math.abs(x/w-i));b.style.transform='scale('+(1+.035*near)+')';b.style.color='rgba(237,249,255,'+(.65+.35*near)+')'})}
function settle(){cancelAnimationFrame(frame);let x=pos,goal=tab*width(),start=performance.now();if(Math.abs(x-goal)<.1)x=goal;tabs.forEach((b,i)=>b.setAttribute('aria-selected',tab===i));function tick(now){let t=Math.max(0,performance.now()-start)/1000;goal=tab*width();if((reduced.matches||document.body.classList.contains("less"))||t>.42)return paint(goal);paint(goal+(x-goal)*(1+19*t)*Math.exp(-22*t));frame=requestAnimationFrame(tick)}tick(start)}
nav.onpointerdown=e=>{if(drag||e.button!==0)return;cancelAnimationFrame(frame);nav.setPointerCapture(e.pointerId);let x=e.clientX-nav.getBoundingClientRect().left-5,w=width(),inside=x>=pos&&x<=pos+w;drag={id:e.pointerId,x:e.clientX,offset:inside?x-pos:w/2,moved:false};nav.classList.add('drag');drag.tap=clamp(Math.floor(x/w),0,2)};
function follow(e){let w=width(),x=e.clientX-nav.getBoundingClientRect().left-5;paint(clamp(x-drag.offset,0,2*w));lens.style.setProperty('--x',clamp((x-pos)/w*100,0,100)+'%')}
nav.onpointermove=e=>{if(drag?.id!==e.pointerId)return;if(Math.abs(e.clientX-drag.x)>3)drag.moved=true;if(drag.moved)follow(e)};
function finish(e,cancel){if(drag?.id!==e.pointerId)return;let moved=drag.moved;if(moved&&!cancel)follow(e);let i=moved?Math.round(pos/width()):drag.tap;drag=null;nav.classList.remove('drag');if(cancel||moved&&i===tab)settle();else select(i)}
nav.onpointerup=e=>finish(e,false);nav.onpointercancel=e=>finish(e,true);
nav.onlostpointercapture=e=>{if(e.target===nav)finish(e,true)};
tabs.forEach((b,i)=>b.onclick=e=>{if(e.detail===0)select(i)});on(window,'resize',()=>{if(!drag)settle()});

  const tabsByName=['home','search','playlists'];
  function select(i){
    const target=tabsByName[i];
    if(target===activeTab&&target==='home'){scrollTo({top:0,behavior:'smooth'});settle();return}
    switchTab(target,null,target===activeTab);
  }
  const observer=new ResizeObserver(()=>{if(!drag){cancelAnimationFrame(frame);paint(tab*width())}});
  observer.observe(nav);
  let history=[],all=false,local=[],lastLoad=0,lastListenRequest;
  let historyRequest, historyLoaded=false, historyView;
  const historyWrites=new Set();
  const recentStatus=$('#recent-status');
  const key=t=>identity(t);
  function recent(){
    if(recentGesture!==null){recentDeferred=true;return}
    const visible=new Map();
    for(const t of unique([...local,...history]).values())if(!visible.has(key(t))&&(all||visible.size<5))visible.set(key(t),t);
    $('#recent-more').hidden=unique([...local,...history]).size<=5;
    $('#recent-more').textContent=all?'Свернуть':'Все ›';
    recentStatus.hidden=!!visible.size;
    if(visible.size||historyLoaded)recentStatus.textContent='Здесь появятся прослушанные треки';
    renderCatalogTracks($('#recent-list'),visible,(arr,i)=>playArtistQueue(arr,i),true,true);
    historyView?.render();
  }
  $('#recent-more').onclick=()=>{all=!all;recent()};
  function artists(){
    const root=$('#home-artists');
    root.replaceChildren();
    for(const a of (window.trendingArtists||[]).slice(0,14)){
      const b=document.createElement('button'),img=new Image();
      setCatalogArtwork(img,artistArt(a));
      b.append(img,document.createTextNode(a.artist));
      b.onclick=()=>viewArtist(a.artist,a);
      root.append(b);
    }
    const hero=$('.td .hero img'),a=window.trendingArtists?.find(t=>t.cover_url||t.has_custom_cover);
    if(a){hero.hidden=false;hero.onerror=()=>{hero.hidden=true};hero.src=artistCoverUrl(a)}
  }
  function loadRecent(){
    if(historyRequest)return historyRequest;
    historyRequest=checkedApi('/api/tide/recent',{signal}).then(data=>{
      if(signal.aborted)return false;
      history=Array.isArray(data.tracks)?data.tracks:[];historyLoaded=true;recent();
      return true;
    }).catch(()=>{
      if(!signal.aborted){
        if(!historyLoaded&&!local.length){
          const retry=document.createElement('button');retry.type='button';retry.className='ui-button';
          retry.textContent='Не удалось загрузить историю · Повторить';retry.onclick=loadRecent;
          recentStatus.replaceChildren(retry);
        }
        lastLoad=0;
      }
      return false;
    }).finally(()=>{historyRequest=null;if(!signal.aborted)$('#recent-status').removeAttribute('data-fm-loading')});
    return historyRequest;
  }
  const retryDelays=[500,1500];
  function writeHistory(event){
    if(signal.aborted||event.inFlight)return;
    const call=()=>checkedApi('/api/tide/listened',{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(event.payload),
      keepalive:true
    });
    event.inFlight=true;
    call().then(()=>historyWrites.delete(event)).catch(error=>{
      if([400,401,403,404,410,422].includes(error.status)||event.retry>=retryDelays.length||signal.aborted){
        historyWrites.delete(event);
        return;
      }
      event.timer=setTimeout(()=>{event.timer=0;writeHistory(event)},retryDelays[event.retry++]);
    }).finally(()=>{event.inFlight=false});
  }
  // Start writes as soon as position advances: waiting on a previous track's
  // request prevented keepalive from carrying later starts across close.
  on(document,'visibilitychange',()=>{
    if(!document.hidden){if(activeTab==='home'||(modal.open&&historyView?.list.isConnected))loadRecent();return}
    for(const event of historyWrites){
      if(event.timer){clearTimeout(event.timer);event.timer=0;writeHistory(event)}
    }
  });
  async function feed(){
    if(Date.now()-lastLoad<4000)return;
    lastLoad=Date.now();
    artists();
    loadRecent();
    try{
      const data=await checkedApi('/api/playlists',{signal});
      if(signal.aborted)return;
      const root=$('#home-playlists');root.replaceChildren();
      for(const pl of data.playlists.slice(0,12)){
        const b=document.createElement('button'),img=new Image();
        setCatalogArtwork(img,['/api/stream_playlist_cover/'+pl.id]);
        b.append(img,document.createTextNode(pl.title));
        b.onclick=()=>switchTab('playlists',pl.id);root.append(b);
      }
      if(!root.childElementCount)root.textContent='Создайте первый плейлист в библиотеке';
    }catch{if(!signal.aborted)$('#home-playlists').textContent='Не удалось загрузить плейлисты'}
    finally{if(!signal.aborted)$('#home-playlists').removeAttribute('data-fm-loading')}
  }
  const input=$('#search-input'),suggestions=put($('.new-search-bar'),'<div class="td links" id="tide-suggestions"></div>','afterend');
  let timer=0,queries=[];
  try{queries=JSON.parse(localStorage.getItem(tideKey()+':queries')||'[]').filter(x=>typeof x==='string').slice(0,5)}catch{}
  function hints(){
    suggestions.replaceChildren();
    const q=searchName(input.value);
    if(!q)return historyRows();
    const pool=[...readList(':visited'),...saved,...(window.trendingArtists||[])];
    const byName=new Map();
    for(const a of pool){
      const name=searchName(a?.artist);
      if(name.includes(q)&&(!byName.has(name)||(!byName.get(name).id&&a.id)))byName.set(name,a);
    }
    const matches=[...byName.entries()].sort(([a],[b])=>Number(b.startsWith(q))-Number(a.startsWith(q))).slice(0,4).map(([,a])=>a);
    for(const v of matches){
      const b=document.createElement('button');b.textContent=typeof v==='string'?v:v.artist;
      b.onclick=()=>{clearTimeout(timer);input.blur();input.value=v.artist;searchMusic()};
      suggestions.append(b);
    }
    const proposed=correct(input.value);
    if(proposed!==input.value.trim())suggest(proposed);
  }
  on(document,'playing',e=>{if(e.target===audio()&&rate!==1)audio().playbackRate=rate},true);
  on(input,'input',()=>{clearTimeout(timer);if(!input.value.trim())return resetSearch();
    ++searchRequest;searchRun?.abort();searchPager?.disconnect();hints();
    if(input.value.trim().length>=1)timer=setTimeout(()=>{if(activeTab==='search')searchMusic()},430)});
  on(input,'keydown',e=>{
    if(e.key==='Enter'&&!e.isComposing){
      e.preventDefault();e.stopPropagation();clearTimeout(timer);input.blur();searchMusic();
    }
  });
  const swipe=$('.fp-cover-container'),art=$('#fp-cover'),fullPlayer=$('#full-player');
  const coverPreviews=new Map();
  let origin,settling=false;
  function adjacent(dir){
    if(dir<0){
      if(isShuffle&&!preparationMatchesQueue(nextPreparation))return;
      const choice=nextQueueChoice(nextPreparation?.random??0);
      return choice&&audioQueue[choice.index];
    }
    const offset=shuffleHistory[shuffleHistoryIndex]===currentAudioIndex?1:0;
    return audioQueue[isShuffle?shuffleHistory[shuffleHistoryIndex-offset]:currentAudioIndex-1];
  }
  function previewCover(track){
    if(!track)return null;
    let img=coverPreviews.get(track);
    if(img)return img;
    // Keep at most the two artwork nodes used by this gesture (not audio).
    if(coverPreviews.size>=2)coverPreviews.delete(coverPreviews.keys().next().value);
    img=new Image();img.className='td-neighbor';img.alt='';img.setAttribute('aria-hidden','true');
    setCatalogArtwork(img,trackCardArtwork(track));coverPreviews.set(track,img);
    return img;
  }
  on(document,'playing',e=>{
    if(e.target!==audio()||navigator.connection?.saveData)return;
    const queue=audioQueue,index=currentAudioIndex,request=playbackRequest;
    requestAnimationFrame(()=>{
      if(signal.aborted||queue!==audioQueue||index!==currentAudioIndex||request!==playbackRequest||origin||settling)return;
      previewCover(adjacent(-1));previewCover(adjacent(1));
    });
  },true);
  function restorePlayerDrag(d,close){
    fullPlayer.style.transition=d.transition;
    // Flush the inline drag position before transitioning to the open/closed state.
    fullPlayer.getBoundingClientRect();
    if(close)closeFullPlayer();
    fullPlayer.style.transform=d.transform;
  }
  // Lyrics follow the actual media clock, including pauses and manual seeks.
  const lyricPane=put(swipe,'<div class="td-lyrics" role="region" aria-label="Текст песни" inert></div>');
  const textKey=variant=>'<button type="button" disabled class="fp-btn td-text-key fp-eq-'+variant+'" aria-label="Текст песни" aria-pressed="false" title="Текст песни"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8V5h12v3M10 5v14m-3 0h6m2-6h5m-4 4h4"/></svg></button>';
  const lyricKeys=[put($('.fp-header .fp-close'),textKey('mobile'),'afterend'),
    put($('.fp-eq-desktop'),textKey('desktop'),'afterend')];
  let reading=false,lyricKey,lyricState,lyricTimer,lyricRequest,lines=[],activeLine=-1,manualUntil=0,followTimer;
  function followLine(){
    const row=lyricPane.children[activeLine];
    if(!row||!reading||performance.now()<manualUntil)return;
    lyricPane.scrollTo({top:row.offsetTop+(row.offsetHeight-lyricPane.clientHeight)/2,
      behavior:reduced.matches||body.classList.contains('less')?'instant':'smooth'});
  }
  function markLine(){
    if(!lines.length)return;
    const time=soundCloudPlayback?.position??audio().currentTime;
    let i=lines.length-1;
    while(i>=0&&lines[i].time>time)i--;
    if(i===activeLine)return;
    lyricPane.children[activeLine]?.classList.remove('current');
    activeLine=i;
    lyricPane.children[i]?.classList.add('current');
    if(i<0)lyricPane.scrollTop=0;
    else followLine();
  }
  function lyricStatus(message){
    clearTimeout(followTimer);
    lines=[];activeLine=-1;manualUntil=0;
    lyricPane.classList.remove('timed');
    const p=document.createElement('p');p.className='td-status';p.textContent=message;
    lyricPane.replaceChildren(p);lyricPane.scrollTop=0;
  }
  // Recording identity is separate from whichever provider supplied the audio.
  // tideFallback is populated only for the existing bound local/catalog pair.
  const lyricCache=new Map(), idForLyrics=t=>{
    const value=String(t?.yandex_track_id||(t?.provider==='yandex'?t.source_id:'')||'');
    return /^[1-9]\d{0,17}$/.test(value)?value:'';
  };
  function lyricIdentity(track){
    const title=String(track?.title||'').trim(),artist=String(track?.artist||'').trim();
    if(!title||!artist||track.is_trailer)return null;
    const yandex_id=idForLyrics(track)||idForLyrics(track.tideFallback);
    const seconds=Number(track.duration);
    const duration=Number.isFinite(seconds)&&seconds>0&&seconds<=86400?seconds:0;
    const isrc=String(track.isrc||track.tideFallback?.isrc||'').trim().slice(0,20);
    const album=String(track.albumContext?.title||track.release?.title||'').trim().slice(0,300);
    const key=yandex_id?'ya:'+yandex_id:JSON.stringify([
      track.provider||'local',track.source_id||track.local_track_id||track.id||'',
      title.normalize('NFC').toLowerCase(),artist.normalize('NFC').toLowerCase(),Math.round(duration)
    ]);
    return {key,payload:{title:title.slice(0,300),artist:artist.slice(0,300),duration,yandex_id,...(isrc?{isrc}:{}),...(album?{album}:{})}};
  }
  const currentLyric=()=>lyricIdentity(audioQueue[currentAudioIndex]);
  const lyricLabel='\u0422\u0435\u043a\u0441\u0442 \u043f\u0435\u0441\u043d\u0438';
  const unavailableLabel='\u0414\u043b\u044f \u044d\u0442\u043e\u0439 \u043f\u0435\u0441\u043d\u0438 \u043d\u0435\u0442 \u0442\u0435\u043a\u0441\u0442\u0430';
  const loadingLabel='\u0417\u0430\u0433\u0440\u0443\u0436\u0430\u0435\u043c \u0442\u0435\u043a\u0441\u0442\u2026';
  const retryLabel='\u041d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u0437\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u044c \u0442\u0435\u043a\u0441\u0442. \u041f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u044c';
  function setLyricState(state){
    lyricState=state;
    for(const key of lyricKeys){
      key.disabled=state!=='ready'&&state!=='error';
      const label=state==='error'?retryLabel:state==='loading'?loadingLabel:state==='missing'?unavailableLabel:lyricLabel;
      key.title=label;
      key.setAttribute('aria-label',label);
      key.setAttribute('aria-busy',String(state==='loading'));
    }
  }
  function showLyrics(data,key){
    if(!data.lines.length){
      setLyricState('missing');lyricStatus(unavailableLabel);return;
    }
    setLyricState('ready');
    if(!data.synced){
      const p=document.createElement('p');p.textContent=data.lines.map(row=>row.text).join('\n');
      lyricPane.replaceChildren(p);return;
    }
    lines=data.lines;
    lyricPane.classList.add('timed');
    lyricPane.replaceChildren(...lines.map(row=>{
      const b=document.createElement('button');b.type='button';b.textContent=row.text;
      b.onclick=()=>{
        if(!reading||currentLyric()?.key!==key)return;
        manualUntil=0;
        if(soundCloudPlayback){
          soundCloudPlayback.widget.seekTo(Math.round(row.time*1000));
          soundCloudPlayback.position=row.time;
        }else seekAudio(row.time);
        markLine();followLine();
      };
      return b;
    }));
    markLine();
  }
  function refreshLyrics(retry=false){
    const selection=currentLyric(),key=selection?.key||'';
    if(key===lyricKey&&!retry)return;
    clearTimeout(lyricTimer);lyricRequest?.abort();lyricRequest=null;
    if(reading)toggleLyrics();
    lyricKey=key;
    if(!selection){setLyricState('missing');lyricStatus(unavailableLabel);return}
    lyricStatus(loadingLabel);
    const cached=lyricCache.get(key);
    if(cached?.expires>Date.now()){showLyrics(cached.data,key);return}
    lyricCache.delete(key);
    setLyricState('loading');
    // Keep audio selection synchronous; skip tracks rapidly passed over.
    lyricTimer=setTimeout(()=>void loadLyrics(selection),retry?0:160);
  }
  async function loadLyrics({key,payload}){
    if(signal.aborted||currentLyric()?.key!==key)return;
    const request=lyricRequest=new AbortController();
    const timeout=setTimeout(()=>request.abort(),30000);
    const fresh=()=>!signal.aborted&&lyricRequest===request&&lyricKey===key&&currentLyric()?.key===key;
    try{
      const data=await checkedApi('/api/tide/lyrics',{method:'POST',signal:request.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      if(!fresh())return;
      if(!Array.isArray(data?.lines)||!data.lines.every(row=>typeof row?.text==='string'&&
        (!data.synced||(Number.isFinite(row.time)&&row.time>=0))))throw Error('Invalid lyrics response');
      if(lyricCache.size>=24)lyricCache.delete(lyricCache.keys().next().value);
      lyricCache.set(key,{data,expires:Date.now()+(data.lines.length?600000:90000)});
      showLyrics(data,key);
    }catch{
      if(fresh()){setLyricState('error');lyricStatus(retryLabel)}
    }finally{
      clearTimeout(timeout);
      if(lyricRequest===request)lyricRequest=null;
    }
  }
  function toggleLyrics(){
    if(!reading&&(origin||settling))return;
    reading=!reading;
    swipe.classList.toggle('td-reading',reading);
    lyricPane.inert=!reading;
    for(const key of lyricKeys)key.setAttribute('aria-pressed',String(reading));
    if(reading){
      manualUntil=0;markLine();
      const row=lyricPane.children[activeLine];
      if(row)lyricPane.scrollTop=row.offsetTop+(row.offsetHeight-lyricPane.clientHeight)/2;
    }
  }
  for(const key of lyricKeys)on(key,'click',()=>{
    if(lyricState==='error')refreshLyrics(true);
    else if(lyricState==='ready')toggleLyrics();
  });
  for(const event of ['touchstart','touchmove','wheel'])on(lyricPane,event,()=>{
    manualUntil=performance.now()+3500;
    clearTimeout(followTimer);followTimer=setTimeout(followLine,3550);
  });
  function lyricClock(){
    if(reading&&fullPlayer.classList.contains('show'))markLine();
  }
  for(const event of ['timeupdate','seeked','playing'])on(document,event,e=>{
    if(e.target===audio())lyricClock();
  },true);
  let lyricPlayerOpen=false;
  const lyricChanges=new MutationObserver(()=>{
    const open=fullPlayer.classList.contains('show');
    if(open!==lyricPlayerOpen){
      lyricPlayerOpen=open;
      if(open){refreshLyrics();lyricClock();if(reading)followLine()}
    }
  });
  lyricChanges.observe(fullPlayer,{attributes:true,attributeFilter:['class']});
  on(window,'resize',followLine);
  signal.addEventListener('abort',()=>{
    lyricChanges.disconnect();clearTimeout(lyricTimer);lyricRequest?.abort();
    clearTimeout(followTimer);swipe.classList.remove('td-reading');lyricCache.clear();
  },{once:true});
  on(fullPlayer,'pointerdown',e=>{
    if(reading||e.target.closest('.td-lyrics,.td-text-key'))return;
    const overCover=!!e.target.closest('.fp-cover-container');
    if(!e.isPrimary||e.button!==0||settling||origin||!fullPlayer.classList.contains('show')||
      e.target.closest('button,input,textarea,select,a,[role=slider],.fp-progress-container,.fp-progress-bar')||
      (!overCover&&!e.target.closest('.fp-header')))return;
    origin={x:e.clientX,y:e.clientY,id:e.pointerId,index:currentAudioIndex,queue:audioQueue,
      request:playbackRequest,shuffle:isShuffle,repeat:repeatMode,overCover,step:swipe.clientWidth+18};
    fullPlayer.setPointerCapture(e.pointerId);
  });
  on(fullPlayer,'pointermove',e=>{
    const d=origin;if(!d||e.pointerId!==d.id)return;
    const dx=e.clientX-d.x,dy=e.clientY-d.y;
    if(!d.axis){
      if(Math.max(Math.abs(dx),Math.abs(dy))<6)return;
      d.axis=Math.abs(dx)>=Math.abs(dy)?(d.overCover?'x':'ignored'):'y';
      if(d.axis==='y'){
        d.transition=fullPlayer.style.transition;d.transform=fullPlayer.style.transform;
        fullPlayer.style.transition='none';
      }
    }
    if(d.axis==='ignored')return;
    if(d.axis==='y'){
      fullPlayer.style.transform='translateY('+Math.max(0,dy)+'px)';
      return;
    }
    const dir=dx<0?-1:1;
    if(dir!==d.dir){
      d.dir=dir;d.peek?.remove();
      d.neighbor=adjacent(dir);d.peek=previewCover(d.neighbor);
      if(d.peek){d.peek.style.translate=(-dir*d.step)+'px 0';swipe.append(d.peek)}
    }
    // Resist gestures at the edge instead of exposing an empty full-width slide.
    d.dx=Math.max(-d.step,Math.min(d.step,d.peek?dx:dx*.28));
    art.style.translate=d.dx+'px 0';
    if(d.peek)d.peek.style.translate=(d.dx-dir*d.step)+'px 0';
  });
  function coverContextValid(d){
    return !reading&&d.request===playbackRequest&&d.index===currentAudioIndex&&d.queue===audioQueue&&
      d.shuffle===isShuffle&&d.repeat===repeatMode;
  }
  function endCover(e){
    const d=origin;if(!d||e.pointerId!==d.id||e.type==='lostpointercapture'&&e.target!==fullPlayer)return;
    origin=null;
    const valid=e.type==='pointerup'&&fullPlayer.classList.contains('show')&&coverContextValid(d);
    if(d.axis==='y'){restorePlayerDrag(d,valid&&e.clientY-d.y>80);return}
    if(d.axis!=='x')return;
    const dx=e.clientX-d.x;
    const commit=valid&&Math.abs(dx)>55&&Math.sign(dx)===d.dir&&
      (d.dir<0||!!d.peek)&&(!d.neighbor||adjacent(d.dir)===d.neighbor);
    const dest=commit&&d.peek?d.dir*d.step:0;
    const finish=()=>{
      settling=false;
      if(commit&&!signal.aborted&&fullPlayer.classList.contains('show')&&coverContextValid(d)&&
        (!d.neighbor||adjacent(d.dir)===d.neighbor)){
        d.dir<0?playNextTrack(false,'swipe'):playPrevTrack(true);
      }
      art.style.translate='';d.peek?.remove();
    };
    if(reduced.matches||body.classList.contains('less'))return finish();
    settling=true;
    const timing={duration:185,easing:'cubic-bezier(.18,.8,.24,1)'};
    if(d.peek)d.peek.animate([{translate:d.peek.style.translate},{translate:(dest-d.dir*d.step)+'px 0'}],timing);
    art.animate([{translate:art.style.translate},{translate:dest+'px 0'}],timing).finished.then(finish,finish);
  }
  for(const name of ['pointerup','pointercancel','lostpointercapture'])on(fullPlayer,name,endCover);
  const showTrends=$('#home-artists').previousElementSibling.querySelector('button');
  showTrends.onclick=()=>{
    switchTab('search',null,true);
    if(tideSearchArtistTrendsEnabled){if(!showAllArtists&&!$('#trending-more').hidden)toggleAllArtists()}
    else {resetSearch();input.focus()}
  };
  if(!tideSearchArtistTrendsEnabled)showTrends.textContent='Искать ›';
  // Everything added to shared Mini App views must be reversible without reloading audio.
  const undo=[];
  function replaceContent(selector,html){
    const el=$(selector);
    if(!el)return;
    const old=[...el.childNodes];el.innerHTML=html;
    undo.push(()=>el.replaceChildren(...old));
  }
  replaceContent('.new-search-input-wrap span',icon('find'));
  replaceContent('.new-settings-loop-icon',icon('repeat'));
  replaceContent('#tab-playlists .new-playlists-header h1','Библиотека');
  replaceContent('#stats-modal h3','Статистика');
  for(const [id,k] of [['to-market','disc'],['to-admin','settings'],['to-stars','heart']])
    $('#'+id).insertAdjacentHTML('afterbegin',icon(k));
  for(const selector of ['#tab-market .new-market-header','#tab-admin .header-title']){
    const b=put($(selector),'<button class="td round" aria-label="Назад в профиль">'+icon('back')+'</button>','afterbegin');
    b.onclick=()=>switchTab('profile');
  }
  const jump=put($('#tab-admin .header-title'),'<div class="td-jump"></div>','afterend');
  for(const [label,id] of [['Скорость','admin-playback-speed'],['Сервер','admin-server-title'],['Импорт','import-activity'],['Тренды','admin-yandex-trends'],['Статистика','admin-track-list']]){
    const b=document.createElement('button');b.textContent=label;b.className='ui-button';
    b.onclick=()=>{
      const el=$('#'+id);if(el.tagName==='DETAILS')el.open=true;
      el.scrollIntoView({block:'start',behavior:reduced.matches||body.classList.contains('less')?'instant':'smooth'});
    };
    jump.append(b);
  }
  const controls=$('.app-design-picker');
  const marker=document.createComment('design-options');
  controls.before(marker);
  $('.new-settings-modal .ui-dialog-head').after(controls);
  undo.push(()=>marker.replaceWith(controls));
  on(document,'click',e=>{
    const button=e.target.closest('[data-track-like],#mini-like-btn,#fp-like-btn,#sheet-like-btn');
    if(button)motion(button,[{scale:1},{scale:.85},{scale:1.13},{scale:1}],330);
  },true);
  function ask(message,label='Продолжить',kind='normal'){
    return new Promise(resolve=>{
      const dialog=document.createElement('dialog');dialog.className='td td-question';
      dialog.setAttribute('aria-labelledby','td-prompt-title');
      dialog.innerHTML='<form><h2 id="td-prompt-title"></h2><p></p><div class="flex"><button type="button" class="ui-button" autofocus>Отмена</button><button type="submit" class="ui-button"></button></div></form>';
      const form=dialog.firstElementChild,price=kind==='price';
      dialog.querySelector('h2').textContent=price?'Цена плейлиста':'Подтверждение';
      dialog.querySelector('p').textContent=message;
      const [cancel,ok]=form.querySelectorAll('button');
      ok.textContent=label;ok.classList.add(kind==='danger'?'danger':'primary');
      if(price){
        const input=document.createElement('input');input.className='ui-field';input.inputMode='numeric';
        input.name='price';input.required=true;input.setAttribute('aria-label','Цена в поинтах');
        input.placeholder='Количество поинтов';form.querySelector('.flex').before(input);
      }
      const abort=()=>dialog.close();
      signal.addEventListener('abort',abort,{once:true});
      dialog.onclose=()=>{
        signal.removeEventListener('abort',abort);
        const accepted=dialog.returnValue==='accept'&&!signal.aborted;
        resolve(price?(accepted?form.elements.price.value:null):accepted);
        dialog.remove();
      };
      cancel.onclick=abort;
      form.onsubmit=e=>{e.preventDefault();dialog.close('accept')};
      body.append(dialog);dialog.showModal();if(price)form.elements.price.focus();
    });
  }

  // Tide artist overview. Keep the existing live catalog and its pagination.
  const profile=$('#artist-profile-container'),header=$('.artist-header'),albums=$('#artist-albums-panel');
  const back=$('#artist-profile-container .btn-back');
  replaceContent('#artist-profile-container .btn-back',icon('back'));
  back.setAttribute('aria-label','Назад');undo.push(()=>back.removeAttribute('aria-label'));
  const tools=put(header,'<div class="td td-controls"><button class="round" aria-label="Сохранить исполнителя">'+icon('heart')+'</button><button class="round" aria-label="Перемешать">'+icon('shuffle')+'</button></div>');
  const save=tools.firstElementChild;
  const counts=put(header,'<div class="td-count"></div>');
  const title=put($('#artist-tracks-panel'),'<div class="td line td-pop"><h2>Популярное</h2><button>Все треки ›</button></div>','afterbegin');
  const releaseTitle=put(albums,'<div class="td line td-releases"><h2>Альбомы и синглы</h2></div>','afterend');
  $('#artist-tracks-panel').after(releaseTitle,albums);
  undo.push(()=>$('#artist-tracks-panel').before(albums));
  const related=put(profile,'<section hidden><div class="td line"><h2>Похожие исполнители</h2></div><div class="td rail"></div></section>');
  function readList(k){try{const a=JSON.parse(localStorage.getItem(tideKey()+k));return Array.isArray(a)?a:[]}catch{return []}}
  function storeList(k,a){try{localStorage.setItem(tideKey()+k,JSON.stringify(a))}catch{showToast('Не удалось сохранить на устройстве')}}
  const sameName=(a,b)=>a?.trim().toLowerCase()===b?.trim().toLowerCase();
  const saved=readList(':artists'),records=[];
  function artistInfo(v){return {artist:v.name,id:v.artistId,external:v.external,has_custom_cover:v.profile?.has_custom_cover,cover_url:v.profile?.cover_url}}
  function mark(){save.setAttribute('aria-pressed',String(saved.some(a=>sameName(a.artist,currentArtistView?.name))))}
  save.onclick=()=>{
    const a=artistInfo(currentArtistView),i=saved.findIndex(x=>sameName(x.artist,a.artist));
    if(i<0)saved.unshift(a);else saved.splice(i,1);
    storeList(':artists',saved);mark();motion(save,[{scale:.85},{scale:1.12},{scale:1}],260);
  };
  function showAllTracks(full){
    profile.classList.toggle('td-all',full);
    title.querySelector('h2').textContent=full?'Все треки':'Популярное';
    title.querySelector('button').textContent=full?'Свернуть':'Все треки ›';
  }
  title.querySelector('button').onclick=()=>detail('tracks');
  function performArtist(shuffle){
    const rows=[...profile.querySelectorAll('.track-list .track-item')].filter(r=>r.playbackTrack);
    const tracks=[...new Map(rows.map(r=>[catalogTrackKey(r.playbackTrack),r.playbackTrack])).values()];
    if(!tracks.length)return showToast('Дождитесь загрузки треков');
    if(shuffle!==isShuffle)toggleShuffle();
    playArtistQueue(tracks,shuffle?Math.floor(Math.random()*tracks.length):0);
  }
  tools.lastElementChild.onclick=()=>performArtist(true);
  artistPlay.onclick=()=>performArtist(false);
  function refreshProfile(){
    const v=currentArtistView;if(!v||signal.aborted)return;
    const n=v.profile.track_count??(v.catalogTracks.size||v.localTracks.size);
    const m=v.albums?.length;
    counts.textContent=[n?countLabel(n):'',m?m+(v.albumPage!=null?'+':'')+' '+(m%100>=11&&m%100<=14?'релизов':m%10===1?'релиз':m%10>=2&&m%10<=4?'релиза':'релизов'):''].filter(Boolean).join(' · ');
    mark();
    for(const card of albums.querySelectorAll('.artist-album-card:not(:has(.td-meta))')){
      const album=v.albums?.find(a=>a.title===card.querySelector('strong').textContent);
      const meta=document.createElement('span');meta.className='td-meta';
      meta.textContent=v.name+' · '+(album?.release_type==='single'||album?.track_count===1?'Сингл':album?.release_type==='ep'?'EP':'Альбом');
      card.append(meta);
    }
  }
  const changes=new MutationObserver(refreshProfile);
  for(const el of [albums,$('#artist-tracks-list'),$('#artist-profile-stats')])changes.observe(el,{childList:true});
  undo.push(()=>{changes.disconnect();profile.classList.remove('td-all');albums.querySelectorAll('.td-meta').forEach(el=>el.remove())});
  function overview(v){
    showAllTracks(false);related.hidden=true;counts.textContent='';mark();
    const a=artistInfo(v);
    if(input.value.trim())storeList(':visited',[a,...readList(':visited').filter(x=>!sameName(a.artist,x.artist))].slice(0,6));
    loadArtistAlbums(v);
    checkedApi('/api/tide/related?'+new URLSearchParams({artist:v.name,artist_id:v.artistId||''}),{signal}).then(data=>{
      if(signal.aborted||currentArtistView!==v)return;
      const rail=related.lastElementChild;rail.replaceChildren();
      for(const item of data.artists||[]){
        if(sameName(item.artist,v.name))continue;
        const b=document.createElement('button'),img=new Image();
        setCatalogArtwork(img,[item.cover_url,'/api/artist_cover?artist='+encodeURIComponent(item.artist)]);
        b.append(img,document.createTextNode(item.artist));b.onclick=()=>viewArtist(item.artist,item);rail.append(b);
      }
      related.hidden=!rail.childElementCount;
    }).catch(()=>{});
  }
  const clear=put($('.new-search-input-wrap'),'<button class="td" aria-label="Очистить поиск">'+icon('close')+'</button>');
  clear.onclick=()=>{resetSearch();input.focus()};
  function historyRows(){
    const visited=readList(':visited');
    if(!queries.length&&!visited.length)return;
    suggestions.innerHTML='<div class="td line"><h2>Недавно искали</h2><button>Очистить ›</button></div>';
    suggestions.querySelector('button').onclick=async()=>{if(!await ask('Очистить историю поиска?', 'Очистить','danger'))return;queries=[];storeList(':queries',[]);storeList(':visited',[]);hints()};
    const seen=new Set();
    for(const item of [...visited,...queries]){
      const name=item.artist||item;if(seen.has(name.toLowerCase()))continue;seen.add(name.toLowerCase());
      const b=document.createElement('button');b.innerHTML=icon('time');b.append(document.createTextNode(name));
      b.onclick=()=>{input.blur();if(item.artist)viewArtist(name,item);else{input.value=name;searchMusic()}};
      suggestions.append(b);
    }
  }
  const library=put($('.new-playlists-header'),'<button class="td round" aria-label="Профиль">'+icon('user')+'</button>');
  library.onclick=()=>switchTab('profile');
  const grid=put($('.new-playlists-header'),'<div class="td td-grid"></div>','afterend');
  const heading=put(grid,'<div class="td line td-pl"><h2>Плейлисты</h2><button>Создать ›</button></div>','afterend');
  heading.querySelector('button').onclick=()=>openCreatePlaylist();
  function collection(label,items,fn,refresh,priorY=0){
    sheet(label);
    const list=document.createElement('div');modal.append(list);
    function render(state){
      list.replaceChildren();
      if(!items.length){
        const p=document.createElement('p');p.setAttribute('role','status');
        p.textContent=state==='loading'?'Загрузка альбомов…':state==='error'?'Не удалось загрузить альбомы':
          label==='Исполнители'?'Нажмите сердечко в профиле артиста':'Нажмите сердечко на странице альбома';
        list.append(p);
        if(state==='error'){
          const retry=document.createElement('button');retry.type='button';retry.className='ui-button';
          retry.textContent='Повторить';retry.onclick=load;list.append(retry);
        }
      }
      for(const a of items){
        const b=document.createElement('button');b.type='button';b.className='td-action';
        b.innerHTML=icon(a.title?'disc':'user');
        b.append(document.createTextNode(a.title?a.title+' · '+a.artist:a.artist));
        b.onclick=()=>{const y=modal.scrollTop;modal.close();fn(a,y)};list.append(b);
      }
      modal.scrollTop=priorY;
    }
    async function load(){
      if(!items.length)render('loading');
      const ok=await refresh();
      if(modal.open&&list.isConnected)render(ok?'ready':'error');
    }
    if(refresh)load();else render('ready');
  }
  function showHistory(){
    sheet('История');
    const list=document.createElement('div');list.className='track-list';modal.append(list);
    const render=()=>{
      if(!modal.open||!list.isConnected)return;
      const rows=unique([...local,...history]);
      if(!rows.size){list.textContent=historyLoaded?'Здесь появятся прослушанные треки':'Загрузка истории…';return}
      const top=modal.scrollTop;
      if(!list.querySelector('.track-item'))list.replaceChildren();
      renderCatalogTracks(list,rows,(arr,i)=>playArtistQueue(arr,i),false,true);
      modal.scrollTop=top;
    };
    historyView={list,render};
    render();
    const refresh=async()=>{
      const loaded=await loadRecent();
      if(!modal.open||!list.isConnected||loaded||historyLoaded||local.length)return;
      const retry=document.createElement('button');retry.type='button';retry.className='ui-button';
      retry.textContent='Не удалось загрузить историю · Повторить';retry.onclick=refresh;
      list.replaceChildren(retry);
    };
    refresh();
    // The separate action sheet is outside this native dialog's top layer.
    list.addEventListener('click',event=>{
      if(event.target.closest('button[aria-label="Действия"]'))modal.close();
    },{capture:true});
  }
  const showSavedAlbums=(y=0)=>collection('Альбомы',records,openFavorite,()=>syncAlbums(),y);
  const showSavedArtists=(y=0)=>collection('Исполнители',saved,(a,scroll)=>{
    artistLibraryScroll=scroll;viewArtist(a.artist,a)
  },null,y);
  let artistLibraryScroll=null;
  for(const [k,label,fn] of [
    ['heart','Любимые треки',()=>viewLikedTracks()],
    ['user','Исполнители',()=>showSavedArtists()],
    ['disc','Альбомы',()=>showSavedAlbums()],
    ['time','История',showHistory]]){
    const b=document.createElement('button');b.type='button';b.classList.add('tactile-btn');
    b.innerHTML=icon(k);b.append(document.createTextNode(label));b.onclick=fn;grid.append(b);
  }
  const plList=$('#playlists-list');
  const listFind=put(plList,'<div class="td-library-search"><input type="search" id="library-playlist-search" placeholder="Найти плейлист" aria-label="Найти плейлист"></div>','beforebegin');
  const listEmpty=put(plList,'<p class="td-list-empty" role="status" hidden>Плейлисты не найдены</p>','afterend');
  function filterLibrary(){
    const query=normalized(listFind.firstElementChild.value);
    const cards=[...plList.querySelectorAll(':scope > .new-playlist-card')].filter(el=>el.querySelector('.new-playlist-card-title'));
    let found=0;
    for(const card of cards){
      const matches=!query||normalized(card.querySelector('.new-playlist-card-title').textContent).includes(query);
      card.classList.toggle('td-list-filtered',!matches);
      if(matches)found++;
    }
    listEmpty.hidden=!query||!cards.length||found>0;
  }
  on(listFind.firstElementChild,'input',filterLibrary);
  function playlistTools(){
    const list=$('#pl-tracks');
    if(!list||list.parentElement.querySelector('.td-pl-tools'))return;
    const bar=document.createElement('div');bar.className='td td-pl-tools';
    bar.innerHTML='<button class="round" aria-label="Перемешать">'+icon('shuffle')+'</button><button class="big" aria-label="Слушать">'+icon('play')+'Слушать</button>';
    for(const b of bar.children)b.onclick=()=>{
      const rows=[...list.querySelectorAll('.track-main')].filter(el=>el.getClientRects().length);
      if(!rows.length)return showToast('Нет доступных треков');
      const mix=b===bar.firstElementChild;if(mix!==isShuffle)toggleShuffle();
      rows[mix?Math.floor(Math.random()*rows.length):0].click();
    };
    list.before(bar);decorateList(list);
  }
  const plObserver=new MutationObserver(()=>{playlistTools();filterLibrary()});plObserver.observe(plList,{childList:true});
  undo.push(()=>{
    plObserver.disconnect();plList.querySelector('.td-pl-tools')?.remove();
    plList.querySelectorAll('.td-list-filtered').forEach(el=>el.classList.remove('td-list-filtered'));
  });

  // A local ID is authoritative only when a catalog binding was confirmed.
  function identity(t){
    const id=t.local_track_id||t.saved_track_id||(!t.provider&&t.id);
    return id?'local:'+id:t.playback_id||catalogTrackKey(t);
  }
  function unique(items){
    const rows=new Map();
    for(const t of items){
      if(!t||typeof t!=='object'||Array.isArray(t))continue;
      const k=identity(t),old=rows.get(k);
      const ext=[old?.tideFallback,old,t].find(x=>x?.playback_ticket);
      const file=[old,t].find(x=>x?.id&&!x.playback_ticket&&x.has_file!==false&&!x.provider);
      if(ext?.local_track_id&&ext.local_playable===true){
        rows.set(k,{...(file||ext),id:ext.local_track_id,provider:null,playback_ticket:null,playback_id:null,tideFallback:ext});
      }else if(ext?.local_playable===false)rows.set(k,ext);
      else if(file&&ext)rows.set(k,{...file,tideFallback:ext});
      else rows.set(k,file||old||t);
    }
    return rows;
  }
  const lastArt=new Map(),portraits=new Map(readList(':portraits').filter(a=>Array.isArray(a)&&a.length===2));
  function artistArt(a){
    const key=String(a.id||normalized(a.artist));
    const current=a.has_custom_cover?artistCoverUrl(a):a.cover_url;
    const saved=portraits.get(key);
    return [current,large(a.cover_url),a.cover_url,saved,'/api/artist_cover?artist='+encodeURIComponent(a.artist)].filter(Boolean);
  }
  on(document,'load',e=>{
    const img=e.target,v=currentArtistView;
    if(img.id!=='artist-profile-img'||!v||img.src===catalogPlaceholder||img.src.startsWith('data:'))return;
    const url=new URL(img.src);
    if(url.origin!==location.origin&&!/(^|\.)yandex\.(net|ru)$/.test(url.hostname))return;
    if(url.origin===location.origin&&!url.pathname.startsWith('/api/artist_cover')&&!url.pathname.startsWith('/pic/'))return;
    if(portraits.size>=60)portraits.delete(portraits.keys().next().value);
    portraits.set(String(v.artistId||normalized(v.name)),img.getAttribute('src'));
    storeList(':portraits',[...portraits]);
  },true);
  function large(src){
    if(!src)return '';
    try{
      const u=new URL(src,location.href);
      if(/(^|\.)yandex\.(net|ru)$/.test(u.hostname)&&/\/\d+x\d+$/.test(u.pathname))return src.replace(/\/\d+x\d+(?=\?|$)/,'/1000x1000');
      if(u.hostname.endsWith('.sndcdn.com'))return src.replace(/-large\./,'-t500x500.');
    }catch{}
    return src;
  }
  function artwork(img,urls){
    const base=urls.find(x=>x&&x!==catalogPlaceholder);
    if(!base)return urls;
    const cached=lastArt.get(base);
    const big=img.id==='artist-profile-img'||img.id==='fp-cover';
    if(img.dataset.tideArt!==base){
      img.dataset.tideArt=base;
      const remember=()=>{
        if(img.dataset.tideArt!==base||img.src===catalogPlaceholder||img.src.startsWith('data:'))return;
        if(lastArt.size>=120)lastArt.delete(lastArt.keys().next().value);
        lastArt.set(base,img.getAttribute('src'));
      };
      img.addEventListener('load',remember,{once:true});
    }
    return [big&&large(base),cached,...urls];
  }
  const normalized=s=>String(s||'').trim().toLowerCase().replace(/ё/g,'е').replace(/[^\p{L}\d]+/gu,' ').trim();
  const latin=s=>normalized(s).replace(/[а-я]/g,c=>('a b v g d e zh z i y k l m n o p r s t u f h ts ch sh sch _ y _ e yu ya'.split(' ')[c.charCodeAt(0)-1072]||'')).replaceAll('_','');
  function distance(a,b){
    if(Math.abs(a.length-b.length)>2)return 3;
    let d=Array.from({length:b.length+1},(_,i)=>i);
    for(let i=1;i<=a.length;i++){
      const n=[i];
      for(let j=1;j<=b.length;j++)n.push(Math.min(d[j]+1,n[j-1]+1,d[j-1]+Number(a[i-1]!==b[j-1])));
      d=n;
    }
    return d[b.length];
  }
  function correct(raw){
    const q=normalized(raw),l=latin(q);
    if(q.length<3||q.length>70)return raw.trim();
    const pool=[...(window.trendingArtists||[]).map(a=>a.artist),...history.map(t=>t.title),...queries];
    const terms=q.split(' ');
    const sound=w=>w.replace(/ie/g,'e').replace(/y$/,'i').replace(/^th/,'t').replace(/u(?=g)/g,'a');
    let best=2,candidate='';
    for(const entry of lexicon){
      if(entry.q===q||entry.q.startsWith(q+' '))return raw.trim();
      if(entry.l===l||entry.l.startsWith(l+' '))return entry.value;
      if(q.length<5||entry.words.length<terms.length)continue;
      let score=0;
      for(let i=0;i<terms.length&&score<best;i++){
        const a=sound(latin(terms[i])),b=entry.words[i];
        score+=distance(a,b);
      }
      if(score<best){best=score;candidate=entry.value.split(' ').slice(0,terms.length).join(' ')}
    }
    if(candidate)return candidate;
    for(const value of pool){
      const name=normalized(value);
      if(name===q||name.startsWith(q+' '))return raw.trim();
      if(latin(name)===l||latin(name).startsWith(l+' '))return value;
    }
    return pool.find(v=>q.length>=5&&distance(normalized(v),q)<=1)||raw.trim();
  }
  function suggest(value){
    const b=document.createElement('button');b.textContent='Возможно, вы искали «'+value+'»';
    b.onclick=()=>{input.value=value;input.blur();searchMusic()};suggestions.prepend(b);
  }
  let lexicon=[];
  checkedApi('/api/tide/terms',{signal}).then(d=>{
    lexicon=(d.terms||[]).map(value=>({value,q:normalized(value),l:latin(value),words:latin(value).split(' ').map(w=>w.replace(/ie/g,'e').replace(/y$/,'i').replace(/^th/,'t').replace(/u(?=g)/g,'a'))}));
  }).catch(()=>{});
  // Search-only ranking. Keep original tickets, source IDs and album context intact.
  const searchName=value=>normalized(String(value||'').normalize('NFC')).split(' ').map(w=>w==='гуф'?'guf':w).join(' ');
  const searchTitle=value=>searchName(String(value||'').replace(/\s*\(explicit\)\s*$/i,''));
  const alternate=/\b(remix|cover|slowed|sped up|speed up|nightcore|instrumental|karaoke|live|reverb|edit|bootleg)\b|(?:^| )(?:ремикс|кавер|минус|ускоренная|замедленная|версия)(?: |$)/i;
  function ranked(values,q){
    const query=searchName(q);
    const input=[...values].filter(Boolean);
    const firstCatalog=input.find(t=>t.provider==='yandex');
    const queryWords=query.split(' ');
    // Keep the existing local-file fallback for confirmed bindings.
    input.sort((a,b)=>Number(b.provider==='yandex')-Number(a.provider==='yandex'));
    const rows=[...unique(input).values()].map((t,index)=>{
      const title=searchTitle(t.title),artist=searchName(t.artist);
      const lead=searchName(t.artists?.[0]?.artist||String(t.artist||'').split(/,| & /)[0]);
      const catalog=t.provider==='yandex'||!!t.yandex_track_id||t.tideFallback?.provider==='yandex';
      const priority=catalog?4:!t.provider?3:t.uploader_verified===true?2:1;
      const combined=[artist,lead].some(a=>a&&(a+' '+title===query||title+' '+a===query));
      const exactArtist=artist===query||lead===query;
      const phrase=title.length>=6&&query.endsWith(' '+title)&&title.includes(' ');
      const words=new Set((artist+' '+title).split(' '));
      const matches=queryWords.every(w=>words.has(w));
      let score=combined?150:exactArtist?140:title===query?130:
        phrase&&catalog?119:matches?107:title.startsWith(query+' ')?95:
        artist.startsWith(query+' ')?90:title.includes(query)?80:artist.includes(query)?70:0;
      // Preserve the catalog's first result for a lyric-like phrase with a shorter title.
      if(firstCatalog&&identity(t)===identity(firstCatalog)&&phrase&&queryWords.length<=title.split(' ').length+2)score=133;
      if(alternate.test(title)&&!alternate.test(query))score-=35;
      return {t,index,artist,title,priority,score:score+priority*6};
    });
    rows.sort((a,b)=>b.score-a.score||b.priority-a.priority||
      (Number(b.t.popularity)||0)-(Number(a.t.popularity)||0)||a.index-b.index);
    const matched=new Map(),output=new Map(),copies=[];
    for(const {t,artist,title} of rows){
      const id=identity(t);
      if(output.has(id))continue;
      const key=artist+'\0'+title;
      const peers=matched.get(key)||[];
      const same=peers.some(x=>{
        if(x.isrc&&t.isrc&&x.isrc!==t.isrc)return false;
        const a=x.artists?.[0]?.id,b=t.artists?.[0]?.id;
        if(a&&b&&String(a)!==String(b))return false;
        if(!x.duration||!t.duration||Math.abs(x.duration-t.duration)>2)return false;
        return (x.isrc&&x.isrc===t.isrc)||x.provider==='yandex'&&t.provider!=='yandex';
      });
      if(same){copies.push([id,t]);continue}
      peers.push(t);matched.set(key,peers);
      output.set(id,t);
    }
    // Keep alternate uploads accessible in All results with their own playback tickets.
    return new Map([...output,...copies]);
  }
  function searchArtists(items,tracks,query){
    const name=searchName(query),credit=new Map(),pool=new Map();
    for(const a of items){
      const key=a.id?'id:'+a.id:'local:'+catalogName(a.artist);
      if(!pool.has(key)||a.cover_url)pool.set(key,a);
    }
    for(const t of tracks){
      if(t.provider!=='yandex')continue;
      for(const a of t.artists||[]){
        if(!a.id||!a.artist)continue;
        const key='id:'+a.id;
        const relevant=searchName(a.artist)===name||searchTitle(t.title)===name||name.endsWith(' '+searchTitle(t.title));
        credit.set(key,(credit.get(key)||0)+(relevant?5:1));
        if(relevant&&!pool.has(key))pool.set(key,a);
      }
    }
    const rules=new Map(readList(':search-artist-rules').filter(r=>Array.isArray(r)&&typeof r[0]==='string'&&typeof r[1]==='string'));
    const weight=([k,a])=>(searchName(a.artist)===name?1000:0)+(rules.get(k)==='first'?500:0)+
      (a.id?100:0)+Math.min(80,credit.get(k)||0)+(a.cover_url?1:0);
    const ordered=[...pool].sort((a,b)=>weight(b)-weight(a));
    const visible=ordered.filter(([k,a])=>{
      if(rules.get(k)==='separate'||rules.get(k)==='first')return true;
      if(pool.has(rules.get(k)))return false;
      if(a.id)return true;
      const matches=ordered.filter(([key,item])=>item.id&&searchName(item.artist)===searchName(a.artist)&&!pool.has(rules.get(key)));
      return matches.length!==1;
    });
    return {visible:visible.map(([,a])=>a),ordered,rules};
  }
  function moderateArtists({ordered,rules},redraw){
    sheet('Исполнители в поиске');
    const save=()=>{storeList(':search-artist-rules',[...rules]);modal.close();redraw()};
    const label=([key,a])=>a.artist+' · '+(a.id?'Яндекс '+a.id:'Библиотека');
    for(const entry of ordered){
      const [key]=entry;
      action(label(entry),()=>{
        sheet(label(entry));
        action('Показывать первым',()=>{
          for(const [k,v] of rules)if(v==='first'&&ordered.some(([id])=>id===k))rules.delete(k);
          rules.set(key,'first');save();
        });
        action('Показывать отдельно',()=>{rules.set(key,'separate');save()});
        action('Сбросить правило',()=>{rules.delete(key);save()});
        for(const target of ordered){
          if(target[0]===key||!target[1].id||rules.has(target[0])&&rules.get(target[0]).startsWith('id:'))continue;
          action('Объединить с '+label(target),()=>{rules.set(key,target[0]);save()});
        }
      },'user');
    }
  }
  let exact=false,searchScroll=0;
  function query(raw){
    clearTimeout(timer);
    // Never replace a literal search with a nearby history entry.
    const suggested=exact?raw:correct(raw);exact=false;
    const proposed=raw;
    suggestions.replaceChildren();
    if(suggested!==raw){
      const b=document.createElement('button');b.textContent='Искать · '+suggested;
      b.onclick=()=>{input.value=suggested;exact=true;searchMusic()};suggestions.append(b);
    }
    return proposed;
  }
  function line(text,label,handler){
    const h=document.createElement('div');h.className='td line';
    h.innerHTML='<h2></h2>';h.firstChild.textContent=text;
    if(label){const b=document.createElement('button');b.textContent=label;b.onclick=handler;h.append(b)}
    return h;
  }
  const resultsRoot=$('#search-results'),searchTab=$('#tab-search');
  function results(root,groups,rows){
    root.classList.remove('td-full');searchTab.classList.remove('td-focus');
    const h=line('Треки','Все результаты ›',()=>detail('results'));
    h.classList.add('td-hits');groups.className='td-entities';rows.classList.add('td-hits-list');
    root.replaceChildren(h,rows,groups);motion(root,[{opacity:.5,transform:'translateY(7px)'},{opacity:1,transform:'none'}],210);
  }
  function entities(root,cards,q,manage,preserve=false){
    const artists=[],releases=[],names=new Set();
    for(const row of [...resultsRoot.querySelectorAll('.td-hits-list .track-item')].slice(0,3)){
      const t=row.playbackTrack;if(!t)continue;
      if(normalized(t.title).startsWith(normalized(q)))for(const name of (t.page_artists||t.artist.split(/,| & /)))names.add(normalized(name));
    }
    for(const card of cards){
      const label=normalized(card.querySelector('strong').textContent);
      const kind=card.querySelector('small').textContent;
      if(kind==='Исполнитель'){
        artists.push(card);
        if(label===normalized(q)||label.startsWith(normalized(q)+' '))names.add(label);
      }else if(label===normalized(q)||[...names].some(n=>normalized(kind).includes(n)))releases.push(card);
    }
    for(const name of names){
      if(!name||artists.some(c=>searchName(c.querySelector('strong').textContent)===searchName(name)))continue;
      const item=window.trendingArtists?.find(t=>normalized(t.artist)===name);
      if(item)artists.push(searchCatalogCard(item,'artist',()=>viewArtist(item.artist,item)));
    }
    if(!preserve)root.replaceChildren();
    for(const [text,items] of [['Исполнители',artists],['Альбомы',releases]]){
      if(!items.length)continue;
      const type=items===artists?'artists':'albums';
      let rail=root.querySelector('[data-search-rail="'+type+'"]');
      if(!rail){
        rail=document.createElement('div');rail.className='td rail'+(items===artists?'':' td-covers');
        rail.dataset.searchRail=type;
        root.append(items===artists&&isAdmin&&manage?line(text,'Настроить',manage):line(text),rail);
      }
      const manager=items===artists&&rail.previousElementSibling.querySelector('button');
      if(manager&&manage)manager.onclick=manage;
      const keys=new Set([...rail.children].map(card=>card.dataset.searchEntity||normalized(card.querySelector('strong').textContent)));
      for(const card of items){
        const key=card.dataset.searchEntity||normalized(card.querySelector('strong').textContent);
        if(!keys.has(key)){keys.add(key);rail.append(card)}
      }
    }
  }
  const trendContainer=$('#trending-container');
  if(!tideSearchArtistTrendsEnabled){
    const hidden=[...trendContainer.querySelectorAll('.new-trending-header,#trending-artists-container')];
    const prior=hidden.map(el=>el.hidden);
    hidden.forEach(el=>{el.hidden=true;el.classList.add('td-artist-trends-off')});
    undo.push(()=>hidden.forEach((el,i)=>{el.hidden=prior[i];el.classList.remove('td-artist-trends-off')}));
  }
  const trend=put(trendContainer,'<button class="td td-trend" aria-expanded="false">Тренды Яндекс Музыки <span>⌄</span></button>');
  trend.onclick=()=>{const open=trend.getAttribute('aria-expanded')!=='true';trend.setAttribute('aria-expanded',String(open));searchTab.classList.toggle('td-charts',open);if(open)motion($('#yandex-trends-panel'),[{opacity:0},{opacity:1}])};
  on(input,'focus',()=>{if(!input.value)remember('search');body.classList.add('td-keyboard')});
  const searchFields='#library-playlist-search,#liked-search,#playlist-track-search';
  const editing=el=>el===input||el?.matches?.(searchFields);
  on(document,'focusin',e=>{if(editing(e.target))body.classList.add('td-keyboard')},true);
  on(document,'focusout',e=>{
    if(editing(e.target))queueMicrotask(()=>body.classList.toggle('td-keyboard',!!editing(document.activeElement)));
  },true);
  let dismissStart;
  on(document,'touchstart',e=>{
    dismissStart=e.touches.length===1&&editing(document.activeElement)&&!editing(e.target)?e.touches[0]:null;
  },true);
  on(document,'touchmove',e=>{
    const t=e.touches[0],start=dismissStart;
    if(!start||!t)return;
    const dy=Math.abs(t.clientY-start.clientY);
    if(dy>10&&dy>Math.abs(t.clientX-start.clientX)){
      dismissStart=null;
      if(editing(document.activeElement))document.activeElement.blur();
    }
  },true);
  on(document,'touchmove',e=>{if(document.activeElement===input&&!input.contains(e.target))input.blur()},true);
  on(document,'click',e=>{if(document.activeElement===input&&e.target!==input&&e.target.closest('button,.track-main'))input.blur()},true);
  on(input,'keydown',e=>{if(e.key==='Enter')clearTimeout(timer)});
  const strip=put(main,'<button class="td td-news"><span>Бета-тест　·　Улучшаем FreeDom Music каждый день　·　Предложить идею ›</span></button>','afterbegin');
  strip.onclick=()=>openBetaFeedback();
  const ticker=put($('.app-design-picker'),'<button class="ui-button">Строка на главной</button>');
  function setTicker(off){strip.hidden=off;ticker.textContent='Строка на главной · '+(off?'выкл':'вкл');ticker.setAttribute('aria-pressed',String(!off))}
  setTicker(readList(':ticker')[0]===false);ticker.onclick=()=>{setTicker(!strip.hidden);storeList(':ticker',[!strip.hidden])};
  $('#to-market svg').innerHTML='<path d="M2 3h3l3 13h11l3-10H6"/><circle cx="10" cy="20" r="1"/><circle cx="18" cy="20" r="1"/>';
  $('#to-stars svg').innerHTML=$('#support svg').innerHTML;
  if (!isAdmin) {
    for (const id of ['to-admin','to-stars','support']) $('#'+id).remove();
  }
  let previousTab='home',returnY=0,artistStack=[],detailY=0,detailMode='',insideReturn=null;
  let fromLibrary=false,returnToHits=false,hitsY=0;
  // Keep the previous viewport isolated from live IDs, event handlers and observers.
  const scenes=new Map();
  let sceneCSS,activeScene;
  function duplicateScene(tab,band){
    const rows='.track-item,.playlist-row-item';
    const live=tab.querySelectorAll(rows);
    // Avoid copying hundreds of off-screen controls in long playlists.
    const gaps=new Map();
    if(live.length>32)for(const row of live){
      const r=row.getBoundingClientRect();
      if(!r.height||r.top>(band?.bottom??innerHeight+100)||r.bottom<(band?.top??-100))gaps.set(row,r.height);
    }
    function duplicate(node){
      if(gaps.has(node)){
        const block=document.createElement('div');
        block.style.cssText='height:'+gaps.get(node)+'px;flex-shrink:0';
        return block;
      }
      if(!gaps.size||!node.childNodes.length)return node.cloneNode(true);
      const clone=node.cloneNode(false);
      for(const child of node.childNodes)clone.appendChild(duplicate(child));
      return clone;
    }
    const copy=duplicate(tab);
    const rails='.td-rail,.td-entities,.artist-albums-list,.horizontal-scroll,[class*=carousel], [class*=scroll], [class*=rail]';
    const offsets=Array.from(tab.querySelectorAll(rails),n=>n.scrollLeft);
    copy.querySelectorAll('script,iframe,video,audio,source,.td-optical').forEach(n=>n.remove());
    copy.querySelectorAll('*').forEach(n=>{
      for(const a of [...n.attributes])if(a.name.startsWith('on'))n.removeAttribute(a.name);
    });
    return {copy,rails,offsets};
  }
  function remember(key){
    const tab=$('.tab-content.active');
    if(!tab||signal.aborted)return;
    if(key==='library'){scenes.set(key,{y:scrollY});return}
    const rect=tab.getBoundingClientRect();
    const {copy,rails,offsets}=duplicateScene(tab);
    scenes.delete(key);
    scenes.set(key,{copy,rect,rails,offsets,y:scrollY});
    if(scenes.size>10)scenes.delete(scenes.keys().next().value);
  }
  function reveal(d){
    if(d.el.id==='full-player')return;
    const key=activeTab==='search'?(currentArtistView?.albumView?'album':detailMode?'detail':
      profile.style.display==='block'?'artist'+artistStack.length:'search'):
      activeTab;
    const saved=scenes.get(key);if(!saved)return;
    const {copy,rect,rails,offsets,y}=saved;
    activeScene?.remove();
    const layer=document.createElement('div');activeScene=layer;layer.inert=true;
    layer.className='td-under';layer.setAttribute('aria-hidden','true');
    layer.style.cssText='position:fixed;inset:0;pointer-events:none;overflow:hidden;z-index:990;background:var(--bg-color);contain:strict';
    const shadow=layer.attachShadow({mode:'open'});
    const skin=document.createElement('style');
    sceneCSS??=Array.from(document.querySelectorAll('style'),s=>s.textContent).join('\n');
    skin.textContent=sceneCSS+' body.tide *,body.tide .tab-content.active{animation:none!important;transition:none!important}';
    const surface=body.cloneNode(false);
    surface.style.cssText='position:absolute;inset:0;margin:0;padding:0;overflow:hidden;display:block';
    copy.style.cssText+=';position:absolute;top:'+(rect.top+y)+'px;left:'+rect.left+'px;width:'+rect.width+'px;margin:0';
    surface.append(copy);shadow.append(skin,surface);body.append(layer);
    surface.scrollTop=y;copy.querySelectorAll(rails).forEach((el,i)=>el.scrollLeft=offsets[i]||0);
    d.layer=layer;d.surface=surface;
  }
  function expose(d,x){
    if(!d.layer)return;
    const left=Math.max(0,innerWidth-x);
    d.layer.style.clipPath='inset(0 '+left+'px 0 0)';
    d.surface.style.transform='translate3d('+(-left*.19)+'px,0,0)';
    d.surface.style.opacity=String(1-.24*left/innerWidth);
  }
  function leaving(from,to){
    if(from!==to&&['profile','market','admin'].includes(to)&&!(to==='profile'&&['market','admin'].includes(from)))remember(to);
    if(from===to)return;
    if(to==='profile')previousTab=from==='market'||from==='admin'?'home':from;
    if(to==='search'&&from!=='search'&&opening)insideReturn={tab:from,y:scrollY};
  }
  let opening=false;
  function beforeArtist(){
    opening=activeTab!=='search';
    if(!opening&&currentArtistView&&currentArtistView.profile&&profile.style.display==='block'&&!restoring){
      artistStack.push({a:artistInfo(currentArtistView),y:scrollY,mode:detailMode,y0:detailY});
    }else if(!restoring){returnY=scrollY;artistStack=[];insideReturn=opening?{tab:activeTab,y:scrollY}:null}
    if(!restoring)remember('artist'+artistStack.length);
    if(detailMode==='results'){returnToHits=true;hitsY=detailY}
    clearDetail(false);opening=false;
  }
  let restoring=false;
  function artistClosed(){
    clearDetail(false);artistStack=[];insideReturn=null;
  }
  function restoreY(y){requestAnimationFrame(()=>{if(!signal.aborted)scrollTo(0,y)})}
  function artistBack(){
    if(detailMode&&detailMode!=='results')return clearDetail();
    const prior=artistStack.pop();
    if(prior){
      restoring=true;const pending=viewArtist(prior.a.artist,prior.a);restoring=false;
      const v=currentArtistView;
      Promise.allSettled([pending,v.albumRequest]).then(()=>{if(!signal.aborted&&v===currentArtistView){if(prior.mode){detail(prior.mode);detailY=prior.y0}restoreY(prior.y)}});
      return;
    }
    const dest=insideReturn, dialogY=artistLibraryScroll;artistLibraryScroll=null;
    closeArtistProfile();
    if(returnToHits){returnToHits=false;detail('results');detailY=hitsY}
    if(dest)switchTab(dest.tab);
    restoreY(dest?.y??returnY);
    if(dest?.tab==='playlists'&&dialogY!==null)showSavedArtists(dialogY);
  }
  const oldBack=back.onclick;back.onclick=artistBack;
  const fullBar=put(searchTab,'<div class="td td-subbar" hidden><button class="round" aria-label="Назад">'+icon('back')+'</button><strong></strong></div>','afterbegin');
  fullBar.firstChild.onclick=()=>clearDetail();
  function detail(mode){
    remember('detail');detailY=scrollY;detailMode=mode;
    fullBar.hidden=false;
    fullBar.lastChild.textContent=mode==='results'?'Все результаты':mode==='albums'?'Все альбомы':'Все треки';
    profile.classList.toggle('td-albums',mode==='albums');showAllTracks(mode==='tracks');
    if(mode==='albums'&&currentArtistView){
      const view=currentArtistView;view.albumExpanded=true;
      if(view.albums)renderArtistAlbumList(view);
      if(!view.localAlbumsLoaded)loadArtistAlbums(view);
    }
    searchTab.classList.add('td-focus');resultsRoot.classList.toggle('td-full',mode==='results');
    scrollTo(0,0);arrive(searchTab);
  }
  function clearDetail(restore=true){
    if(!detailMode)return;
    if(detailMode==='albums'&&currentArtistView){
      const view=currentArtistView;view.albumExpanded=false;
      if(view.albums)renderArtistAlbumList(view);
    }
    showAllTracks(false);profile.classList.remove('td-albums');searchTab.classList.remove('td-focus');resultsRoot.classList.remove('td-full');
    detailMode='';fullBar.hidden=true;if(restore)restoreY(detailY);
  }
  const allAlbums=document.createElement('button');allAlbums.textContent='Все альбомы ›';allAlbums.onclick=()=>detail('albums');releaseTitle.append(allAlbums);
  function arrive(el){motion(el,[{opacity:.35,transform:'translateX(26px)'},{opacity:1,transform:'none'}],285)}
  function albumClosed(restore){
    if(currentArtistView&&!currentArtistView.profile)currentArtistView=null;
    const goBack=fromLibrary&&restore;fromLibrary=false;
    const dialogY=savedAlbumDialogY;savedAlbumDialogY=null;
    if(goBack)queueMicrotask(()=>{
      if(signal.aborted)return;
      switchTab('playlists');restoreY(scenes.get('album')?.y??0);
      if(dialogY!==null)showSavedAlbums(dialogY);
    });
  }
  function backAction(){
    if($('#full-player.show'))return closeFullPlayer;
    if(activeTab==='search'){
      if(currentArtistView?.albumView)return ()=>closeArtistAlbum();
      if(detailMode)return ()=>clearDetail();
      if(profile.style.display==='block')return artistBack;
      if(showAllArtists)return toggleAllArtists;
      if(input.value)return resetSearch;
    }
    if(activeTab==='playlists'&&$('#playlist-controls').hidden)return listBack;
    if(activeTab==='market'||activeTab==='admin')return ()=>switchTab('profile');
    if(activeTab==='profile')return ()=>switchTab(previousTab);
    return null;
  }
  function button(k,label,fn){
    const b=document.createElement('button');b.type='button';b.className='round';b.setAttribute('aria-label',label);b.innerHTML=icon(k);b.onclick=fn;return b;
  }
  function sticky(label,close,menu,find){
    const bar=document.createElement('div');bar.className='td td-stick';
    const name=document.createElement('strong');name.textContent=label;
    const inlineBack=button('back','Назад',close);inlineBack.classList.add('td-inline-back');
    bar.append(inlineBack,name);
    if(find)bar.append(button('find','Поиск внутри',find));
    const compact=document.createElement('span');compact.className='td-controls-compact';
    compact.append(button('more','Действия',menu));bar.append(compact);
    return bar;
  }
  let scrollFrame=0;
  const foldByBar=new WeakMap();
  function updateScroll(){
    if(scrollFrame)return;
    scrollFrame=requestAnimationFrame(()=>{
      scrollFrame=0;
      if(signal.aborted)return;
      const container=$('.tab-content.active');
      const bar=container?.querySelector('.td-stick');
      if(!bar||!bar.getClientRects().length)return;
      const root=bar.parentElement;
      const progress=Math.min(1,Math.max(0,scrollY/Math.max(145,Math.min(innerWidth*.59,285))));
      const rounded=progress.toFixed(3);
      if(foldByBar.get(bar)===rounded)return;
      // Fade the complete header in with the scroll, before rows reach it.
      const t=clamp(progress/.68,0,1);
      const veil=t*t*(3-2*t);
      bar.style.setProperty('--veil',veil.toFixed(3));
      foldByBar.set(bar,rounded);
      // Do not change an inherited custom property on the ancestor of every row.
      bar.style.setProperty('--fold',rounded);
      for(const heading of root.children){
        if(heading.matches('.td-art,.td-heart,h2,.td-pl-tools,div:not(#pl-tracks):has([data-owned-playlist-title])')){
          heading.style.setProperty('--fold',rounded);
          if(heading.classList.contains('td-heart'))heading.style.setProperty('--heart-alpha',(1-veil).toFixed(3));
        }
      }
      bar.classList.toggle('compact',progress>.69);
    });
  }
  on(window,'scroll',updateScroll);on(window,'resize',updateScroll);
  const albumAPI='/api/tide/albums';
  let albumRead,albumMutation=Promise.resolve(),likedError=false;
  function syncAlbums(change){
    async function request(){
      try{
        const data=await checkedApi(albumAPI,change?{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(change),signal}:{signal});
        if(signal.aborted||!Array.isArray(data.albums))return false;
        records.splice(0,records.length,...data.albums);likedError=false;paintAlbum();
        return true;
      }catch{
        if(!signal.aborted){likedError=true;if(change)showToast('Не удалось обновить избранные альбомы',true)}
        return false;
      }
    }
    if(change){
      albumMutation=Promise.all([albumRead,albumMutation]).then(request);
      return albumMutation;
    }
    if(!albumRead)albumRead=albumMutation.then(request).finally(()=>{albumRead=null});
    return albumRead;
  }
  let savedAlbumDialogY=null;
  function openFavorite(a,collectionY=null){
    const libraryOrigin=activeTab==='playlists';remember('album');
    savedAlbumDialogY=libraryOrigin?collectionY:null;
    switchTab('search');resetSearch();
    fromLibrary=libraryOrigin;
    const view={name:a.artist,external:!!a.external,albumView:null,tideLibraryOrigin:true};
    currentArtistView=view;
    openArtistAlbum(view,a.id,null,a.source);
  }
  function paintAlbum(){
    const b=$('#td-like-album');
    if(b)b.setAttribute('aria-pressed',String(records.some(a=>catalogAlbumKey({...a,album_id:a.id})===b.dataset.key)));
  }
  function albumMenu(ctx,queue){
    sheet(ctx.title);
    action('Поделиться',async()=>{
      const payload=encodeURIComponent(JSON.stringify([String(ctx.id),ctx.source,ctx.artist,!!ctx.external])).replace(/%([0-9A-F]{2})/g,(_,n)=>String.fromCharCode(parseInt(n,16)));
      const param='rel_'+btoa(payload).replaceAll('+','-').replaceAll('/','_').replace(/=+$/,'');
      if(param.length>512)return showToast('Слишком длинная ссылка',true);
      const url='https://t.me/'+botUsername+'/app?startapp='+param;
      try{
        if(tg.openTelegramLink)tg.openTelegramLink('https://t.me/share/url?url='+encodeURIComponent(url)+'&text='+encodeURIComponent(ctx.artist+' — '+ctx.title));
        else{await navigator.clipboard.writeText(url);showToast('Ссылка скопирована')}
      }catch{showToast('Не удалось поделиться',true)}
    },'user');
    function insert(next){
      if(!queue.length)return showToast('Нет доступных треков');
      modal.close();
      if(!audioQueue.length)return playArtistQueue(queue,0);
      const i=next?currentAudioIndex+1:audioQueue.length;
      audioQueue.splice(i,0,...queue);
      shuffleHistory=shuffleHistory.map(n=>n>=i?n+queue.length:n);
      reconsiderNextPreparation();savePlayerSnapshot();showToast('Альбом добавлен в очередь');
    }
    action('Играть следующим',()=>insert(true),'next');action('Добавить в очередь',()=>insert(false),'queue');
  }
  function release(content,ctx,queue,view){
    const openMenu=()=>albumMenu(ctx,queue);
    const bar=sticky(ctx.title,()=>closeArtistAlbum(),openMenu);
    const hero=document.createElement('section');hero.className='td td-art';
    const img=new Image();img.alt='';setCatalogArtwork(img,[large(ctx.coverUrl),ctx.coverUrl]);
    img.addEventListener('load',()=>hero.style.setProperty('--art','url('+JSON.stringify(img.src)+')'));
    const artist=document.createElement('button');artist.textContent=ctx.artist+' ›';
    artist.onclick=()=>{fromLibrary=false;closeArtistAlbum();if(!view.profile)viewArtist(ctx.artist,{artist:ctx.artist,external:ctx.external})};
    hero.append(img,content.querySelector('h2'),artist);
    const year=content.querySelector('.artist-album-meta');if(year)hero.append(year);
    const controls=document.createElement('div');controls.className='td td-buttons';
    const like=button('heart','Нравится',async()=>{
      like.disabled=true;
      await syncAlbums({id:String(ctx.id),source:ctx.source||'yandex',title:ctx.title,artist:ctx.artist,external:!!ctx.external,liked:like.getAttribute('aria-pressed')!=='true'});
      like.disabled=false;motion(like,[{scale:.85},{scale:1.13},{scale:1}],250);
    });
    like.id='td-like-album';like.dataset.key=catalogAlbumKey({...ctx,album_id:ctx.id});
    const play=button('play','Слушать',()=>playArtistQueue(queue,0,null,{kind:'album',id:ctx.id,view}));
    play.append('Слушать');play.classList.add('td-primary-listen');play.disabled=!queue.length;
    const compactPlay=button('play','Слушать',()=>play.click());compactPlay.disabled=play.disabled;
    bar.querySelector('.td-controls-compact').prepend(compactPlay);
    controls.append(like,play,button('more','Действия',openMenu));hero.append(controls);content.prepend(bar,hero);
    paintAlbum();motion(content,[{opacity:.55},{opacity:1}],220);updateScroll();
    const addOthers=items=>{
      if(!bar.isConnected||signal.aborted)return;
      const rail=document.createElement('div');rail.className='td rail td-covers';
      for(const a of items.filter(x=>catalogAlbumKey(x)!==like.dataset.key).slice(0,10)){
        const b=searchCatalogCard(a,'album',()=>openArtistAlbum(view,a.album_id,null,a.source));
        rail.append(b);
      }
      if(rail.childElementCount)content.append(line('Другие альбомы'),rail);
      // Related portraits belong on the artist overview, not as a second gallery inside an album.
    };
    if(view.albums)addOthers(view.albums);
    else checkedApi(artistEndpoint(view,'artist_albums'),{signal}).then(d=>addOthers(d.albums||[])).catch(()=>{});
  }
  function listBack(){
    plList.querySelector('input[type=search]')?.blur();
    plList.classList.remove('td-filter');
    const y=scenes.get('library')?.y||0;
    Promise.resolve(loadPlaylists()).then(()=>{if(activeTab==='playlists'&&!$('#playlist-controls').hidden)restoreY(y)});
  }
  function decorateList(list){
    const container=list.parentElement,field=container.querySelector('input[type=search]');
    const liked=!!container.querySelector('#liked-search');
    const name=container.querySelector('h2')?.textContent.replace('❤️','').trim()||'Плейлист';
    plList.classList.remove('td-filter');
    const openMenu=()=>{const info=container.tideInfo||{};openActionModal(liked?'liked':info.id||list.dataset.playlistId,name,!!info.is_public,!!info.original_playlist_id)};
    const bar=sticky(name,listBack,openMenu,()=>{
      if(!field)return;
      if(!field.hidden){closeFilter();return}
      searchScroll=scrollY;
      plList.classList.add('td-filter');
      field.hidden=false;
      findButton.innerHTML=icon('close');findButton.setAttribute('aria-label','Закрыть поиск');
      field.focus({preventScroll:true});
    });
    const findButton=bar.querySelector('[aria-label="Поиск внутри"]');
    function closeFilter(){
      findButton.innerHTML=icon('find');findButton.setAttribute('aria-label','Поиск внутри');
      field.blur();field.hidden=true;plList.classList.remove('td-filter');
      if(field.value){field.value='';field.dispatchEvent(new Event('input'));restoreY(searchScroll)}
    }
    if(field){
      field.hidden=true;bar.querySelector('strong').after(field);
      field.addEventListener('keydown',e=>{if(e.key==='Escape'){e.preventDefault();closeFilter()}});
      field.addEventListener('input',()=>{
        if(field.value){
          const offset=list.getBoundingClientRect().top-bar.getBoundingClientRect().bottom-8;
          scrollBy({top:offset,behavior:'instant'});
        }else restoreY(searchScroll);
      });
    }
    const actions=container.querySelector('.td-pl-tools');
    const play=actions.querySelector('.big');
    bar.querySelector('.td-controls-compact').prepend(button('play','Слушать',()=>play.click()));
    actions.append(button('more','Действия',openMenu));
    bar.style.order='-5';container.prepend(bar);
    if(liked){
      container.classList.add('td-stable-list');
      const heart=document.createElement('div');heart.className='td td-heart';heart.innerHTML=icon('heart').replace('<path','<defs><radialGradient id="td-heart-paint" cx=".72" cy=".2" r=".92"><stop stop-color="#ffe4ce"/><stop offset=".32" stop-color="#ff808b"/><stop offset=".72" stop-color="#da326d"/><stop offset="1" stop-color="#691b53"/></radialGradient></defs><path');heart.style.order='-3';bar.after(heart);
    }

    if(activeTab==='playlists')scrollTo(0,0);
    if(!liked)motion(container,[{opacity:.55},{opacity:1}],220);
    updateScroll();
  }
  function expandCover(){
    const small=$('#player-cover').getBoundingClientRect();
    const y=small.top+small.height/2-innerHeight*.37;
    motion(cover,[{opacity:.35,transform:'translate('+(small.left-innerWidth*.35)+'px,'+y+'px) scale(.19)'},{opacity:1,transform:'none'}],395);
  }
  const mini=$('#player-bar'),topRow=mini.querySelector('.player-top');
  const viewport=document.createElement('div'),miniStrip=document.createElement('div');
  viewport.className='td-slide-window';miniStrip.className='td-slide-row';
  topRow.prepend(viewport);viewport.append(miniStrip);miniStrip.append($('#player-cover'),topRow.querySelector('.player-info'));
  undo.push(()=>{
    viewport.replaceWith(...miniStrip.childNodes);origin?.peek?.remove();
    if(origin?.axis==='y')restorePlayerDrag(origin,false);
    origin=null;coverPreviews.clear();art.style.translate='';
  });
  let dragMini=null,blockClick=0;
  on(mini,'pointerdown',e=>{
    if(!e.isPrimary||e.target.closest('button,.player-progress-container,input'))return;
    dragMini={x:e.clientX,y:e.clientY,id:e.pointerId};
  });
  on(mini,'pointermove',e=>{
    const d=dragMini;if(!d||e.pointerId!==d.id)return;
    const dx=e.clientX-d.x,dy=e.clientY-d.y;
    if(!d.active&&Math.abs(dx)<9)return;
    if(!d.active&&Math.abs(dy)>Math.abs(dx)){dragMini=null;return}
    if(!d.active){d.active=true;mini.setPointerCapture(e.pointerId);d.queue=audioQueue;d.index=currentAudioIndex}
    miniStrip.style.translate=dx+'px 0';
    if(Math.sign(dx)!==d.dir){
      d.dir=Math.sign(dx);d.preview?.remove();
      const neighbor=adjacent(d.dir);
      d.preview=null;if(!neighbor)return;
      const peek=document.createElement('div');peek.className='td td-peek';peek.setAttribute('aria-hidden','true');
      const img=new Image();setCatalogArtwork(img,trackCardArtwork(neighbor));
      peek.append(img,document.createTextNode(neighbor.title));peek.style.left=(-d.dir*100)+'%';
      viewport.append(peek);d.preview=peek;
    }
    if(d.preview)d.preview.style.translate=dx+'px 0';
  });
  function dropMini(e){
    if(e.type==='lostpointercapture'&&e.target!==mini)return;
    const d=dragMini;if(!d||e.pointerId!==d.id)return;dragMini=null;
    if(!d.active)return;
    const dx=e.clientX-d.x;blockClick=performance.now()+360;d.preview?.remove();miniStrip.style.translate='';
    const commit=e.type==='pointerup'&&d.queue===audioQueue&&d.index===currentAudioIndex&&Math.abs(dx)>Math.min(74,mini.clientWidth*.19);
    if(commit)dx<0?playNextTrack():playPrevTrack(true);
    motion(miniStrip,[{translate:(commit?-Math.sign(dx)*68:dx)+'px 0',opacity:commit?.45:1},{translate:'0px 0',opacity:1}],225);
  }
  for(const event of ['pointerup','pointercancel','lostpointercapture'])on(mini,event,dropMini);
  on(mini,'click',e=>{if(performance.now()<blockClick&&!e.target.closest('button')){e.preventDefault();e.stopImmediatePropagation()}},true);
  on(document,'playing',e=>{if(e.target===audio())motion($('#fp-cover'),[{scale:.94},{scale:1}],380)},true);
  on(document,'pause',e=>{if(e.target===audio())body.classList.remove('td-playing')},true);
  on(document,'playing',e=>{if(e.target===audio())body.classList.add('td-playing')},true);
  // A sheet takes over a downward pull only after its own scroller reaches the top.
  const overlays='.modal-overlay.show,#settings-modal.show,dialog[open]';
  let locked=false,edge=null,pan=null;
  const root=document.documentElement;
  const nativeBack=tg.initData&&typeof tg.BackButton?.show==='function'&&typeof tg.BackButton?.hide==='function'&&
    typeof tg.BackButton?.onClick==='function'&&typeof tg.BackButton?.offClick==='function'&&
    (typeof tg.isVersionAtLeast!=='function'||tg.isVersionAtLeast('6.1')) ? tg.BackButton:null;
  const webBack=button('back','Назад',()=>closeTop());
  webBack.id='td-web-back';webBack.classList.add('td');webBack.hidden=true;
  body.append(webBack);body.classList.add('td-unified-back');body.classList.toggle('td-native-back',!!nativeBack);
  let shownNativeBack=null;
  function lock(){
    const active=!!$(overlays);if(active!==locked){locked=active;root.classList.toggle('tide-lock',active)}
    const action=backAction();
    const showNative=Boolean(active||action);
    if(nativeBack&&shownNativeBack!==showNative){
      shownNativeBack=showNative;
      if(showNative)nativeBack.show();else nativeBack.hide()
    }
    webBack.hidden=Boolean(nativeBack||active||!action||$('#full-player.show'));
    body.classList.toggle('td-web-back',!webBack.hidden);
  }
  const locks=new MutationObserver(lock);
  for(const el of document.querySelectorAll('.modal-overlay,#settings-modal,dialog,.tab-content,#artist-profile-container,#playlist-controls,#full-player'))locks.observe(el,{attributes:true,attributeFilter:['class','hidden','open','style']});
  const sheets=new Map();
  for(const [id,close] of [['action-modal',closeActionModal],['playlist-picker-modal',closePlaylistModal],['track-sheet-modal',closeTrackSheet],['stats-modal',closeStats],['settings-modal',closeSettings]]){
    const panel=id==='settings-modal'?$('#settings-modal'):$('#'+id+' .modal-content');
    const handle=panel.querySelector('.new-settings-handle,.modal-close-btn + div');
    handle?.classList.add('td-grip');undo.push(()=>handle?.classList.remove('td-grip'));
    sheets.set(panel,close);
  }
  for(const el of document.querySelectorAll('dialog'))sheets.set(el,()=>el.close());
  function closeTop(){
    const dialog=$('dialog[open]');if(dialog){dialog.close();return}
    for(const [panel,close] of sheets)if(panel.closest(overlays)){close();return}
    backAction()?.();
  }
  nativeBack?.onClick(closeTop);
  on(input,'input',()=>queueMicrotask(()=>{if(!signal.aborted)lock()}));
  on(document,'keydown',event=>{
    if(event.key!=='Escape'||event.defaultPrevented||$('dialog[open]'))return;
    if($(overlays)||backAction()){event.preventDefault();closeTop()}
  });
  function finishPan(cancel){
    const d=pan||edge;pan=edge=null;if(!d)return;
    const x=d.value||0;
    if(d.light){
      d.indicator?.remove();
      if(!cancel&&x>d.threshold&&d.tab===activeTab&&!signal.aborted)d.close();
      return;
    }
    d.el.style.translate='';
    if(!x){d.layer?.remove();return}
    const shouldClose=!cancel&&(x>d.threshold||x>35&&x/(performance.now()-d.start)>.55);
    if(d.layer){
      const end=shouldClose?innerWidth:0,ms=reduced.matches||body.classList.contains('less')?0:shouldClose?170:210;
      const timing={duration:ms,easing:'cubic-bezier(.2,.72,.24,1)',fill:'forwards'};
      const slide=d.el.animate([{translate:x+'px 0'},{translate:end+'px 0'}],timing);
      d.layer.animate([{clipPath:d.layer.style.clipPath},{clipPath:'inset(0 '+(innerWidth-end)+'px 0 0)'}],timing);
      d.surface.animate([{transform:d.surface.style.transform,opacity:d.surface.style.opacity},{transform:'translateX('+((end-innerWidth)*.19)+'px)',opacity:shouldClose?1:.76}],timing);
      slide.finished.then(()=>{
        if(shouldClose&&!signal.aborted&&d.tab===activeTab&&activeScene===d.layer)d.close();
      }).catch(()=>{}).finally(()=>{
        slide.cancel();requestAnimationFrame(()=>{d.layer.remove();if(activeScene===d.layer)activeScene=null});
      });
      return;
    }
    if(shouldClose){
      if(d.vertical){d.close();return}
      if(reduced.matches||body.classList.contains('less')){d.close();return}
      d.el.animate([{translate:x+'px 0'},{translate:innerWidth+'px 0'}],{duration:155,easing:'ease-out'}).finished.then(()=>{if(!signal.aborted&&d.tab===activeTab)d.close()}).catch(()=>{});
    }else motion(d.el,[{translate:d.vertical?'0 '+x+'px':x+'px 0'},{translate:'0 0'}],215);
  }
  on(document,'touchstart',e=>{
    if(e.touches.length!==1){finishPan(true);return}
    const t=e.touches[0],target=e.target;
    if(target.closest('input,textarea,select,[role=slider],.fp-progress-bar,.player-progress-container,#tide-nav,#player-bar,.fp-cover-container,#full-player .fp-header'))return;
    const el=target.closest('.modal-content,#settings-modal,dialog');
    const start={el,start:performance.now(),x:t.clientX,y:t.clientY,tab:activeTab};
    if(sheets.has(el)){pan={...start,close:sheets.get(el),threshold:75,vertical:true};return}
    const close=backAction();
    if(!close||locked||activeScene||editing(document.activeElement)||(reading&&fullPlayer.classList.contains('show')))return;
    if(t.clientX>=28){
      for(let node=target;node&&node!==body;node=node.parentElement){
        if(node.scrollWidth>node.clientWidth+2&&/auto|scroll/.test(getComputedStyle(node).overflowX))return;
      }
    }
    const screen=$('#full-player.show')||$('.tab-content.active');
    if(screen)edge={...start,el:screen,close,light:activeTab==='playlists'||screen.scrollHeight>innerHeight*3,threshold:Math.min(115,innerWidth*.28)};
  },true);
  document.addEventListener('touchmove',e=>{
    const d=pan||edge;
    if(!d){if(locked&&!e.target.closest('.modal-content,#settings-modal,dialog')&&e.cancelable)e.preventDefault();return}
    const t=e.touches[0],dy=t.clientY-d.y,dx=t.clientX-d.x;
    if(!d.value&&Math.max(Math.abs(dx),Math.abs(dy))<(d.vertical?5:12))return;
    if(!d.vertical&&!d.attempted&&(dx<=0||dx<Math.abs(dy)*1.5||!e.cancelable)){finishPan(true);return}
    if(!d.value&&Math.abs(d.vertical?dx:dy)>Math.abs(d.vertical?dy:dx)){finishPan(true);return}
    if(d.vertical&&!d.value){
      for(let node=e.target;node&&node!==d.el.parentElement;node=node.parentElement){
        if(node.scrollTop>1){d.y=t.clientY;return}
      }
      if(dy<0){d.y=t.clientY;return}
    }
    if(e.cancelable)e.preventDefault();
    if(d.light){
      if(!d.indicator){
        d.attempted=true;
        const arrow=d.indicator=document.createElement('div');
        arrow.className='td-back-progress';arrow.innerHTML=icon('back');arrow.setAttribute('aria-hidden','true');
        arrow.style.top=clamp(d.y-22,50,innerHeight-80)+'px';body.append(arrow);
      }
      d.value=Math.max(0,dx);
      const fraction=Math.min(1,d.value/d.threshold);
      d.indicator.style.transform='translateX('+(-44+56*fraction)+'px)';
      d.indicator.style.opacity=.45+.55*fraction;
      return;
    }
    if(!d.vertical&&dx>0&&!d.attempted){d.attempted=true;reveal(d)}
    if(!d.vertical)expose(d,Math.max(0,dx));
    d.value=Math.max(0,d.vertical?dy:dx);d.el.style.translate=d.vertical?'0 '+d.value+'px':d.value+'px 0';
  },{signal,capture:true,passive:false});
  on(window,'blur',()=>finishPan(true));
  on(document,'touchend',()=>finishPan(false),true);on(document,'touchcancel',()=>finishPan(true),true);
  on(document,'click',e=>{
    if(e.target.matches('dialog[open]')){
      const r=e.target.getBoundingClientRect();if(e.clientY<r.top||e.clientY>r.bottom||e.clientX<r.left||e.clientX>r.right)e.target.close();
    }
  },true);
  undo.push(()=>{
    finishPan(true);activeScene?.remove();scenes.clear();locks.disconnect();cancelAnimationFrame(scrollFrame);root.classList.remove('tide-lock');
    nativeBack?.offClick(closeTop);nativeBack?.hide();webBack.remove();
    body.classList.remove('td-playing','td-keyboard','td-native-back','td-unified-back','td-web-back');searchTab.classList.remove('td-focus','td-charts');
    profile.classList.remove('td-albums');back.onclick=oldBack;
    plList.classList.remove('td-filter');plList.querySelectorAll('.td-stick,.td-heart').forEach(el=>el.remove());
    plList.querySelectorAll('input[type=search]').forEach(el=>el.style.removeProperty('order'));
    dragMini?.preview?.remove();topRow.style.translate='';
    if(resultsRoot.querySelector('.td-hits')){resultsRoot.replaceChildren();if(input.value)queueMicrotask(()=>{if(!currentArtistView)searchMusic()})}
    if($('#artist-album-content .td-stick'))closeArtistAlbum(false);
  });
  playlistTools();syncAlbums();lock();
  const launch=tg.initDataUnsafe?.start_param||'';
  if(/^rel_[\w-]{1,508}$/.test(launch)){
    try{
      const [id,source,artist,external]=JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(launch.slice(4).replaceAll('-','+').replaceAll('_','/')),c=>c.charCodeAt(0))));
      if(typeof id==='string'&&typeof artist==='string'&&['yandex','yandex_live','vk'].includes(source))
        queueMicrotask(()=>{if(!signal.aborted)openFavorite({id,source,artist,external})});
    }catch{}
  }
  // SVG filters on backdrop-filter are not consistently rendered by WKWebView.
  // Filter an aligned copy of the active view instead. The PNG is a signed
  // displacement field: red and green encode the horizontal and vertical normal.
  const opticalLayers=new Map(), opticalPad=18;
  const opticalWebKit=/AppleWebKit\//.test(navigator.userAgent)&&!/(Chrome|Chromium|Edg|OPR)\//.test(navigator.userAgent);
  let opticalFrame=0,opticalSequence=0,opticalTab=null,opticalDirty=true,opticalObserver;
  function displacementMap(width,height,radius){
    const canvas=document.createElement('canvas');canvas.width=width;canvas.height=height;
    const ctx=canvas.getContext('2d');if(!ctx)return null;
    const image=ctx.createImageData(width,height),pixels=image.data;
    const halfWidth=width/2-opticalPad,halfHeight=height/2-opticalPad;
    const r=Math.min(radius,halfWidth,halfHeight),edge=20;
    for(let y=0;y<height;y++)for(let x=0;x<width;x++){
      const dx=x+.5-width/2,dy=y+.5-height/2;
      const qx=Math.abs(dx)-halfWidth+r,qy=Math.abs(dy)-halfHeight+r;
      const ox=Math.max(qx,0),oy=Math.max(qy,0),length=Math.hypot(ox,oy);
      const distance=length+Math.min(Math.max(qx,qy),0)-r;
      let nx=0,ny=0;
      if(length>0){nx=ox/length*Math.sign(dx);ny=oy/length*Math.sign(dy)}
      else if(qx>qy)nx=Math.sign(dx);else ny=Math.sign(dy);
      // Bend light towards the centre and taper to zero away from the bevel.
      const t=Math.max(0,Math.min(1,-distance/edge));
      const amount=distance<=0&&distance>=-edge?Math.sin(Math.PI*t)*.24:0;
      const i=(y*width+x)*4;
      pixels[i]=128-Math.round(nx*amount*255);pixels[i+1]=128-Math.round(ny*amount*255);pixels[i+2]=128;pixels[i+3]=255;
    }
    ctx.putImageData(image,0,0);return canvas.toDataURL('image/png');
  }
  function removeOptical(target){
    const layer=opticalLayers.get(target);if(!layer)return;
    layer.host.remove();target.classList.remove('td-optical-ready');opticalLayers.delete(target);
  }
  function makeOptical(target){
    const host=document.createElement('div');host.className='td-optical';host.inert=true;host.setAttribute('aria-hidden','true');
    const shadow=host.attachShadow({mode:'open'}),skin=document.createElement('style');
    sceneCSS??=Array.from(document.querySelectorAll('style'),s=>s.textContent).join('\n');
    skin.textContent=sceneCSS+'\nbody.tide *,body.tide .tab-content.active{animation:none!important;transition:none!important}';
    const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),defs=document.createElementNS(ns,'defs');
    const filter=document.createElementNS(ns,'filter'),map=document.createElementNS(ns,'feImage'),warp=document.createElementNS(ns,'feDisplacementMap');
    svg.setAttribute('aria-hidden','true');svg.style.cssText='position:absolute;width:0;height:0;pointer-events:none';
    const id='td-refract-'+(++opticalSequence);filter.id=id;
    filter.setAttribute('filterUnits','userSpaceOnUse');filter.setAttribute('primitiveUnits','userSpaceOnUse');
    filter.setAttribute('color-interpolation-filters','sRGB');filter.setAttribute('x','0');filter.setAttribute('y','0');
    map.setAttribute('x','0');map.setAttribute('y','0');map.setAttribute('preserveAspectRatio','none');map.setAttribute('result','normals');
    warp.setAttribute('in','SourceGraphic');warp.setAttribute('in2','normals');warp.setAttribute('scale','24');warp.setAttribute('xChannelSelector','R');warp.setAttribute('yChannelSelector','G');
    filter.append(map,warp);defs.append(filter);svg.append(defs);
    const plane=document.createElement('div');plane.style.cssText='position:absolute;overflow:hidden;pointer-events:none;filter:url(#'+id+') blur(1.15px) brightness(.84) saturate(1.16)';
    const surface=body.cloneNode(false);surface.removeAttribute('id');surface.style.cssText='position:absolute;margin:0;padding:0;overflow:hidden;display:block;pointer-events:none;';
    plane.append(surface);shadow.append(skin,svg,plane);target.prepend(host);
    const layer={host,filter,map,plane,surface,copy:null,key:'',y:NaN,geometry:''};opticalLayers.set(target,layer);
    return layer;
  }
  function updateOptical(){
    opticalFrame=0;
    if(signal.aborted||document.hidden)return;
    const tab=$('.tab-content.active');
    const stable=tab?.querySelector('.td-stable-list #pl-tracks');
    const lite=!!stable&&(opticalWebKit||stable.childElementCount>=120);
    body.classList.toggle('td-optical-lite',lite);
    const allowed=tab&&body.classList.contains('tide')&&!body.classList.contains('solid')&&!lite&&typeof SVGFEImageElement!=='undefined';
    const targets=allowed?[nav,lens]:[];
    for(const target of opticalLayers.keys())if(!targets.includes(target))removeOptical(target);
    // Keep an eye on DOM transitions even in lite mode, so closing the list
    // restores refraction without requiring an extra scroll or resize.
    if(tab!==opticalTab){
      opticalObserver?.disconnect();opticalTab=tab;opticalDirty=true;
      if(tab){
        opticalObserver=new MutationObserver(()=>{opticalDirty=true;scheduleOptical()});
        opticalObserver.observe(tab,{subtree:true,childList:true,attributes:true,attributeFilter:['class','hidden','src','aria-pressed']});
      }
    }
    if(!allowed)return;
    const rect=tab.getBoundingClientRect(),scroll=window.scrollY,background=getComputedStyle(body).background;
    // Read both live rectangles before mutating either clone or the lens.
    const measured=targets.map(target=>({target,box:target.getBoundingClientRect(),radius:parseFloat(getComputedStyle(target).borderTopLeftRadius)||20}));
    const band={top:Math.floor((Math.min(...measured.map(({box})=>box.top))-170)/64)*64,
      bottom:Math.ceil((Math.max(...measured.map(({box})=>box.bottom))+170)/64)*64};
    const bandKey=band.top+','+band.bottom;
    let snapshot;
    for(const {target,box,radius} of measured){
      if(box.width<10||box.height<10||box.bottom<0||box.top>innerHeight){removeOptical(target);continue}
      try{
        const layer=opticalLayers.get(target)||makeOptical(target);
        const width=Math.ceil(box.width)+opticalPad*2,height=Math.ceil(box.height)+opticalPad*2;
        const geometry=width+','+height+','+radius;
        if(layer.geometry!==geometry){
          const url=displacementMap(width,height,radius);if(!url)throw Error('No displacement map');
          layer.geometry=geometry;layer.filter.setAttribute('width',width);layer.filter.setAttribute('height',height);
          layer.map.setAttribute('width',width);layer.map.setAttribute('height',height);layer.map.setAttribute('href',url);layer.map.setAttributeNS('http://www.w3.org/1999/xlink','href',url);
          Object.assign(layer.plane.style,{left:-opticalPad+'px',top:-opticalPad+'px',width:width+'px',height:height+'px'});
        }
        if(!layer.copy||opticalDirty||layer.key!==tab.id||layer.bandKey!==bandKey||Math.abs(scroll-layer.y)>120){
          // The pane only samples the dock's vertical band, plus enough overscan
          // to cover the next 120px of scroll and the padded SVG filter.
          snapshot??=duplicateScene(tab,band);
          const copy=snapshot.used?snapshot.copy.cloneNode(true):snapshot.copy;
          snapshot.used=true;layer.copy=copy;layer.key=tab.id;layer.y=scroll;layer.bandKey=bandKey;layer.scenePosition='';
          layer.surface.className=body.className;layer.surface.dataset.theme=body.dataset.theme||'';
          layer.surface.replaceChildren(copy);
          copy.querySelectorAll(snapshot.rails).forEach((el,i)=>el.scrollLeft=snapshot.offsets[i]||0);
        }
        const surfacePosition=[innerWidth,innerHeight,box.left,box.top,background].join(',');
        if(layer.surfacePosition!==surfacePosition){
          layer.surfacePosition=surfacePosition;
          Object.assign(layer.surface.style,{width:innerWidth+'px',height:innerHeight+'px',left:(opticalPad-box.left)+'px',top:(opticalPad-box.top)+'px',background,backgroundAttachment:'scroll'});
        }
        const scenePosition=[rect.top,rect.left,rect.width].join(',');
        if(layer.scenePosition!==scenePosition){
          layer.scenePosition=scenePosition;
          Object.assign(layer.copy.style,{position:'absolute',top:rect.top+'px',left:rect.left+'px',width:rect.width+'px',margin:'0'});
        }
        // WebKit can cache CSS filter output when only the sampled scene moves.
        const sample=[box.left,box.top,rect.top,rect.left,geometry].map(v=>typeof v==='number'?Math.round(v):v).join(',');
        if(opticalWebKit&&(opticalDirty||layer.sample!==sample)){
          const id='td-refract-'+(++opticalSequence);layer.filter.id=id;
          layer.plane.style.filter='url(#'+id+') blur(1.15px) brightness(.84) saturate(1.16)';
        }
        layer.sample=sample;
        target.classList.add('td-optical-ready');
      }catch{removeOptical(target)}
    }
    opticalDirty=false;
  }
  function scheduleOptical(){if(!opticalFrame&&!signal.aborted)opticalFrame=requestAnimationFrame(updateOptical)}
  const opticalState=new MutationObserver(scheduleOptical);
  for(const el of [body,...document.querySelectorAll('.tab-content')])opticalState.observe(el,{attributes:true,attributeFilter:['class','open','data-theme','hidden']});
  on(window,'resize',scheduleOptical);on(document,'scroll',scheduleOptical,true);on(document,'visibilitychange',scheduleOptical);
  on(document,'transitionend',scheduleOptical,true);on(document,'animationend',scheduleOptical,true);
  undo.push(()=>{body.classList.remove('td-optical-lite');opticalState.disconnect();opticalObserver?.disconnect();cancelAnimationFrame(opticalFrame);for(const target of opticalLayers.keys())removeOptical(target)});
  scheduleOptical();
  document.head.append(style);nodes.push(style);
  delete body.dataset.design;body.classList.add('tide');hints();
  return {
    remember,artists,ask,unique,ranked,searchArtists,moderateArtists,artwork,artistArt,query,entities,results,leaving,beforeArtist,artistClosed,albumClosed,
    changed(name){
      const next=Math.max(0,tabsByName.indexOf(name));
      body.style.setProperty('--td-shift',Math.sign(next-tab)*18+'px');
      clearTimeout(timer);
      tab=Math.max(0,tabsByName.indexOf(name));settle();
      if(name==='home'){feed();scheduleWavePreparation()}updateScroll();
    },
    listened(track,request,attemptId){
      if(track?.is_trailer||!track||request!==playbackRequest||request===lastListenRequest)return;
      if(!track.playback_ticket&&!track.id)return;
      lastListenRequest=request;
      local=[track,...local.filter(t=>key(t)!==key(track))].slice(0,30);
      recent();
      const data=track.playback_ticket?{ticket:track.playback_ticket}:{track_id:track.id};
      data.attempt_id = attemptId || playbackRunId();
      const event={payload:{...data,started_ms:Date.now()},retry:0,inFlight:false,timer:0};
      historyWrites.add(event);
      writeHistory(event);
    },
    release,
    lyricTrackChanged:()=>refreshLyrics(),lyricClock,
    artistTab(name){motion($('#artist-'+name+'-panel'),[{opacity:.4,transform:'translateY(7px)'},{opacity:1,transform:'none'}],230)},
    artistOpened(view){overview(view);loadPopular(view);clearTimeout(timer);suggestions.replaceChildren();scrollTo(0,0);motion($('.artist-header'),[{opacity:.3,transform:'translateY(12px)'},{opacity:1,transform:'none'}])},
    reset(){clearTimeout(timer);if(!input.value.trim())returnToHits=false;hints()},
    searched(q){clearTimeout(timer);if(!q)return;queries=[q,...queries.filter(s=>normalized(s)!==normalized(q))].slice(0,5);try{localStorage.setItem(tideKey()+':queries',JSON.stringify(queries))}catch{}},
    expanded(){expandCover()},
    remove(){
      life.abort();observer.disconnect();cancelAnimationFrame(frame);clearTimeout(timer);clearTimeout(wake);
      for(const event of historyWrites)clearTimeout(event.timer);historyWrites.clear();
      if(rate!==1)audio().playbackRate=1;
      for(const restore of undo)restore();
      body.style.removeProperty('--td-shift');
      anchor.replaceWith(betaBar);
      $('.tide-album-art')?.remove();
      nodes.forEach(el=>el.remove());
      body.classList.remove('tide','solid','less');
      if(oldDesign)body.dataset.design=oldDesign;
    }
  }
}
