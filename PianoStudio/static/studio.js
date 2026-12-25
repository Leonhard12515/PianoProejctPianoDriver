import {PianoAudio, beatAt, timeAt} from './audio.js';

const paths = {
  sliders:'M4 6h4m4 0h8M4 12h10m4 0h2M4 18h2m4 0h10M8 3v6m6 0v6m-6 0v6',
  fine:'M4 7h9m4 0h3M4 17h3m4 0h9M13 4v6M8 14v6',
  search:'M20 20l-5-5M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0',
  plus:'M12 5v14M5 12h14',clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 6v6l4 2',
  notes:'M9 17V6l11-3v11M9 9l11-3M9 17c0 1.8-1.7 3-3.5 3S2 19.2 2 17.8s1.6-2.8 3.5-2.8c1.5 0 2.5.4 3.5 1M20 14c0 1.6-1.7 3-3.5 3S13 16.2 13 14.8s1.6-2.8 3.5-2.8c1.5 0 2.5.4 3.5 1',
  layers:'m3 8 9-5 9 5-9 5zM3 12l9 5 9-5M3 16l9 5 9-5',
  sparkles:'m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 15v5m-2.5-2.5h5M4 3v4M2 5h4',
  chevron:'m6 9 6 6 6-6',headphones:'M4 15v-3a8 8 0 0 1 16 0v3M4 13h2a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1zm14 0h2a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1h-2a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1z',
  volume:'M3 9h4l5-4v14l-5-4H3zM16 8a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14',
  play:'m7 4 13 8-13 8z',pause:'M6 5h4v14H6zm8 0h4v14h-4z',stop:'M5 5h14v14H5z',
  refresh:'M20 8a8 8 0 1 0 .2 7M20 3v5h-5',download:'M12 4v11m-5-5 5 5 5-5M5 20h14',list:'M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01',piano:'M3 5h18v14H3zM7 6v7m3-7v7m5-7v7m3-7v7M7.5 14v5m4.5-8v8m4.5-5v5'
};
function icon(name) {
  const solid = ['play','pause','stop'].includes(name);
  return '<svg class="ico" aria-hidden="true" viewBox="0 0 24 24" fill="'+(solid?'currentColor':'none')+'" stroke="currentColor" stroke-width="'+(solid?'0':'1.6')+'" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[name]+'"/></svg>';
}
document.querySelectorAll('[data-icon]').forEach(el => el.outerHTML = icon(el.dataset.icon));
const $ = id => document.getElementById(id);
const piano = new PianoAudio();
const state = {songs:[], piece:null, version:'original', filter:'All', settings:{}, render:'absent', stamp:0, previewStamp:0, board:'idle', playingRequest:false};
const modelNames = ['temperature','top_p','seed','max_tempo','pedal_offset'];
const clock = seconds => {
  const s = Math.floor(Math.max(0,seconds||0));
  return Math.floor(s/60)+':'+String(s%60).padStart(2,'0');
};
function notice(message) {
  $('notice').querySelector('span').textContent = message;
  $('notice').hidden = false;
}
$('notice').querySelector('button').onclick = () => $('notice').hidden = true;
async function api(route, body) {
  const options = body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json','X-Piano-Studio':'1'},body:JSON.stringify(body)};
  const response = await fetch('/api/'+route, options);
  if (!response.ok) {
    const error = await response.json().catch(()=>({}));
    throw new Error(error.error || 'The local studio is unavailable.');
  }
  return response.json();
}
function bind(action) {
  return async (...args) => {
    try { await action(...args); }
    catch (error) { notice(error.message); }
  };
}
function strElement(tag, cls, text) {
  const el = document.createElement(tag);
  el.className = cls; el.textContent = text;
  return el;
}

