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
let mode='chat', project='', query='', general=false, qmd=false, serena=false, liveText='', reviewID='', lastTest=null;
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
 if(mode==='research')extra=`<div class="web-input">${icon('search',16)}<input id="web-query" value="${esc(query)}" maxlength="250" placeholder="외부 검색어 입력 · 비우면 로컬 자료만 사용" aria-label="외부 검색어"></div>
 ${toggle('general','DuckDuckGo 추가',general)}<small>검색어만 Wikipedia${general?'와 DuckDuckGo':''}에 전송합니다.</small>`;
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
  web_query:mode==='research'?query.trim():'',web_general:mode==='research'&&general,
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
 $('#live-step').textContent=busy?.steps?.at(-1)||'';
 $('#live-text').textContent=liveText;
 $('#live-stats').textContent=telemetry(busy||{});
 if(bottom)sc.scrollTop=sc.scrollHeight;
}
function liveAnswer(){
 return `<div class="ask"><div class="bubble">${esc(pending)}</div></div>
 <div class="answer"><div class="line-head">${icon('loader-circle')}<span id="phase"></span></div>
 <small class="muted" id="live-step"></small><div class="text" id="live-text"></div><small id="live-stats" class="muted"></small></div>`;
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
 const links=refs.map(r=>{
  const label=esc(r.title);
  const link=/^https:\/\/[^\s]+$/i.test(r.url||'')?`<a target="_blank" rel="noreferrer noopener" href="${esc(r.url)}">${label} ↗</a>`:label;
  return `<li>${link}<div>${esc(r.excerpt)}</div></li>`;
 }).join('');
 const info=steps.length||links?`<details class="evidence"><summary>작업 ${steps.length}단계 · 근거 ${refs.length}개</summary><ul>${steps.map(x=>'<li>'+esc(x)+'</li>').join('')}</ul><ol>${links}</ol></details>`:'';
 return `${d.warning?'<div class="warning">'+esc(d.warning)+'</div>':''}<small class="muted metrics">${d.mode?modes[d.mode][0]+' · '+esc(d.effort.toUpperCase())+' · ':''}${fmt(t.seconds)}초 · 출력 ${fmt(t.completion)} 토큰</small>
 <small class="muted metrics">${telemetry(t)}</small>${info}
 ${d.edit?btn('review',icon('file-code-2',16)+'변경 전후 보기','secondary review',d.edit):''}`;
}
function projectReset(path){
 if(path!==project){
  project=path;serena=false;lastTest=null;
  if(thread){thread=0;turns=[];ids=[];}
 }
}
async function projectDialog(){
 if(!project){
  modal('프로젝트 연결',field('작업 폴더',pathInput('project-path'),'신뢰하는 로컬 폴더를 선택하세요. 코딩과 에이전트 모드에서 파일을 읽습니다.')+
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
 modal('변경 전후 · '+r.files.length+'개 파일','<code class="location">'+esc(project)+'</code><pre class="diff">'+diff+'</pre>',btn('close','닫기','secondary')+action,true);
}
function testDialog(){
 modal('프로젝트 검사','<code class="location">'+esc(project)+'</code>'+
 field('검사 종류','<select id="test-kind">'+Object.entries(testTypes).map(([k,v])=>'<option value="'+k+'">'+v+'</option>').join('')+'</select>')+
 '<div class="warning">테스트는 이 PC의 권한으로 프로젝트 코드를 실행합니다. 신뢰하는 코드와 변경 사항만 승인하세요.</div>',foot('승인하고 실행','test-run'));
}
function showTest(){
 modal(lastTest.ok?'검사 통과':'검사 실패',`<h3>${testTypes[lastTest.kind]}</h3><pre class="read">${esc(lastTest.text)}</pre>`,
 btn('test-dialog','다시 검사','secondary')+(lastTest.ok?btn('close','닫기','primary'):btn('repair','오류 수정 요청 작성','primary')),true);
}
async function studioAction(a,k){
 if(busy&&['connect-project','disconnect','review','apply','undo','test-run','repair'].includes(a))throw Error('진행 중인 작업이 끝나면 다시 시도하세요.');
 switch(a){
 case 'mode':mode=k;chooseEffort();draw();$('#question').focus();break;
 case 'cancel':if(busy?.id){await api('cancel',{id:busy.id});busy.cancelling=true;paintJob();}break;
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
 case 'test-run':await run('test',{project,kind:$('#test-kind').value,approved:true});break;
 case 'repair':
  if(!lastTest||lastTest.project!==project)throw Error('프로젝트를 다시 확인하세요.');
  mode='agent';chooseEffort();
  draft='다음 검사 실패를 분석하고 관련 코드만 고치는 수정안을 만들어 줘. 테스트와 기대값을 유지해 줘.\n'+testTypes[lastTest.kind]+'\n'+lastTest.text.slice(-12000);
  go('chat');$('#question').focus();break;
 }
}
