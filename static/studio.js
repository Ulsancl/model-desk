'use strict';
const modes={
 chat:['일반 대화','message-circle','모델에 질문하거나 공유 자료를 첨부해 보세요.'],
 deep:['심층 추론','brain','가정과 예외까지 검토할 문제를 입력하세요.'],
 code:['코딩','code-xml','파일 이름과 바꾸려는 동작을 알려 주세요.'],
 research:['조사','search','조사할 내용과 비교 기준을 적어 보세요.'],
 docs:['문서 분석','file-text','자료를 첨부하고 찾을 근거나 계산할 항목을 알려 주세요.'],
 agent:['에이전트','bot','목표와 작업 범위, 검증할 동작을 적어 보세요.']
};
const strength={off:'끔',low:'낮음',medium:'중간',high:'높음',max:'MAX',xhigh:'XHIGH'};
const testTypes={syntax:'Python 구문 검사',unittest:'Python unittest',pytest:'Python pytest',node:'Node.js 테스트'};
const isCode=()=>mode==='code'||mode==='agent';
const projectTitle=()=>project.split(/[\\/]/).filter(Boolean).at(-1)||'프로젝트';
let mode='chat', project='', query='', qmd=false, serena=false, liveText='', reviewID='', lastTest=null;
function chooseEffort(){
 const p=S.profiles[model];
 effort=mode==='deep'?p.efforts.at(-1):mode==='agent'||mode==='code'?'high':p.default;
}
function strengthControl(){
 return S.profiles[model].efforts.map(x=>`<option value="${x}" ${effort===x?'selected':''}>${strength[x]}</option>`).join('');
}
const toggle=(id,label,value)=>`<label class="check"><input type="checkbox" id="${id}" ${value?'checked':''}>${label}</label>`;
function modeStrip(){
 let extra='';
 if(webEnabled())extra=webFields();
 if(mode==='docs'||mode==='agent')extra+=toggle('qmd','QMD 색인 검색',qmd);
 if(isCode())extra+=project?toggle('serena','Serena MCP 심볼 탐색',serena):btn('project','프로젝트를 연결하면 파일을 읽고 수정안을 준비합니다.','link');
 if(mode==='docs')extra+=btn('attach','문서 첨부 '+icon('plus',13),'link');
 if(mode==='agent'&&project)extra+='<small>계획 · 파일 확인 · 승인 후 수정 및 검사</small>';
 return `<div class="modes">${Object.entries(modes).map(([k,[name,ic]])=>btn('mode',icon(ic,16)+name,'mode'+(mode===k?' chosen':''),k)).join('')}
 ${btn('project',icon('folder-open',16)+'<span>'+esc(projectTitle())+'</span>','project-pill'+(project?' linked':''),'',project||'프로젝트 연결')}</div>
 ${extra?'<div class="extra">'+extra+'</div>':''}`;
}
function chatOptions(){
 return {
  web_query:webEnabled()?query.trim():'',provider:chosenProvider(),
  ...(mode==='docs'&&ids.length===1&&tableChoice?.id===ids[0]&&tableChoice.question===draft?{table_plan:tableChoice.plan}:{}),
  qmd:(mode==='docs'||mode==='agent')&&qmd,serena:!!(isCode()&&project&&serena)
 };
}
const percent=(v,count)=>v!=null&&count>0&&v<=count?fmt(100*v/count)+'%':'—';
function telemetry(v){
 const first=v.first_visible==null?'—':v.first_visible.toFixed(2)+'초';
 return `첫 응답 ${first} · 생성 ${fmt(v.decode_rate)} 토큰/초 · 캐시 ${percent(v.cached_tokens,v.prompt_tokens??v.prompt)}`;
}
function paintStream(){
 if(!pending||!$('#live-text'))return;
 const sc=$('.messages'), bottom=sc.scrollHeight-sc.scrollTop-sc.clientHeight<80;
 const phase={prepare:'작업 준비 중',prefill:'입력 처리 중',reasoning:'추론 중',output:'답변 작성 중'};
 $('#phase').textContent=busy?.cancelling?'중지 중':phase[busy?.phase]||'응답 대기 중';
 const steps=busy?.steps||[], panel=$('#live-step');
 if(panel.dataset.count!==String(steps.length)){
  panel.dataset.count=steps.length;panel.hidden=!steps.length;
  panel.querySelector('summary').textContent=steps.length+'단계 · '+(steps.at(-1)||'');
  panel.querySelector('ol').innerHTML=steps.map(x=>'<li>'+esc(x)+'</li>').join('');
 }
 $('#live-text').textContent=liveText;
 $('#live-stats').textContent=(busy?.phase==='prefill'&&busy.prefill_ratio!=null?'입력 처리 '+fmt(busy.prefill_ratio*100)+'% · ':'')+telemetry(busy||{});
 if(bottom)sc.scrollTop=sc.scrollHeight;
}
function liveAnswer(){
 return `<div class="ask"><div class="bubble">${esc(pending)}</div></div>
 <div class="answer"><div class="line-head">${icon('loader-circle')}<span id="phase"></span></div>
 <details class="activity" id="live-step" hidden><summary></summary><ol></ol></details><div class="text" id="live-text"></div><small id="live-stats" class="muted"></small></div>`;
}
function inline(s){
 return esc(s).replace(/`([^`\n]+)`/g,'<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g,'<strong>$1</strong>');
}
function answerText(text){
 // Escape model output before formatting. Never load images, HTML or scripts from a reply.
 return text.split(/^\x60{3}[^\n]*\n?/gm).map((part,i)=>{
  if(i%2)return '<pre class="codeblock"><code>'+esc(part.trimEnd())+'</code></pre>';
  const lines=part.split('\n'), out=[];
  const cells=row=>row.trim().replace(/^\||\|$/g,'').split('|').map(s=>s.trim());
  for(let n=0;n<lines.length;n++){
   const line=lines[n], sep=lines[n+1]||'';
   if(line.includes('|')&&sep.includes('|')&&cells(sep).every(c=>/^:?-{3,}:?$/.test(c))){
    const row=(s,t)=>'<tr>'+cells(s).map(c=>'<'+t+'>'+inline(c)+'</'+t+'>').join('')+'</tr>';
    let html='<div class="scroll"><table>'+row(line,'th');n++;
    while(n+1<lines.length&&lines[n+1].includes('|'))html+=row(lines[++n],'td');
    out.push(html+'</table></div>');
   }else out.push(inline(line).replace(/^#{1,5} (.*)$/,'<strong>$1</strong>'));
  }
  return out.join('\n');
 }).join('');
}
function turnDetails(t){
 const d=t.details||{},refs=d.references||[],steps=d.steps||[];
 const links=refs.map((r,index)=>{
  const label=esc(r.title);
  const link=/^https:\/\/[^\s]+$/i.test(r.url||'')?`<a target="_blank" rel="noreferrer noopener" href="${esc(r.url)}">${label} ↗</a>`:label;
  const check=/^https:\/\/[^\s]+$/i.test(r.url||'')?btn('read-source','검색 발췌와 원문 대조','link',t.id+'-'+index):'';
  return `<li>${link}<div>${esc(r.excerpt)}</div>${check}</li>`;
 }).join('');
 const info=(steps.length?`<details class="activity"><summary>작업 내역 · ${steps.length}단계</summary><ol>${steps.map(x=>'<li>'+esc(x)+'</li>').join('')}</ol></details>`:'')+
 (links?`<details class="evidence"><summary>참고 자료 · ${refs.length}개</summary><ol>${links}</ol></details>`:'');
 return `${d.compacted?'<small class="summary-mark">앞선 대화 요약 사용</small>':''}${d.warning?'<div class="warning">'+esc(d.warning)+'</div>':''}<small class="muted metrics">${d.mode?modes[d.mode][0]+' · '+esc(d.effort?.toUpperCase())+' · ':''}${fmt(t.seconds)}초 · 출력 ${fmt(t.completion)} 토큰</small>
 <small class="muted metrics">${telemetry(t)}</small>${auditTrail(t,turns.indexOf(t))}${window.deskWorkbench?.traceDetails(t)||''}${info}
 ${d.edit?btn('review',icon('file-code-2',16)+'변경 전후 보기','secondary review',d.edit):''}`;
}
function projectReset(path){
 if(path!==project){
  project=path;serena=false;files=[];editing=null;contextInfo=null;compact=false;treeCache=null;lastTest=null;
  tableChoice=qwenChoice=null;
  if(thread){thread=0;turns=[];ids=[];}
 }
}
async function projectDialog(){
 if(!project){
  modal('프로젝트 연결',field('작업 폴더',pathInput('project-path'),'신뢰하는 로컬 폴더를 선택하세요. @로 파일을 첨부할 수 있고 코딩과 에이전트 모드에서는 관련 파일을 자동으로 읽습니다.')+
  '<p class="helper">폴더를 바꾸면 새 대화가 시작됩니다. 프로젝트 메모는 같은 폴더를 연결한 세 모델에 공통으로 적용됩니다.</p>',foot('연결','connect-project'));
  return;
 }
 const p=await api('project',{project});
 const labels={pending:'검토 대기',applied:'적용됨',undone:'복원됨'};
 modal('프로젝트 · '+projectTitle(),`<code class="location">${esc(project)}</code>
 ${field('프로젝트 메모','<textarea rows="4" id="memory" placeholder="코딩 규칙, 용어, 결정 사항 등을 기록하세요.">'+esc(p.memory)+'</textarea>','직접 저장한 메모를 이 프로젝트의 웹과 터미널 대화에 넣습니다.')}
 <div class="rowline">${btn('remember','메모 저장','secondary')}${btn('test-dialog',icon('play',14)+'검사 실행','secondary')}</div>
 <h3 class="subhead">변경 기록</h3>${p.records.map(r=>btn('review',`<b>${labels[r.status]}</b><span>${esc(r.files.join(', '))}</span><small>${date(r.updated)}</small>`,'record',r.id)).join('')||'<small class="muted">아직 제안된 수정안이 없습니다.</small>'}`,
 btn('disconnect','연결 해제','link')+btn('close','닫기','primary'),true);
}
async function review(id){
 const r=await api('review',{project,id});
 reviewID=id;
 const diff=r.diff.split('\n').map(line=>'<span class="'+(line.startsWith('+')?'added':line.startsWith('-')?'removed':'')+'">'+esc(line)+'</span>').join('\n');
 const action=r.status==='pending'?btn('apply','승인하고 적용','primary',id):r.status==='applied'?btn('undo','되돌리기','secondary',id)+btn('test-dialog','검사 실행','primary'):'복원 완료';
 modal('변경 전후 · '+r.files.length+'개 파일','<code class="location">'+esc(project)+'</code><pre class="diff">'+diff+'</pre>',btn('close','닫기','secondary')+(['pending','applied'].includes(r.status)?btn('compare-tests','변경 전후 검사','secondary',id):'')+action,true);
}
function testDialog(proposal=''){
 modal('프로젝트 검사','<code class="location">'+esc(project)+'</code>'+
 field('검사 종류','<select id="test-kind">'+Object.entries(testTypes).map(([k,v])=>'<option value="'+k+'">'+v+'</option>').join('')+'</select>')+
 (proposal?'<div class="warning">기준본과 수정안의 복사본에서 같은 검사를 두 번 실행합니다. 복사본은 보안 격리를 제공하지 않습니다.</div>':'')+
 '<div class="warning">테스트는 이 PC의 권한으로 프로젝트 코드를 실행합니다. 신뢰하는 코드와 변경 사항만 승인하세요.</div>',foot('승인하고 실행','test-run',proposal));
}
function showTest(){
 modal(lastTest.ok?'검사 통과':'검사 실패',`<h3>${testTypes[lastTest.kind]}</h3><pre class="read">${esc(lastTest.text)}</pre>`,
 btn('test-dialog','다시 검사','secondary')+(lastTest.ok?btn('close','닫기','primary'):btn('repair','오류 수정 요청 작성','primary')),true);
}
async function studioAction(a,k){
 if(busy&&['connect-project','disconnect','review','apply','undo','test-run','repair'].includes(a))throw Error('진행 중인 작업이 끝나면 다시 시도하세요.');
 switch(a){
 case 'mode':mode=k;chooseEffort();draw();$('#question').focus({preventScroll:true});break;
 case 'cancel':{
  if(!busy?.id||!stoppable(busy)||busy.cancelling)break;
  const id=busy.id;
  if(busy.op==='chat')window.deskWorkbench?.stopVoice();
  const current=()=>busy?.id===id&&stoppable(busy)&&busy.active!==false&&!busy.saved;
  if(!current())break;
  try{await api('cancel',{id});}
  catch(e){if(current())throw e;break;}
  if(current()){busy.cancelling=true;paintJob();paintStream();}
  break;
 }
 case 'project':await projectDialog();break;
 case 'connect-project':{
  const path=$('#project-path').value.trim().replace(/^"|"$/g,'');
  await api('project',{project:path});projectReset(path);closeModal();draw();toast('프로젝트를 연결했습니다.');break;
 }
 case 'disconnect':projectReset('');closeModal();draw();toast('프로젝트 연결을 해제했습니다.');break;
 case 'remember':await api('remember',{project,text:$('#memory').value});closeModal();toast('프로젝트 메모를 저장했습니다.');break;
 case 'review':await review(k);break;
 case 'apply':case 'undo':{
  if(k!==reviewID)throw Error('수정안을 다시 확인하세요.');
  if(a==='undo'&&!confirm('이 변경을 적용하기 전 상태로 복원할까요?'))return;
  await api(a,{project,id:k,approved:true});
  await review(k);break;
 }
 case 'test-dialog':testDialog();break;
 case 'compare-tests':if(!k||k!==reviewID)throw Error('수정안을 다시 열어 주세요.');testDialog(k);break;
 case 'test-run':await run('test',{project,kind:$('#test-kind').value,proposal:k||undefined,approved:true});break;
 case 'repair':
  if(!lastTest||lastTest.project!==project)throw Error('프로젝트를 다시 확인하세요.');
  mode='agent';chooseEffort();
  draft='다음 검사 실패를 분석하고 관련 코드만 고치는 수정안을 만들어 줘. 테스트와 기대값을 유지해 줘.\n'+testTypes[lastTest.kind]+'\n'+lastTest.text.slice(-12000);
  go('chat');$('#question').focus();break;
 }
}

// Draft-only controls. Images are deliberately kept out of browser storage.
let picture=null, loadingImage=0, files=[], editing=null, compact=false, contextInfo=null;
let web=false, provider='', treeCache=null;
const providers={searxng:'SearXNG',auto:'자동 선택',wiki:'Wikipedia',duckduckgo:'DuckDuckGo'};
const chosenProvider=()=>provider||S.prefs?.provider||'auto';
const providerLabel=k=>k==='auto'?'DuckDuckGo, Bing, Wikipedia 중 응답 가능한 서비스':k==='searxng'?'SearXNG를 통해 외부 검색 엔진':providers[k];
const providerHint=k=>k==='searxng'?'SearXNG가 여러 검색 엔진의 결과를 모아서 보여줍니다.':
 k==='auto'?'DuckDuckGo, Bing, Wikipedia 순으로 검색합니다.':providers[k]+'에 검색어를 직접 보냅니다.';
const providerOptions=k=>Object.entries(providers).map(([id,label])=>`<option value="${id}" ${id===k?'selected':''}>${label}</option>`).join('');
const webEnabled=()=>mode==='research'||web;
const visibleTurns=()=>editing&&pending?turns.slice(0,editing.index):turns;
const hasHistory=()=>page==='chat'&&thread&&turns.length;
function useHistory(data){
 turns=data.turns;
 contextInfo=data.context||null;
}
function clearSent(){
 tableChoice=null;files=[];picture=null;editing=null;compact=false;loadingImage=0;
}
function resetExtras(){
 window.deskWorkbench?.stopVoice();
 qwenChoice=null;clearSent();contextInfo=null;web=qmd=serena=false;provider='';query='';treeCache=null;hideSuggestions();
}
function checkExtras(){
 if(loadingImage)throw Error('이미지를 확인하고 있습니다.');
 if(picture&&model==='glimmer')throw Error('이미지를 빼거나 Qwen4 또는 Mistral 5 Nano를 선택하세요.');
 if(files.length&&!project)throw Error('프로젝트 폴더를 먼저 연결하세요.');
 if(editing&&(!hasHistory()||editing.id!==turns[editing.index]?.id))throw Error('원본 대화를 열어 질문을 다시 선택하세요.');
}
function requestExtras(){
 return {...(model==='qwen'&&qwenChoice?{qwen_profile:qwenChoice}:{}),...(picture?{image:picture.photos.length>1?picture.photos.map(p=>p.url):picture.url}:{}),files:[...files],...(editing?{branch:editing.id}:{}),compact:!!(hasHistory()&&compact)};
}
function pastSources(t){
 const sources=[...(t.sources||[]).map(s=>['paperclip',s.title]),...(t.details?.files||[]).map(p=>['file-code-2',p])];
 if(t.details?.image)sources.push(['picture','이미지 첨부']);
 return sources.map(([ic,title])=>`<small>${icon(ic,14)} ${esc(title)}</small>`).join('');
}
function additions(){
 if(pending)return '';
 const branch=editing?`<div class="fork-note">${icon('git-fork',16)}<span>${editing.index+1}번째 질문 수정 · 새 대화로 이어집니다.</span>${btn('cancel-branch','수정 취소','link')}</div>`:'';
 const photo=picture?`<div class="preview">${btn('enlarge',`<img src="${picture.url}" alt="첨부 이미지">`,'thumbnail')}<span>${esc(picture.name)}<small>${model==='glimmer'?'이 모델은 이미지를 지원하지 않습니다.':'이번 질문에만 첨부'}</small></span>${picture.original?btn('original-picture','원본 복원','link'):picture.photos.length===1?btn('crop-picture','영역 확대','link'):''}${ib('remove-picture','x','이미지 제거')}</div>`:'';
 const paths=files.map((p,i)=>btn('remove-file',icon('file-code-2',15)+'<span>'+esc(p)+'</span>'+icon('x',13),'chip',i,'파일 첨부 해제 · '+p)).join('');
 const note=compact&&hasHistory()?`<div class="fork-note">${icon('layers-3',15)}이전 대화를 요약한 뒤 답변합니다.${ib('compact','x','요약 취소')}</div>`:'';
 return branch+note+photo+paths;
}
function refreshAdditions(){
 if($('#attachments'))$('#attachments').innerHTML=additions();
}
function switchModel(next){
 model=next;chooseEffort();draw();
 if(picture&&model==='glimmer')toast('Glimmer는 이미지를 읽을 수 없습니다. 이미지 첨부를 해제하세요.',true);
 else if(hasHistory())toast(models[model].title+'에서 같은 대화를 이어갑니다.');
}
// Read-only status surfaces share the same server snapshot. Never probe a search URL here.
const searchLabels={ready:'실행 중',starting:'시작 중',external:'기존 서버 사용',missing:'미포함',error:'실행 오류'};
function searchMarkup(scope){
 const info=S.search||{};
 const status=Object.hasOwn(searchLabels,info.status)?info.status:'starting';
 const managed=info.managed??(S.prefs?.managed_search!==false);
 const label=searchLabels[status];
 const title=managed?'내장 SearXNG':'SearXNG';
 const issue=status==='error'||status==='missing';
 const detail=info.detail||'';
 const explain=detail&&detail!==title+' '+label&&detail!=='기존 로컬 서버 사용';
 const badge=`<span class="search-badge ${status}" title="${esc(detail)}"><i></i>${scope==='panel'?'':managed?'내장 서버 · ':''}${label}</span>`;
 if(scope==='chat'&&chosenProvider()!=='searxng')return '';
 if(scope==='chat')return badge+(issue?btn('integrations','검색 설정','link'):'');
 if(scope==='tile')return badge;
 return `<span class="search-panel">
  <span class="symbol sky">${icon('server',20)}</span>
  <span class="search-service"><b>${title}</b>${badge}
   ${explain?`<small>${esc(detail)}</small>`:''}
   ${info.endpoint&&!detail.includes(info.endpoint)?`<code>${esc(info.endpoint)}</code>`:''}</span>
  ${ib('refresh-search','refresh-cw','검색 서버 상태 새로고침')}</span>`;
}
function searchView(scope){
 return `<span data-search-view="${scope}" role="status">${searchMarkup(scope)}</span>`;
}
function paintSearch(){
 document.querySelectorAll('[data-search-view]').forEach(el=>{
  el.innerHTML=searchMarkup(el.dataset.searchView);
 });
}
async function refreshSearch(){
 const {search}=await api('pulse');
 if(search){S.search=search;paintSearch();}
}
function webFields(){
 return `<div class="web-fields"><div class="web-input">${icon('search',16)}<input id="web-query" value="${esc(query)}" maxlength="250" placeholder="웹에 보낼 검색어 · 비우면 로컬 자료만 사용" aria-label="외부 검색어"></div>
 <select id="web-provider" aria-label="검색 서비스">${providerOptions(chosenProvider())}</select>
 ${searchView('chat')}<small>확인한 검색어만 외부로 보냅니다.</small></div>`;
}
function quickControls(){
 const n=(S.memories||[]).length;
 return `<div class="quick-controls">
 ${btn('commands','<kbd>/</kbd> 명령어','quick')}
 ${btn('mention','<kbd>@</kbd> 파일','quick')}
 ${btn('web',icon('search',14)+'웹 검색','quick'+(webEnabled()?' chosen':''))}
 ${btn('memories',icon('notebook-text',15)+'공통 기억'+(n&&S.prefs?.memory?' '+n:''),'quick')}
 ${btn('recommend',icon('cpu',14)+'모델 비교','quick')}
 ${btn('private-ask',icon('message-square',14)+'임시 질문','quick')}
 ${window.deskWorkbench?.voiceButton()||''}
 ${model==='qwen'?btn('adapter',esc(qwenChoice?.adapter||'LoRA'),'quick'):''}
 ${mode==='docs'&&ids.length===1?btn('table',icon('sliders-horizontal',14)+'표 계산','quick'):''}
 ${mode==='docs'&&tableChoice&&ids.length===1&&tableChoice.id===ids[0]?btn('clear-plan','지정 조건 해제','quick chosen'):''}
 <span>Enter로 전송</span></div>`;
}
function contextButton(){
 if(!hasHistory())return '';
 const {bytes=0,limit=10485760,compacted}=contextInfo||{};
 const pct=Math.min(100,Math.ceil(100*bytes/limit));
 return btn('context-info',`<span>${compacted?'요약됨':'문맥'} ${pct===1&&bytes<limit/100?'&lt;1':pct}%</span><progress max="100" value="${pct}"></progress>`,'context-meter'+(pct>=80?' near':''),'','대화 문맥과 요약 설정');
}
function contextDialog(){
 if(!hasHistory())throw Error('대화를 시작한 후 사용할 수 있습니다.');
 const {bytes=0,limit=10485760,compacted}=contextInfo||{};
 modal('대화 문맥',`<h3>${fmt(bytes/1024)} KiB / ${fmt(limit/1024**2)} MiB</h3>
 <progress max="${limit}" value="${bytes}"></progress>
 <p class="helper">${compacted?'앞선 대화 일부가 요약되었습니다. ':''}저장된 대화를 기준으로 계산한 입력 용량입니다. 모델별 토큰 한도와 다를 수 있습니다.</p>
 <p class="helper">다음 질문을 보낼 때 이전 대화를 요약합니다. 원래 대화 기록은 남지만 세부 내용이 요약에서 빠질 수 있습니다. 문맥이 한도에 가까워지면 자동으로 요약합니다.</p>`,foot(compact?'예약 취소':'다음 질문에서 요약','compact'));
}
function editPast(index){
 if(busy||loadingImage)throw Error('현재 작업이 끝나면 수정할 수 있습니다.');
 const turn=turns[index];
 if(!turn?.id)return;
 const backup=editing?.backup||{ids,draft,picture,files,compact,mode,model,effort,web,query,provider,qmd,serena,tableChoice,qwenChoice};
 editing={index,id:turn.id,backup};
 tableChoice=null;qwenChoice=turn.details?.qwen_profile||null;
 picture=null;compact=false;files=turn.details?.files?.slice()||[];draft=turn.question;
 query='';web=qmd=serena=false;provider='';mode=turn.details?.mode||'chat';chooseEffort();
 ids=turn.sources.map(s=>s.id).filter(id=>S.materials.some(m=>m.id===id));
 draw();$('#question').focus();
 if(turn.details?.image)toast('이전 이미지를 다시 첨부하세요.');
}
async function addPicture(input){
 if(busy)throw Error('작업을 마친 뒤 이미지를 첨부하세요.');
 if(model==='glimmer')throw Error('이미지를 첨부하려면 Qwen4 또는 Mistral 5 Nano를 선택하세요.');
 const group=Array.isArray(input)?input:[input];
 if(group.length<1||group.length>4||group.some(f=>!['image/png','image/jpeg'].includes(f.type)||!f.size)
    ||group.reduce((n,f)=>n+f.size,0)>6*1024**2)throw Error('PNG 또는 JPEG는 최대 4장, 합계 6 MiB까지 첨부할 수 있습니다.');
 const ticket=loadingImage=Symbol();
 try{
  const photos=[];
  let pixels=0;
  for(const file of group){
   const url=await new Promise((resolve,reject)=>{
    const reader=new FileReader();reader.onload=()=>resolve(reader.result);
    reader.onerror=()=>reject(Error('파일을 읽을 수 없습니다.'));reader.readAsDataURL(file);
   });
   const image=new Image();image.src=url;
   try{await image.decode();}catch{throw Error('이미지를 열 수 없습니다. PNG 또는 JPEG를 확인하세요.');}
   if(ticket!==loadingImage||model==='glimmer')return;
   pixels+=image.naturalWidth*image.naturalHeight;
   if(pixels>16777216||Math.max(image.naturalWidth,image.naturalHeight)>8192)throw Error('한 변 8,192픽셀, 합계 16,777,216픽셀 이내로 줄이세요.');
   photos.push({url,name:file.name||'스크린샷'});
  }
  picture={...photos[0],photos,name:photos.length===1?photos[0].name:photos[0].name+' 외 '+(photos.length-1)+'장'};
  refreshAdditions();$('#question')?.focus();
 }finally{if(ticket===loadingImage)loadingImage=0;}
}
function receivePicture(list){
 addPicture(Array.from(list)).catch(warn);
}
document.addEventListener('paste',e=>{
 const list=e.clipboardData?.files;
 if(!list?.length||!$('.composer')||$('#modal').open)return;
 e.preventDefault();receivePicture(list);
});
for(const type of ['dragover','dragleave','drop'])document.addEventListener(type,e=>{
 const box=$('.composer');
 if(!box||$('#modal').open||!e.dataTransfer?.types.includes('Files'))return;
 e.preventDefault();box.classList.toggle('dragging',type==='dragover');
 if(type==='drop')receivePicture(e.dataTransfer.files);
});

// Use menu item IDs instead of interpreting the text as a shell command.
let suggestion=null, suggestionVersion=0;
function hideSuggestions(){
 suggestion=null;suggestionVersion++;
 $('#suggestions').hidden=true;
 $('#question')?.removeAttribute('aria-activedescendant');
}
function commands(){
 return [
  ['new','새 대화','new','message-square-plus'],
  ['compact','앞선 대화 요약','context-info','layers-3'],
  ['model','모델 변경','choose-model','cpu'],
  ['memory','공통 기억 관리','memories','notebook-text'],
  ['project','프로젝트 연결과 기록','project','folder-open'],
  ['search','웹 검색어 입력','web','search'],
  ['attach','공유 자료 첨부','attach','paperclip'],
  ['image','이미지 첨부','picture','picture'],
  ...Object.entries(modes).map(([k,[t,ic]])=>[k,t+' 모드','mode',ic,k]),
  ...Object.entries(tools).map(([k,[t,n,ic]])=>[k,t+' · '+n,'tool',ic,k])
 ];
}
async function suggest(trigger=''){
 hideSuggestions();
 const input=$('#question');
 if(!input||input.selectionStart!==input.selectionEnd&&!trigger)return;
 const end=input.selectionStart,prefix=draft.slice(0,end);
 const token=trigger||prefix.match(/(?:^|\s)(@[^\s@]*|\/[가-힣\w-]*)$/)?.[1];
 if(!token)return;
 const needle=token.slice(1).toLowerCase();
 const version=suggestionVersion,mention=token[0]==='@';
 let items;
 if(mention){
  if(!project&&needle)return;
  if(!project)items=[['@','프로젝트를 연결해 파일 선택','project','folder-open']];
  else{
   const root=project;
   if(!treeCache||treeCache.project!==root||Date.now()-treeCache.at>15000){
    treeCache={project:root,request:api('files',{project:root}),at:Date.now()};
   }
   let listing;
   try{listing=await treeCache.request;}
   catch(e){
    if(version!==suggestionVersion)return;
    treeCache=null;throw e;
   }
   if(version!==suggestionVersion||project!==root)return;
   items=listing.paths.filter(x=>x.toLowerCase().includes(needle)&&!files.includes(x))
     .slice(0,50).map(path=>['@',path,'file-mention','file-code-2',path]);
  }
 }else items=commands().filter(([k,title])=>k.includes(needle)||title.toLowerCase().includes(needle));
 if(!items.length&&!mention)return;
 const menu=$('#suggestions'),rect=input.getBoundingClientRect();
 suggestion={items,selected:0,start:trigger?end:end-token.length,end};
 menu.innerHTML=`<div class="suggest-head">${mention?'프로젝트 파일 · 최대 8개':'명령어'}<span>↑ ↓ 선택 · Enter 실행 · Esc 닫기</span></div>`+
  (items.map(([key,title,,ic],i)=>`<button type="button" role="option" aria-selected="${i===0}" data-action="suggestion" data-id="${i}" id="pick-${i}">${icon(ic,17)}<span>${esc(title)}</span>${mention?'':'<code>/'+esc(key)+'</code>'}</button>`).join('')||'<p>일치하는 파일이 없습니다.</p>');
 menu.hidden=false;menu.scrollTop=0;
 menu.style.left=Math.max(8,Math.min(rect.left,innerWidth-menu.offsetWidth-8))+'px';
 const above=rect.top>innerHeight-rect.bottom;
 menu.style.maxHeight=Math.max(100,Math.min(304,(above?rect.top:innerHeight-rect.bottom)-16))+'px';
 menu.style.top=(above?Math.max(6,rect.top-menu.offsetHeight-6):rect.bottom+6)+'px';
 if(items.length)input.setAttribute('aria-activedescendant','pick-0');
}
function handleSuggestionKey(e){
 if(!suggestion||e.isComposing||e.keyCode===229)return false;
 if(e.key==='Escape'){e.preventDefault();hideSuggestions();return true;}
 const {items,selected}=suggestion;
 if(!items.length)return false;
 if(['ArrowDown','ArrowUp'].includes(e.key)){
  e.preventDefault();
  $('#pick-'+selected).setAttribute('aria-selected','false');
  suggestion.selected=(selected+(e.key==='ArrowDown'?1:-1)+items.length)%items.length;
  const el=$('#pick-'+suggestion.selected);
  el.setAttribute('aria-selected','true');el.scrollIntoView({block:'nearest'});
  e.target.setAttribute('aria-activedescendant',el.id);
  return true;
 }
 if(!e.shiftKey&&(e.key==='Enter'||e.key==='Tab')){
  e.preventDefault();acceptSuggestion(selected).catch(warn);return true;
 }
 if(['ArrowRight','ArrowLeft','Home','End','Enter'].includes(e.key))hideSuggestions();
 return false;
}
async function acceptSuggestion(i){
 if(!suggestion?.items[i])return;
 const {items,start,end}=suggestion,[,,action,,id]=items[i];
 hideSuggestions();
 if(action==='file-mention'&&files.length>=8)throw Error('프로젝트 파일은 최대 8개까지 첨부할 수 있습니다.');
 const insert=action==='file-mention'?'@'+id+' ':'';
 draft=draft.slice(0,start)+insert+draft.slice(end);$('#question').value=draft;
 if(action==='file-mention'){
  files.push(id);
  refreshAdditions();
  $('#question').focus();$('#question').setSelectionRange(start+insert.length,start+insert.length);
 }else if(action==='web'){web=true;draw();$('#web-query').focus();}
 else await handle(action,id||'');
}
document.addEventListener('pointerdown',e=>{if(!e.target.closest('#suggestions'))hideSuggestions();});
window.addEventListener('resize',hideSuggestions);
window.addEventListener('scroll',hideSuggestions);

function memoryDialog(){
 const prefs=S.prefs||{}, items=S.memories||[];
 modal('공통 기억',`<p class="intro">직접 저장한 내용만 세 모델과 웹·터미널 대화에서 함께 사용합니다. 프로젝트 메모는 프로젝트별로 관리합니다.</p>
 ${toggle('use-memory','대화에 공통 기억 사용',prefs.memory!==false)}
 ${toggle('use-mem0','Mem0로 관련 기억 찾기',prefs.mem0)}
 <small class="muted">Mem0는 로컬에서 검색합니다. 처음 사용할 때 실행 환경과 모델을 내려받을 수 있습니다.</small>
 <div class="title-row memories-title"><h3>저장된 기억 · ${items.length}</h3>${btn('edit-memory',icon('plus',16)+'기억 추가','secondary')}</div>
 ${items.map(m=>`<div class="memory-entry"><p><small>${m.pinned?'고정 선호':'관련 질문에만'} · 중요도 ${Number(m.importance||0)}</small><br>${esc(m.text)}</p>${ib('edit-memory','pen-line','기억 수정',m.id)}${ib('delete-memory','trash-2','기억 삭제',m.id)}</div>`).join('')||'<div class="memory-example">예시 · 답변은 한국어로 하고, 계산 결과에는 단위를 표시해 줘.</div>'}`,
 btn('close','닫기','primary'),true);
}
function preferenceCards(){
 const prefs=S.prefs||{},managed=prefs.managed_search!==false;
 return `<div class="box form">${titleRow('공통 기억',btn('memories','기억 관리 '+icon('chevron-right',16),'link'))}
 <p class="helper">저장된 기억 ${S.memories?.length||0}개 · ${prefs.memory===false?'사용 안 함':prefs.mem0?'Mem0 사용':'사용 중'}</p></div>
 <div class="box form" id="integrations"><h2>웹 검색</h2>
 <p class="helper">대화에서 웹 검색을 켜고 검색어를 입력하면 확인 후 검색합니다. 질문 본문과 첨부 자료는 검색 엔진에 보내지 않습니다.</p>
 ${searchView('panel')}
 ${toggle('managed-search','내장 SearXNG 사용 · Model Desk와 함께 시작',managed)}
 <div id="external-search" ${managed?'hidden':''}>
 ${field('기존 SearXNG 주소',`<input type="url" id="searxng" autocomplete="off" value="${esc(prefs.searxng||'http://127.0.0.1:8888')}" ${managed?'disabled':''}>`,'이 PC에서 실행 중인 서버의 주소와 포트를 입력하세요. JSON 형식의 검색 응답을 지원해야 합니다.')}
 </div>
 ${field('기본 검색 서비스',`<select id="default-provider">${providerOptions(prefs.provider||'auto')}</select>`,providerHint(prefs.provider||'auto'))}
 <h2 class="voice-title">음성 도구</h2>
 ${field('Whisper 음성 인식 모델',pathInput('whisper',prefs.whisper,'자동 · 다국어 기본 모델',true),'선택 사항 · 로컬 ggml 모델(.bin)')}
 ${field('Piper 음성 합성 모델',pathInput('piper',prefs.piper,'자동 · 한국어 KSS',true),'선택 사항 · 음성 모델(.onnx)과 설정(.onnx.json)을 같은 폴더에 두세요.')}
 <div class="foot-row">${btn('save-prefs','연동 설정 저장','primary')}</div></div>`;
}
document.addEventListener('change',async e=>{
 if(!['use-memory','use-mem0'].includes(e.target.id))return;
 const box=e.target;box.disabled=true;
 try{
  S.prefs=await api('prefs',{[box.id==='use-memory'?'memory':'mem0']:box.checked});
  draw();
 }catch(err){box.checked=!box.checked;warn(err);}
 finally{box.disabled=false;}
});
async function workspaceAction(a,k){
 switch(a){
 case 'commands':case 'mention':
  $('#question').focus({preventScroll:true});await suggest(a==='commands'?'/':'@');break;
 case 'suggestion':await acceptSuggestion(Number(k));break;
 case 'choose-model':
  modal('모델 변경','<p class="intro">현재 대화와 첨부 자료를 이어서 사용합니다. 실행할 모델은 질문을 보낼 때 전환됩니다.</p>'+modelIds.map(id=>btn('switch-model',models[id].title+(id===model?' · 선택됨':''),'record',id)).join(''));break;
 case 'switch-model':closeModal();switchModel(k);break;
 case 'web':web=mode!=='research'&&!web;draw();$('#web-query')?.focus();break;
 case 'picture':
  if(model==='glimmer')throw Error('Qwen4 또는 Mistral 5 Nano에서 이미지를 첨부하세요.');
  $('#picture-file').click();break;
 case 'remove-picture':picture=null;loadingImage=0;refreshAdditions();break;
 case 'enlarge':modal('첨부 이미지',picture.photos.map(p=>`<p>${esc(p.name)}</p><img class="full-photo" src="${p.url}" alt="${esc(p.name)}">`).join(''),'',true);break;
 case 'remove-file':{
  const [path]=files.splice(Number(k),1);
  draft=draft.replaceAll('@'+path+' ','');
  if(draft.endsWith('@'+path))draft=draft.slice(0,-path.length-1);
  $('#question').value=draft;refreshAdditions();break;
 }
 case 'context-info':contextDialog();break;
 case 'compact':compact=!compact;closeModal();refreshAdditions();break;
 case 'listen':if(busy)throw Error('현재 작업을 마친 뒤 실행하세요.');toolDialog('piper',turns[k].answer);break;
 case 'branch':editPast(Number(k));break;
 case 'cancel-branch':
  if(!editing||busy?.op==='chat')break;
  loadingImage=0;
  ({ids,draft,picture,files,compact,mode,model,effort,web,query,provider,qmd,serena,tableChoice,qwenChoice}=editing.backup);
  editing=null;draw();break;
 case 'memories':memoryDialog();break;
 case 'edit-memory':{
  const note=S.memories?.find(m=>m.id===Number(k)),text=note?.text||'';
  modal(k?'기억 수정':'기억 추가',field('기억할 내용','<textarea id="memory-text" rows="5" maxlength="1000">'+esc(text)+'</textarea>','기억 한 개에 최대 1,000자까지, 총 100개를 저장할 수 있습니다.')+toggle('pin-note','고정 선호로 모든 대화에 사용',note?.pinned??false)+field('중요도 · 0~5','<input id="importance" type="number" min="0" max="5" value="'+Number(note?.importance||0)+'">'),btn('memories','취소','secondary')+btn('save-memory','저장','primary',k));$('#memory-text').focus();break;
 }
 case 'save-memory':case 'delete-memory':{
  if(a==='delete-memory'&&!confirm('이 기억을 삭제할까요?'))break;
  const data=k?{id:Number(k)}:{};
  if(a==='save-memory')Object.assign(data,{text:$('#memory-text').value.trim(),pinned:$('#pin-note').checked,importance:Number($('#importance').value)});
  await api(a==='save-memory'?'memory_save':'memory_delete',data);await sync();draw();memoryDialog();break;
 }
 case 'integrations':go('settings');$('#integrations').scrollIntoView({block:'center'});break;
 case 'refresh-search':await refreshSearch();break;
 case 'save-prefs':{
  const managed=$('#managed-search').checked;
  const updates={provider:$('#default-provider').value,managed_search:managed,
   whisper:$('#whisper').value.trim(),piper:$('#piper').value.trim()};
  if(!managed)updates.searxng=$('#searxng').value.trim();
  S.prefs=await api('prefs',updates);
  provider='';
  if($('#searxng'))$('#searxng').value=S.prefs.searxng;
  toast('검색과 음성 도구 설정을 저장했습니다.');
  await refreshSearch();break;
 }
 default:return false;
 }
 return true;
}