let libraryRequest = 0, searchTimer;
async function loadLibrary(offset=0) {
  clearTimeout(searchTimer);
  const request=++libraryRequest;
  const params=new URLSearchParams({q:$('search').value, group:state.filter, archive:$('archive').value, offset});
  const page=await api('library-page?'+params);
  if (request!==libraryRequest) return;
  state.page=page;
  state.songs=page.items;
  const archive=$('archive').value;
  $('archive').replaceChildren(new Option('All collections',''),
    ...Object.entries(page.archives).map(([name,n])=>new Option(name+' · '+n.toLocaleString(),name)));
  $('archive').value=archive;
  $('archive').hidden=state.filter!=='All';
  $('libCount').textContent=page.total.toLocaleString()+' pieces in your library';
  $('previousSongs').parentElement.hidden=page.matched<=page.limit;
  $('previousSongs').disabled=page.offset===0;
  $('nextSongs').disabled=page.offset+page.limit>=page.matched;
  $('pageRange').textContent=(page.offset+1).toLocaleString()+'–'+(page.offset+page.items.length).toLocaleString()+' / '+page.matched.toLocaleString();
  drawLibrary();
  $('songs').scrollTop=0;
}
function drawLibrary() {
  const songs = state.songs;
  const fragment = document.createDocumentFragment();
  const colors = ['#758768','#a88a53','#916d65','#657c81','#8d8263','#7e748b','#7e8960'];
  for (const group of ['Uploads','Project','Repertoire']) {
    const entries=songs.filter(s=>s.collection===group);
    if (!entries.length) continue;
    fragment.append(strElement('div','group-title',({Project:'PROJECT PIECES',Repertoire:'PIANO COLLECTION',Uploads:'YOUR UPLOADS'})[group]));
    for (const [i,s] of entries.entries()) {
      const el = document.createElement('button');
      el.className='song'+(state.piece?.id===s.id?' selected':'');
      el.dataset.id=s.id;
      el.title=s.title+' · '+s.composer;
      el.setAttribute('aria-pressed',String(state.piece?.id===s.id));
      const art=strElement('span','art','');
      art.style.setProperty('--tile',colors[(i+(group==='Repertoire'?2:0))%colors.length]);
      art.innerHTML=icon('notes');
      const copy=strElement('span','song-copy','');
      const credit=s.archive && s.archive!==s.composer ? s.composer+' · '+s.archive : s.composer;
      copy.append(strElement('strong','',s.title),strElement('small','',credit));
      el.append(art,copy,strElement('span','duration',clock(s.duration)));
      const row=strElement('div','song-row','');
      const queue=strElement('button','queue-song queue-add','');
      queue.innerHTML=icon('plus');
      queue.dataset.queuePiece=s.id;
      queue.title='Add '+s.title+' to the piano queue';
      queue.setAttribute('aria-label',queue.title);
      const render=strElement('button','queue-song','Render');
      render.dataset.renderPiece=s.id;
      render.title='Render '+s.title+' in the background with the current model settings';
      render.setAttribute('aria-label',render.title);
      render.hidden=!state.config?.generate;
      row.append(el,queue,render);
      fragment.append(row);
    }
  }
  if (!songs.length) fragment.append(strElement('p','empty',state.filter==='Uploads'&&!$('search').value?'Add a MIDI file to start your upload library.':'No matching songs.'));
  $('songs').replaceChildren(fragment);
}
$('songs').onclick=bind(async e=>{
  const queued=e.target.closest('[data-queue-piece]');
  if (queued) {
    const settings=pianoSettings();
    if (!settings) return;
    queued.disabled=true;
    try { boardStatus(await api('queue-add',{...payload('original',queued.dataset.queuePiece),...settings})); }
    finally { queued.disabled=false; poll(); }
    return;
  }
  const render=e.target.closest('[data-render-piece]');
  if (render) {
    render.disabled=true;
    try {
      const piece=render.dataset.renderPiece;
      await api('render',{piece,model:model()});
      $('renderQueue').open=true;
      await Promise.all([refreshJobs(),piece===state.piece?.id && watchRender(false)]);
    } finally {render.disabled=false;}
    return;
  }
  const row=e.target.closest('.song');
  if (row) await selectPiece(state.songs.find(s=>s.id===row.dataset.id));
});
$('search').oninput=()=>{
  libraryRequest++;
  clearTimeout(searchTimer);
  searchTimer=setTimeout(bind(()=>loadLibrary()),120);
};
$('previousSongs').onclick=bind(()=>loadLibrary(state.page.offset-state.page.limit));
$('nextSongs').onclick=bind(()=>loadLibrary(state.page.offset+state.page.limit));
$('archive').onchange=bind(()=>loadLibrary());
function setFilter(name) {
  state.filter=name;
  $('archive').value='';
  for (const b of document.querySelectorAll('[data-filter]')) {
    b.classList.toggle('active',b.dataset.filter===name);
    b.setAttribute('aria-pressed',String(b.dataset.filter===name));
  }
  return loadLibrary();
}
for (const btn of document.querySelectorAll('[data-filter]')) {
  btn.onclick=bind(()=>setFilter(btn.dataset.filter));
}
$('import').onclick=()=>$('file').click();
$('file').onchange=bind(async ()=>{
  const file=$('file').files[0];
  if (!file) return;
  $('file').value='';
  const response=await fetch('/api/upload',{method:'POST',headers:{'X-Piano-Studio':'1','X-Midi-Filename':encodeURIComponent(file.name)},body:file});
  const result=await response.json();
  if (!response.ok) throw new Error(result.error);
  $('search').value='';
  await setFilter('Uploads');
  await selectPiece(result.item);
});

