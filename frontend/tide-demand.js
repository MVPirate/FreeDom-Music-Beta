/* FreeDom Music: internal demand and explicit licensed master jobs. */
(() => {
  'use strict';
  const base = '/api/admin/tide-demand';
  const state = { period:'today', sort:'plays', query:'', tracks:[], albums:[],
    selected:new Set(), pending:null, request:0, busy:false, job:null, timer:null };
  const labels = {
    already_local:'Уже есть локально', manual_choice:'У записи закреплён другой источник',
    licensed_store_off:'Хранилище разрешённых мастеров не настроено',
    not_authorized:'Нет разрешённого проверенного мастера',
    recording_changed:'Версия изменилась', space:'Недостаточно места с резервом',
    integrity:'Контрольная сумма или размер не совпали', duration:'Длительность не совпала',
    decode:'Файл не декодируется', decode_timeout:'Истекло время проверки файла',
    decoder_unavailable:'Декодер недоступен', io:'Ошибка сохранения',
    queued:'В очереди', running:'Проверяется', done:'Сохранено', skipped:'Пропущено',
    failed:'Ошибка', cancelled:'Отменено', eligible:'Подходит'
  };
  const token = () => [...crypto.getRandomValues(new Uint8Array(16))]
    .map(x=>x.toString(16).padStart(2,'0')).join('');
  const elem = (name,text,cls) => {
    const node=document.createElement(name);
    if(text != null) node.textContent=text;
    if(cls) node.className=cls;
    return node;
  };
  const btn = (label,fn) => {
    const b=elem('button',label,'ui-button');
    b.type='button';
    b.onclick=fn;
    return b;
  };
  const bytes=n=>n > 0 ? (n/1024/1024).toLocaleString('ru',{maximumFractionDigits:2})+' МиБ' : '0 МиБ';
  const date=(s,tz)=>{
    if(!s)return 'пока нет данных';
    try{return new Date(s*1000).toLocaleString('ru-RU',{timeZone:tz.split(' ')[0]});}
    catch{return new Date(s*1000).toISOString();}
  };
  function completeSearch(session,query,noMatches,track) {
    send({session,kind:'search',query,no_matches:noMatches});
    if(track) trackEvent('search_match',session,track,query);
  }
  function trackEvent(kind,session,track,query) {
    const target = track?.playback_ticket ? {ticket:track.playback_ticket} :
      Number.isSafeInteger(track?.id)&&track.id>0 ? {track_id:track.id} : null;
    if(target) send({session,kind,query,...target});
  }
  function send(data) {
    checkedApi('/api/tide/demand-search',{method:'POST',headers:{'Content-Type':'application/json'},
      keepalive:true,body:JSON.stringify(data)}).catch(()=>{});
  }
  window.tideDemandSearch={token,complete:completeSearch,choose:(session,track)=>trackEvent('search_click',session,track)};

  function mount() {
    const root=document.getElementById('tab-admin');
    if(!root || !isAdmin || document.getElementById('tide-demand'))return;
    const block=elem('details',null,'admin-section admin-card');
    block.id='tide-demand';
    const title=elem('summary','Топ-100 · спрос в FreeDom Music');
    const rule=elem('p','Рейтинг по подтверждённым прослушиваниям, затем поискам и уникальным слушателям. Поиск считается один раз за завершённую сессию; трек получает один поисковый балл за однозначное совпадение или выбор записи. Запуск считается только после движения позиции. Это внутренняя статистика, не Google.');
    const todayStats=elem('div');
    todayStats.setAttribute('aria-live','polite');
    const selects=elem('div',null,'demand-actions');
    const periods=elem('select'), sort=elem('select');
    for(const [key,label] of [['today','Сегодня'],['yesterday','Вчера'],['7','7 дней'],['30','30 дней']]){
      const option=elem('option',label); option.value=key; periods.append(option);
    }
    for(const [key,label] of [['plays','По прослушиваниям'],['searches','По поискам'],['listeners','По слушателям']]){
      const option=elem('option',label); option.value=key; sort.append(option);
    }
    periods.setAttribute('aria-label','Период рейтинга'); sort.setAttribute('aria-label','Сортировка рейтинга');
    periods.onchange=()=>{state.period=periods.value;state.selected.clear();refresh();};
    sort.onchange=()=>{state.sort=sort.value;refresh();};
    selects.append(periods,sort,btn('Обновить',()=>refresh()));
    const filter=elem('input');filter.type='search';filter.placeholder='Артист, трек или альбом';
    filter.setAttribute('aria-label','Поиск по рейтингу');
    filter.oninput=()=>{state.query=filter.value;renderLists();};
    const controls=elem('div',null,'demand-actions');
    const all=btn('Скачать всё',()=>prepare('all',state.tracks.map(r=>r.key)));
    const chosen=btn('Скачать выбранные',()=>prepare('selected',[...state.selected]));
    controls.append(all,chosen);
    const status=elem('p');status.setAttribute('aria-live','polite');
    const confirm=elem('div');confirm.hidden=true;
    const tracks=elem('ol',null,'demand-scroll'), albums=elem('ol',null,'demand-scroll');
    const missing=elem('ul',null,'demand-scroll');
    const job=elem('div');
    block.append(title,rule,todayStats,selects,filter,status,controls,confirm,elem('h3','Треки без локальной копии'),tracks,
      elem('h3','Альбомы'),albums,elem('h3','Поиски без совпадений'),missing,job);
    document.getElementById('admin-playback-speed')?.after(block);
    if(!block.parentNode)root.prepend(block);
    const css=elem('style');
    css.textContent='.demand-scroll{height:auto;max-height:58dvh;overflow:auto;overscroll-behavior:contain;padding:0 6px 0 25px;margin:6px 0}.demand-scroll li{padding:10px 0;border-bottom:1px solid #ccddff22}.demand-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0}.demand-cover{width:42px;height:42px;border-radius:8px;object-fit:cover;float:left;margin:0 9px 5px 0}.demand-meta{color:inherit;opacity:.8}.demand-job-summary{display:block;margin:10px 0}';
    block.prepend(css);
    const post=(route,body)=>checkedApi(base+'/'+route,{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    function renderLists(){
      const q=state.query.toLocaleLowerCase('ru').trim();
      const matches=(...parts)=>!q||parts.join(' ').toLocaleLowerCase('ru').includes(q);
      tracks.replaceChildren();
      for(const row of state.tracks.filter(r=>matches(r.artist,r.title,r.album))){
        const item=elem('li');item.value=row.rank;
        if(row.cover && /^\/api\/cover\/[1-9]\d*$/.test(row.cover)){
          const cover=elem('img',null,'demand-cover');cover.src=row.cover;cover.alt='';cover.loading='lazy';item.append(cover);
        }
        item.append(elem('strong',[row.artist,row.title].filter(Boolean).join(' — ')),
          elem('div',[row.album,row.version].filter(Boolean).join(' · ') || 'Версия не указана','demand-meta'),
          elem('div',row.plays+' просл. · '+row.searches+' поисков · '+row.clicks+' переходов · '+row.listeners+' слуш. · '+row.errors+' ошибок','demand-meta'),
          elem('div',[row.reason?labels[row.reason]:bytes(row.bytes),labels[row.job_state]].filter(Boolean).join(' · '),'demand-meta'));
        const select=elem('input');select.type='checkbox';select.checked=state.selected.has(row.key);
        select.setAttribute('aria-label','Выбрать '+row.title);
        select.onchange=()=>{select.checked?state.selected.add(row.key):state.selected.delete(row.key);
          chosen.textContent='Скачать выбранные ('+state.selected.size+')';chosen.disabled=!state.selected.size;};
        const actions=elem('div',null,'demand-actions');
        actions.append(select,btn('Скачать',()=>prepare('single',[row.key])));
        if(row.reason && !['already_local','licensed_store_off'].includes(row.reason))
          actions.append(btn('К проверке',()=>{
            const moderation=document.getElementById('admin-moderation');
            if(moderation){moderation.open=true;moderation.scrollIntoView({block:'start'});}
            else status.textContent='Откройте раздел модерации для сверки версии.';
          }));
        item.append(actions);tracks.append(item);
      }
      if(!tracks.childElementCount)tracks.append(elem('li',state.tracks.length?'В рейтинге нет совпадений.':'Рейтинг пока пуст.'));
      albums.replaceChildren();
      for(const row of state.albums.filter(r=>matches(r.album))){
        const item=elem('li');item.value=row.rank;
        item.append(elem('strong',row.album||'Альбом без названия'),
          elem('div',row.tracks+' записей в статистике · '+row.plays+' просл. · '+row.searches+' поисков · '+row.listeners+' слуш.','demand-meta'),
          btn('Скачать альбом',()=>prepare('album',[],row.album_key)));albums.append(item);
      }
      if(!albums.childElementCount)albums.append(elem('li','Нет совпадений с подтверждённым ID релиза.'));
      all.disabled=!state.tracks.length;chosen.disabled=!state.selected.size;
      chosen.textContent='Скачать выбранные ('+state.selected.size+')';
    }
    function renderJob(data){
      state.job=data;job.replaceChildren();
      if(!data)return;
      const h=elem('h3','Последнее задание');
      const c=data.counts;
      const list=elem('ol',null,'demand-scroll');
      for(const row of data.items)list.append(elem('li',[row.artist+' — '+row.title,labels[row.state],
        labels[row.reason]].filter(Boolean).join(' · ')));
      const buttons=elem('div',null,'demand-actions');
      if(c.queued+c.running>0 && !data.cancelled){
        buttons.append(btn('Отменить задание',async()=>{
          try{renderJob((await post('cancel/'+data.id,{})).job);}
          catch(e){status.textContent=e.message;}
        }));
      }
      if(c.failed>0 && c.queued+c.running===0)
        buttons.append(btn('Повторить ошибки',()=>prepare('retry',[],null,data.id)));
      job.append(h,elem('div','Готово '+c.done+' · Пропущено '+c.skipped+' · Ошибок '+c.failed+
        ' · В работе '+c.running+' · В очереди '+c.queued+' · Отменено '+c.cancelled+
        ' · Сохранено '+bytes(data.used),'demand-job-summary'),buttons,list);
      clearTimeout(state.timer);
      if(block.open && c.queued+c.running>0)state.timer=setTimeout(()=>refresh({quiet:true}),3500);
    }
    async function refresh({quiet=false}={}){
      const req=++state.request;
      if(!quiet)status.textContent='Загрузка рейтинга…';
      try{
        const data=await checkedApi(base+'?'+new URLSearchParams({period:state.period,sort:state.sort}),{cache:'no-store'});
        if(req!==state.request)return;
        state.tracks=data.tracks;state.albums=data.albums;
        const rankedKeys=new Set(state.tracks.map(row=>row.key));
        for(const key of state.selected)if(!rankedKeys.has(key))state.selected.delete(key);
        const snapshotCount = value=>value == null ? '—' : value;
        todayStats.replaceChildren(
          elem('div','Прослушиваний скачанных треков сегодня — '+snapshotCount(data.today_downloaded_plays)),
          elem('div','Прослушиваний нескачанных треков сегодня — '+snapshotCount(data.today_not_downloaded_plays))
        );
        if(data.today_unknown_plays)todayStats.append(elem('small',
          'Ещё '+data.today_unknown_plays+' — статус копии на момент события неизвестен.'));
        status.textContent=data.zone+' · Обновлено '+date(data.updated_at,data.zone)+
          ' · Сбор с '+date(data.first_seen,data.zone)+
          ' · '+data.total_tracks+' треков · '+data.search_sessions+' завершённых поисков';
        missing.replaceChildren(...data.no_matches.map(x=>elem('li',x.query+' · '+x.count)));
        if(!missing.childElementCount) missing.append(elem('li','Нет сохранённых запросов без совпадений.'));
        renderLists();renderJob(data.job);
      }catch(e){if(req===state.request) status.textContent=e.message;}
    }
    async function prepare(mode,keys,album=null,jobId=null){
      if(state.busy||(!keys.length&&!['album','retry'].includes(mode)))return;
      state.busy=true;
      const order={mode,keys:[...keys],album,job:jobId,nonce:token(),preview:true};
      confirm.hidden=false;confirm.replaceChildren(elem('p','Проверяем разрешения и место…'));
      try{
        const p=await post('job',order);
        const info=Object.entries(p.counts).map(([k,n])=>(labels[k]||k)+': '+n).join(' · ');
        confirm.replaceChildren(elem('strong','Выбрано '+p.total+' · Оценка '+bytes(p.bytes)),
          elem('p',info+(p.space_ok?'':' · Недостаточно места с резервом.')));
        const go=btn('Подтвердить задание',async()=>{
          go.disabled=true;
          try{
            const data=await post('job',{...order,preview:false});
            confirm.hidden=true;renderJob(data.job);refresh({quiet:true});
          }catch(e){confirm.append(elem('p',e.message));go.disabled=false;}
        });
        go.disabled=!p.space_ok||!(p.counts.eligible>0);
        const actions=elem('div',null,'demand-actions');
        actions.append(go,btn('Закрыть',()=>{confirm.hidden=true;}));confirm.append(actions);
      }catch(e){confirm.replaceChildren(elem('p',e.message),btn('Закрыть',()=>{confirm.hidden=true;}));}
      finally{state.busy=false;}
    }
    block.addEventListener('toggle',()=>{if(block.open)refresh();else clearTimeout(state.timer);});
    renderLists();
  }
  window.mountTideDemand=mount;
})();
