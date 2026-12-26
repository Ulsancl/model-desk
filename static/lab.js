'use strict';
// 비교는 현재 질문과 선택한 공유 자료만 사용하며 대화 기록을 바꾸지 않는다.
let qwenChoice=null, tableChoice=null,calcVersion=0;
const stoppable = task => ['chat','evaluate','compare','temporary','verify_reference','probe'].includes(task?.op);
function jobReport(data){
 const parts=data.results.map(r=>[
  models[r.model].title+(r.error?' · 오류':' · 전환 '+fmt(r.switch)+'초 · 응답 '+fmt(r.seconds)+'초'),
  r.error||r.answer].join('\n'));
 const top=['수치 '+(data.different_numbers?'차이 있음':'차이 미확인'),
  '출처·링크 '+(data.different_sources?'차이 있음':'차이 미확인')].join(' · ');
 const summary=data.synthesis?['교차 검토 · '+models[data.synthesis.model].title,data.synthesis.answer].join('\n'):'';
 return [top,...data.warnings,summary,...parts].filter(Boolean).join('\n\n');
}
function auditTrail(t,idx){
 const d=t.details||{},c=d.tokens||{},links=d.locations||[],mem=d.memories||[];
 const metrics=[];
 if(c.bytes!=null)metrics.push('전송 본문 '+fmt(c.bytes/1024)+' KiB');
 if(c.input_tokens!=null)metrics.push('사전 계수 '+fmt(c.input_tokens)+'토큰');
 if(c.remaining_tokens!=null)metrics.push('입력 후 여유 '+fmt(c.remaining_tokens)+'토큰');
 if(c.reported!=null)metrics.push('사용량 기준 입력 '+fmt(c.reported)+'토큰');
 if(d.qwen_profile)metrics.push('어댑터 '+esc(d.qwen_profile.adapter)+(d.qwen_adapter?.confirmed?' · 적용 확인':' · 적용 미확인'));
 const info=metrics.length?'<small class="muted metrics">'+metrics.join(' · ')+'</small>':'';
 if(!links.length&&!mem.length&&!d.timeline?.length)return info;
 const loc=links.map((l,i)=>btn('locate-quote',esc(l.title)+' · '+l.line+'~'+l.end_line+'행','link',idx+'-'+i)).join('<br>');
 const notes=mem.map(n=>'기억 '+n.id+' · '+esc(n.reason)+(n.conflicts?.length?' · 충돌 확인 필요':'')).join('<br>');
 const times=(d.timeline||[]).map(s=>esc(s.step)+' · '+fmt(s.seconds)+'초').join('<br>');
 return info+'<details class="activity"><summary>선택 근거와 단계별 시간</summary><div class="helper">'+[loc,notes,times].filter(Boolean).join('<br>')+'</div></details>';
}
async function assistAction(a,k){
 switch(a){
 case 'private-ask':{
  if(busy)throw Error('실행 중인 작업을 마친 뒤 다시 시도하세요.');
  if(!S.models[model].owned||!S.models[model].online)throw Error('제어센터에서 모델을 먼저 시작하세요.');
  modal('임시 질문 · '+models[model].title,
   '<p class="intro">이전 대화, 기억, 첨부를 사용하지 않고 아래 내용만 한 번 보냅니다. 제어센터 대화·성능 DB에는 저장하지 않습니다. 엔진 자체의 캐시와 로그는 별도입니다.</p>'+
   field('질문','<textarea id="temporary-input" rows="6" maxlength="131072" autocomplete="off"></textarea>'),
   foot('한 번 보내기','run-temporary',model));
  const input=$('#temporary-input');input.focus();
  $('#modal').addEventListener('close',()=>{input.value='';input.remove();},{once:true});break;
 }
 case 'run-temporary':{
  if(k!==model)throw Error('모델이 변경됐습니다. 다시 확인하세요.');
  const question=$('#temporary-input').value.trim();
  if(!question)throw Error('질문을 입력하세요.');
  await run('temporary',{model,effort,question});break;
 }
 case 'probe':{
  if(busy)throw Error('처리 중인 작업이 끝난 후 검사하세요.');
  if(!confirm(models[k].title+'에 합성 질문과 형식 확인 요청을 보낼까요? 대화와 기억을 사용하지 않으며 실행 중인 모델의 캐시가 바뀔 수 있습니다.'))break;
  await run('probe',{model:k,approved:true});break;
 }
 case 'capabilities':{
  const snap=await api('capabilities');
  const rows=modelIds.map(name=>{
   const x=snap.models[name];
   const fields=[x.engine_online?(x.managed?'제어센터에서 실행 중':'외부 연결'):'실행 전',
    '가중치 '+(x.weights_bytes?fmt(x.weights_bytes/1024**3)+' GiB':'미확인'),
    '이미지 '+(x.vision==null?'미확인':x.vision?'지원 표시':'지원 안 함'),
    '문맥 '+(x.context_tokens?fmt(x.context_tokens)+'토큰':'미확인')];
   if(name==='qwen')fields.push('LoRA 등록 '+(x.adapter_registry==null?'미확인':x.adapter_registry+'개'));
   if(x.observed){
    const o=x.observed;
    fields.push('계수 '+(o.count_matches==null?'미확인':o.count_matches?'일치':'불일치'),
      '형식 제약 '+(o.schema==null?'미확인':o.schema?'확인':'확인 실패'),
      '진행률 '+(o.progress?'수신':'미확인'));
    if(o.context_tokens&&!x.context_tokens)fields[3]='문맥 '+fmt(o.context_tokens)+'토큰';
   }
   const control=x.managed&&x.engine_online?btn('probe','기능 검사','link',name):'';
   return '<div class="title-row"><h3>'+esc(models[name].title)+'</h3>'+control+'</div><p class="helper">'+fields.join(' · ')+'</p>';
  });
  modal('실행 상태와 용량',rows.join('')+'<p class="helper">가중치 용량은 확인된 GGUF 파일 크기의 합입니다. 실제 실행에는 KV 캐시와 작업 메모리가 추가로 필요합니다. 모델이 제공하지 않는 값은 미확인으로 둡니다.</p>',btn('close','닫기','primary'));break;
 }
 case 'save-sheet':{
  const sheet=importedSheets[Number(k)];
  if(!sheet)throw Error('파일을 다시 선택하세요.');
  await storeNote(sheet.title,sheet.body,'file');break;
 }
 case 'queue-list':await showQueue();break;
 case 'queue-next':{
  if(busy)throw Error('진행 중인 작업이 있습니다.');
  if(!queueView?.items?.length)throw Error('대기열을 새로고침하세요.');
  const next=queueView.items.find(x=>x.status==='waiting');
  if(!next||next.id!==k)throw Error('다음 문항을 다시 확인하세요.');
  if(!confirm(models[next.model].title+'에서 '+next.count+'문항을 평가할까요? 이전 도구 결과는 교체됩니다.'))return true;
  const started=await api('queue',{action:'next',approved:true,after:queueView.after,id:k});
  await run('evaluate',{model:started.model,effort:started.effort},started.id);break;
 }
 case 'queue-cancel':case 'queue-resume':case 'queue-priority':case 'queue-remove':{
  const row=queueView?.items.find(r=>r.id===k);
  if(!row)throw Error('목록이 바뀌었습니다.');
  const params={id:k,job_id:row.job_id,action:a.slice(6)};
  if(a==='queue-priority')params.priority=Number($('#priority-'+k).value);
  await api('queue',params);await showQueue();break;
 }
 case 'recommend':{
  if(!draft.trim())throw Error('먼저 질문을 작성하세요.');
  const unchanged=watchInput();
  const route=await api('recommend',{question:draft});
  if(!unchanged())break;
  const labels={reason:'추론·검증',code:'코드 분석',extract:'추출·정리',chat:'일반 대화'};
  const body='<p>'+labels[route.kind]+' · '+esc(route.basis)+'</p><h3>'+models[route.model].title+' · '+esc(route.effort)+'</h3>'+
   '<p class="helper">동일 조건 비교 '+Number(route.paired_count||0)+'문항'+(route.hold_reason?' · '+esc(route.hold_reason):'')+'</p>'+
   '<p class="helper">선택한 모델로 직접 보낼 수 있습니다. 세 모델 비교는 현재 질문과 공유 자료만 순서대로 전달하고 실행 중이던 모델을 복원합니다. 대화 이력, 파일, 이미지, 검색어는 전달하지 않습니다.</p>'+
   toggle('synthesize','검토 모델이 다른 모델의 답변에서 수치와 근거 교차 검토',true);
  modal('모델 추천과 비교',body,btn('close','닫기','secondary')+btn('run-compare','세 모델 비교','secondary')+
   btn('apply-model','추천 적용','primary',route.model+'-'+route.effort));break;
 }
 case 'apply-model':{
  const [name,level]=k.split('-');closeModal();switchModel(name);effort=level;draw();break;
 }
 case 'run-compare':
  if(busy)throw Error('현재 작업을 마친 뒤 비교하세요.');
  if(!confirm('모델을 차례로 전환해 현재 질문과 선택한 공유 자료를 비교할까요? 모델을 전환할 때 메모리 캐시가 비워집니다.'))break;
  await run('compare',{question:draft,ids:[...ids],approved:true,synthesize:$('#synthesize').checked});break;
 case 'adapter':{
  const unchanged=watchInput();
  let registry=null, note='Qwen4를 실행하면 등록 상태를 확인할 수 있습니다.';
  if(S.models.qwen.online){
   try{registry=await api('qwen_adapters');note='등록 '+registry.registered.length+'개 · 엔진 기본 '+registry.default;}
   catch(e){note=e.message;}
  }
  if(!unchanged())break;
  const history=editing?turns.slice(0,editing.index):turns;
  const p=qwenChoice||history.findLast(t=>t.model==='qwen')?.details?.qwen_profile||{};
  const options=['stock','r16','v2-r32','v3-main','v3-focus'].map(name=>{
   const x=registry?.registered.find(r=>r.adapter===name);
   const status=name==='stock'?'원본':(name+(x?.verified?' · 파일 확인':x?' · 등록됨':' · 미확인'));
   return '<option value="'+name+'" '+(name===p.adapter?'selected':'')+'>'+status+'</option>';
  }).join('');
  modal('Qwen4 실행 프로필',field('어댑터','<select id="q-adapter">'+options+'</select>',esc(note))+
   field('추론 예산','<input id="q-budget" type="number" min="-1" max="1048576" value="'+Number(p.budget??-1)+'">','−1이면 엔진의 설정을 사용합니다.')+
   toggle('q-experiment','실험용 샘플링 사용',p.sampling==='experimental')+
   '<p class="helper">요청 단위로 적용합니다. 기존 대화의 어댑터를 바꾸려면 질문을 수정해 분기하세요. 등록 여부와 엔진이 확인한 적용값을 구분합니다.</p>',foot('선택 저장','adapter-use'));break;
 }
 case 'adapter-use':{
  const budget=Number($('#q-budget').value);
  if(!Number.isInteger(budget)||budget< -1||budget>1048576)throw Error('추론 예산을 확인하세요.');
  qwenChoice={adapter:$('#q-adapter').value,budget,sampling:$('#q-experiment').checked?'experimental':'stock'};
  closeModal();draw();break;
 }
 case 'locate-quote':{
  const [turn,hit]=k.split('-').map(Number),loc=turns[turn]?.details?.locations?.[hit];
  if(!loc)throw Error('원문 위치를 찾을 수 없습니다.');
  const view=await api('citation',{location:loc});
  modal(loc.title+' · '+loc.line+'~'+loc.end_line+'행','<pre class="read">'+esc(view.quote)+'</pre>',btn('close','닫기','primary'),true);break;
 }
 case 'table':{
  if(ids.length!==1)throw Error('계산할 표 한 개만 첨부하세요.');
  const ticket=++calcVersion,id=ids[0],unchanged=watchInput();
  const result=await api('table_preview',{id,question:draft});
  if(ticket!==calcVersion||!unchanged())break;
  const plan=result.plan||{},first=plan.filters?.[0]||[];
  const input=(id,val)=>'<input id="'+id+'" value="'+esc(val||'')+'" maxlength="180">';
  modal('표 계산 범위','<pre class="read" id="calc-result">'+esc(result.summary)+'</pre>'+
   field('합산할 열',input('sum-col',plan.value))+field('조건 열',input('where-col',first[0]))+
   field('정확히 일치하는 값',input('exact-val',first[2]))+field('그룹 열 · 선택',input('group-col',plan.group))+
   '<p class="helper">직접 지정하는 조건은 한 개입니다. 적용하려면 계산을 확인한 뒤 다음 질문에 사용하세요.</p>',
   btn('close','닫기','secondary')+btn('try-plan','합계 확인','secondary')+btn('use-plan','다음 질문에 사용','primary'));
  const output=$('#calc-result');
  output.dataset.source=String(id);
  for(const input of $('#modal').querySelectorAll('input'))input.addEventListener('input',()=>{
   delete output.dataset.plan;delete output.dataset.request;
   output.textContent='조건이 바뀌었습니다. 합계를 다시 확인하세요.';
  });
  break;
 }
 case 'try-plan':{
  const col=$('#where-col').value.trim(),value=$('#sum-col').value.trim(),group=$('#group-col').value.trim();
  if(!value)throw Error('합산할 열을 입력하세요.');
  const plan={value,op:'sum',filters:col?[[col,'=',$('#exact-val').value]]:[],...(group?{group}:{})};
  const dest=$('#calc-result');delete dest.dataset.plan;
  const ticket=String(++calcVersion);
  dest.dataset.request=ticket;
  const result=await api('table_preview',{id:ids[0],plan});
  if(!dest.isConnected||dest.dataset.request!==ticket||dest.dataset.source!==String(ids[0]))return;
  dest.textContent=result.summary;
  if(result.status==='ok')dest.dataset.plan=JSON.stringify(plan);
  break;
 }
 case 'use-plan':{
  const plan=$('#calc-result').dataset.plan;
  if(!plan||ids.length!==1||String(ids[0])!==$('#calc-result').dataset.source)throw Error('먼저 합계를 확인하세요.');
  tableChoice={plan:JSON.parse(plan),id:ids[0],question:draft};mode='docs';closeModal();draw();break;
 }
 case 'clear-plan':tableChoice=null;draw();break;
 default:return false;
 }
 return true;
}