function model() {
  const values={};
  for (const k of modelNames) {
    const input=$(k);
    if (k==='seed') {
      values[k]=input.value.trim()||null;
      if (values[k]!==null && !/^[+-]?\d+$/.test(values[k])) throw new Error('Enter a whole number for the random seed.');
    } else {
      values[k]=input.valueAsNumber;
      if (!input.checkValidity() || !Number.isFinite(values[k]) || (['temperature','top_p'].includes(k) && values[k]<=0)) throw new Error('Check '+input.labels[0].textContent+' in Advanced.');
    }
  }
  return values;
}
function payload(version=state.version, piece=state.piece.id) {
  return {piece, version, model:version==='generated'?model():{}, speed:Number($('speed').value), pedal:$('pedal').value,
    keyReturn:$('keyReturn').value==='' ? null : $('keyReturn').valueAsNumber};
}
function buttons() {
  const generated=state.version==='generated';
  for (const [id,isOn] of [['original',!generated],['generate',generated]]) {
    $(id).classList.toggle('selected',isOn);
    $(id).setAttribute('aria-pressed',String(isOn));
  }
  for(const b of document.querySelectorAll('[data-version]')) {
    const v=b.dataset.version;
    b.hidden=v==='score'&&!state.piece?.paired || v==='generated'&&!state.config?.generate;
    b.disabled=v==='generated'&&state.render!=='ready';
    b.classList.toggle('active',state.version===v);
    b.setAttribute('aria-pressed',String(state.version===v));
  }
  $('generate').disabled=['queued','rendering'].includes(state.render);
  $('listen').disabled=!piano.data;
  $('previewBack').disabled=$('previewAhead').disabled=!piano.data;
  $('play').disabled=state.playingRequest || !piano.data || !$('port').value || ['preparing','stopping','playing','seeking'].includes(state.board);
  $('queueAdd').disabled=state.playingRequest || !piano.data || !$('port').value;
}
const previewCache=new Map();
let pendingPassage = {beat:0, resume:false};
async function loadPreview(version,{keep=true, resume}={}) {
  const stamp=++state.previewStamp;
  // Keep the same musical cursor even if another switch arrives during a fetch.
  if (!keep) pendingPassage={beat:0,resume:false};
  else if (piano.data) pendingPassage={beat:beatAt(piano.now(),piano.data.beats),resume:piano.playing||piano.loading};
  const beat=pendingPassage.beat;
  resume ??= pendingPassage.resume;
  piano.pause(); piano.data=null;
  state.version=version; buttons();
  const data=payload(version);
  const key=JSON.stringify([data.piece,version,data.model,data.pedal,data.pedal==='adaptive'?data.speed:1]);
  let result=previewCache.get(key);
  if (!result) {
    result=await api('preview',{...data,keyReturn:null});
    previewCache.set(key,result);
    if (previewCache.size>18) previewCache.delete(previewCache.keys().next().value);
  }
  if (stamp!==state.previewStamp) return;
  piano.data=result; piano.speed=Number($('speed').value);
  piano.position=Math.max(0,Math.min(result.duration,timeAt(beat,result.beats)));
  $('songDuration').textContent=clock(result.duration);
  $('songNotes').textContent=result.notes.length.toLocaleString()+' notes';
  $('previewCaption').textContent=({original:state.piece.paired?'Pianist recording':'Original performance',generated:'Generated interpretation',score:'Written score'})[version];
  $('endTime').textContent='/ '+clock(result.duration/piano.speed);
  $('seek').max=result.duration;
  buttons(); paintRoll(); updateTransport();
  if (resume) await piano.start();
}
async function selectPiece(piece, version='original') {
  state.stamp++;
  piano.pause(); piano.data=null; piano.position=0;
  state.piece=piece;
  state.render='absent';
  $('songTitle').textContent=state.piece.title;
  $('songComposer').textContent=state.piece.composer;
  $('songDuration').textContent=clock(state.piece.duration);
  $('songNotes').textContent='Loading…';
  $('renderState').hidden=true;
  $('renderNote').textContent='Shape a score with PianistTransformer.';
  $('notice').hidden=true;
  drawLibrary();
  await Promise.all([loadPreview(version,{keep:false,resume:false}),watchRender(false)]);
}
let jobsTimer, jobsRequest=0, jobsSignature;
async function refreshJobs() {
  clearTimeout(jobsTimer);
  const request=++jobsRequest;
  let active=false;
  try {
    const jobs=await api('renders');
    if (request!==jobsRequest) return;
    const pending=jobs.filter(j=>j.state==='queued').length;
    const running=jobs.filter(j=>j.state==='rendering').length;
    active=Boolean(pending||running);
    $('renderQueue').hidden=!jobs.length;
    $('queueCount').textContent=[running && 'Rendering',pending && pending+' queued'].filter(Boolean).join(' · ') || 'Recent';
    // Preserve keyboard focus on actions while polling elapsed time.
    const signature=JSON.stringify(jobs.map(j=>[j.key,j.piece.id,j.state,j.message]));
    if (signature===jobsSignature) return;
    jobsSignature=signature;
    const rows=jobs.map(job=>{
      const row=document.createElement('li');
      const label={queued:'Queued',rendering:'Rendering',ready:'Ready',error:'Failed'}[job.state];
      const name=strElement('span','job-name',job.piece.title);
      name.title='Temperature '+job.model.temperature+' · top-p '+job.model.top_p+
        ' · seed '+(job.model.seed??'random')+' · '+job.model.max_tempo+' BPM ceiling · pedal offset '+job.model.pedal_offset;
      if (job.state==='error') name.append(strElement('small','job-error',job.message));
      row.append(name,strElement('span','job-status',label));
      if (job.state==='ready' || job.state==='error') {
        const action=strElement('button','',job.state==='ready'?'Open take':'Retry');
        action.onclick=bind(async ()=>{
          if (job.state==='ready') {
            for (const k of modelNames) $(k).value=job.model[k]??'';
            await selectPiece(job.piece,'generated');
          } else {
            await api('render',{piece:job.piece.id,model:job.model});
            await Promise.all([refreshJobs(),job.piece.id===state.piece?.id && watchRender(false)]);
          }
        });
        row.append(action);
      }
      return row;
    });
    $('renderJobs').replaceChildren(...rows);
  } finally {
    if (request===jobsRequest) jobsTimer=setTimeout(()=>refreshJobs().catch(()=>{}),active?1000:4000);
  }
}
let renderTimer;
async function watchRender(start, selectWhenReady=start && !piano.playing && !piano.loading) {
  clearTimeout(renderTimer);
  const stamp=state.stamp;
  const params=model();
  const result=await api(start?'render':'render-status',{piece:state.piece.id,model:params});
  if (start) await refreshJobs();
  if (stamp!==state.stamp || JSON.stringify(params)!==JSON.stringify(model())) return;
  state.render=result.state;
  $('renderState').hidden=!['error','queued','rendering'].includes(result.state);
  if (['queued','rendering'].includes(result.state)) {
    $('renderState').textContent=result.state==='queued'?'Queued for background rendering.':
      'Rendering in the background · '+clock(result.seconds)+' elapsed.';
    renderTimer=setTimeout(bind(()=>watchRender(false,selectWhenReady)),1200);
  } else if (result.state==='error') $('renderState').textContent=result.message;
  $('renderNote').textContent=({ready:'Listen to the cached interpretation.',queued:'Waiting in the render queue.',rendering:'Rendering the score on this laptop…'})[result.state] || 'Shape a score with PianistTransformer.';
  buttons();
  if (selectWhenReady && result.state==='ready' && !piano.playing && !piano.loading) await loadPreview('generated');
}
$('generate').onclick=bind(()=>state.render==='ready'?loadPreview('generated'):watchRender(true));
$('original').onclick=bind(()=>{state.stamp++; return Promise.all([loadPreview('original'),watchRender(false)]);});
for (const b of document.querySelectorAll('[data-version]')) b.onclick=bind(()=>{
  state.stamp++;
  return Promise.all([loadPreview(b.dataset.version),watchRender(false)]);
});
for (const k of modelNames) $(k).onchange=bind(async ()=>{
  state.stamp++; state.render='absent'; buttons();
  if (state.version==='generated') await loadPreview('original');
  await watchRender(false);
});
$('speed').oninput=()=> $('speedValue').textContent=Number($('speed').value).toFixed(2)+'×';
$('speed').onchange=bind(()=>loadPreview(state.version));
function updateStrength() {
  const slider=$('strength');
  piano.strength=slider.valueAsNumber;
  $('strengthValue').textContent=slider.value+'%';
  slider.setAttribute('aria-valuetext',slider.value+'%'+(piano.strength===100?' (original touch)':''));
  $('softer').disabled=piano.strength<=Number(slider.min);
  $('stronger').disabled=piano.strength>=Number(slider.max);
}
$('strength').oninput=updateStrength;
$('softer').onclick=()=>{$('strength').stepDown();updateStrength();};
$('stronger').onclick=()=>{$('strength').stepUp();updateStrength();};
$('harderStrikes').onclick=()=>{$('strength').value=150;updateStrength();};
$('pedal').onchange=bind(()=>{
  $('pedalHelp').textContent=({full:'Let notes ring until pedal release.',adaptive:'Clear sustained notes in fast passages.',off:'Release notes when their keys lift.'})[$('pedal').value];
  return loadPreview(state.version);
});
$('listen').onclick=bind(async ()=>{
  if (piano.playing||piano.loading) piano.pause();
  else await piano.start();
  updateTransport();
});
async function seekPreview(position) {
  if (!piano.data) return;
  const resume=piano.playing||piano.loading;
  piano.pause(); piano.position=Math.max(0,Math.min(position,piano.data.duration));
  if (resume && piano.position<piano.data.duration) await piano.start();
  updateTransport();
}
$('seek').oninput=bind(()=>seekPreview(Number($('seek').value)));
$('previewBack').onclick=bind(()=>seekPreview(piano.now()-10*piano.speed));
$('previewAhead').onclick=bind(()=>seekPreview(piano.now()+10*piano.speed));
let baseRoll, rollSize='';
function paintRoll() {
  const canvas=$('roll');
  const box=canvas.getBoundingClientRect();
  if (!box.width || !piano.data) return;
  const dpr=Math.min(window.devicePixelRatio||1,2);
  canvas.width=Math.round(box.width*dpr); canvas.height=Math.round(box.height*dpr);
  baseRoll=document.createElement('canvas');
  baseRoll.width=canvas.width; baseRoll.height=canvas.height;
  const ctx=baseRoll.getContext('2d');ctx.scale(dpr,dpr);
  const w=box.width,h=box.height;
  ctx.strokeStyle='#d9decd';ctx.lineWidth=.7;
  for (let i=1;i<6;i++) {ctx.beginPath();ctx.moveTo(0,h*i/6);ctx.lineTo(w,h*i/6);ctx.stroke();}
  for(let i=1;i<16;i++){ctx.beginPath();ctx.moveTo(w*i/16,0);ctx.lineTo(w*i/16,h);ctx.stroke();}
  let low=127,high=0;
  for(const n of piano.data.notes){low=Math.min(low,n[1]);high=Math.max(high,n[1]);}
  for(const [t,p,v,len] of piano.data.notes){
    ctx.fillStyle='rgba(67,94,57,'+(.42+v/220)+')';
    ctx.fillRect(t*w/piano.data.duration,5+(high-p)*(h-12)/Math.max(1,high-low),
      Math.max(1.8,len*w/piano.data.duration-1),Math.min(4,Math.max(2,h/(high-low+4))));
  }
  rollSize='';updateTransport();
}
let lastPlay, lastPosition;
function updateTransport(){
  const active=piano.playing||piano.loading;
  if(lastPlay!==active){
    $('listen').innerHTML=icon(active?'pause':'play');
    $('listen').setAttribute('aria-label',active?'Pause browser preview':'Play browser preview');
    $('listen').title=$('listen').getAttribute('aria-label');
    lastPlay=active;
  }
  const now=piano.now();
  if (!piano.data || !baseRoll || (lastPosition===now && rollSize)) return;
  lastPosition=now;rollSize='drawn';
  $('seek').value=now; $('playTime').textContent=clock(now/piano.speed);
  $('seek').setAttribute('aria-valuetext',clock(now/piano.speed));
  const canvas=$('roll'), ctx=canvas.getContext('2d'), x=now/piano.data.duration*canvas.width;
  ctx.clearRect(0,0,canvas.width,canvas.height);ctx.drawImage(baseRoll,0,0);
  ctx.fillStyle='#637e4926';ctx.fillRect(0,0,x,canvas.height);
  ctx.fillStyle='#a77e37';ctx.fillRect(x,0,2,canvas.height);
}
new ResizeObserver(()=>paintRoll()).observe($('roll').parentElement);
setInterval(updateTransport,60);

