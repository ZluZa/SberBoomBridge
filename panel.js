'use strict';
const el = id => document.getElementById(id);
const show = (id, yes) => { el(id).hidden = !yes; };
const put = (id, text) => { if (el(id).textContent !== text) el(id).textContent = text; };
const icons = {
  previous:'M5 5v14M19 5L8 12l11 7z',forward:'M19 5v14M5 5l11 7-11 7z',
  play:'M6 4l13 8-13 8z',pause:'M8 5v14m8-14v14',
  user:'M20 21a8 7 0 0 0-16 0M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
  refresh:'M20 10a8 8 0 1 0-1.6 7M20 4v6h-6',
  wifi:'M2 8q10-9 20 0M5 12q7-6 14 0M8.5 16q3.5-3 7 0M12 19h.1',
  cast:'M5 17H3a1 1 0 0 1-1-1V5q0-1 1-1h18q1 0 1 1v11q0 1-1 1h-2M6 21l6-7 6 7z',
  next:'M9 5l7 7-7 7',close:'M5 5l14 14M19 5L5 19',
  shield:'M12 2l8 3v6q0 7-8 11-8-4-8-11V5zM8 11l3 3 5-5',
  spotify:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M6 9q7-2 12 1M7 12q5.5-1.5 10 1M8 15q4-1 8 1',
  file:'M10 17V6l10-2v11M10 17a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0m10-2a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0M10 10l10-2',
  muted:'M3 9h4l5-4v14l-5-4H3zM16 9l6 6m0-6-6 6',
  volume:'M3 9h4l5-4v14l-5-4H3zM16 8q4 4 0 8M19 5q7 7 0 14',
  edit:'M4 16L17 3q1-1 2 0l2 2q1 1 0 2L8 20l-5 1zM14 6l4 4',
  tune:'M3 7h8m4 0h6M3 17h3m4 0h11M15 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M10 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  speaker:'M5 5c0-4 14-4 14 0v14c0 4-14 4-14 0zM5 5c0 4 14 4 14 0M9 13v2m3-4v6m3-4v2'
};
function icon(name){
  return '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="'+icons[name]+'"/></svg>';
}
document.querySelectorAll('[data-icon]').forEach(i=>i.innerHTML=icon(i.dataset.icon));
const views = {rooms:'Комнаты', remote:'Пульт', sound:'Звук', voice:'Голос', apps:'Интеграции'};
function navigate(){
  const view = Object.hasOwn(views,location.hash.slice(1)) ? location.hash.slice(1) : 'rooms';
  if(document.body.dataset.view==='remote'&&view!=='remote') resetSliders();
  document.body.dataset.view=view;
  put('title',views[view]);
  document.querySelectorAll('.page').forEach(p=>p.hidden=p.id!==view && !(p.id==='sources'&&view==='rooms'));
  document.querySelectorAll('nav a').forEach(a=>{
    if(a.hash==='#'+view) a.setAttribute('aria-current','page');
    else a.removeAttribute('aria-current');
  });
  show('refresh',view==='rooms');
  show('device',view!=='rooms'&&view!=='apps');
  window.scrollTo(0,0);
}
window.onhashchange=()=>{speechRevision++;navigate();};
navigate();
const presets={'Ровный':[0,0,0,0,0,0,0],'Бас':[6,4,1,0,0,0,0],'Речь':[-5,-3,0,2,4,2,0],'Ночь':[-5,-3,-1,1,2,0,-3]};
const sources={boxAuto:'Автоприём AirPlay 1',boxSpotify:'Spotify Connect',boxFile:'Аудиофайл',boxTest:'Две тихие ноты',boxAir:'AirPlay 1',air2:'AirPlay 2',air1:'AirPlay 1',spotify:'Spotify Connect',file:'Аудиофайл',test:'Тихий сигнал',speak:'Озвучка',tvtest:'Тест ТВ',hybrid1:'Авто · AirPlay 1',hybrid2:'Авто · AirPlay 2'};
let state, selected='', online=false, pending=false, revision=0, polling=false, errorTimer, queued=null;
let edited=false, saving=false, previousList, dialogKey;
const time = t=>t?new Date(t*1000).toLocaleTimeString('ru-RU'):'—';
const nameOf = d=>d.label||d.name;
function error(msg){
  put('error',msg); show('error',true);
  clearTimeout(errorTimer);
  errorTimer=setTimeout(()=>show('error',false),6500);
}
function modal(id,title){
  dialogKey=selected;
  if(id==='auth'){
    el('rememberLogin').checked=!!state?.boxStorage;
    if(state?.sberbox)el('fallback').open=true;
  }
  for (const key of ['auth','signout','rename','confirm','manualAddress','lanConfirm','restartConfirm']) show(key,key===id);
  put('modalTitle',title);
  el('modal').showModal();
}
const close = ()=>el('modal').close();
el('cancel').onclick=el('close').onclick=close;
el('modal').onclose=()=>{el('link').value='';show('return',false);el('fallback').open=!!state?.sberbox;queued=null;};
el('account').onclick=()=>state?.signed?modal('signout','Сбер ID в Bridge'):modal('auth','Вход в Сбер ID');
el('edit').onclick=()=>{el('label').value=state.devices[selected].label;modal('rename','Название комнаты');el('label').focus();};
el('rename').onsubmit=e=>{e.preventDefault();const label=el('label').value.trim();close();run('mix',{label},dialogKey);};
el('setAddress').onclick=()=>modal('manualAddress','Адрес колонки');
el('manualAddress').onsubmit=e=>{
  e.preventDefault();
  const address=el('address').value.trim();
  el('address').value='';close();
  run('address',{address},dialogKey);
};
function select(key){
  resetSliders();
  if(key!==selected){speechRevision++;el('trialConsent').checked=false;}
  selected=key;
  edited=false;
  sessionStorage.setItem('room',selected);
  render(state);
}
el('device').onchange=()=>select(el('device').value);
const rates=document.querySelectorAll('#outputRates button');
const latencyModes=document.querySelectorAll('#latencyModes button');
const latencyNames={stable:'Стабильный',fast:'Быстрый',minimum:'Минимальная'};
const latencyNotes={
  stable:'Обычный запас времени на подключение и передачу звука.',
  fast:'Сокращает время запуска. Если звук прерывается, выберите «Стабильный».',
  minimum:'Самый короткий буфер. Возможны пропуски в начале трека и заикания.'
};
for(const button of latencyModes)button.onclick=async()=>{
  const key=selected, airLatency=button.dataset.latency;
  if(!state?.devices[key]?.airLatency||airLatency===state.devices[key].airLatency)return;
  if(await run('mix',{airLatency},key))put('saved','Режим задержки сохранён');
};
for(const button of rates)button.onclick=async()=>{
  const key=selected, airBitrate=+button.dataset.rate;
  if(!state?.devices[key]?.airBitrate||airBitrate===state.devices[key].airBitrate)return;
  if(await run('mix',{airBitrate},key))put('saved','Битрейт AirPlay сохранён');
};
function renderQuality(d){
  show('outputQuality',!!d);
  if(!d)return;
  const configured=d.airBitrate, active=d.streamBitrate;
  for(const button of rates){
    button.hidden=+button.dataset.rate===256&&!state.airFrameMs?.[256];
    button.disabled=!configured;
    button.setAttribute('aria-pressed',String(+button.dataset.rate===(configured||64)));
  }
  const note=!configured?'Выбор битрейта появится после перезапуска Bridge.':
    active&&active!==configured?'Сейчас '+active+' кбит/с. Новый битрейт включится при следующей передаче.':
    configured===256?'Кадры по 5 мс. Поддержка колонкой не проверена. Если звук пропадёт или начнёт прерываться, вернитесь на 128 или 64 кбит/с и подключитесь заново.':
    configured===128?'Пробный режим. Если звук пропадёт или начнёт прерываться, выберите 64 кбит/с и подключитесь заново.':
    'Для этой комнаты. Битрейт меняется при следующей передаче.';
  put('outputNote',note);
  const mode=d.airLatency, live=d.streamLatency;
  for(const button of latencyModes){
    button.disabled=!mode;
    button.setAttribute('aria-pressed',String(button.dataset.latency===(mode||'stable')));
  }
  put('latencyNow',live?'Сейчас · '+latencyNames[live]:'');
  put('latencyNote',!mode?'Выбор задержки появится после перезапуска Bridge.':
    (live&&live!==mode?'Новый режим включится при следующей передаче. ':'')+latencyNotes[mode]);
}
const lastGain=new Map();
function makeCard(key){
  const card=document.createElement('article');
  card.className='roomCard';
  card.dataset.room=key;
  card.innerHTML='<button class="room"><i>'+icon('speaker')+'</i><span><strong></strong><small></small></span><span class="activity"><b></b><small></small></span></button>'+
    '<div class="quick"><div class="miniTransport">'+
    '<button data-mini="previous" title="Предыдущий трек">'+icon('previous')+'</button>'+
    '<button data-mini="toggle" class="miniPlay"></button>'+
    '<button data-mini="next" title="Следующий трек">'+icon('forward')+'</button></div>'+
    '<div class="miniVolume"><button data-mini="mute"></button><input type="range" min="0" max="100" step="1"><output></output></div></div>'+
    '<div class="miniFoot"><small></small><button class="openRemote">Пульт '+icon('next')+'</button></div>';
  const head=card.querySelector('.room'), slider=card.querySelector('input'), percent=card.querySelector('output');
  head.dataset.room=key;
  head.onclick=()=>select(key);
  card.querySelector('.openRemote').onclick=()=>{select(key);location.hash='remote';};
  for(const button of card.querySelectorAll('[data-mini]'))button.onclick=()=>{
    const d=state.devices[key], r=d?.remote;
    if(!d||pending||!online)return;
    const action=button.dataset.mini;
    if(action==='mute'&&button.dataset.mode==='gain'){
      if(!(d.source||d.airSender)||r?.phase==='ready')return;
      if(d.volume)lastGain.set(key,d.volume);
      return run('mix',{volume:d.volume?0:lastGain.get(key)||25},key);
    }
    if(action!=='mute'&&d.airSender)return sendRemote('airCommand',{command:action,sender:d.airSender},key);
    if(r?.phase!=='ready'||(action!=='mute'&&d.source))return;
    const command=action==='mute'?(r.muted?'unmute':'mute'):action==='toggle'?(r.playing?'pause':'play'):action;
    sendRemote(command,{},key);
  };
  slider.oninput=()=>{
    slider.dataset.drag=slider.dataset.mode;
    level(slider,slider.value);percent.textContent=slider.value+'%';
  };
  slider.onpointercancel=()=>{delete slider.dataset.drag;render(state);};
  slider.onchange=()=>{
    const mode=slider.dataset.drag;
    delete slider.dataset.drag;
    const d=state.devices[key], value=+slider.value;
    if(pending||!online||!d||!mode||mode!==slider.dataset.mode){
      if(online)render(state);
      return error('Проверьте состояние комнаты и повторите изменение громкости.');
    }
    if(mode==='gain'&&(d.source||d.airSender))return run('mix',{volume:value},key);
    if(mode==='physical'&&d.remote?.phase==='ready')sendRemote('volume',{value},key);
  };
  return card;
}
function updateCard(card,key,d){
  const b=card.querySelector('.room'), r=d.remote, ready=r?.phase==='ready';
  const air=!!d.airSender, airStream=d.source?.startsWith('AirPlay');
  const name=nameOf(d), gain=!ready&&!!(d.source||air);
  b.querySelector('strong').textContent=name;
  const method={direct:'Адресный ответ',multicast:'Групповой поиск',bonjour:'Bonjour'}[d.discovery];
  b.querySelector('small').textContent=d.seen?(method||'Bonjour')+' · '+d.firmware:
    d.lastSeen?'Ответ в '+time(d.lastSeen):d.address===false?'Из Сбер ID':d.verified?'Проверка в '+time(d.verified):'Сохранённый адрес';
  b.querySelector('b').textContent=d.seen||ready||d.frames?'В сети':d.reachable?'Адрес отвечает':'Не видна';
  b.querySelector('b').className=d.seen||ready||d.frames?'on':'';
  b.querySelector('.activity small').textContent=d.source?d.source+' · '+d.activity:ready?remoteSummary(r):physicalStates[r?.phase]||'Нет сеанса';
  const slider=card.querySelector('input'), label=gain?'Громкость Bridge':'Громкость колонки';
  const mode=gain?'gain':ready?'physical':'off', volume=gain?d.volume:r?.volume, muted=gain?!volume:r?.muted;
  card.classList.toggle('chosen',key===selected);
  card.querySelector('.quick').hidden=!ready&&!gain;
  card.querySelector('.miniTransport').hidden=!(air||airStream||ready&&!d.source);
  const foot=card.querySelector('.miniFoot small');
  foot.classList.toggle('wrap',!!(air||airStream||d.volumeNotice));
  const setup=card.querySelector('.openRemote');
  setup.setAttribute('aria-label','Пульт · '+name);
  if(airStream&&!state.continuousRemote)foot.textContent='Громкость Bridge · для пульта нужен перезапуск после музыки';
  else if(d.volumeNotice)foot.textContent=d.volumeNotice;
  else if(air||airStream)foot.textContent=label+(d.volumeBeforeAirPlay!=null?' · вернётся к '+d.volumeBeforeAirPlay+'%':'')+
    (air?' · треки AirPlay':' · отправитель недоступен');
  else if(gain)foot.textContent='Громкость Bridge · пульт подключится после передачи';
  else if(d.source&&ready)foot.textContent='Громкость колонки · треки на устройстве-источнике';
  else if(ready)foot.textContent=[r.artist,r.title].filter(Boolean).join(' · ')||'Громкость колонки';
  else if(r?.phase!=='off')foot.textContent=physicalStates[r?.phase]||'Подключение…';
  else foot.textContent=r?.note?.startsWith('В Связке ключей нет')?'Нужно первое сопряжение':r?.note||(!d.address?'Укажите адрес колонки':r?.paired?'Можно подключить пульт':d.inputs?.enabled.includes('remote')?'Жду подключения пульта':'Настройте пульт для этой комнаты');
  foot.title=foot.textContent;
  if(slider.dataset.mode!==mode)delete slider.dataset.drag;
  slider.dataset.mode=mode;
  slider.setAttribute('aria-label',label+' · '+name);
  slider.disabled=volume==null;
  if(!slider.dataset.drag){
    level(slider,volume??0);
    card.querySelector('output').textContent=volume==null?'—':volume+'%';
  }
  for(const button of card.querySelectorAll('[data-mini]')){
    const action=button.dataset.mini;
    if(action==='toggle'){
      const playing=air||airStream?!!d.frames:r?.playing;
      button.title=playing?'Пауза':'Воспроизвести';
      button.innerHTML=icon(playing?'pause':'play');
    }
    if(action==='mute'){
      button.dataset.mode=mode;
      button.title=(muted?'Включить звук':'Выключить звук')+(gain?' Bridge':' колонки');
      button.innerHTML=icon(muted?'muted':'volume');
    }
    button.disabled=action==='mute'?muted==null:!air&&(!ready||!!d.source);
    button.setAttribute('aria-label',button.title+(air&&action!=='mute'?' AirPlay':'')+' · '+name);
  }
}
function rooms(entries){
  const signature=JSON.stringify(entries.map(([k,d])=>[k,nameOf(d)]));
  const list=el('list'), selectBox=el('device');
  if(signature!==previousList){
    previousList=signature;
    list.replaceChildren();selectBox.replaceChildren();
    for(const [key,d] of entries){
      list.append(makeCard(key));
      selectBox.add(new Option(nameOf(d),key));
    }
    if(!entries.length){
      list.textContent=state.sberbox?'Колонки не найдены. Проверьте Wi-Fi или укажите адрес колонки ниже.':'Колонки не найдены. Проверьте Wi-Fi и доступ к локальной сети для Терминала.';
      selectBox.add(new Option('Нет колонок',''));
    }
  }
  entries.forEach(([key,d],i)=>updateCard(list.children[i],key,d));
  const pults=el('remoteList');
  if(pults.dataset.keys!==JSON.stringify(entries.map(([k])=>k))){
    pults.dataset.keys=JSON.stringify(entries.map(([k])=>k));
    pults.replaceChildren(...entries.map(([key])=>{
      const button=document.createElement('button');
      button.append(document.createElement('span'),document.createElement('small'));
      button.onclick=()=>select(key);
      return button;
    }));
  }
  entries.forEach(([key,d],i)=>{
    const b=pults.children[i];
    b.firstChild.textContent=nameOf(d);
    b.lastChild.textContent=d.remote?.phase==='ready'?remoteSummary(d.remote):physicalStates[d.remote?.phase]||'—';
    b.setAttribute('aria-pressed',String(key===selected));
  });
  el('device').value=selected;
  document.querySelectorAll('.room').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.room===selected)));
  put('count',entries.filter(([,d])=>d.seen||d.frames||d.remote?.phase==='ready').length+' из '+entries.length+' в сети');
}
const bands=()=>Array.from(el('eq').querySelectorAll('input'));
function sliders(){
  const current=bands().map(b=>+b.value);
  for(const slider of [el('volume'),...bands()]){
    const value=+slider.value;
    slider.style.setProperty('--value',100*(value-slider.min)/(slider.max-slider.min)+'%');
    if(slider.id==='volume') put('percent',value+'%');
    else slider.previousElementSibling.textContent=(value>0?'+':'')+value;
  }
  for(const b of el('presets').children) b.setAttribute('aria-pressed',String(String(current)===String(presets[b.textContent])));
}
function buildEQ(freq){
  if(el('eq').children.length)return;
  for(const f of freq){
    const l=document.createElement('label');
    l.innerHTML='<output></output><input type="range" min="-9" max="9" value="0"><span></span>';
    l.lastChild.textContent=f>=1000?f/1000+' кГц':f+' Гц';
    l.querySelector('input').setAttribute('aria-label',f+' Гц, дБ');
    el('eq').append(l);
  }
  for(const slider of [el('volume'),...bands()]){
    slider.oninput=()=>{edited=true;sliders();};
    slider.onchange=saveMix;
    slider.onblur=()=>{if(edited)saveMix();};
  }
  for(const [name,values] of Object.entries(presets)){
    const b=document.createElement('button');b.textContent=name;
    b.onclick=()=>{bands().forEach((input,i)=>input.value=values[i]);saveMix();};
    el('presets').append(b);
  }
  el('reset').onclick=()=>el('presets').firstChild.click();
}
async function saveMix(){
  if(!online||!selected){edited=false;return;}
  sliders();
  edited=true;
  if(saving)return;
  if(pending){edited=false;render(state);error('Дождитесь завершения операции.');return;}
  saving=true;
  const key=selected;
  put('saved','Сохраняю…');
  while(edited && key===selected){
    edited=false;
    const ok=await run('mix',{volume:+el('volume').value,bands:bands().map(s=>+s.value)},key);
    put('saved',ok?'Настройки сохранены':'Не удалось сохранить настройки');
  }
  saving=false;
  render(state);
}
el('findForm').onsubmit=async e=>{
  e.preventDefault();
  if(await run('discover',{ip:el('findIp').value.trim()}))el('findIp').value='';
};
function prepareBox(s){
  document.title='SberBoom Bridge · SberBox';
  show('musicSources',false);show('boxNote',true);show('findBox',true);
  document.querySelector('[data-act="native"]').hidden=true;
  el('fallback').open=true;
  el('bridgeLevels').querySelector('.level').hidden=true;
  show('volume',false);
  el('fallback').querySelector('summary').textContent='Вход через браузер';
  if(s.boxStorage){
    put('loginNote','Войдите под аккаунтом колонки.');
    el('rememberLogin').nextSibling.textContent='Запомнить вход на SberBox';
    el('rememberOptions').querySelector('small').textContent='Приставка сохранит зашифрованный ключ обновления. Пароль Сбер ID не сохраняется.';
    el('restoreOptions').querySelector('p').textContent='Можно повторить вход с приставки. Для смены аккаунта удалите сохранённый вход.';
    put('saveLogin','Запомнить вход на SberBox');
    put('keyNote','Если автоподключение включено, приставка восстановит пульт при запуске. «Отключить» действует до перезапуска, «Забыть» удаляет ключ.');
    put('lanSave','Сохранить на SberBox');
    put('lanRestore','Загрузить с SberBox');
    descriptions.pair[1]+=' После проверки связи приставка сохранит ключ пульта для следующих запусков.';
    descriptions.save[1]='Сохранить ключ на SberBox для автоматического подключения?';
  }else{
    put('loginNote','Сеанс Сбер ID действует до выхода или перезапуска Bridge.');
    put('keyNote','Ключ пульта хранится в памяти приставки до выхода или перезапуска Bridge.');
  }
  put('lanForget','Забыть сопряжение');
  put('eqNote','Настройки сохраняются для комнаты. Пока передача музыки выключена, они не влияют на звук колонки.');
  el('provider').querySelector('[value="ollama"]').hidden=true;
  descriptions.forget[1]='Удалить ключ пульта с приставки? Для повторного сопряжения понадобится нажать «+».';
}
function render(s){
  if(s.sberbox&&!state?.sberbox)prepareBox(s);
  if(state&&state.instance!==s.instance&&usingPlan())planAction();
  state=s;online=true;
  const entries=Object.entries(s.devices);
  if(!s.devices[selected]){
    if(selected)speechRevision++;
    const remembered=sessionStorage.getItem('room');
    const preferred=s.sberbox?(s.boxAudio?.auto||entries.find(([,x])=>x.remote?.saved&&x.account)?.[0]):'';
    selected=s.active||(s.devices[remembered]?remembered:preferred||entries[0]?.[0])||'';
  }
  const d=s.devices[selected], active=s.devices[s.active];
  el('session').classList.toggle('busy',s.busy);
  rooms(entries);buildEQ(s.bands);renderRemote(d);
  put('updated',s.scanning?'Поиск…':'Обновлено в '+time(s.scanned));
  put('server',s.sberbox?'Bridge · SberBox · Debian':'Bridge на этом Mac');el('server').classList.add('on');
  el('restart').disabled=!s.canRestart;
  el('restart').title=s.canRestart?'':'Дождитесь завершения операции Bridge';
  el('restartYes').disabled=!s.canRestart;
  put('roomName',d?nameOf(d):'Нет колонок');
  put('deviceName',d?[d.label?d.name:'SberBoom',d.firmware==='?'?'':d.firmware].filter(Boolean).join(' · '):'Проверьте сеть');
  show('setAddress',!!d?.account&&!d.seen&&!s.busy);
  put('deckStatus',d?(d.source?d.source+' · '+d.activity:d.remote?.phase==='ready'?'Пульт подключён':d.seen?'В сети · Нет сеанса':d.reachable?'Адрес отвечает · Ожидаю StarOS':'Не видна в сети'):'Нет подключения');
  el('deckStatus').classList.toggle('on',!!d?.seen);
  el('diagram').classList.toggle('playing',!!d?.frames||d?.remote?.playing===true);
  put('live',s.boxPlaying?'Выход SberBox':active?nameOf(active):'');
  put('status',s.status);
  const rate=active?.streamBitrate;
  const frameMs=s.airFrameMs?.[rate]??(rate===128?10:20);
  put('counter',s.active&&s.frames?(s.frames*frameMs/1000).toFixed(1)+' с · '+
    (rate?rate+' кбит/с · ':'')+s.frames+' пакетов':d?.verified?'Связь проверена в '+time(d.verified):'');
  show('hybrid',s.tvConfigured);
  const support=(!s.sberbox||s.boxStorage)&&typeof s.loginSaved==='boolean', saved=s.loginSaved&&!s.loginWarning;
  put('accountText',s.signed?(saved?'Сбер ID · Вход сохранён':'Сбер ID · Аккаунт'):'Войти в Сбер ID');
  show('loginWarning',!!s.loginWarning);put('loginWarning',s.loginWarning||'');
  show('rememberOptions',support);show('savedOptions',support);
  show('restoreOptions',!!s.loginSaved||!!s.loginWarning);
  show('loginOptions',!s.loginSaved);
  show('saveLogin',!saved);show('forgetLogin',!!s.loginSaved||!!s.loginWarning);
  if(s.boxStorage)put('loginInfo',s.loginWarning||(saved?'Вход сохранён на SberBox. Bridge восстановит его автоматически.':'Вход действует до остановки Bridge.'));
  else put('loginInfo',s.loginWarning||(saved?'Вход сохранён в Связке ключей. Bridge восстановит его автоматически при запуске.':'Сейчас вход действует до остановки Bridge. Можно сохранить ключ обновления в Связке ключей macOS.'));
  for(const id of ['saveLogin','forgetLogin','retryLogin','removeLogin'])el(id).disabled=s.busy;
  put('mqttState',s.mqtt);
  show('mqttForm',!s.mqttEnabled);
  el('apiKey').placeholder=s.openai?'Используется ключ сервера':'Только для этого запроса';
  const inputs=s.sberbox?null:d?.inputs;
  const automatic=kind=>!!inputs?.enabled.includes(kind);
  show('autoNote',!!inputs);
  put('autoNote',inputs?'«Авто» сохраняет выбор для '+nameOf(d)+'. AirPlay без кода доступен всем в сети. Музыка может прервать звук ТВ.':'');
  for(const [id,kind] of Object.entries(inputKinds)){
    const box=el(id);
    if(s.sberbox&&kind==='remote'){
      box.parentElement.hidden=!s.boxStorage||!d?.remote?.saved||typeof d.autoRemote!=='boolean';
      box.checked=!!d?.autoRemote;
      box.disabled=!online||pending||s.busy||!d?.remote?.saved;
      continue;
    }
    box.parentElement.hidden=!inputs||kind==='airFull'&&!s.airVolumeSupported;
    box.checked=automatic(kind);
    box.disabled=!online||!inputs||s.active===selected&&s.busy||(!s.signed&&kind!=='remote'&&!box.checked);
  }
  show('airLevelOptions',!!inputs&&!!s.airVolumeSupported);
  put('airLevelNote',d?.volumeNotice||(automatic('airFull')?
    d?.remote?.phase!=='ready'?'Нужен подключённый пульт. Без него громкость колонки не изменится.':
    'Сначала убавьте звук на отправителе. После паузы или отключения вернётся прежняя громкость.':
    'Уровень колонки останется прежним.'));
  const inputLabel=(kind,fallback)=>!automatic(kind)?fallback:!s.signed?'Войдите в Сбер ID':
    !d.account?'Комната не найдена в Сбер ID':!d.address?'Нужен адрес колонки':
    inputs[kind]==='Готов'?'Готов · '+inputs.name:inputs[kind]||'Запуск…';
  put('airInfo',inputLabel('air2','Без кода подключения'));
  put('spotifyInfo',inputLabel('spotify',s.spotify?'Для Spotify Premium в локальной сети':'Нужно установить librespot'));
  if(!edited&&!saving){
    el('volume').value=d?.volume??0;
    bands().forEach((b,i)=>b.value=d?.bands[i]??0);
    sliders();
  }
  for(const input of document.querySelectorAll('#sound button, #sound input, #volume, #edit'))input.disabled=!d;
  renderQuality(d);
  for(const b of document.querySelectorAll('[data-act]')){
    const a=b.dataset.act;
    if(a==='stop'||a==='unmqtt'){b.hidden=!(a==='stop'?s.busy:s.mqttEnabled);continue;}
    b.classList.toggle('waiting',automatic(a));
    b.disabled=automatic(a)||a!=='logout'&&(s.busy||(!d&&!['scan','native'].includes(a))||
      (a==='scan'&&s.scanning)||(a==='spotify'&&!s.spotify));
  }
  voiceControls();
  el('pick').disabled=s.busy||!d;
  if(s.sberbox){
    const chooser=el('boxOutput');
    const air=s.boxAudio?.auto, profile=s.devices[air];
    if(s.boxPlaying||s.boxAudio?.casting)chooser.value=s.boxPlaying?'box':'speaker';
    else if(air)chooser.value=s.boxAudio.autoCast?'speaker':'box';
    chooser.disabled=pending||s.busy||!!air;
    const cast=chooser.value==='speaker';
    const output=cast?!!s.boxAudio?.cast:!!s.boxAudio?.output;
    const available=output&&!!d&&(!cast||s.signed&&d.account);
    for(const action of ['boxTest','boxSpotify']){
      document.querySelector('[data-act="'+action+'"]').disabled=s.busy||!available;
    }
    el('bridgeLevels').querySelector('.level').hidden=!output;
    show('volume',output);
    show('outputQuality',!!(d && output && s.boxAudio?.air1));
    show('outputRates',cast);
    show('outputNote',cast);
    put('airFormat',cast?'SberCast · Opus · 48 кГц':'AirPlay 1 · PCM · 44,1 кГц');
    document.querySelector('#outputQuality h2').textContent=cast?'Передача на колонку':'Вывод AirPlay';
    if(d&&!cast){
      const offset={stable:'Без коррекции',fast:'На 100 мс раньше',minimum:'На 250 мс раньше'};
      put('latencyNote',offset[d.airLatency]+'. Применится при следующем запуске приёмника. Если включено «Авто», выключите и включите его снова. При обрывах вернитесь к стабильному режиму.');
    }
    el('boxPick').disabled=s.busy||!available;
    document.querySelector('[data-act="boxSpotify"]').hidden=!s.boxAudio?.spotify;
    show('boxAirRow',s.boxAudio?.air1||air);
    show('boxControls',output||air);
    const airButton=document.querySelector('[data-act="boxAir"]');
    airButton.disabled=!!air||!available||s.busy;
    airButton.classList.toggle('waiting',!!air);
    const sw=el('boxAuto');
    sw.checked=!!air;
    sw.disabled=pending||(!air&&(!available||s.busy));
    put('boxAirInfo',air?[s.boxAudio.note,profile?nameOf(profile):'Сохранённый профиль'].filter(Boolean).join(' · '):'Имя приёмника · SberBox Bridge');
    if(s.boxPlaying)put('counter',(s.frames/50).toFixed(1)+' с · '+s.frames+' кадров');
    const target=s.boxAudio?.casting?active:d;
    put('boxRoute',cast?(!s.signed?'Войдите в Сбер ID для передачи на колонку.':
      !target?.account?'Выберите колонку из Сбер ID.':
      'SberBox Bridge → '+nameOf(target)+' · по сети, без HDMI и Bluetooth. Звук ТВ на колонке может прерваться.'):
      !output?'Плеер SberBox не запущен. Для управления колонкой откройте «Пульт».':
      'Звук пойдёт на текущий аудиовыход приставки. '+(d?'Профиль «'+nameOf(d)+'» задаёт громкость Bridge, эквалайзер и задержку AirPlay.':'Выберите профиль комнаты.'));
    if(cast)put('eqNote','Громкость Bridge и эквалайзер применяются перед отправкой на SberBoom. Громкость самой колонки регулируется с пульта.');
    else if(output)put('eqNote','Для файлов и приёмников на выходе SberBox. Настройки сохраняются в выбранной комнате. Пульт и озвучка используют громкость самой колонки.');
  }
  el('account').disabled=s.busy&&!s.signed;
}
async function request(path,data,key=selected,direct=false,signal){
  const headers={'X-Bridge':'local','X-Speaker':key};
  if((path==='/do/native'||path==='/do/login')&&el('rememberLogin').checked)
    headers['X-Remember']='yes';
  if(direct) headers['X-Direct-Audio']='once';
  if(path.startsWith('/do/box'))headers['X-Output']=el('boxOutput').value;
  if(data && !(data instanceof Blob) && typeof data!=='string'){
    headers['Content-Type']='application/json';
    data=JSON.stringify(data);
  }
  const res=await fetch(path,{method:'POST',headers,body:data,signal});
  if(!res.ok){
    if(res.status===409)throw Error('Bridge занят. Дождитесь завершения операции.');
    throw Error(res.status<500?(await res.text()).slice(0,200):'Ошибка сервера Bridge.');
  }
  return res.json();
}
async function run(action,data,key=selected,tab=null){
  if(pending||!online){error('Дождитесь подключения к Bridge.');return false;}
  pending=true;revision++;
  if(action==='scan')put('updated','Поиск…');
  if(action==='address')put('status','Проверяю адрес…');
  try{
    const result=await request('/do/'+action,data,key,Object.hasOwn(sources,action));
    if(action==='begin'&&result.url){
      tab.opener=null;tab.location.replace(result.url);show('return',true);
    }else{
      render(result);
      if(action==='login'&&result.signed)close();
      if(action==='login'&&!result.signed)put('returnStatus',result.status);
    }
    return true;
  }catch(e){if(tab)tab.close();if(el('modal').open)close();error(e.message);return false;}
  finally{pending=false;}
}
function start(action,data){
  put('warning','Звук ТВ может пропасть до перезапуска колонки. Сначала убавьте громкость.');
  const cast=el('boxOutput').value==='speaker';
  if(action==='boxAuto'){
    const d=state.devices[selected];
    if(!d)return;
    put('route',(cast?'AirPlay 1 → колонка «':'AirPlay 1 · профиль «')+nameOf(d)+'». Приёмник будет доступен без пароля всем в домашней сети, в том числе после перезапуска.');
    put('warning',cast?'Музыка пойдёт прямо на колонку и может прервать звук ТВ. Включайте только в доверенной сети.':'Звук пойдёт на текущий аудиовыход SberBox. Включайте только в доверенной сети.');
    queued={action,data,output:el('boxOutput').value};
    put('start','Включить автоприём');
    return modal('confirm','Принимать AirPlay автоматически?');
  }
  if(state?.sberbox&&['boxTest','boxFile','boxAir','boxSpotify'].includes(action)){
    put('warning',cast?'Сначала убавьте громкость на колонке. Передача может прервать звук ТВ.':'Сначала убавьте громкость на приставке и телевизоре.');
    if(!state.devices[selected])return error('Выберите профиль комнаты.');
    queued={action,data,output:el('boxOutput').value};
    put('route',sources[action]+(cast?' → '+nameOf(state.devices[selected])+' по Wi-Fi.':' · системный выход SberBox. Профиль «'+nameOf(state.devices[selected])+'» не переключает звук на колонку.')+
      (['boxAir','boxSpotify'].includes(action)?' Приёмник доступен в локальной сети до остановки. Используйте только в доверенной сети.':''));
    put('start','Запустить');
    return modal('confirm',cast?'Передать на SberBoom?':'Вывод через SberBox?');
  }
  if(!state?.signed)return modal('auth','Вход в Сбер ID');
  if(!selected||!state.devices[selected])return;
  if(state.devices[selected].address===false)return modal('manualAddress','Адрес колонки');
  if(action==='speak'&&!data.text)return error('Введите текст для озвучки.');
  if(!Object.hasOwn(sources,action))return run(action,data);
  queued={action,data};
  const receiver=['air1','air2','spotify','hybrid1','hybrid2'].includes(action);
  put('route',sources[action]+' · '+nameOf(state.devices[selected])+(receiver?'. Приёмник будет доступен в локальной сети до остановки.':'.'));
  put('start',action==='speak'?'Озвучить':'Запустить');
  modal('confirm','Передать звук?');
}
el('start').onclick=()=>{
  const {action,data,output}=queued;
  close();
  if(output&&output!==el('boxOutput').value)return error('Выход изменился. Подтвердите передачу заново.');
  if(selected!==dialogKey||!state.devices[dialogKey])return error('Выберите колонку заново.');
  run(action,data,dialogKey);
};
document.querySelectorAll('[data-act]').forEach(b=>b.onclick=()=>{
  const a=b.dataset.act;
  if(['native','logout','unmqtt','stop','scan'].includes(a)){
    if(el('modal').open)close();
    if(a==='logout'){el('apiKey').value='';el('phrase').value='';el('question').value='';}
    return run(a);
  }
  start(a,a==='speak'?{text:el('phrase').value.trim()}:null);
});
el('begin').onclick=()=>{
  const tab=window.open('about:blank','_blank');
  if(tab)run('begin',null,selected,tab);
  else error('Разрешите открывать новую вкладку.');
};
el('login').onclick=()=>{const url=el('link').value.trim();el('link').value='';if(url)run('login',url);};
for(const [id,action] of Object.entries({saveLogin:'remember',forgetLogin:'forgetLogin',removeLogin:'forgetLogin',retryLogin:'restoreLogin'})){
  el(id).onclick=()=>{close();run(action);};
}
el('boxOutput').onchange=()=>render(state);
el('boxAuto').onchange=async e=>{
  const active=state.boxAudio.auto;
  e.target.checked=!!active;
  if(active)await run('boxAuto',{enabled:false,confirmed:true},active);
  else start('boxAuto',{enabled:true,confirmed:true});
};
el('boxPick').onclick=()=>el('file').click();
el('pick').onclick=()=>state.signed?el('file').click():modal('auth','Вход в Сбер ID');
el('file').onchange=()=>{
  const file=el('file').files[0];el('file').value='';
  if(!file?.size||file.size>33554432)return error('Выберите аудиофайл до 32 МБ.');
  start(state?.sberbox?'boxFile':'file',file);
};
let plan={}, planTimer, planRevision=0, asking=false, speechRevision=0;
const usingPlan=()=>el('provider').value==='chatgpt';
const automaticSpeech=()=>usingPlan()&&el('autoSpeak').checked;
function voiceControls(){
  const auto=automaticSpeech(), d=state?.devices[selected];
  const signed=!!plan.active;
  renderTrial(d);
  show('planSpeech',usingPlan()&&signed);
  show('questionLabel',!usingPlan()||signed);
  show('ask',!usingPlan()||signed);
  el('ask').disabled=asking||(usingPlan()&&(!signed||!el('planModel').value));
  el('ask').classList.toggle('primary',usingPlan());
  put('ask',asking?'Получаю ответ…':auto?'Спросить и озвучить':'Получить ответ');
  show('speechTarget',auto);
  if(auto)put('speechTarget',!state?.signed?'Для озвучки войдите в Сбер ID.':
    !d?'Выберите колонку.':!d.account?'Выберите колонку из своего Сбер ID.':
    !d.address?'Укажите адрес колонки в настройках комнаты.':
    'Колонка «'+nameOf(d)+'». Ответ получит сервис Сбера. Озвучка может прервать звук ТВ.');
}
function renderTrial(d){
  const t=state?.voiceTrial;
  show('homeTrial',!!t);
  if(!t)return;
  show('trialSetup',!t.running);
  show('trialStop',t.running);
  show('trialCode',t.ready);
  if(!t.ready){show('trialDraft',false);el('trialText').value='';}
  const room=state.devices[t.room];
  const missing=!state.signed?'Войдите в Сбер ID.':!plan.active||!usingPlan()?'Выберите «ChatGPT · подписка» и войдите в аккаунт.':
    !d?.account||!d.address?'Выберите доступную колонку из Сбер ID.':state.busy?'Дождитесь окончания передачи.':'';
  put('trialState',t.running?[(room?nameOf(room):'Комната недоступна'),t.ready?'Осталось вопросов: '+t.left:'Подключение…',t.seconds+' с',t.message].filter(Boolean).join(' · '):
    [t.message,missing||'Ответы прозвучат в комнате «'+nameOf(d)+'».'].filter(Boolean).join(' '));
  el('trialStart').disabled=!!missing||!el('trialConsent').checked||!el('planModel').value;
}
el('trialConsent').onchange=()=>renderTrial(state?.devices[selected]);
el('homeTrial').ontoggle=()=>{
  if(!el('homeTrial').open){el('trialConsent').checked=false;show('trialDraft',false);el('trialText').value='';}
};
for(const action of ['start','stop','code']){
  const button=el('trial'+action[0].toUpperCase()+action.slice(1));
  button.onclick=async()=>{
    button.disabled=true;
    try{
      const data=await request('/voice-trial',{action,model:el('planModel').value,generation:plan.generation,
        confirmed:el('trialConsent').checked},selected);
      if(action==='code'){
        el('trialText').value=data.scenario;show('trialDraft',true);el('trialText').select();
      }else{
        el('trialConsent').checked=false;
        state.voiceTrial=data;
        renderTrial(state.devices[selected]);
      }
    }catch(e){error(e.message);}
    finally{button.disabled=false;renderTrial(state?.devices[selected]);}
  };
}
function renderPlan(info){
  const previous=el('planModel').value;
  const same=plan.generation===info.generation;
  plan=info;
  show('planConnect',!info.active);
  show('planReady',!!info.active);
  const localLogin=state?.sberbox&&location.protocol==='https:';
  show('planOnMac',localLogin&&!info.pending);
  show('planChoice',!localLogin&&!!info.accounts.length&&!info.pending);
  show('planLogin',!localLogin&&!info.pending);
  show('planRememberOption',!!info.storage&&!localLogin&&!info.pending);
  show('planStorage',!!info.storage&&!!info.active);
  put('planSaved',info.saved?'Вход сохранён на SberBox':'Вход до перезапуска Bridge');
  show('planToggle',!!info.renewable);
  put('planToggle',info.saved?'Отключить автовход':'Запомнить вход на SberBox');
  show('planHint',!localLogin);
  show('planCancel',info.pending);
  const label=id=>'Аккаунт '+(info.accounts.indexOf(id)+1)+' · '+id.slice(-6);
  el('planAccounts').replaceChildren(...info.accounts.map(id=>new Option(label(id),id)),new Option('Добавить аккаунт',''));
  put('planAccount',info.active?'ChatGPT · '+label(info.active):'');
  el('planModel').replaceChildren(...Object.entries(info.models).map(([id,name])=>new Option(name,id)));
  if(same&&Object.hasOwn(info.models,previous))el('planModel').value=previous;
  put('planStatus',info.pending?'Завершите вход во вкладке ChatGPT.':info.notice);
  voiceControls();
}
async function planAction(action='status',tab=null){
  clearTimeout(planTimer);
  const rev=++planRevision;
  for(const id of ['planLogin','planCancel','planLogout','planToggle'])el(id).disabled=true;
  try{
    const info=await request('/chatgpt',{action,client:el('planAccounts').value,remember:el('planRemember').checked},'');
    if(rev!==planRevision){tab?.close();return;}
    if(tab){
      tab.opener=null;
      tab.location.replace(info.url);
      show('planCancel',true);show('planRememberOption',false);show('planLogin',false);show('planChoice',false);
      put('planStatus','Завершите вход во вкладке ChatGPT.');
    }else renderPlan(info);
    if(tab||info.pending)planTimer=setTimeout(()=>planAction(),1200);
  }catch(e){
    tab?.close();
    put('planStatus',e.message);
    if(action==='status'&&!el('planCancel').hidden)planTimer=setTimeout(()=>planAction(),1800);
  }finally{
    if(rev===planRevision)for(const id of ['planLogin','planCancel','planLogout','planToggle'])el(id).disabled=asking;
  }
}
el('planLogin').onclick=()=>{
  const tab=window.open('about:blank','_blank');
  if(tab)planAction('begin',tab);
  else put('planStatus','Разрешите открыть вкладку для входа в ChatGPT.');
};
el('planReload').onclick=()=>planAction();
window.addEventListener('focus',()=>{
  if(state?.sberbox&&usingPlan()&&!asking&&!plan.active&&!plan.pending&&!el('planLogin').disabled)planAction();
});
el('planCancel').onclick=()=>planAction('cancel');
el('planToggle').onclick=()=>planAction(plan.saved?'forget':'remember');
el('planLogout').onclick=()=>{
  el('question').value=el('phrase').value='';
  put('askStatus','');
  planAction('logout');
};
el('autoSpeak').onchange=voiceControls;
el('provider').onchange=()=>{
  const p=el('provider').value;
  show('modelFields',p!=='manual');show('openai',p==='openai');show('ollama',p==='ollama');
  show('chatgpt',usingPlan());
  el('apiKey').value='';put('askStatus','');
  voiceControls();
  if(usingPlan())planAction();
};
el('ask').onclick=async()=>{
  if(asking)return;
  const question=el('question').value.trim(), auto=automaticSpeech();
  if(!question)return error('Введите вопрос.');
  const key=selected, target=state?.devices[key], session=state?.speechSession;
  if(auto){
    if(!state?.signed)return modal('auth','Вход в Сбер ID');
    if(!target?.account)return error('Выберите колонку из своего Сбер ID.');
    if(!target.address)return modal('manualAddress','Адрес колонки');
    if(!online||pending||state.busy)return error('Дождитесь готовности Bridge.');
  }
  const route=speechRevision;
  const data=usingPlan()?{provider:'chatgpt',question,model:el('planModel').value,generation:plan.generation}:
    {provider:el('provider').value,question,key:el('apiKey').value.trim(),model:el('model').value.trim()};
  el('apiKey').value='';
  const controls=['provider','phrase','planModel','planLogout','planToggle','autoSpeak','question'];
  asking=true;
  for(const id of controls)el(id).disabled=true;
  voiceControls();
  put('askStatus',auto?'Жду ответ для «'+nameOf(target)+'»…':'Жду ответ модели…');
  try{
    const result=await request('/ask',data,'');
    el('phrase').value=result.answer;
    if(!auto)return put('askStatus','Ответ готов. Проверьте его перед озвучкой.');
    if(key!==selected||route!==speechRevision||!online||pending||state.busy||!state.signed||
       !state.devices[key]?.account||session!==state.speechSession||document.body.dataset.view!=='voice')
      return put('askStatus','Ответ готов. Комната или состояние Bridge изменились, автоозвучка отменена.');
    put('askStatus','Отправляю ответ на «'+nameOf(target)+'»…');
    const sent=await run('speak',{text:result.answer,speechSession:session,generation:data.generation},key);
    put('askStatus',sent?'Запрошена озвучка в «'+nameOf(target)+'». Статус передачи виден в сеансе Bridge.':
      'Ответ готов. Не удалось запустить озвучку.');
  }catch(e){
    put('askStatus',e.message);
    if(usingPlan())planAction();
  }finally{
    asking=false;
    for(const id of controls)el(id).disabled=false;
    voiceControls();
  }
};
el('tls').onchange=()=>el('port').value=el('tls').checked?8883:1883;
el('mqttForm').onsubmit=e=>{
  e.preventDefault();
  const data={host:el('broker').value.trim(),port:+el('port').value,user:el('mqttUser').value,password:el('mqttPass').value,tls:el('tls').checked,control:el('control').checked};
  el('mqttPass').value='';
  run('mqtt',data);
};
let restartInstance;
const restartInfo=el('restartInfo').textContent;
el('restartCancel').onclick=close;
el('restart').onclick=()=>{
  if(pending||!online||!state?.canRestart)return error('Дождитесь завершения операции Bridge.');
  restartInstance=state.instance;
  const login=state.loginSaved&&!state.loginWarning?'Bridge попробует восстановить вход в Сбер ID автоматически.':
    'Для SberCast потребуется снова войти в Сбер ID.';
  put('restartInfo',restartInfo+' '+login);
  show('restartActions',true);
  modal('restartConfirm','Перезапустить Bridge?');
};
el('modal').oncancel=e=>{if(el('close').disabled)e.preventDefault();};
el('restartYes').onclick=async()=>{
  if(pending||!online||!state?.canRestart)return;
  pending=true;revision++;
  el('close').disabled=true;
  show('restartActions',false);
  put('modalTitle','Перезапуск Bridge');
  put('restartInfo','Ждём запуск сервера. Панель обновится автоматически…');
  try{
    await request('/restart',{instance:restartInstance,confirmed:true},'',false,AbortSignal.timeout(6000));
    const until=Date.now()+30000;
    while(Date.now()<until){
      await new Promise(resolve=>setTimeout(resolve,750));
      try{
        const response=await fetch('/state',{cache:'no-store',signal:AbortSignal.timeout(2500)});
        const next=await response.json();
        if(next.instance&&next.instance!==restartInstance){
          location.reload();
          return;
        }
      }catch{ /* The local listener is down while Bridge starts. */ }
    }
    throw Error('Bridge не ответил за 30 секунд. Если панель не подключится, проверьте сервер Bridge.');
  }catch(e){
    pending=false;
    el('close').disabled=false;
    put('modalTitle','Не удалось подтвердить перезапуск');
    put('restartInfo',e.message);
    update();
  }
};
async function update(){
  if(pending||polling)return;
  polling=true;
  const startRev=revision;
  try{
    const response=await fetch('/state',{signal:AbortSignal.timeout(6000)});
    const s=await response.json();
    if(startRev===revision&&!pending)render(s);
  }catch{
    if(startRev===revision){
      online=false;
      el('restart').disabled=el('restartYes').disabled=true;
      resetSliders();
      show('lanControls',false);put('lanBadge','Нет связи');
      put('server','Сервер недоступен');el('server').classList.remove('on');
      put('status','Проверьте подключение к серверу Bridge.');
      put('deckStatus','Нет связи с Bridge');
      put('updated','Нет обновлений');
      put('count','Нет данных');
      el('list').textContent='Подключение к Bridge потеряно.';previousList=null;
      for(const id of Object.keys(inputKinds))el(id).disabled=true;
    }
  }finally{polling=false;}
}

