'use strict';
// User-triggered source checks and media tools. State lives only in this tab.
window.deskWorkbench = (() => {
 let armed=false, voice=null, approvalVersion=0;
 const timeLabel=ms=>{
  const sec=Math.floor(ms/1000);
  return [Math.floor(sec/60),sec%60].map(v=>String(v).padStart(2,'0')).join(':')+'.'+String(ms%1000).padStart(3,'0');
 };
 const label=(name,value)=>'<div class="meter"><span>'+esc(name)+'</span><strong>'+esc(value)+'</strong></div>';
 function voiceButton(){
  const text=voice?'낭독 중지':armed?'낭독 예약 취소':'다음 답변 읽기';
  return btn('speak-next',icon(voice?'square':'speaker',14)+text,'quick'+(voice||armed?' chosen':''),'',text);
 }
 function paintVoice(){
  const old=$('[data-action=speak-next]');
  if(old)old.outerHTML=voiceButton();
 }
 function stopVoice(){
  const prev=voice;
  armed=false;voice=null;approvalVersion++;
  if(prev){
   clearTimeout(prev.timer);
   if(prev.player){prev.player.pause();prev.player.removeAttribute('src');prev.player.load();}
   api('voice',{id:prev.id,key:prev.key,stop:true}).catch(()=>{});
  }
  paintVoice();
 }
 async function pollVoice(session){
  if(voice!==session)return;
  const finish=()=>{if(voice===session){voice=null;paintVoice();}};
  const next=()=>{if(voice===session)session.timer=setTimeout(()=>pollVoice(session),130);};
  try{
   const item=await api('voice',{key:session.key,id:session.id});
   if(voice!==session)return;
   if(item.error){finish();toast(item.error,true);return;}
   if(!item.audio){if(item.done)finish();else next();return;}
   if(!/^data:audio\/wav;base64,[a-zA-Z0-9+/=]+$/.test(item.audio))throw Error('오디오 형식 오류');
   const player=session.player=new Audio(item.audio);
   player.onended=item.done?finish:next;
   player.onerror=()=>{if(voice===session){stopVoice();toast('음성 재생을 중지했습니다.',true);}};
   await player.play();
  }catch{
   if(voice===session){stopVoice();toast('낭독을 중단했습니다. 오디오 재생 권한과 로컬 음성 환경을 확인하세요.',true);}
  }
 }
 function beginVoice(op,requested){
  if(voice)stopVoice();
  return op==='chat'&&requested&&armed?approvalVersion:null;
 }
 function accept(task,version){
  if(!task?.voice_key)return;
  if(!armed||version!==approvalVersion){
   api('voice',{id:task.id,key:task.voice_key,stop:true}).catch(()=>{});
   return;
  }
  stopVoice();
  voice={id:task.id,key:task.voice_key,player:null,timer:null};
  paintVoice();pollVoice(voice);
 }
 function traceDetails(t){
  const trace=t.details?.trace;
  if(!trace)return '';
  const points=trace.checkpoints_ms||{},cache=trace.cache||{};
  const pairs=[];
  function interval(name,from,to){
   if(Number.isFinite(from)&&Number.isFinite(to)&&to>=from)pairs.push(label(name,fmt(to-from)+' ms'));
  }
  interval('작업 시작 대기',0,trace.queue_ms);
  interval('이전 대화 요약',points.summary_start,points.summary_end);
  interval('자료·도구 조회',points.tools_start,points.tools_end);
  interval('코드 읽기와 계획',points.code_start,points.code_end);
  interval('토큰 사전 계수',points.count_start,points.count_end);
  interval('입력 처리 완료 신호',points.prefill,points.prefill_complete);
  interval('생성 요청부터 첫 본문',points.prefill,points.first_text);
  interval('첫 본문부터 완료',points.first_text,points.complete);
  interval('캐시 복원',0,cache.restore_ms);
  if(cache.miss)pairs.push(label('캐시 미스',({empty:'저장된 내용 없음',evicted:'공간 확보로 제거',prefix_changed:'입력 앞부분 변경',invalid:'저장 상태 오류',disabled:'사용 안 함'})[cache.miss]||'미확인'));
  if(trace.input_difference!=null)pairs.push(label('보고량 − 사전 계수',fmt(trace.input_difference)+' 토큰'));
  return pairs.length?'<details class="activity"><summary>응답 시간 분석</summary><div class="trace-grid">'+pairs.join('')+'</div><small>확인된 구간만 표시합니다. 일부 시간은 서로 겹칩니다.</small></details>':'';
 }
 async function handoff(){
  const current=thread;
  if(!current||busy)throw Error('대화가 완료된 후 확인하세요.');
  const data=await api('handoff',{thread:current,last:turns.at(-1)?.id||0});
  if(current!==thread||page!=='chat'||busy||$('#modal').open)return;
  if(data.history&&data.last!==(turns.at(-1)?.id||0)){
   if(editing)throw Error('대화가 바뀌었습니다. 질문 수정을 마치고 새로고침하세요.');
   if((turns.at(-1)?.id||0)>data.last)throw Error('최신 대화에서 인계 기록을 다시 열어 주세요.');
   useHistory(data.history);draw();
  }
  if(data.last!==(turns.at(-1)?.id||0))throw Error('대화가 갱신됐습니다. 인계 기록을 다시 열어 주세요.');
  const list=data.decisions.map(row=>{
   const tag=row.since_summary?' <small>요약 이후</small>':'';
   return (row.omitted_before?'<p class="helper">중간 '+row.omitted_before+'건은 원래 질문에서 확인하세요.</p>':'')+
    btn('goto-turn','<b>질문 '+row.turn+' · '+row.line+'행</b><span>'+esc(row.text)+'</span>'+tag,'record evidence-row',row.turn_id);
  }).join('');
  const prior=data.summaries.map(entry=> {
   const item=turns.find(t=>t.id===entry.id);
   if(!item)return '';
   return '<details class="record-summary"><summary>'+entry.position+'번째 질문 전 요약</summary><pre class="read">'+esc(item.details.summary)+'</pre>'+
    btn('goto-turn','대화에서 보기','link',entry.id)+'</details>';
  }).join('');
  modal('대화 인계 기록','<p class="intro">질문 '+data.turns+'개 · 요약 '+data.summaries.length+'회</p>'+
   '<h3>사용자가 기록한 결정과 예외</h3><p class="helper">질문 원문에서 찾은 후보입니다. 선택하면 해당 질문으로 이동합니다.</p>'+
   (list||'<p class="helper">확정·정정·예외가 표시된 질문이 없습니다.</p>')+
   (prior?'<h3 class="subhead">이전 요약</h3>'+prior:''),btn('close','닫기','primary'),true);
 }
 function reportSource(row){
  const states={matched:'본문 일치',different:'차이 발견',insufficient:'판단 보류',missing:'본문 미확보'};
  const c=row.comparison, tag=states[c.status]||'판단 보류';
  const matches=(c.passages||[]).map(p=>'<blockquote>'+esc(Array.from(row.body).slice(p.start,p.end).join(''))+'</blockquote>').join('');
  modal('검색 발췌와 원문 대조','<div class="check-state '+(c.status==='matched'?'ok':'')+'"><strong>'+tag+'</strong><span>'+esc(c.message)+'</span></div>'+
   '<p class="helper">'+esc(row.title)+' · '+esc(new Date(row.checked).toLocaleString('ko-KR'))+'</p>'+
   '<div class="source-columns"><div><h3>검색 발췌</h3><blockquote>'+esc(row.excerpt)+'</blockquote></div>'+
   '<div><h3>가져온 원문</h3>'+(matches||'<p>충분히 비슷한 문장을 찾지 못했습니다.</p>')+'</div></div>'+
   '<p class="helper">링크와 문장이 같아도 주장의 사실 여부는 별도로 확인해야 합니다.</p>'+
   '<details class="record-summary"><summary>확인한 본문과 최종 주소</summary><p class="location">'+esc(row.final_url)+'</p><pre class="read">'+esc(row.body)+'</pre></details>',btn('close','닫기','primary'),true);
 }
 async function crop(){
  if(busy||loadingImage||!picture||picture.photos.length!==1)throw Error('이미지 한 장을 먼저 첨부하세요.');
  const selected=picture;
  const img=new Image();img.src=selected.url;await img.decode();
  if(selected!==picture||busy||$('#modal').open)return;
  const w=img.naturalWidth,h=img.naturalHeight;
  const scale=Math.min(1,720/w,390/h);
  const coord=(name,id,n,max)=>field(name,'<input type="number" id="'+id+'" value="'+n+'" min="0" max="'+max+'" step="1">');
  modal('화면의 세부 영역 선택','<p class="intro">확대할 영역을 드래그하거나 원본 픽셀 좌표를 입력하세요.</p>'+
   '<canvas id="detail-canvas" aria-label="이미지 영역 선택" width="'+Math.max(1,Math.round(w*scale))+'" height="'+Math.max(1,Math.round(h*scale))+'"></canvas>'+
   '<div class="crop-fields">'+coord('왼쪽','crop-x',Math.floor(w/4),w-1)+coord('위쪽','crop-y',Math.floor(h/4),h-1)+
    coord('너비','crop-w',Math.max(1,Math.ceil(w/2)),w)+coord('높이','crop-h',Math.max(1,Math.ceil(h/2)),h)+'</div>'+
   '<p class="helper" id="crop-hint">전체 축소본과 지정한 영역만 이번 질문에 첨부합니다. 원본 파일은 그대로 유지됩니다.</p>',
   btn('close','취소','secondary')+'<button type="button" class="primary" id="apply-crop">전체와 세부 영역 첨부</button>',true);
  const canvas=$('#detail-canvas'),ctx=canvas.getContext('2d'),apply=$('#apply-crop');
  const fields=['x','y','w','h'].map(k=>$('#crop-'+k));
  const values=()=>fields.map(el=>el.valueAsNumber);
  const drawBox=()=>{
   const [x,y,width,height]=values();
   const valid=values().every(Number.isInteger)&&x>=0&&y>=0&&width>0&&height>0&&x+width<=w&&y+height<=h;
   apply.disabled=!valid;
   ctx.drawImage(img,0,0,canvas.width,canvas.height);
   if(!valid)return;
   const dx=x*canvas.width/w,dy=y*canvas.height/h,dw=width*canvas.width/w,dh=height*canvas.height/h;
   ctx.fillStyle='rgba(12,22,57,.48)';ctx.fillRect(0,0,canvas.width,canvas.height);
   ctx.drawImage(img,x,y,width,height,dx,dy,dw,dh);
   ctx.strokeStyle='#fff';ctx.lineWidth=3;ctx.strokeRect(dx,dy,dw,dh);
   ctx.strokeStyle='#394ed4';ctx.lineWidth=1.5;ctx.strokeRect(dx,dy,dw,dh);
  };
  fields.forEach(el=>el.addEventListener('input',drawBox));
  const point=e=>{
   const rect=canvas.getBoundingClientRect();
   return [Math.max(0,Math.min(w,Math.round((e.clientX-rect.left)*w/rect.width))),
           Math.max(0,Math.min(h,Math.round((e.clientY-rect.top)*h/rect.height)))];
  };
  let origin=null;
  canvas.onpointerdown=e=>{origin=point(e);canvas.setPointerCapture(e.pointerId);};
  canvas.onpointermove=e=>{
   if(!origin)return;
   const [x,y]=point(e),[u,v]=origin;
   [Math.min(x,u),Math.min(y,v),Math.abs(x-u),Math.abs(y-v)].forEach((n,i)=>fields[i].value=n);
   drawBox();
  };
  canvas.onpointerup=canvas.onpointercancel=()=>{origin=null;};
  drawBox();
  apply.onclick=()=>{
   if(busy||picture!==selected||model==='glimmer'||apply.disabled)return;
   const [x,y,width,height]=values();
   const fit=Math.min(1,512/Math.max(w,h));
   const tw=Math.max(1,Math.round(w*fit)),th=Math.max(1,Math.round(h*fit));
   if(tw*th+width*height>16777216){warn(Error('세부 영역을 더 작게 선택하세요.'));return;}
   function frame(name,sw,sh,box){
    const c=document.createElement('canvas');c.width=sw;c.height=sh;
    c.getContext('2d').drawImage(img,...box,0,0,sw,sh);
    return {url:c.toDataURL('image/png'),name};
   }
   const overview=frame('전체 화면',tw,th,[0,0,w,h]);
   const detail=frame('세부 영역 '+width+'×'+height,width,height,[x,y,width,height]);
   const photos=[overview,detail];
   if(photos.some(p=>!p.url.startsWith('data:image/png;base64,'))||photos.reduce((sum,p)=>sum+p.url.length,0)>8*1024**2){
    warn(Error('합계가 6 MiB를 넘습니다. 영역을 더 작게 선택하세요.'));return;
   }
   picture={...overview,name:'전체와 세부 영역 · 2장',photos,original:selected};
   closeModal();refreshAdditions();
  };
 }
 function transcript(current){
  let url=null,version=0;
  const segments=current.segments;
  current.corrections??=segments.map(s=>s.text.trim());
  const updateBody=()=>{
   current.body=segments.map((s,i)=>'['+timeLabel(s.start_ms)+'–'+timeLabel(s.end_ms)+'] '+current.corrections[i]).join('\n');
   current.edited=current.corrections.some((line,i)=>line!==segments[i].text.trim());
  };
  const rows=segments.map((s,i)=>'<div class="segment-row">'+
    '<button type="button" class="time-link" data-segment="'+i+'" disabled>'+timeLabel(s.start_ms)+'</button>'+
    '<div><p>'+esc(s.text)+'</p><textarea rows="2" maxlength="5000" aria-label="'+(i+1)+'번째 구간 교정문" data-edit="'+i+'">'+esc(current.corrections[i])+'</textarea></div></div>').join('');
  modal('받아쓰기 · '+segments.length+'개 구간',
    '<div class="audio-head"><label class="secondary file-btn">같은 녹음 선택<input type="file" id="recording" accept=".wav,.mp3,.flac,.ogg" hidden></label>'+
    '<span id="recording-state" role="status">이 탭에서만 재생합니다.</span><audio id="timeline-player" controls hidden></audio></div>'+
    '<p class="helper">같은 녹음을 선택하면 시각을 눌러 이동할 수 있습니다. 교정 내용은 이 결과에 바로 반영됩니다. 자료함에 저장할 때 원문과 교정본을 함께 보관합니다.</p><div id="segments">'+rows+'</div>',
    btn('close','닫기','secondary')+'<button id="transcript-export" class="secondary">원문·교정본 저장</button><button id="transcript-apply" class="primary">교정본 확인</button>',true);
  const audio=$('#timeline-player'),file=$('#recording'),content=$('#segments'),state=$('#recording-state');
  const release=()=>{version++;audio.pause();audio.removeAttribute('src');audio.load();if(url)URL.revokeObjectURL(url);url=null;};
  const end=()=>{release();$('#modal').removeEventListener('close',end);};
  $('#modal').addEventListener('close',end);
  file.onchange=async()=>{
   const f=file.files[0];if(!f)return;
   release();audio.hidden=true;
   const ticket=version;
   content.querySelectorAll('[data-segment]').forEach(b=>b.disabled=true);
   try{
    if(f.size>100*1024**2||!current.recording_sha256)throw Error('100 MiB 이하의 원본을 확인하세요.');
    state.textContent='원본 대조 중…';
    const digest=await crypto.subtle.digest('SHA-256',await f.arrayBuffer());
    if(ticket!==version)return;
    const hex=Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
    if(hex!==current.recording_sha256)throw Error('받아쓴 녹음과 다른 파일입니다.');
    url=URL.createObjectURL(f);audio.src=url;audio.hidden=false;
    audio.onloadedmetadata=()=>{if(ticket!==version)return;state.textContent='원본 확인 완료';
     content.querySelectorAll('[data-segment]').forEach(b=>b.disabled=segments[+b.dataset.segment].start_ms/1000>=audio.duration);
    };
    audio.onerror=()=>{if(ticket===version)state.textContent='이 브라우저에서 재생할 수 없는 파일입니다.';};
   }catch(e){if(ticket===version)state.textContent=e.message;}
  };
  content.onclick=e=>{
   const b=e.target.closest('[data-segment]');if(!b||b.disabled)return;
   audio.currentTime=segments[+b.dataset.segment].start_ms/1000;
   audio.play().catch(()=>{state.textContent='재생 버튼을 누르세요.';});
  };
  content.oninput=e=>{if(e.target.hasAttribute('data-edit')){current.corrections[+e.target.dataset.edit]=e.target.value;updateBody();}};
  $('#transcript-export').onclick=()=>saveAs('받아쓰기-교정.json',JSON.stringify(segments.map((s,i)=>({...s,correction:current.corrections[i]})),null,2));
  $('#transcript-apply').onclick=()=>{updateBody();end();showResult();};
 }
 async function action(a,k){
  switch(a){
   case 'speak-next':
    if(armed||voice){stopVoice();break;}
    if(busy)throw Error('현재 작업이 끝난 뒤 낭독을 선택하세요.');
    if(confirm('다음 일반 답변 한 번만 이 PC의 Piper로 읽을까요? 저장된 음성 환경만 사용하며 모델을 새로 받지 않습니다.')){
     approvalVersion++;armed=true;paintVoice();
    }break;
   case 'voice-stop':stopVoice();break;
   case 'crop-picture':await crop();break;
   case 'original-picture':if(picture?.original&&!busy){picture=picture.original;refreshAdditions();}break;
   case 'handoff':await handoff();break;
   case 'goto-turn':{
    const item=$('.ask[data-turn="'+Number(k)+'"]');
    if(!item)throw Error('대화가 바뀌었습니다. 기록을 다시 열어 주세요.');
    closeModal();item.focus({preventScroll:true});item.scrollIntoView({block:'center'});break;
   }
   case 'transcript':if(result?.segments?.length)transcript(result);break;
   case 'saved-transcript':{
    if(busy)throw Error('진행 중인 작업을 먼저 마치세요.');
    if(result&&!confirm('이전 도구 결과를 닫고 저장한 받아쓰기를 불러올까요?'))break;
    const data=await api('read',{id:k});
    if(!data.recording)throw Error('저장한 구간을 찾을 수 없습니다.');
    result={kind:'whisper',title:data.title+' · 교정',body:data.body,...data.recording};
    paintJob();transcript(result);break;
   }
   case 'read-source':{
    if(busy)throw Error('현재 작업을 먼저 마치세요.');
    const [turn,reference]=k.split('-').map(Number);
    const ref=turns.find(t=>t.id===turn)?.details?.references?.[reference];
    if(!ref||!/^https:\/\/[^\s]+$/i.test(ref.url))throw Error('출처를 다시 확인하세요.');
    if(!confirm('아래 공개 주소에 접속해 검색 발췌와 대조할까요? 주소만 전달합니다. 처음에는 Crawl4AI 패키지를 받을 수 있습니다.\n\n'+ref.url))break;
    await run('verify_reference',{thread,turn,reference,url:ref.url,approved:true});break;
   }
   default:return false;
  }
  return true;
 }
 window.addEventListener('pagehide',stopVoice);
 return {action,beginVoice,accept,stopVoice,traceDetails,reportSource,voiceButton,armed:()=>armed};
})();