async function ports(){
  const list=await api('ports');
  const previous=$('port').value;
  const choices=list.map(p=>new Option(p.name,p.id));
  if (list.length!==1) choices.unshift(new Option(list.length?'Select Arduino port':'No USB port found',''));
  $('port').replaceChildren(...choices);
  if (list.some(p=>p.id===previous)) $('port').value=previous;
  buttons();
}
$('refresh').onclick=bind(ports); $('port').onchange=buttons;
let pollTimer, statusSeq=0;
let outputStatus, editingPosition=null, seekPending=false;
function pianoTransport() {
  const s=outputStatus;
  const available=s?.phase==='playing' && !seekPending;
  const slider=$('pianoPosition');
  $('pianoTransport').hidden=!state.config?.pianoSeek || !['playing','seeking'].includes(s?.phase);
  slider.disabled=$('pianoBack').disabled=$('pianoAhead').disabled=!available;
  slider.max=s?.duration||1;
  if (!editingPosition || editingPosition!==s?.playbackId) slider.value=s?.elapsed||0;
  slider.setAttribute('aria-valuetext',clock(Number(slider.value)));
  $('jumpTime').hidden=!editingPosition;
  $('jumpTime').textContent=clock(Number(slider.value));
}
async function jumpOnPiano(position, playbackId=outputStatus?.playbackId) {
  if (seekPending || outputStatus?.phase!=='playing' || playbackId!==outputStatus.playbackId) return;
  seekPending=true; pianoTransport();
  try {
    await api('seek',{playbackId,position});
  } finally {
    await poll();
    seekPending=false; pianoTransport();
  }
}
$('pianoBack').onclick=bind(()=>jumpOnPiano(outputStatus.elapsed-10));
$('pianoAhead').onclick=bind(()=>jumpOnPiano(outputStatus.elapsed+10));
$('pianoPosition').oninput=()=>{
  editingPosition??=outputStatus?.playbackId;
  pianoTransport();
};
$('pianoPosition').onchange=bind(async e=>{
  const id=editingPosition??outputStatus?.playbackId;
  const position=e.target.valueAsNumber;
  editingPosition=null;
  await jumpOnPiano(position,id);
});
$('pianoPosition').onpointercancel=$('pianoPosition').onblur=()=>{editingPosition=null;pianoTransport();};
function boardStatus(s) {
  outputStatus=s;
  state.board=s.phase;
  const busy=['preparing','playing','seeking','stopping'].includes(s.phase);
  $('stop').disabled=!busy && !state.playingRequest;
  $('boardLine').textContent=({idle:'Ready',preparing:'Preparing piano…',playing:'Playing · '+s.title,seeking:'Jumping · '+s.title,stopping:'Stopping…',stopped:'Playback stopped',done:'Playback complete',error:'Playback error'})[s.phase];
  $('boardDetail').textContent=({idle:state.config?.simulated?'Simulated output':'Select a port to play',preparing:s.title,playing:clock(s.elapsed)+' / '+clock(s.duration)+' · '+s.played+' played',seeking:'Moving to '+clock(s.elapsed),stopping:'Releasing keys',stopped:'Last reported: '+s.played+' played · '+s.skipped+' skipped',done:s.played+' strikes played · '+s.skipped+' skipped',error:s.fault?.summary||s.message})[s.phase];
  if (s.jumped && s.phase==='done') $('boardDetail').textContent+=' · reported across passages';
  const fault=s.fault||s.lastFault;
  $('boardFault').hidden=!fault;
  if(fault) {
    $('boardFaultLabel').textContent=s.fault?'Controller report':'Previous controller fault';
    const context=[fault.title, Number.isFinite(fault.elapsed)?'last reported at '+clock(fault.elapsed):'', s.fault?'':fault.summary];
    $('boardFaultContext').textContent=context.filter(Boolean).join(' · ');
    $('boardFaultRaw').textContent=fault.raw;
  }
  if(s.timingNotice && ['playing','done'].includes(s.phase)) $('boardDetail').textContent+=' · '+s.timingNotice;
  if(s.queue?.length && ['stopped','error'].includes(s.phase)) $('boardDetail').textContent+=' · Queue paused';
  drawQueue(s.queue);
  pianoTransport();
  $('boardProgress').hidden=!busy || !$('pianoTransport').hidden;
  $('boardProgress').max=s.duration||1; $('boardProgress').value=s.elapsed||0;
  buttons();
}
async function poll() {
  clearTimeout(pollTimer);
  const seq=++statusSeq;
  try {
    const status=await api('status');
    if(seq===statusSeq) boardStatus(status);
  } catch {
    $('boardLine').textContent='Studio connection lost';
    $('boardDetail').textContent='Reconnecting…';
  } finally {
    if(seq===statusSeq) pollTimer=setTimeout(poll,['preparing','playing','seeking','stopping'].includes(state.board)?220:1500);
  }
}
function pianoSettings() {
  const strike=$('minStrike');
  if (!$('port').value) throw new Error('Select the Arduino port at the bottom of the page first.');
  if (!$('keyReturn').reportValidity() || !strike.reportValidity()) return null;
  return {port:$('port').value, strength:$('strength').valueAsNumber,
    minStrike:strike.value==='' ? null : strike.valueAsNumber, slowForRepeats:$('slowForRepeats').checked};
}
$('play').onclick=bind(async ()=>{
  const settings=pianoSettings();
  if (!settings) return;
  state.requestId=crypto.randomUUID();
  const body={...payload(),...settings,requestId:state.requestId};
  piano.pause(); state.playingRequest=true; buttons(); $('stop').disabled=false;
  try{boardStatus(await api('play',body));}
  finally{state.playingRequest=false;state.requestId=null;buttons();poll();}
});
$('queueAdd').onclick=bind(async ()=>{
  const settings=pianoSettings();
  if (!settings) return;
  try { boardStatus(await api('queue-add',{...payload(),...settings})); }
  finally { poll(); }
});
let queueSignature;
function drawQueue(queue=[]) {
  const busy=['preparing','playing','seeking','stopping'].includes(state.board);
  $('queuePlay').disabled=busy || !queue.length;
  $('queueClear').disabled=!queue.length;
  $('queueEmpty').hidden=queue.length>0;
  $('queueSummary').textContent=!queue.length ? '' : queue.length+(queue.length===1?' song ':' songs ')+(busy?'up next':'waiting');
  const signature=JSON.stringify(queue.map(item=>item.id));
  if (signature===queueSignature) return;
  queueSignature=signature;
  const versions={score:'Written score',generated:'Generated interpretation'};
  $('queueList').replaceChildren(...queue.map(item=>{
    const li=document.createElement('li');
    const copy=strElement('span','queue-copy','');
    copy.append(strElement('strong','',item.title),
      strElement('small','',[item.composer,clock(item.duration),versions[item.version]].filter(Boolean).join(' · ')));
    const remove=strElement('button','queue-remove','×');
    remove.dataset.queueRemove=item.id;
    remove.title='Remove '+item.title+' from the queue';
    remove.setAttribute('aria-label',remove.title);
    li.append(copy,remove);
    return li;
  }));
}
$('queueList').onclick=bind(async e=>{
  const remove=e.target.closest('[data-queue-remove]');
  if (remove) boardStatus(await api('queue-remove',{id:remove.dataset.queueRemove}));
});
$('queuePlay').onclick=bind(async ()=>{
  piano.pause();
  try { boardStatus(await api('queue-next',{})); }
  finally { poll(); }
});
$('queueClear').onclick=bind(async ()=>boardStatus(await api('queue-clear',{})));
$('stop').onclick=bind(async ()=>{
  piano.pause();
  boardStatus(await api('stop',{requestId:state.requestId}));poll();
});
window.addEventListener('pagehide',()=>piano.pause());