let queueView=null,importedSheets=[];
async function showQueue(){
 const data=await api('queue',{action:'list'});
 queueView=data;
 const next=data.items.find(r=>r.status==='waiting');
 const states={waiting:'대기',running:'진행 중',failed:'실패',done:'완료',cancelling:'중지 중',cancelled:'중지'};
 const paths={model:'모델 단독',docs:'문서 분석',agent:'에이전트 문서 분석'};
 const rows=data.items.map(row=>{
  const k=row.id;
  const controls=[];
  if(row.status==='waiting'){
   controls.push('<input aria-label="우선순위" id="priority-'+k+'" type="number" min="0" max="9" value="'+row.priority+'">',btn('queue-priority','순위 변경','link',k));
  }
  if(['waiting','running'].includes(row.status))controls.push(btn('queue-cancel','중지','link',k));
  if(['cancelled','failed'].includes(row.status))controls.push(btn('queue-resume','다시 대기','link',k));
  if(!['running','cancelling'].includes(row.status))controls.push(btn('queue-remove','목록에서 제거','link',k));
  return '<section><h3>'+models[row.model].title+' · '+row.count+'문항 · '+states[row.status]+'</h3><p class="helper">'+paths[row.pathway]+' · '+esc(row.effort)+'</p><div class="quick-controls">'+controls.join('')+'</div></section>';
 });
 modal('평가 대기열','<p class="intro">우선순위가 같으면 먼저 등록한 순서대로 표시합니다. 실행 중인 모델에서 한 묶음씩 승인해 시작하세요.</p>'+(rows.join('')||'<p>대기 중인 문항이 없습니다.</p>'),
  btn('close','닫기','secondary')+btn('queue-list','새로고침','link')+(next?btn('queue-next','다음 평가 시작','primary',next.id):''));
}
async function importSheets(file){
 if(file.size>7*1024**2)throw Error('웹에서 여는 XLSX는 최대 7 MiB입니다. 필요한 시트로 나눠 주세요.');
 const encoded=await new Promise((ok,no)=>{
  const reader=new FileReader();reader.onload=()=>ok(reader.result.split(',')[1]);
  reader.onerror=()=>no(Error('통합 문서를 열 수 없습니다.'));reader.readAsDataURL(file);
 });
 const data=await api('spreadsheet',{name:file.name,data:encoded});
 importedSheets=data.sheets;
 const body='<p class="intro">시트를 선택하면 TSV 텍스트로 자료함에 저장합니다. 숨은 시트는 제외하며 수식과 외부 링크는 실행하지 않습니다.</p>'+
  importedSheets.map((sheet,i)=>btn('save-sheet','<b>'+esc(sheet.sheet)+'</b><span>'+sheet.rows+'행 · 수식 '+sheet.formulas+'개</span><small>'+esc(sheet.warnings.join(' · '))+'</small>','record',i)).join('');
 modal('엑셀 시트 선택',body,btn('close','닫기','secondary'));
 $('#modal').addEventListener('close',()=>{importedSheets=[];},{once:true});
}
