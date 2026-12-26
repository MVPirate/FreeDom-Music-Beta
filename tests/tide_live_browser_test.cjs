const assert=require('node:assert/strict'),http=require('http'),fs=require('fs'),p=require('puppeteer-core');
let admin=true,loads=0;
let favorites=[],many=false;
const tracks=[1,2].map(id=>({id,title:'Запись '+id,artist:'Исполнитель',duration:45,quality:'HQ'}));
const wav=Buffer.alloc(44+8000*45,128);
wav.write('RIFF');wav.write('WAVEfmt ',8);wav.write('data',36);
for(const [n,x] of [[4,wav.length-8],[16,16],[24,8000],[28,8000],[40,wav.length-44]])wav.writeUInt32LE(x,n);
for(const [n,x] of [[20,1],[22,1],[32,1],[34,8]])wav.writeUInt16LE(x,n);
const server=http.createServer((req,res)=>{
 const path=req.url.split('?')[0],send=v=>{res.setHeader('content-type','application/json');res.end(JSON.stringify(v))};
 if(path==='/'){res.setHeader('content-type','text/html;charset=utf-8');return res.end(fs.readFileSync('frontend/index.html'))}
 if(path==='/api/admin/tide'||/^\/assets\/playback-[\w-]+.js$/.test(path)){
   res.setHeader('content-type','text/javascript; charset=utf-8');
   if(path==='/api/admin/tide')loads++;
   return res.end(fs.readFileSync('frontend/'+(path.startsWith('/assets/')?path.slice(8):'tide-live.js')))
 }
 if(path.endsWith('.wav')){res.setHeader('content-type','audio/wav');return res.end(wav)}
 const playlist={id:4,title:'Ночной маршрут',track_count:2,seller_tg:88,username:'demo',price:100};
 if(path==='/api/playlists')return send({playlists:[playlist]});
 if(path==='/api/playlists/4')return send({playlist,tracks});
 if(path==='/api/market')return send({playlists:[playlist]});
 if(path==='/api/market/decorations')return send({items:[{id:'vinyl',slot:'frame',name:'Винил',price:80}],equipped:{}});
 if(path==='/api/stats')return send({likes:32,downloaded:5,uploaded:3,playlists:2});
 if(path==='/api/admin/stats')return send({sources:[],top_tracks:[],total_users:130,total_tracks:5802,dau:15});
 if(path==='/api/admin/yandex-trends')return send({source_url:'',ready:0,count:0});
 if(path==='/api/profile')return send({is_admin:admin,tide_enabled:admin,level:'Куратор',xp:500,points:234});
 if(path==='/api/trending_artists')return send({artists:[{artist:'Исполнитель'}]});
 if(path==='/api/admin/tide/related')return send({artists:[{artist:'Север',id:'45'}]});
 if(path==='/api/admin/tide/terms')return send({terms:['БАНК','FRIENDLY THUG 52 NGG','Гуф умер','Исполнитель']});
 if(path==='/api/admin/tide/albums'){
   if(req.method==='GET')return send({albums:favorites});
   let raw='';req.on('data',c=>raw+=c);
   return req.on('end',()=>{const body=JSON.parse(raw);favorites=body.liked?[body]:[];send({albums:favorites})});
 }
 if(path==='/api/likes'&&many)return send({tracks:Array.from({length:870},(_,i)=>({...tracks[0],id:i+1,title:'Песня '+(i+1)}))});
 if(path==='/api/search'&&req.url.includes('q='+encodeURIComponent('Исполнитель')))return send({tracks:[{...tracks[0],page_artist:'Исполнитель'}],similar_artists:['Север']});
 if(path.startsWith('/api/get_stream_url/'))return send({url:'/demo.wav?expires=2000000000'});
 if(path==='/api/artist_albums')return send({albums:[{title:'Релиз',album_id:'1',source:'yandex',artist:'Исполнитель',track_count:2}]});
 if(path==='/api/artist_albums/1')return send({album:{title:'Релиз',source:'yandex',tracks:tracks.map(track=>({...track,track,position:track.id,disc:1}))}});
 send({enabled:false,tracks,albums:[],artists:[],items:[],playlists:[],entries:[],next_offset:null,next_page:null});
});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 const b=await p.launch({executablePath:process.env.BETA_TEST_BROWSER,args:['--autoplay-policy=no-user-gesture-required']});
 try{
 const page=await b.newPage(),errors=[];
 page.setDefaultTimeout(15000);page.on('pageerror',e=>{errors.push(e.message);console.log(e.stack)});
 page.on('console',m=>{if(m.text().includes('Tide'))console.log(m.text())});
 await page.setViewport({width:390,height:844,isMobile:true,hasTouch:true});
 await page.setRequestInterception(true);
 page.on('request',r=>/^https?:/.test(r.url())&&!r.url().includes('127.0.0.1')?r.abort():r.continue());
 await page.evaluateOnNewDocument(()=>{window.Telegram={WebApp:{initData:'test',initDataUnsafe:{user:{id:123,first_name:'Тест'}},ready(){},expand(){},onEvent(){}}}});
 await page.goto('http://127.0.0.1:'+server.address().port);
 const ev=s=>page.evaluate(s),wait=s=>page.waitForFunction(s),click=s=>page.evaluate(s=>document.querySelector(s).click(),s);
 await wait('isAdmin');await ev("switchTab('profile');openSettings()");await click('#future-design');await wait("activeTab==='home'&&document.querySelector('#recent-list .track-main')");
 console.log('mounted');await new Promise(r=>setTimeout(r,450));
 assert(await ev("document.querySelector('#tab-admin .header-title + .td-jump button') && document.querySelector('#search-btn').textContent==='Найти'"));
 await ev("switchTab('profile');openSettings()");
 await wait("document.getElementById('settings-modal').getAnimations().length===0 && getComputedStyle(document.getElementById('settings-modal')).opacity==='1'");
 const y=await ev("document.querySelector('#settings-modal .td-grip').getBoundingClientRect().top+12");
 assert(await ev(`document.elementFromPoint(170,${y})?.classList.contains('td-grip')`));
 await page.touchscreen.touchStart(170,y);await page.touchscreen.touchMove(170,y+105);await page.touchscreen.touchEnd();
 await wait("!document.querySelector('#settings-modal.show')");
 await ev("switchTab('home')");
 if(process.env.TIDE_IMG)await page.screenshot({path:'offline-demo/live.png'});
 if(process.env.TIDE_SCREENS){
   const take=async(name,cmd)=>{
     await ev(cmd); await new Promise(r=>setTimeout(r,470));
     console.log(name,await ev("[innerWidth,document.body.scrollWidth,document.querySelector('dialog[open]')?.scrollWidth]"));
     await page.screenshot({path:'offline-demo/'+name+'.png'});
   };
   await page.setViewport({width:390,height:844,isMobile:true,hasTouch:true,deviceScaleFactor:.65});
   const pics=JSON.parse(fs.readFileSync('FreeDom-Tide.html','utf8').split('const pics=')[1].split(', $=')[0]);
   await take('artist-live',"switchTab('search');viewArtist('ICEGERGERT',{artist:'ICEGERGERT',cover_url:"+JSON.stringify(pics[9])+"})");
   await take('profile',"closeArtistProfile();switchTab('profile')");
   await take('settings',"openSettings()");
   await take('eq',"openEqualizer(document.querySelector('.eq-settings-entry'))");
   await take('market',"document.getElementById('eq-dialog').close();closeSettings();switchTab('market')");
   await take('admin',"switchTab('admin')");
   await take('library',"switchTab('playlists',null,true)");
   await take('import',"openPlaylistImport()");
   await take('inside',"uiDialog.close();viewPlaylist(4)");
   await take('menu',"showTrackSheet({id:1,title:'Ночной ветер',artist:'Север'},4)");
   await take('confirm',"void deleteFromPlaylistFromSheet()");
   await ev("document.querySelector('.td-question button').click();closeTrackSheet()");
   await take('search',"switchTab('search',null,true)");
   await ev("switchTab('home')");
 }
 await ev("switchTab('playlists');loadPlaylists()");await wait("document.querySelector('[data-playlist-card]')");
 await ev("Promise.all(document.querySelector('[data-playlist-card]').getAnimations().map(a=>a.finished))");
 assert(await ev("getComputedStyle(document.querySelector('[data-playlist-card]')).opacity==='1'"));
 await click('[data-playlist-card]');await page.waitForSelector('#pl-tracks .track-main',{visible:true});
 await click('#playlists-list .td-stick button');await page.waitForSelector('[data-playlist-card]',{visible:true});
 await ev("document.body.classList.add('less')");
 assert(await ev("[...document.querySelectorAll('#playlists-list .new-playlist-card')].every(c=>getComputedStyle(c).opacity==='1'&&c.offsetHeight>0)"));
 await ev("document.body.classList.remove('less')");
 await ev("switchTab('home')");
 await page.waitForSelector('#recent-list .track-main',{visible:true});
 await page.click('#recent-list .track-main');await wait("document.getElementById('audio-element').currentTime>.15");
 const miniY=await ev("document.querySelector('#player-bar').getBoundingClientRect().top+24");
 const playX=await ev("document.querySelector('#btn-play-pause').getBoundingClientRect().left");
 await page.touchscreen.touchStart(205,miniY);await page.touchscreen.touchMove(140,miniY);await page.touchscreen.touchMove(66,miniY);
 assert.equal(await ev("document.querySelector('#btn-play-pause').getBoundingClientRect().left"),playX);
 assert(await ev("getComputedStyle(document.querySelector('#player-bar .player-progress-bar')).pointerEvents==='none'"));
 await page.touchscreen.touchEnd();
 await wait("currentAudioIndex===1&&displayedTrack.id===2");
 await ev("showPlayingTrackActions()");
 await new Promise(r=>setTimeout(r,420));
 const sheetY=await ev("document.querySelector('#track-sheet-modal .modal-content').getBoundingClientRect().top+65");
 await page.touchscreen.touchStart(149,sheetY);await page.touchscreen.touchMove(149,sheetY+115);await page.touchscreen.touchEnd();
 await wait("!document.querySelector('#track-sheet-modal.show')");
 assert(await ev("!document.documentElement.classList.contains('tide-lock')"));
 console.log('PASS swipe from track text, pull down below handle, background unlocked');
 await ev('openFullPlayer()');
 await new Promise(r=>setTimeout(r,490));
 const coverY=await ev("document.querySelector('#fp-cover').getBoundingClientRect().top+100");
 await page.touchscreen.touchStart(115,coverY);await page.touchscreen.touchMove(230,coverY+30);
 await wait("document.querySelector('.td-neighbor')");
 assert(Math.abs(await ev("document.querySelector('#fp-cover').getBoundingClientRect().top+100")-coverY)<2);
 await page.touchscreen.touchMove(125,coverY+30);await page.touchscreen.touchEnd();
 await wait("!document.querySelector('.td-neighbor')&&currentAudioIndex===1");
 await click('#fp-more');await click('#td-order');await wait("document.querySelector('#tide-dialog').innerText.includes('Запись 2')");
 await ev("document.querySelector('#tide-dialog').close();closeFullPlayer()");
 await wait("document.elementFromPoint(70,800)?.closest('#tide-nav')");
 await new Promise(r=>setTimeout(r,450));
 await page.touchscreen.touchStart(70,800);await page.touchscreen.touchMove(170,800);await page.touchscreen.touchMove(306,800);await page.touchscreen.touchEnd();
 console.log(await ev("[location.pathname,typeof activeTab,document.body.className]"));await wait("activeTab==='playlists'");await ev("switchTab('home')");await click('#home-artists button');await wait("activeTab==='search'&&document.querySelector('#artist-tracks-list .track-main')");
 await page.waitForSelector('.artist-album-card',{visible:true});
 await new Promise(r=>setTimeout(r,400));
 await page.touchscreen.touchStart(9,314);await page.touchscreen.touchMove(130,318);
 await wait("document.querySelector('.td-under')?.shadowRoot.querySelector('#tab-home.active')");
 await page.touchscreen.touchMove(16,318);await page.touchscreen.touchEnd();
 await wait("!document.querySelector('.td-under')&&activeTab==='search'");
 await page.waitForSelector('#artist-profile-container .rail button',{visible:true});
 assert(await ev("['.artist-header','.td-pop','#artist-tracks-list','.td-releases','.artist-album-card','#artist-profile-container .rail'].map(s=>document.querySelector(s).getBoundingClientRect().top).every((n,i,a)=>!i||a[i-1]<n)"));
 await click('.td-controls button');await click('.td-pop button');await wait("document.querySelector('.td-all')");await click('.td-subbar button');await click('.td-releases button');await wait("document.querySelector('.td-albums')");await click('.artist-album-card');await page.waitForSelector('#artist-album-content .track-main');
 assert.equal(favorites.length,0);
 await click('#td-like-album');await wait("document.querySelector('#td-like-album').getAttribute('aria-pressed')==='true'");
 assert.equal(favorites.length,1);
 await click('#td-like-album');await wait("document.querySelector('#td-like-album').getAttribute('aria-pressed')==='false'");
 assert.equal(favorites.length,0);
 await ev("closeArtistProfile();document.getElementById('search-input').value='трек';searchMusic()");await page.waitForSelector('#search-results .track-main');
 assert.deepEqual(await ev("['Уф умер','гуф умкр','Френдли','bank'].map(tide.query)"),['Гуф умер','Гуф умер','FRIENDLY','БАНК']);
 assert(await ev(`(()=>{
   const file={id:1925,title:'Евродэнс.ru',duration:103},net={title:file.title,provider:'yandex',source_id:'153312698',local_track_id:1925,local_playable:true,playback_ticket:'test',duration:104};
   const pair=tide.unique([net,file]);return pair.size===1&&[...pair.values()][0].tideFallback===net&&
   [...tide.unique([file,{...net,local_playable:false}]).values()][0].playback_ticket==='test'&&
   tide.unique([file,{...net,local_track_id:null}]).size===2;
 })()`));
 many=true;
 await ev("switchTab('playlists');viewLikedTracks()");
 await wait("document.querySelectorAll('#pl-tracks .track-item').length===870");
 await ev("scrollTo(0,600)");await wait("document.querySelector('#playlists-list .td-stick.compact')");
 await click('#playlists-list .td-stick button[aria-label="Поиск внутри"]');
 await ev("const testField=document.querySelector('#liked-search');testField.value='Песня 870';testField.dispatchEvent(new Event('input'))");
 assert.equal(await ev("document.querySelectorAll('#pl-tracks .track-item').length"),1);
 await click('#playlists-list .td-stick button');await wait("document.querySelectorAll('#pl-tracks .track-item').length===870");
 await page.touchscreen.touchStart(8,345);await page.touchscreen.touchMove(220,346);await page.touchscreen.touchEnd();
 await page.waitForSelector('[data-playlist-card]',{visible:true});
 console.log('PASS favorites, search correction, recording aliases, 870 likes, edge swipe');
 await ev("switchTab('profile');openSettings()");await click('#future-design');assert(await ev("!tide&&!document.getElementById('audio-element').paused"));
 assert(await ev("!document.querySelector('.td-jump,#tide-suggestions,#to-market') && document.querySelector('#search-btn').textContent==='Найти'"));
 await click('#future-design');await wait("activeTab==='home'");await page.reload();await wait("activeTab==='home'");assert.equal(loads,3);
 admin=false;await page.reload();await wait("userPoints===234");assert(await ev("!tide&&document.getElementById('future-design').hidden"));assert.equal(loads,3);
 assert.deepEqual(errors,[]);console.log('PASS audio, queue, gesture, artist, album, search, restore, exit, denied')
 }finally{await b.close();server.close()}
})().catch(e=>{console.error(e);process.exitCode=1;server.close()})