const size = bytes => bytes>=1e9 ? (bytes/1e9).toFixed(1)+' GB' : Math.max(1,Math.round(bytes/1e6))+' MB';
let collectionTimer, collectionsInstalled;
async function loadCollections() {
  clearTimeout(collectionTimer);
  const data=await api('collections');
  const installed=data.collections.reduce((n,c)=>n+c.installed,0);
  if (collectionsInstalled!==undefined && installed!==collectionsInstalled) await loadLibrary(state.page?.offset||0);
  collectionsInstalled=installed;
  drawCollections(data);
  if (data.busy) collectionTimer=setTimeout(bind(loadCollections),1000);
}
function drawCollections({collections,busy}) {
  const missing=collections.filter(c=>c.installed<c.songs);
  $('collectionsAll').disabled=busy || !missing.length;
  $('collectionsAll').lastChild.textContent=' Download all'+(missing.length?' ('+size(missing.reduce((n,c)=>n+c.download*(1-c.installed/c.songs),0))+')':'');
  $('collectionsStop').hidden=!busy;
  const total=collections.reduce((n,c)=>n+c.installed,0);
  $('collectionsSummary').textContent=total.toLocaleString()+' of '+collections.reduce((n,c)=>n+c.songs,0).toLocaleString()+' songs installed';
  const labels={queued:'Waiting',preparing:'Preparing',downloading:'Downloading',installing:'Unpacking',indexing:'Adding to library'};
  $('collectionList').replaceChildren(...collections.map(c=>{
    const li=document.createElement('li');
    const copy=strElement('span','collection-copy','');
    const name=strElement('strong','',c.name);
    if (c.noncommercial) name.append(strElement('span','collection-tag','non-commercial'));
    copy.append(name,strElement('small','',[c.songs.toLocaleString()+' songs',size(c.download)+' download',c.license,c.publisher].join(' · ')));
    const active=labels[c.state];
    let line=c.message||'';
    if (active) {
      line=labels[c.state]+(c.message&&c.state!=='downloading'?' · '+c.message:'');
      if (c.wanted) line+=' · '+(c.found||0).toLocaleString()+' of '+c.wanted.toLocaleString()+' songs';
      if (c.state==='downloading' && c.total) line+=' · '+size(c.bytes||0)+' of '+size(c.total);
    }
    if (line) copy.append(strElement('small','collection-state'+(c.state==='error'?' collection-error':''),line));
    if (c.state==='downloading' && c.total) {
      const bar=document.createElement('progress');
      bar.max=c.total; bar.value=c.bytes||0;
      copy.append(bar);
    }
    const done=c.installed>=c.songs;
    const action=strElement('button','secondary', done ? 'Installed' : c.installed || c.started ? 'Resume' : 'Download');
    action.dataset.collection=c.key;
    action.disabled=done || !!active;
    if (!done) action.setAttribute('aria-label',action.textContent+' '+c.name);
    li.append(copy,action);
    return li;
  }));
}
$('collectionList').onclick=bind(async e=>{
  const button=e.target.closest('[data-collection]');
  if (!button) return;
  button.disabled=true;
  drawCollections(await api('collections-install',{key:button.dataset.collection}));
  await loadCollections();
});
$('collectionsAll').onclick=bind(async ()=>{
  $('collectionsAll').disabled=true;
  drawCollections(await api('collections-install',{key:'all'}));
  await loadCollections();
});
$('collectionsStop').onclick=bind(async ()=>{
  drawCollections(await api('collections-stop',{}));
  await loadCollections();
});

bind(async ()=>{
  const [config]=await Promise.all([api('config'),loadLibrary()]);
  state.config=config;
  for(const k of modelNames) $(k).value=config.model[k]??'';
  Object.assign($('keyReturn'),{min:config.returnMin,max:config.returnMax});
  $('returnHelp').textContent='Auto uses each key’s measured or estimated return time. Fallback '+config.returnDefault+' ms.';
  Object.assign($('speed'),{min:config.speedMin,max:config.speedMax});
  if (config.strengthDefault!==undefined) {
    Object.assign($('strength'),{min:config.strengthMin,max:config.strengthMax,value:config.strengthDefault});
    updateStrength();
    $('strengthControl').hidden=false;
  }
  // Without the optional AI model, the studio plays MIDI files as written.
  $('generate').hidden=$('advanced').hidden=!config.generate;
  $('sessionLabel').textContent=config.simulated?'Simulator session':'Local session';
  if(config.simulated) $('outputName').textContent='Simulated piano';
  await Promise.all([selectPiece(state.songs.find(s=>s.id==='entchen') || state.songs[0]),ports(),poll(),refreshJobs(),loadCollections()]);
})();