// A page refresh never initiates pairing or sends playback commands.
let challenge='', seeking=false, settingVolume=false;
const physicalStates={
  connecting:'Подключение', pairing:'Ожидаю «+»', reading:'Обновление', ready:'Подключён', off:'Отключён'
};
const descriptions={
  pair:['Сопрячь колонку','Начинайте, только когда колонка свободна. Она может подать сигнал. Дождитесь запроса и нажмите «+» на корпусе этой колонки. Первое локальное подключение выполняйте в доверенной сети.','Начать сопряжение'],
  save:['Сохранить ключ','Сохранить доступ к этой колонке в Связке ключей macOS? Существующий ключ этой комнаты будет заменён.','Сохранить'],
  forget:['Забыть колонку','Закрыть пульт и удалить его ключ из памяти и Связки ключей на этом Mac? Для повторного сопряжения понадобится нажать «+».','Забыть']
};
function remoteSummary(r){
  if(r?.phase!=='ready')return r?.phase&&r.phase!=='off'?physicalStates[r.phase]:'Нет сеанса';
  return [r.playing===true?'Играет':r.playing===false?'Пауза':'Пульт',r.muted?'Без звука':r.volume!=null?r.volume+'%':''].filter(Boolean).join(' · ');
}
function resetSliders(){
  seeking=settingVolume=false;
}
const clock=sec=>Math.floor(sec/60)+':'+String(sec%60).padStart(2,'0');
function level(input,value){
  input.value=value;
  input.style.setProperty('--value',(100*value/input.max)+'%');
}
function renderRemote(d){
  const r=d?.remote, ready=r?.phase==='ready', waiting=r&&r.phase!=='off'&&!ready;
  if(!ready)resetSliders();
  put('lanTitle',d?nameOf(d):'Пульт колонки');
  put('lanBadge',r?physicalStates[r.phase]:'');
  show('lanSetup',!!r&&r.phase==='off');
  show('lanControls',ready);
  show('lanKeys',!!r&&!waiting);
  show('lanDisconnect',(ready||waiting)&&state.active!==selected);
  el('lanForget').disabled=state.active===selected;
  put('lanDisconnect',waiting?'Отменить':'Отключить пульт');
  show('lanSave',(!state.sberbox||state.boxStorage)&&ready&&!r.saved);
  show('lanSession',ready||waiting);
  show('lanConnect',!!r?.paired);
  show('lanPair',!r?.paired&&!(state.boxStorage&&r?.saved));
  show('lanRestore',(!state.sberbox||(state.boxStorage&&r?.saved))&&!r?.paired);
  el('lanPair').disabled=el('lanRestore').disabled=el('lanConnect').disabled=!d?.address||state.active===selected;
  if(!d)return put('lanNote','Выберите колонку в разделе «Комнаты».');
  if(!r)return put('lanNote','Пульт станет доступен после следующего запуска Bridge. Текущий сеанс продолжает работать.');
  if(r.phase==='off'){
    put('lanNote',r.note||(!d.address?'Укажите адрес колонки в разделе «Комнаты».':
      state.active===selected?'Дождитесь завершения передачи Bridge в этой комнате.':
      state.boxStorage&&r.saved?'Ключ сохранён на SberBox. Можно подключиться без повторного сопряжения.':
      r.paired?'Ключ в памяти. Можно подключиться без повторного сопряжения.':'Подключите пульт к этой колонке по домашней сети.'));
    return;
  }
  if(waiting)return put('lanNote',r.phase==='pairing'?'Нажмите «+» на выбранной колонке в течение двух минут.':
    r.phase==='reading'?'Получаю состояние колонки…':'Устанавливаю соединение…');
  put('lanNote',r.note||(d.airSender?'Громкость меняется на колонке. Команды плеера отправляются в AirPlay.':d.source?'Громкость меняется на колонке. Управляйте треками в источнике звука.':
    !r.saved&&!state.continuousRemote?'Пульт подключён. Нажмите «Сохранить в Связке ключей», чтобы он подключался после перезапуска.':'Пульт подключён. Команды отправляются сразу.'));
  const source={MUSIC:'Музыка',BLUETOOTH:'Bluetooth',PODCAST:'Подкаст',RADIO:'Радио'}[r.media]||r.media;
  put('lanSource',[source,r.playing===true?'Играет':r.playing===false?'Пауза':''].filter(Boolean).join(' · ')||'Источник неизвестен');
  put('lanTrack',r.title||'Нет данных о треке');
  put('lanArtist',r.artist||'');
  show('lanProgress',!d.airSender&&!!r.duration&&r.position!=null);
  if(!seeking&&r.duration){
    el('lanSeek').max=r.duration-1;
    level(el('lanSeek'),Math.max(0,Math.min(r.position,r.duration-1)));
    put('lanElapsed',clock(r.position||0));put('lanDuration',clock(r.duration));
  }
  if(!settingVolume){
    level(el('lanVolume'),r.volume??0);
    put('lanPercent',r.volume==null?'—':r.volume+'%');
  }
  el('lanMute').dataset.lan=r.muted?'unmute':'mute';
  put('lanMute',r.muted?'Включить звук':'Выключить звук');
  show('lanStereo',!!r.stereo);
  for(const button of document.querySelectorAll('[data-lan]'))button.disabled=!!d.source&&!d.airSender;
  for(const a of ['play','pause'])document.querySelector('[data-lan="'+a+'"]').hidden=!!d.airSender&&(a==='play'?!!d.frames:!d.frames);
  if(d.airSender){
    put('lanSource','AirPlay 2');
    put('lanTrack',d.frames?'Идёт передача':'Ожидание музыки');
    put('lanArtist','');
  }
  el('lanMute').disabled=r.muted==null;
  el('lanVolume').disabled=r.volume==null;
  el('lanSeek').disabled=!!d.source||!(r.duration>1);
  put('lanTime',[r.updated?'Опрос в '+time(r.updated):'',
    r.saved?'Ключ сохранён':'Ключ в памяти'].filter(Boolean).join(' · '));
}
async function sendRemote(action,extra={},key=selected){
  if(pending||!online||!key||!state?.devices[key]||(key!==selected&&document.body.dataset.view!=='rooms'))return error('Проверьте выбранную комнату и подключение Bridge.');
  pending=true;revision++;
  if(!state.sberbox&&['save','restore','forget'].includes(action))put('lanNote','Ожидаю Связку ключей macOS…');
  try{
    const physical=['previous','next','play','pause','mute','unmute','volume','seek'].includes(action);
    // A running pre-update server cannot be replaced during AirPlay. Use its
    // old per-room API only for a command explicitly clicked in the panel.
    if(!state.continuousRemote&&physical){
      const permit=await request('/remote',{action:'arm',confirmed:true},key);
      if(!permit.grant)throw Error('Обновите панель после перезапуска Bridge.');
      extra.grant=permit.grant;
    }
    const result=await request('/remote',{action,remember:!state.sberbox||!!state.boxStorage,...extra},key);
    if(action==='disconnect'||action==='forget')resetSliders();
    render(result.state);
  }catch(e){resetSliders();render(state);error(e.message);}
  finally{pending=false;}
}
for(const action of ['pair','save','forget']){
  el('lan'+action[0].toUpperCase()+action.slice(1)).onclick=()=>{
    if(!state?.devices[selected]?.remote||pending)return;
    const [title,warning,yes]=descriptions[action];
    challenge=action;
    put('lanWarning',warning+(action==='pair'&&state.continuousRemote&&!state.sberbox?' Ключ сохранится в Связке ключей Mac, пульт будет подключаться автоматически.':''));
    put('lanYes',yes);
    modal('lanConfirm',title+' · '+nameOf(state.devices[selected]));
  };
}
el('lanYes').onclick=()=>{close();sendRemote(challenge,{confirmed:true},dialogKey);};
el('lanCancel').onclick=close;
for(const action of ['connect','restore','disconnect'])
  el('lan'+action[0].toUpperCase()+action.slice(1)).onclick=()=>sendRemote(action);
