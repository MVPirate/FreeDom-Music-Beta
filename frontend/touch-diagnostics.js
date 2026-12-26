// Owner-only diagnostic module; never loaded by ordinary players. No application gestures are modified.
const kinds = new Set(['touch','pen','mouse','unknown']);
const actions = new Set([
  'play_track','toggle_like','open_track_menu','toggle_wave','toggle_play','play_all','next_track','prev_track',
  'open_playlist','open_album','open_artist','open_recent','open_library','open_search','open_history',
  'open_likes','navigate','open_settings','open_admin','go_back','close_dialog','open_import','open_section','seek'
]);
// Matching selectors are private implementation details; only literal category names enter the buffer.
const interactive = [
  ['editable','input:not([type=range]), textarea, select, [contenteditable]:not([contenteditable=false]), [role=textbox]'],
  ['track_like','#mini-like-btn,#fp-like-btn,.track-actions button:first-of-type,.track-like-btn,[data-track-like]'],
  ['track_menu','#mini-more,#fp-more,.track-actions button:nth-of-type(2),[data-track-actions],[data-playlist-actions]'],
  ['progress','input[type=range],[role=slider],#progress-bar-container,#fp-progress-bar-container'],
  ['wave','#tide-wave,#wave-btn,#tide-tune'],
  ['play_pause','#btn-play-pause,#fp-btn-play-pause,[onclick^="togglePlay("]'],
  ['play_all','.td-pl-play,[data-play-all],[onclick^="playPlaylistFrom("]'],
  ['next','[onclick^="playNextTrack("]'],['previous','[onclick^="playPrevTrack("]'],
  ['back','#td-web-back,.btn-back,[data-back]'],['close','.fp-close,.modal-close-btn,[data-close]'],
  ['track_cover','.track-main .track-cover'],['track_title','.track-main .track-title'],
  ['track','.track-main,.track-item[role=button]'],
  ['artist','.artist-card,[data-artist]'],['album','.album-card,[data-album]'],
  ['playlist','#home-playlists button,.playlist-row-item,[data-playlist]'],
  ['history','#playlist-import-history,[data-history]'],['likes','[onclick^="viewLikedTracks("],[data-likes]'],
  ['settings','[onclick^="openSettings("]'],['admin','#nav-admin,[data-admin]'],
  ['import','#import-strip-status,[data-import]'],
  ['library','#nav-playlists'],['search','#search-btn,#nav-search'],['navigation','#tide-nav button,.nav-item'],
  ['section','[data-section]'],['button','button,a[href],[role=button],summary,[onclick]'],
];
const find = (el) => {
  if (!(el instanceof Element)) return ['none',null];
  for (const [code,selector] of interactive) {
    const matched=el.closest(selector);
    if (matched) return [code,code==='track_cover'||code==='track_title'?(matched.closest('.track-main')||matched):matched];
  }
  return ['other',null];
};
const layer = (el) => {
  if (!(el instanceof Element)) return 'none';
  const [code] = find(el);
  if (code!=='other') return code;
  if (el.closest('.liquid-glass,.td-glass,.td-lens,.td-optic')) return 'glass';
  if (el.closest('.modal-overlay,[data-overlay]')) return 'overlay';
  if (el.closest('dialog,.modal-content,#settings-modal')) return 'modal';
  return 'other';
};
const num = (v, min=-8192, max=8192, places=1) => {
  if (!Number.isFinite(v)) return null;
  const n=10**places;
  return Math.round(Math.min(max,Math.max(min,v))*n)/n;
};
const distance = (x,y,x2,y2) => Math.hypot((x||0)-(x2||0),(y||0)-(y2||0));
function sampleViewport(){
  const view=window.visualViewport,tg=window.Telegram?.WebApp;
  const safe=tg?.safeAreaInset,content=tg?.contentSafeAreaInset;
  const css=getComputedStyle(document.documentElement);
  const cssInset = (side) => {
    for(const name of ['--tg-safe-area-inset-'+side,'--safe-area-inset-'+side]){
      const raw=css.getPropertyValue(name).trim();
      if(/^-?\d+(?:\.\d+)?px$/.test(raw)) return num(parseFloat(raw),0,1000);
    }
    return null;
  };
  return {
    w:num(document.documentElement.clientWidth,0),h:num(document.documentElement.clientHeight,0),
    vw:num(view?.width,0),vh:num(view?.height,0),vx:num(view?.offsetLeft),vy:num(view?.offsetTop),
    scale:num(view?.scale,0,10,3),innerH:num(innerHeight,0),
    tgH:num(tg?.viewportHeight,0),tgStableH:num(tg?.viewportStableHeight,0),
    safeTop:num(safe?.top,0,1000),safeBottom:num(safe?.bottom,0,1000),
    contentTop:num(content?.top,0,1000),contentBottom:num(content?.bottom,0,1000),
    cssTop:cssInset('top'),cssBottom:cssInset('bottom'),
    expanded:typeof tg?.isExpanded==='boolean'?tg.isExpanded:null,
    fullscreen:typeof tg?.isFullscreen==='boolean'?tg.isFullscreen:null
  };
}
const fresh = (kind,x,y,pageX,pageY,target,top,expected,rect) => ({
  kind,phase:'start',x,y,pageX,pageY,upX:null,upY:null,upPageX:null,upPageY:null,
  ms:null,clickMs:null,actionMs:null,target,top,expected,action:null,cancel:'none',
  rect,connected:null,sameNode:null,prevented:false,bubbled:null
});
let mountedStop;
export function mountTouchDiagnostics({send,build,onStop}) {
  if(typeof send!=='function'||typeof build!=='string'||!/^[a-z0-9._-]{1,48}$/.test(build)) throw Error('diagnostic options');
  mountedStop?.();
  let stopped=false,active=null,last=null,viewport=sampleViewport(),busy=false,reportId=null;
  const tape=[], listeners=[], timers=new Set(), clicks=new WeakMap();
  const after=(fn,ms=0)=>{
    const timer=setTimeout(()=>{timers.delete(timer);if(!stopped)fn()},ms);
    timers.add(timer);
  };
  const bind=(node,name,cb,capture=true)=>{
    node.addEventListener(name,cb,{capture,passive:true});
    listeners.push(()=>node.removeEventListener(name,cb,{capture}));
  };
  const make=(tag,style,text)=>{
    const el=document.createElement(tag);el.style.cssText=style;
    if(typeof text==='string')el.textContent=text;
    return el;
  };
  const overlay=make('div','position:fixed;inset:0;pointer-events:none;z-index:2147483647;font:12px system-ui;color:#fff;');
  const dot=make('div','position:absolute;width:12px;height:12px;background:#ff263e;border:1px solid #fff;border-radius:50%;box-sizing:border-box;display:none;pointer-events:none;');
  const box=make('div','position:absolute;border:2px solid #39ff54;border-radius:4px;box-sizing:border-box;display:none;pointer-events:none;');
  dot.setAttribute('aria-hidden','true');box.setAttribute('aria-hidden','true');
  const bar=make('div','position:absolute;left:8px;right:8px;bottom:calc(86px + env(safe-area-inset-bottom,0px));pointer-events:none;');
  const status=make('div','display:block;width:fit-content;max-width:100%;padding:5px 8px;margin:0 auto 4px;background:#10151be6;border-radius:5px;line-height:1.28;pointer-events:none;','Касания: 0 · '+build);
  const buttons=make('div','display:flex;justify-content:center;gap:4px;pointer-events:none;');
  const btn=(title)=>{
    const el=make('button','pointer-events:auto;min-height:44px;border:1px solid #8a9cb6;border-radius:6px;padding:4px 8px;color:#fff;background:#141e2e;font:12px system-ui;',title);
    el.type='button'; buttons.append(el);return el;
  };
  const submit=btn('Отправить'),copy=btn('Копировать ID'),dock=btn('Вверх'),close=btn('Выключить');
  copy.hidden=true; submit.disabled=true;
  bar.append(status,buttons);overlay.append(box,dot,bar);document.body.append(overlay);
  function paint(row,movePoint=true){
    if (!row) return;
    if(movePoint) {
      dot.style.left=(row.upX??row.x)-6+'px';dot.style.top=(row.upY??row.y)-6+'px';dot.style.display='block';
      box.style.display=row.rect?'block':'none';
      if(row.rect) {
        const [l,t,w,h]=row.rect;
        box.style.left=l+'px';box.style.top=t+'px';box.style.width=w+'px';box.style.height=h+'px';
      }
    }
    status.textContent='Касания: '+tape.length+' · '+row.phase+' · '+row.x+','+row.y+
      ' · цель '+row.target+' / сверху '+row.top+' / кнопка '+row.expected+
      ' · действие '+(row.action||'—')+(row.actionMs===null?'':' '+row.actionMs+' мс');
  }
  const capDuration=(ms)=>num(ms,0,120000);
  function inspect(e,point) {
    const x=num(point.clientX),y=num(point.clientY);
    if(x===null||y===null||!(e.target instanceof Element)||overlay.contains(e.target)) return null;
    const target=e.target;
    const [targetCode,targetNode]=find(target);
    if(targetCode==='editable') return null;
    const stack=document.elementsFromPoint?.(point.clientX,point.clientY)||[];
    const first=stack.find(el=>!overlay.contains(el))||target;
    const candidate=stack.map(find).find(([code,node])=>node&&code!=='editable')||['none',null];
    const expected=targetNode?[targetCode,targetNode]:candidate;
    const topNode=find(first)[1];
    const rect=expected[1]?.getBoundingClientRect();
    const bounds=rect?[num(rect.left),num(rect.top),num(rect.width,0),num(rect.height,0)]:null;
    return {x,y,pageX:num(point.pageX),pageY:num(point.pageY),target:layer(target),top:layer(first),
      expected:expected[0],node:expected[1]||target,topNode,rect:bounds?.every(v=>v!==null)?bounds:null};
  }
  function begin(e,point,kind,key){
    const hit=inspect(e,point);
    if(!hit){active=null;last=null;return null}
    viewport=sampleViewport();
    const row=fresh(kind,hit.x,hit.y,hit.pageX,hit.pageY,hit.target,hit.top,hit.expected,hit.rect);
    const surface = Object.entries({home:'#tab-home.active', search:'#tab-search.active',
      library:'#tab-playlists.active', admin:'#tab-admin.active', profile:'#tab-profile.active',
      settings:'#settings-modal.show', full_player:'#full-player.show'})
      .reverse().find(([,selector])=>document.querySelector?.(selector))?.[0] || 'other';
    Object.assign(row,{surface,vY:viewport.vy,vH:viewport.vh,vInnerH:viewport.innerH,vScale:viewport.scale,
      vTgH:viewport.tgH,vStableH:viewport.tgStableH,vCssTop:viewport.cssTop});
    const rec={row,node:hit.node,topNode:hit.topNode,key,at:performance.now(),upAt:null,moved:false};
    tape.push(rec); if(tape.length>100)tape.shift();
    active=last=rec;
    submit.disabled=busy;
    paint(row);
    observe(e,rec);
    return rec;
  }
  function observe(e,rec) {
    // Defer past native dispatch; app capture listeners may still cancel after our window capture.
    after(()=>{
      if(e.defaultPrevented){
        rec.row.prevented=true;
        if(rec.row.cancel==='none'||rec.row.cancel==='no_click'||rec.row.cancel==='moved')rec.row.cancel='prevented';
      }
      if(rec===last)paint(rec.row,false);
    });
  }
  function finish(e,point,key,cancel) {
    const rec=active;
    if(!rec||rec.key!==key)return;
    const row=rec.row;
    active=null;
    rec.upAt=performance.now();
    row.phase=cancel?'cancel':'end';
    row.ms=capDuration(rec.upAt-rec.at);
    row.upX=num(point?.clientX);row.upY=num(point?.clientY);
    row.upPageX=num(point?.pageX);row.upPageY=num(point?.pageY);
    row.connected=Boolean(rec.node?.isConnected);
    row.endVY=num(window.visualViewport?.offsetTop);row.endVH=num(window.visualViewport?.height,0);
    if(rec.topNode&&Number.isFinite(point?.clientX)&&Number.isFinite(point?.clientY)){
      const end=(document.elementsFromPoint?.(point.clientX,point.clientY)||[]).find(el=>!overlay.contains(el));
      row.sameNode=rec.topNode===find(end)[1];
    }
    if(cancel)row.cancel=cancel;
    else if(!row.connected)row.cancel='target_removed';
    observe(e,rec);
    paint(row);
    if(!cancel) after(()=>{
      if(row.phase==='end'&&row.cancel==='none'&&!row.action)row.cancel=rec.moved?'moved':'no_click';
      if(rec===last)paint(row,false);
    },650);
  }
  const primary=(e)=>e.isTrusted&&e.isPrimary!==false;
  const kindOf=(e)=>kinds.has(e.pointerType)?e.pointerType:'unknown';
  if('PointerEvent' in window){
    bind(window,'pointerdown',e=>{if(primary(e)&&(e.button===0||e.button===-1))begin(e,e,kindOf(e),e.pointerId)});
    bind(window,'pointerup',e=>{if(primary(e))finish(e,e,e.pointerId,null)});
    bind(window,'pointercancel',e=>{if(primary(e))finish(e,e,e.pointerId,'pointer_cancel')});
    bind(window,'pointermove',e=>{
      if(primary(e)&&active?.key===e.pointerId&&distance(e.clientX,e.clientY,active.row.x,active.row.y)>=5)active.moved=true;
    });
  }else{
    bind(window,'touchstart',e=>{if(e.isTrusted&&e.touches.length===1){const p=e.changedTouches[0];if(p)begin(e,p,'touch',p.identifier)}});
    for(const name of ['touchend','touchcancel'])bind(window,name,e=>{
      if(!e.isTrusted||!active)return;
      const p=Array.from(e.changedTouches).find(t=>t.identifier===active?.key);
      if(p)finish(e,p,p.identifier,name==='touchcancel'?'touch_cancel':null);
    });
  }
  // Existing iOS handlers can prevent native touch events even when PointerEvents are also emitted.
  bind(window,'touchmove',e=>{
    if(!e.isTrusted||e.touches.length!==1||last?.row.kind!=='touch'||last.row.phase==='click')return;
    if(!active&&(!last.upAt||performance.now()-last.upAt>100))return;
    const p=e.touches[0];
    if(distance(p.clientX,p.clientY,last.row.x,last.row.y)>=5)last.moved=true;
    observe(e,last);
  });
  bind(window,'touchcancel',e=>{
    if(!e.isTrusted||last?.row.kind!=='touch'||last.row.phase==='click'||performance.now()-last.at>1800)return;
    if(active)finish(e,e.changedTouches[0],active.key,'touch_cancel');
    else if(last.row.phase==='end'){last.row.phase='cancel';last.row.cancel='touch_cancel';paint(last.row,false)}
  });
  bind(window,'click',e=>{
    if((!e.isTrusted&&!e.tideRelease)||e.detail===0)return;
    if(!inspect(e,e)){last=null;return}
    const now=performance.now();
    let rec=last,matched=rec&&now-(rec.upAt??rec.at)<1300&&
      distance(e.clientX,e.clientY,rec.row.upX??rec.row.x,rec.row.upY??rec.row.y)<70;
    if(!matched){
      rec=begin(e,e,kindOf(e),null);
      active=null;
    }
    if(!rec)return;
    rec.clickAt=now;
    const row=rec.row;
    row.phase='click';row.clickMs=capDuration(now-rec.at);
    row.connected=Boolean(rec.node?.isConnected);row.bubbled=false;
    if(row.cancel==='no_click'||row.cancel==='moved')row.cancel='none';
    clicks.set(e,rec);observe(e,rec);paint(row);
  });
  bind(window,'click',e=>{
    const rec=clicks.get(e);
    if(rec){rec.row.bubbled=true;if(rec===last)paint(rec.row,false)}
  },false);
  bind(document,'fm-touch-action',e=>{
    if(!last||typeof e.detail!=='string'||!actions.has(e.detail)||last.row.action)return;
    const now=performance.now();
    if(now-(last.clickAt??last.upAt??last.at)>750)return;
    last.row.action=e.detail;last.row.actionMs=capDuration(now-last.at);
    paint(last.row,false);
  });
  bind(document,'fm-touch-cancel',e=>{
    if(e.detail!=='row_guard'||!last||last.row.phase!=='click'||performance.now()-(last.clickAt??0)>100)return;
    last.row.cancel='row_guard';
    paint(last.row,false);
  });
  close.addEventListener('click',stop);
  dock.addEventListener('click',()=>{
    const up=bar.style.top!=='';
    bar.style.top=up?'':'calc(10px + env(safe-area-inset-top,0px))';
    bar.style.bottom=up?'calc(86px + env(safe-area-inset-bottom,0px))':'auto';
    dock.textContent=up?'Вверх':'Вниз';
  });
  copy.addEventListener('click',async()=>{
    if(!reportId)return;
    try{await navigator.clipboard.writeText(reportId);if(!stopped)status.textContent='Скопирован ID: '+reportId}
    catch{if(!stopped)status.textContent='ID отчёта: '+reportId}
  });
  submit.addEventListener('click',async()=>{
    if(busy||!tape.length)return;
    busy=true;submit.disabled=true;
    const snapshot={build,viewport:{...viewport},gestures:tape.map(({row})=>({...row,rect:row.rect?.slice()||null}))};
    status.textContent='Отправляю '+snapshot.gestures.length+' касаний…';
    try{
      const answer=await send(snapshot);
      if(stopped)return;
      if(typeof answer?.report_id!=='string'||!/^[a-zA-Z0-9_-]{1,40}$/.test(answer.report_id))throw Error('report id');
      reportId=answer.report_id;copy.hidden=false;status.textContent='ID отчёта: '+reportId;
    }catch{if(!stopped)status.textContent='Не отправлено. Повтори отправку.'}
    finally{busy=false;if(!stopped)submit.disabled=!tape.length}
  });
  function stop(){
    if(stopped)return;
    stopped=true;
    if(mountedStop===stop)mountedStop=null;
    for(const remove of listeners)remove();
    for(const timer of timers)clearTimeout(timer);
    timers.clear();tape.length=0;active=last=null;overlay.remove();
    try{if(typeof onStop==='function')onStop()}catch{}
  }
  mountedStop=stop;
  return stop;
}