function physical(action,value){
  if(state?.devices[selected]?.remote?.phase!=='ready'||document.body.dataset.view!=='remote')return error('Сначала подключите пульт.');
  const sender=state.devices[selected].airSender;
  if(sender&&['next','previous','play','pause'].includes(action))
    return sendRemote('airCommand',{command:['play','pause'].includes(action)?'toggle':action,sender});
  sendRemote(action,{value});
}
document.querySelectorAll('[data-lan]').forEach(b=>b.onclick=()=>physical(b.dataset.lan));
el('lanVolume').oninput=e=>{settingVolume=true;level(e.target,e.target.value);put('lanPercent',e.target.value+'%');};
el('lanVolume').onchange=e=>{settingVolume=false;physical('volume',+e.target.value);};
el('lanSeek').oninput=e=>{seeking=true;level(e.target,e.target.value);put('lanElapsed',clock(+e.target.value));};
el('lanSeek').onchange=e=>{seeking=false;physical('seek',+e.target.value);};
const inputKinds={autoAir:'air2',autoSpotify:'spotify',autoRemote:'remote',airFull:'airFull'};
for(const [id,kind] of Object.entries(inputKinds)){
  el(id).onchange=async e=>{
    const enabled=e.target.checked,key=selected;
    e.target.disabled=true;
    if(state.sberbox&&kind==='remote'){
      await run('mix',{autoRemote:enabled},key);
      if(online)render(state);
    }else if(!await run('input',{kind,enabled,confirmed:true},key)&&online)render(state);
  };
}
update();setInterval(update,1500);
