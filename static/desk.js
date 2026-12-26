'use strict';
const $ = sel => document.querySelector(sel);
const esc = x => String(x ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icon = (name,size=18) => `<svg class="ic" aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">${shapes[name]||shapes.boxes}</svg>`;
const btn = (action,body,cls='',id='',label='') => `<button type="button" class="${cls}" data-action="${action}" data-id="${esc(id)}"${label?' title="'+esc(label)+'" aria-label="'+esc(label)+'"':''}>${body}</button>`;
const ib = (act,ic,label,id='',cls='') => btn(act,icon(ic,18),'icon-btn '+cls,id,label);
const fmt = n => n==null?'—':Number(n).toLocaleString('ko-KR',{maximumFractionDigits:1});
const date = ms => new Date(ms).toLocaleString('ko-KR',{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
const models = {
 qwen:{title:deskPerformance.names.qwen,spec:'35B · A3B',engine:'Q8_0',helper:'DFlash2',dir:'AtomicChat-Qwen4',repo:'qwen4-local-setup'},
 mistral:{title:deskPerformance.names.mistral,spec:'95B · A7B',engine:'APEX-I',helper:'MTP',dir:'Mistral-5-Nano-Fast',repo:'mistral-5-nano-setup'},
 glimmer:{title:deskPerformance.names.glimmer,spec:'30B',engine:'Q4_U',helper:'DFlash2',dir:'Glimmer-1.5-Turbo',repo:'glimmer-1.5-setup'}
};
const modelIds=Object.keys(models);
const performanceView=deskPerformance.create({openAnswer:record=>{
 if(busy?.op==='chat')return toast('응답이 완료된 후 대화를 변경할 수 있습니다.',true);
 if((draft||picture||loadingImage||ids.length||files.length||editing||query||compact)&&
    !confirm('작성 중인 내용과 첨부 선택이 사라집니다. 해당 답변을 열까요?'))return;
 openThread(record.thread,record.id).catch(warn);
}});
shapes.picture='<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8" cy="8" r="1.7"/><path d="m4 18 5-5 3 3 5-6 4 4"/>';
shapes.speaker='<path d="M11 4 6 9H3v6h3l5 5zM15 9a4 4 0 0 1 0 6M18 6a8 8 0 0 1 0 12"/>';
const tools={
 kordoc:['문서 변환','kordoc','file-text','sky','HWP·PDF·엑셀 등을 Markdown으로 변환합니다.','Node.js 22 이상 · 처음 실행할 때 kordoc 패키지를 내려받습니다.'],
 qmd_search:['문서 검색','QMD','search','violet','Markdown 폴더에서 질문과 관련된 문단을 찾습니다.','처음에는 폴더 색인부터 시작하세요. 최근 색인한 한 폴더에서 상위 5개를 검색합니다.'],
 repomix:['코드 요약','Repomix','code-xml','amber','프로젝트 안의 주요 함수와 클래스 구조를 추출합니다.','Node.js 22 이상 · 소스 전체를 포함하지 않습니다. 비밀 정보가 없는지 결과를 확인하세요.'],
 serena:['심볼 탐색','Serena MCP','waypoints','mint','프로젝트에서 함수나 클래스의 정의 위치를 찾습니다.','uvx 또는 Serena가 필요합니다. 신뢰하는 프로젝트만 선택하세요. 언어 서버가 추가로 설치될 수 있습니다.'],
 qmd_index:['폴더 색인','QMD + Qwen3','folder-search','violet','Markdown 폴더로 의미 검색용 색인을 만듭니다.','Node.js 22 이상 · Qwen3 Embedding 0.6B Q8_0 약 610 MiB 및 실행 파일을 처음에 내려받습니다.'],
 bge:['근거 재정렬','BGE-M3 + Reranker','layers-3','sky','첨부 자료에서 관련 구절을 찾아 다시 정렬합니다.','uv 필요 · 처음 실행 시 가중치 약 4.5 GB와 CPU 실행 환경을 내려받습니다. 디스크 10 GB 이상 권장.'],
 bench:['도구 호출 평가','tool-eval-bench','flask-conical','mint','실행 중인 모델에 모의 도구 호출 시험을 진행합니다.','uvx 필요 · 실제 PC 조작 없이 short 시나리오를 실행합니다. 모델별 API의 도구 지원이 필요합니다.'],
 docling:['문서 구조 변환','Docling','file-stack','violet','문서의 표와 단락을 읽어 Markdown으로 변환합니다.','PDF, DOCX, XLSX, PPTX, PNG, JPG, MD, TXT, HTML, CSV · 최대 100 MiB. 처음 사용할 때 모델과 도구를 내려받습니다.'],
 searxng:['웹 검색','SearXNG','search','sky','이 PC에서 공개 웹 자료를 찾습니다.','검색을 누르면 입력한 검색어만 외부 검색 엔진에 전달됩니다.'],
 crawl4ai:['웹 원문 수집','Crawl4AI','text-search','mint','지정한 공개 페이지에서 읽을 수 있는 본문을 추출합니다.','공개 HTTPS 주소를 입력하세요. 웹사이트에 연결하며 첫 실행 시 도구를 내려받습니다.'],
 playwright:['웹페이지 읽기','Playwright','app-window','amber','브라우저로 공개 페이지를 열고 본문을 읽습니다.','공개 HTTPS 주소를 입력하세요. 신뢰하는 사이트만 여세요. 첫 실행 시 브라우저가 설치될 수 있습니다.'],
 whisper:['음성 받아쓰기','Whisper','audio-lines','mint','녹음한 음성 파일을 텍스트로 바꿉니다.','WAV, FLAC, MP3, OGG · 최대 100 MiB. 첫 실행 시 다국어 기본 모델을 내려받습니다. 환경설정에서 모델 경로를 지정할 수 있습니다.'],
 piper:['소리 내어 읽기','Piper','speaker','violet','입력한 글을 로컬 음성으로 변환합니다.','기본 음성은 한국어 KSS입니다. 환경설정에서 다른 음성 파일을 지정할 수 있습니다. 첫 실행 시 도구와 기본 음성을 내려받을 수 있습니다.'],
 mem0:['기억 검색','Mem0','brain','sky','저장한 공통 기억에서 관련 항목을 의미로 찾습니다.','로컬 검색용 도구와 모델을 처음 사용할 때 내려받습니다. 대화에서 자동으로 검색하려면 공통 기억 설정에서 Mem0를 켜세요.'],
 evaluate:['질문 세트 평가','JSON · JSONL','list-filter','amber','같은 질문으로 모델별 정답과 처리 시간을 비교합니다.','KHAT 등에서 직접 준비한 본문과 문항을 넣으세요. 앞뒤 공백을 제외한 정답 일치 여부를 기록합니다.']
};
const pages={home:['통합 제어센터','layout-dashboard'],chat:['대화','message-square'],library:['공유 자료함','folders'],tools:['도구함','boxes'],stats:['성능 기록','chart-no-axes-combined'],settings:['환경설정','settings']};
const token=$('meta[name=session]').content;
let S, page='home', model='qwen', ids=[], draft='', effort='high', thread=0, turns=[], busy=null, pending='', noticeTimer, result=null, filter='', fetched=null;
const api = async (name,data={})=>{
 const r=await fetch('/api/'+name,{method:'POST',headers:{'Content-Type':'application/json','X-Desk-Key':token},body:JSON.stringify(data)});
 const v=await r.json();
 if(!r.ok)throw Error(v.error||'로컬 서버와 연결되지 않았습니다.');
 return v;
};
function toast(text,error=false){
 const t=$('#toast'); t.className='show'+(error?' error':''); t.textContent=text;
 clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>t.className='',error?6500:3000);
}
function modal(title,body,footer='',wide=false){
 hideSuggestions();
 const el=$('#modal');el.className=wide?'wide':'';
 el.innerHTML=`<div class="dialog-head"><h2>${esc(title)}</h2>${ib('close','x','닫기')}</div><div class="dialog-body">${body}</div>${footer?`<div class="dialog-foot">${footer}</div>`:''}`;
 if(!el.open)el.showModal();
}
function closeModal(){ $('#modal').close(); }
function warn(err){
 const message=err.message||String(err);
 if($('#modal').open){
  const body=$('.dialog-body');body.querySelector('.warning')?.remove();
  body.insertAdjacentHTML('afterbegin',`<div class="warning">${esc(message)}</div>`);body.scrollTop=0;
 }else toast(message,true);
}
const foot=(label,action,id='')=>btn('close','취소','secondary')+btn(action,label,'primary',id);
const field=(label,control,hint='')=>`<label class="field"><span>${label}</span>${control}${hint?`<small>${esc(hint)}</small>`:''}</label>`;
const nav=(key,label)=>btn('nav',icon(pages[key][1],19)+(label||pages[key][0]),'nav-item'+(page===key?' active':''),key);
const titleRow=(t,right='')=>`<div class="title-row"><h2>${t}</h2>${right}</div>`;
function ram(){
 const m=S.memory;
 if(!m)return '';
 return `<div class="ram-label">${icon('memory-stick',17)} 메모리 <strong>${Math.round(m.used/m.total*100)}%</strong></div><progress value="${m.used}" max="${m.total}"></progress><small>${fmt(m.used)} / ${fmt(m.total)} GB 사용 중</small>`;
}
const deskVersion=()=>esc(S.version||'2.2.0');
function chrome(){
 $('#rail').innerHTML=`<div class="brand"><img width="34" height="34" src="/mark.svg" alt=""><span>Model Desk<small>v${deskVersion()}</small></span></div>
 <nav>${nav('home','대시보드')}${nav('chat')}${nav('library')}${nav('tools')}${nav('stats')}</nav>
 <div class="recents"><div class="small-title">최근 대화 ${ib('new','square-pen','새 대화')}</div>
 ${S.threads.slice(0,6).map(x=>btn('thread',icon('message-square',15)+'<span>'+esc(x.title)+'</span>','recent'+(page==='chat'&&thread===x.id?' here':''),x.id)).join('')||'<span class="muted tiny">아직 대화가 없습니다.</span>'}</div>
 <div class="rail-bottom"><div id="ram">${ram()}</div><div class="bottom-nav">${nav('settings')}${ib('quit','power','제어센터 종료')}</div></div>`;
 $('#header').innerHTML=ib('toggle-menu','panel-left','메뉴','','mobile')+`<h1>${pages[page][0]}</h1>
 <div class="head-actions"><span class="connected"><i></i>로컬 서버 연결됨</span>${ib('refresh','refresh-cw','상태 새로고침','','bordered')}${page==='chat'?btn('new',icon('plus',17)+'새 대화','primary'):''}</div>`;
}
function cards(){
 return modelIds.map(k=>{
 const x=models[k],s=S.models[k], live=s.online, start=busy?.op==='start'&&busy.model===k;
 const label=live?(s.owned?'실행 중':'외부 연결'):s.error?'시작 오류':s.external?'외부 실행 중':start||s.owned||s.loading?'시작 중':s.installed?'대기 중':'경로 확인';
 const control=live?btn('talk',icon('message-square',15)+'대화하기','run live',k):
  s.error||s.external||s.loading?btn('detail',icon('circle-alert',16)+'상태 확인','run',k):!s.installed?btn('locate',icon('folder-open',16)+'경로 설정','run',k):
  btn('start',icon('play',15)+(start||s.owned?'불러오는 중':'모델 시작'),'run',k);
 return `<article class="model ${k}"><img class="art" src="/${k}.svg" draggable="false" alt="">
 <span class="status ${live?'on':start?'starting':''}" title="${esc(s.detail)}"><i></i>${label}</span>
 <h3>${x.title}</h3><p>${x.spec} · ${x.engine}</p>
 ${live?'<small class="feature-line">'+[s.vision===true?'이미지 표시':s.vision===false||k==='glimmer'?'텍스트 전용':'이미지 미확인',s.verified?.count_matches===true?'계수 일치':s.verified?.count_matches===false?'계수 차이':'계수 미확인',s.verified?.schema===true?'스키마 확인':''].filter(Boolean).join(' · ')+'</small>':''}
 <div class="model-bottom">${control}${s.owned?ib('stop','square','모델 종료',k,'stop'):ib('detail','more-horizontal','모델 정보 및 설정',k)}</div>
 ${deskPerformance.preview(S.logs,k)}</article>`;
 }).join('');
}
function chipList(){
 return ids.map(id=>{
  const item=S.materials.find(i=>i.id===id);
  return btn('detach','<span>'+esc(item?.title||'자료 '+id)+'</span>'+icon('x',13),'chip',id,'첨부 해제');
 }).join('');
}
function modelChoices(key='model'){
 return `<select id="${key}" aria-label="사용할 모델">${modelIds.map(k=>`<option value="${k}" ${k===model?'selected':''}>${models[k].title}</option>`).join('')}</select>`;
}
function composer(){
 return `<div class="composer">${modeStrip()}
 <div id="chips">${chipList()}</div>
 <div id="attachments">${additions()}</div>
 <input hidden type="file" id="picture-file" multiple accept="image/png,image/jpeg">
 <textarea id="question" rows="3" aria-label="모델에게 보낼 메시지" aria-autocomplete="list" aria-controls="suggestions" placeholder="${modes[mode][2]}">${esc(draft)}</textarea>
 ${quickControls()}
 <div class="compose-bar">
 <div class="attach-group">${ib('attach','paperclip','공유 자료 첨부')}${ib('picture','picture','이미지 첨부 · PNG 또는 JPEG 최대 4장, 합계 6 MiB 이하 · 붙여넣기 또는 끌어놓기')}</div>
 <div class="select model-chooser ${model}"><i></i>${modelChoices()}${icon('chevron-down',14)}</div>
 <div class="select">${icon('brain',16)}<select aria-label="추론 강도" id="effort">${strengthControl()}</select>${icon('chevron-down',14)}</div>
 ${btn('profile',icon('sliders-horizontal',16)+'<span>'+(S.config.max_tokens?fmt(S.config.max_tokens)+' 토큰':'엔진 한도')+'</span>','profile','','생성 설정')}
 <span class="compose-space"></span>${contextButton()}${btn('send',icon('arrow-up',21),'send','','전송')}
 </div></div>`;
}
function toolGrid(all=false){
 return `<div class="tools ${all?'all':''}">${Object.entries(tools).slice(0,all?undefined:4).map(([k,[t,sub,ic,tone,desc]])=>{
  const st=S.tools[k.startsWith('qmd')?'qmd':k];
  const state=k==='searxng'?searchView('tile'):esc(st?.detail||(k==='evaluate'?'기본 제공':'선택 도구 · 처음 실행할 때 설치'));
  return btn('tool',`<span class="symbol ${tone}">${icon(ic,21)}</span><span class="tool-name"><b>${t}</b><small>${sub}</small></span>${icon('chevron-right',15)}${all?`<span class="tool-desc">${desc}</span><small class="tool-state">${state}</small>`:''}`,'tool-card',k)
 }).join('')}</div>`;
}
function home(){
 return `<section>${titleRow('로컬 모델 <em>3</em>',btn('nav',icon('sliders-horizontal',15)+'모델 설정','link','settings'))}<div class="models">${cards()}</div></section>
 <section>${titleRow('빠른 대화',btn('new','새 대화 '+icon('arrow-up-right',15),'link'))}${composer()}</section>
 <section>${titleRow('공통 도구',btn('nav','전체 보기 '+icon('chevron-right',15),'link','tools'))}${toolGrid()}</section>`;
}
function conversations(){
 return `<div class="chat-main"><div class="chat-top">
 ${btn('threads',icon('history',17)+'대화 목록','link')}
 <strong>${esc(S.threads.find(t=>t.id===thread)?.title||'새 대화')}</strong>
 ${thread?btn('handoff','인계 기록','link handoff'):''}
 ${thread?ib('delete-thread','trash-2','대화 삭제',thread):''}</div>
 <div class="messages">${visibleTurns().map((t,i)=>`<div class="ask" data-turn="${esc(t.id)}" tabindex="-1">${ib('branch','pen-line','질문을 수정해 새 대화로 이어가기',i)}<div>${pastSources(t)}<div class="bubble">${esc(t.question)}</div></div></div>
 <div class="answer"><div class="line-head ${t.model}"><i></i><b>${models[t.model].title}</b>${ib('copy-answer','copy','답변 복사',i)}${ib('save-answer','file-plus-2','자료함에 저장',i)}${ib('listen','speaker','Piper로 읽기',i)}</div><div class="text">${answerText(t.answer)}</div>
 ${turnDetails(t)}</div>`).join('')||
 (pending?'':'<div class="empty">'+icon('message-square',30)+'<h3>새 대화</h3><p>대화 중에도 모델을 변경할 수 있습니다.</p></div>')}
 ${pending?liveAnswer():''}</div>
 ${composer()}</div>`;
}
function libraryRows(list,select=false){
 return list.map(x=>`<div class="lib-row">
 ${btn(select?'attach-one':'read',`<span class="symbol ${ids.includes(x.id)?'mint':'sky'}">${icon(ids.includes(x.id)?'check':'file-text',19)}</span><span><b>${esc(x.title)}</b><small>${esc(tools[x.kind]?.[0]||'자료')} · ${fmt(x.size)}자 · ${date(x.created)}</small></span>`,'lib-main',x.id)}
 ${ib(ids.includes(x.id)?'detach':'attach-one',ids.includes(x.id)?'check':'paperclip',ids.includes(x.id)?'첨부 해제':'첨부',x.id,ids.includes(x.id)?'attached':'')}
 ${select?'':ib('delete-material','trash-2','자료 삭제',x.id)}</div>`).join('')||
 '<div class="empty">'+icon('folders',30)+'<h3>표시할 자료가 없습니다</h3><p>메모를 추가하거나 도구 결과를 저장하세요.</p></div>';
}
const fileButton=()=>`<label class="secondary file-btn">${icon('upload',16)}텍스트·엑셀<input type="file" id="file" accept=".xlsx,.txt,.md,.markdown,.csv,.tsv,.json,.py,.js,.ts,.html,.css,.log,.xml,.yaml,.yml" hidden></label>`;
function library(){
 return `<div class="shelf-head"><div class="find">${icon('search',17)}<input id="find" placeholder="제목과 내용 검색" value="${esc(filter)}"></div>${fileButton()}${btn('note',icon('plus')+'메모 추가','primary')}</div>
 <div id="list" class="box">${libraryRows(fetched||S.materials)}</div>
 ${ids.length?btn('chat-with',icon('paperclip',15)+ids.length+'개 첨부하고 대화하기','primary sticky'):''}`;
}
function stats(){
 return '<div id="performance"></div>';
}
function pathInput(key,val='',placeholder='',file=false){
 return `<div class="path"><input id="${key}" value="${esc(val)}" placeholder="${esc(placeholder||'로컬 절대 경로')}">${S.windows?ib(file?'file-path':'folder-path','folder-open','찾아보기',key,'bordered'):''}</div>`;
}
function settings(){
 return `<div class="box form">${titleRow('모델 설치 경로',btn('reset-paths','기본 경로 불러오기','link'))}
 <p class="helper">기존 모델이 설치된 폴더를 선택하세요. 신뢰하는 설치본의 실행 파일과 스크립트만 사용하세요.</p>
 ${modelIds.map(k=>field(models[k].title+` <a target="_blank" rel="noreferrer" href="https://github.com/Ulsancl/${models[k].repo}">설치 안내 ↗</a>`,pathInput('cfg-'+k,S.config[k]),S.models[k].detail)).join('')}
 ${titleRow('생성 설정')}${field('최대 출력 토큰','<input id="max-tokens" type="number" min="0" max="131072" value="'+S.config.max_tokens+'">','0은 엔진의 남은 문맥까지 허용합니다. 128~131072로 제한할 수도 있습니다. 추론과 본문을 합한 수치입니다.')}
 <label class="check"><input id="native" type="checkbox" ${S.config.native?'checked':''}>Glimmer 기본 샘플링 사용 (온도 1, top_p 0.95, top_k 64)</label>
 <p class="helper">해제하면 Glimmer는 온도 0을 사용합니다. Qwen4와 미스트랄은 기존 모델별 설정을 유지합니다.</p>
 <div class="foot-row">${btn('save-settings','변경 사항 저장','primary')}</div></div>
 <div class="box form"><h2>로컬 데이터</h2><p class="helper">대화와 첨부 자료는 이 PC에 저장됩니다. 자료를 삭제해도 이미 생성된 답변은 남습니다.</p><code>${esc(S.directory)}</code></div>
 ${preferenceCards()}
 <div class="box form"><h2>Model Desk ${deskVersion()} · 실행 환경 진단</h2><p class="helper">모델별 설치 상태와 도구 실행 환경을 JSON으로 저장합니다. 대화와 자료 본문은 포함되지 않습니다.</p><p class="helper">저장 폴더 · ${esc(S.directory)}<br>대화, 자료와 평가 재개 기록은 평문입니다. 대화 삭제 시 별도 평가 파일과 외부 색인은 남습니다.</p>${btn('capabilities','실행 상태와 용량','secondary')} ${btn('diag',icon('download',16)+'진단 결과 저장','secondary')}</div>`;
}
function draw(){
 hideSuggestions();chrome();
 const content={home,chat:conversations,library,stats,settings,tools:()=>`<div class="tools-intro">${titleRow('공통 도구 <em>v'+deskVersion()+'</em>',btn('integrations',icon('settings',15)+'연동 설정','link'))}<p>도구 결과를 자료함에 저장하거나 다음 질문에 첨부할 수 있습니다.</p></div>`+toolGrid(true)};
 $('#content').innerHTML='<div id="job"></div>'+content[page]();
 if(page==='stats')performanceView.mount($('#performance'),S);
 paintJob();paintStream();
 const sc=$('.messages');if(sc)sc.scrollTop=sc.scrollHeight;
}
function go(to){
 page=to;document.body.classList.remove('show-menu');
 closeModal();draw();window.scrollTo(0,0);
}
function paintJob(){
 if(!$('#job'))return;
 if(busy?.op==='chat'&&$('#job .cancel')){
  $('#job .cancel').disabled=!!busy.cancelling;
  $('#job .job').childNodes[1].nodeValue=' 응답 생성 진행 중 · '+Math.max(0,Math.round((Date.now()-busy.started)/1000))+'초';
  return;
 }
 const name=busy?.op==='tool'?tools[busy.action][0]:({start:'모델 시작',stop:'모델 종료',chat:'응답 생성',test:'프로젝트 검사',evaluate:'질문 세트 평가',compare:'모델 비교',temporary:'임시 질문',verify_reference:'원문 대조',probe:'모델 기능 검사'})[busy?.op];
 $('#job').innerHTML=busy?`<div class="job">${icon('loader-circle')} ${name} 진행 중 · ${Math.max(0,Math.round((Date.now()-busy.started)/1000))}초${stoppable(busy)?btn('cancel',icon('square',13)+(busy.cancelling?'중지 중':'생성 중지'),'cancel'):''}</div>`:
 (result?`<div class="job">${icon('check')} ${esc(result.title)} 완료 ${btn('result','결과 보기','link')}${ib('discard','x','닫기')}</div>`:'');
 document.querySelectorAll('[data-action=send],[data-action=start],[data-action=stop]').forEach(b=>b.disabled=!!busy);
}
function chooseSource(){
 modal('공유 자료 첨부',`<div class="shelf-head">${fileButton()}${btn('note',icon('plus',16)+'메모','secondary')}${btn('tool','문서 변환','secondary','kordoc')}</div>
 <p class="helper">해제하면 새 질문의 첨부에서 빠집니다. 같은 대화에서는 이전에 첨부한 원문을 계속 참고합니다. 제외하려면 새 대화를 시작하세요.</p>
 <div id="choose-list">${libraryRows(S.materials,true)}</div>`,btn('close','완료','primary'));
}
function addNote(title='',body=''){
 modal('공유 메모 추가',field('제목','<input placeholder="자료 제목" id="note-title" maxlength="180" value="'+esc(title)+'">')+field('내용','<textarea id="note-body" rows="9">'+esc(body)+'</textarea>'),foot('저장 및 첨부','save-note'));
}
function modelInfo(k){
 const x=models[k],s=S.models[k];
 modal(x.title,`<p>${x.spec} · ${x.engine} · ${x.helper}</p>
 <div class="helper">${esc(s.detail)}</div>${field('설치 폴더',pathInput('model-path',S.config[k]),x.dir+' 폴더를 선택하세요.')}
 <p class="helper">${k==='qwen'?'기본값은 원본입니다. 입력창 아래 LoRA에서 등록한 파일과 요청 설정을 확인할 수 있습니다.':k==='glimmer'?'기본 Q4_U와 Gufo2를 사용합니다. 기존 Glimmer 창은 먼저 종료하세요.':'Turbo Long 프로필을 사용합니다. 이미 켜진 로컬 작업실도 연결할 수 있습니다.'}</p>
 <a href="https://github.com/Ulsancl/${x.repo}" rel="noreferrer" target="_blank">GitHub 설치 안내 ↗</a>`,foot('경로 저장','save-path',k));
}
function toolDialog(k,prefill=''){
 const [title,sub,,,desc,hint]=tools[k], availability=S.tools[k.startsWith('qmd')?'qmd':k];
 let form=`<p class="intro">${sub} · ${desc}</p>`;
 if(k==='searxng')form+=searchView('panel');
 if(['crawl4ai','playwright'].includes(k))form+=field('공개 웹 주소','<input id="tool-url" type="url" placeholder="https://…" autocomplete="off">');
 if(k==='piper')form+=field('읽을 글 · 최대 1,500자','<textarea id="speech" rows="7" maxlength="1500">'+esc(prefill.slice(0,1500))+'</textarea>',prefill.length>1500?'답변에서 앞 1,500자만 가져왔습니다. 필요한 부분을 골라 주세요.':'');
 if(['whisper','docling'].includes(k))form+=field(k==='whisper'?'음성 파일':'문서 파일',pathInput('tool-path','','로컬 절대 경로',true));
 if(['qmd_index','kordoc','repomix','serena'].includes(k)){
  form+=field(k==='kordoc'?'문서 파일':k==='qmd_index'?'Markdown 폴더':'프로젝트 폴더',pathInput('tool-path',['repomix','serena'].includes(k)?project:'','로컬 절대 경로',k==='kordoc'));
 }
 if(k==='kordoc')form+='<label class="check"><input id="ocr" type="checkbox">스캔 문서 OCR 강제 적용</label>';
 if(k==='qmd_search'||k==='qmd_index'){
  form+='<p class="helper" id="index-scope">검색 범위 · '+esc(project||'공통')+'</p>';
  if(k==='qmd_search')form+=btn('tool',icon('folder-plus',16)+'폴더 색인 만들기 / 갱신','secondary','qmd_index');
 }
 if(k==='bge')form+=field('검색 범위',`<div class="bge-list">${S.materials.map(m=>`<label class="check"><input type="checkbox" value="${m.id}" class="matcheck" ${ids.includes(m.id)?'checked':''}>${esc(m.title)}</label>`).join('')||'공유 자료함에 먼저 자료를 추가하세요.'}</div>`,'최대 20개. 긴 자료는 일부 구간을 추려서 검색합니다.');
 if(['qmd_search','serena','bge','searxng','mem0'].includes(k))form+=field(k==='serena'?'심볼 이름':'검색어','<input id="query" maxlength="500" placeholder="'+(k==='serena'?'OrderService':'계약 기간 연장 조건')+'">');
 if(['bench','evaluate'].includes(k)){
  form+=field('평가 대상',modelChoices('eval-model'),'실행 중인 모델을 선택하세요.');
  if(k==='bench')form+=field('Qwen4 전용 top_p','<select id="top-p"><option>0.90</option><option>0.95</option></select>');
  else form+=field('평가 경로','<select id="pathway"><option value="model">모델 단독</option><option value="docs">문서 계산과 발췌 포함</option><option value="agent">에이전트 문서 분석 · 편집 제외</option></select>')+toggle('resume-eval','중단 시 이 PC에 문항별 결과를 저장하고 같은 평가 이어 하기',false)+`<div class="shelf-head"><label class="secondary file-btn">${icon('upload',16)}문항 불러오기<input type="file" id="case-file" accept=".json,.jsonl" hidden></label><a href="https://github.com/comsa33/khat" target="_blank" rel="noreferrer">KHAT 자료 ↗</a></div>`+
  field('공통 근거 문서', '<select id="context"><option value="">각 문항의 context 사용</option>'+S.materials.map(m=>'<option value="'+m.id+'">'+esc(m.title)+'</option>').join('')+'</select>', 'KHAT 원문은 직접 복원해 자료함에 넣어 주세요. 같은 bundle_id의 문항끼리 평가하세요.')+
  field('평가 데이터 · 최대 20문항','<textarea id="cases" rows="7" spellcheck="false">'+esc('[{"context":"주차권은 2층에서 받습니다.","question":"주차권 수령 장소는?","answer":"2층"}]')+'</textarea>','문항의 context에 근거 본문을 넣으세요. 정답은 모델에 보내지 않습니다.');
 }
 form+=`<p class="helper">${hint}</p>`;
 if(['mem0','searxng','whisper','piper'].includes(k))form+=btn('integrations','연동 설정 열기 '+icon('arrow-up-right',14),'link');
 if(k!=='searxng'&&availability&&!availability.ready)form+='<div class="warning">'+esc(availability.detail)+'</div>';
 if(k==='evaluate')form+=field('대기열 우선순위 · 높을수록 먼저 실행','<input id="eval-priority" type="number" min="0" max="9" value="5">','대기열에 추가하면 문항별 결과가 이 PC에 저장됩니다. 목록은 앱을 종료하면 비워집니다.');
 const queue=k==='evaluate'?btn('queue-list','대기열 보기','link')+btn('queue-add','대기열에 추가','secondary',k):'';
 modal(title,form,queue+foot(k==='searxng'?'검색':'실행','run-tool',k));
 if(k==='qmd_search'||k==='qmd_index'){
  const info=$('#index-scope'), folder=k==='qmd_index'?$('#tool-path'):null;
  info.dataset.project=project;
  api('qmd_status',{project}).then(data=>{
   if(!info.isConnected||info.dataset.project!==project)return;
   info.textContent+=data.stale?' · 재색인 필요 · '+data.reason:(data.folder?' · 색인 폴더 '+data.folder:' · 연결한 색인 없음');
   if(data.stale)info.className='warning';
   if(folder&&!folder.value&&data.folder)folder.value=data.folder;
  }).catch(()=>{if(info.isConnected)info.textContent+=' · 색인 경로 확인 필요';});
 }
}
function showResult(){
 if(!result)return;
 let summary='';
 if(result.kind==='evaluate'){
    const rows=JSON.parse(result.body), graded=rows.filter(r=>r.match!=null);
    summary='<p class="intro">정답 일치 '+graded.filter(r=>r.match).length+' / '+graded.length+' · 전체 '+rows.length+'문항 · '+fmt(rows.reduce((t,r)=>t+r.seconds,0))+'초</p>';
 }
 if(result.kind==='piper'&&/^data:audio\/(?:x-)?wav;base64,[\w+/=]+$/i.test(result.audio||'')){
  modal(result.title,'<audio controls preload="metadata"></audio><p class="helper">'+esc(result.body)+'</p>',
   btn('close','닫기','secondary')+btn('save-audio',icon('download',16)+'WAV 저장','primary'));
  $('#modal audio').src=result.audio;
  return;
 }
 if(result.kind==='whisper'&&result.segments?.length)summary+=btn('transcript',icon('play',15)+'구간별 듣기와 교정','secondary')+
  '<p class="helper">'+(result.edited?'교정된 본문입니다. ':'')+'자료함에는 시간과 원문·교정본을 보관합니다. 녹음 파일은 저장하지 않습니다.</p>';
 modal(result.title,summary+`<pre class="read">${esc(result.body)}</pre>`,ib('copy-result','copy','결과 복사')+ib('download-result','download','결과 다운로드')+btn('keep','자료함에 저장','secondary')+btn('use','저장 후 첨부','primary'),true);
}
const saveAs=(filename,txt)=>{
 const url=URL.createObjectURL(new Blob([txt],{type:'text/plain;charset=utf-8'}));
 const a=document.createElement('a');a.href=url;a.download=filename;a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);
};
async function sync(){
 S=await api('state');
 if(filter)fetched=(await api('find',{query:filter})).items;
}
async function storeNote(title,body,kind='note',attach=true,media=null){
 const info={title,body,kind};
 if(kind==='whisper'&&media?.segments?.length&&media.recording_sha256){
  info.recording={segments:media.segments,corrections:media.corrections||media.segments.map(x=>x.text.trim()),recording_sha256:media.recording_sha256};
  delete info.body;
 }
 const {id}=await api('save',info);await sync();
 if(attach&&ids.length<20){ids.push(id);tableChoice=null;}
 closeModal();draw();toast(ids.includes(id)?'공유 자료함에 저장하고 대화에 첨부했습니다.':'공유 자료함에 저장했습니다.');
}
function setAttachment(id,select){
 if(ids.includes(id))ids=ids.filter(v=>v!==id);
 else if(ids.length<20)ids.push(id);
 else throw Error('첨부는 최대 20개입니다.');
 tableChoice=null;
 if(page==='library')draw();
 if($('#chips'))$('#chips').innerHTML=chipList();
 if($('.quick-controls'))$('.quick-controls').outerHTML=quickControls();
 if(select&&$('#choose-list'))$('#choose-list').innerHTML=libraryRows(S.materials,true);
}
async function openThread(t,turnId){
 const data=await api('history',{thread:t});resetExtras();useHistory(data);thread=t;
 if(turns.length){
  const last=turns.at(-1);model=last.model;
  project=last.details?.project||'';mode=last.details?.mode||'chat';
  chooseEffort();effort=last.details?.effort||effort;
  lastTest=null;
 }
 ids=[...new Set((turns.at(-1)?.sources||[]).map(s=>s.id).filter(pk=>S.materials.some(m=>m.id===pk)))];
 draft='';go('chat');
 if(turnId){
  const target=$('.ask[data-turn="'+Number(turnId)+'"]');
  if(!target)return toast('해당 요청을 찾지 못해 최근 대화를 열었습니다.');
  target.focus({preventScroll:true});
  target.scrollIntoView({block:'start'});
 }
}
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function run(op,req,existing){
 if(busy)throw Error('진행 중인 작업이 있습니다.');
 const selectedAtStart=model,dialog=$('#modal .dialog-head');
 const voiceVersion=window.deskWorkbench?.beginVoice(op,req.read_aloud);
 busy={op,...req,started:Date.now()};paintJob();
 let id;
 try{
  const accepted=existing?{id:existing}:await api(op,req);
  id=accepted.id;
  if(!existing&&op==='chat'&&accepted.voice_key)window.deskWorkbench?.accept(accepted,voiceVersion);
  if(op!=='temporary')sessionStorage.task=id;
  if(dialog&&dialog===$('#modal .dialog-head'))closeModal();
  busy.id=id;
  if(op==='chat'){
   if(req.options?.web_query&&query.trim()===req.options.web_query)query='';
   thread=req.thread||0;
   if(existing){
    model=req.model;mode=req.mode||'chat';project=req.project||'';ids=req.ids||[];
    chooseEffort();effort=req.effort||effort;
    useHistory(thread?await api('history',{thread}):{turns:[]});
   }
   if(!thread)useHistory({turns:[]});
   pending=req.question||'응답 대기 중';liveText='';
   if(draft===req.question)draft='';
   go('chat');
  }
  if(page==='home')draw();
  let job,cursor=0;
  do{
    await sleep(op==='chat'?120:350);
    job=await api('job',{id,cursor});
    if(job.id!==id)throw Error('다른 창의 작업이 시작되었습니다. 기록을 확인하세요.');
    cursor=job.cursor;
    if(op==='chat')liveText+=job.delta||'';
    busy=job;paintJob();paintStream();
  }while(job.active);
  pending='';if(op!=='temporary')await sync();
  if(job.result.cancelled){
   if(op==='chat'&&!draft)draft=req.question||'';
   if(op==='chat')window.deskWorkbench?.stopVoice();
   toast(op==='evaluate'?'평가를 중지했습니다. 저장한 문항은 같은 평가에서 이어갈 수 있습니다.':op==='compare'?'비교를 중지했습니다.':'응답을 중지했습니다. 미완성 답변은 저장하지 않았습니다.');return;
  }
  if(job.result.error)throw Error(job.result.error);
  if(op==='chat'){
    thread=job.result.thread;useHistory(await api('history',{thread}));clearSent();
    if(page!=='chat')toast('답변이 도착했습니다.');
  }else if(op==='test'){
    lastTest={...job.result,kind:req.kind,project:req.project};
    showTest();
  }else if(op==='temporary'){
    modal('임시 답변','<pre class="read" id="temporary-response">'+esc(job.result.text)+'</pre>',btn('close','닫기','primary'),true);
    const response=$('#temporary-response');
    $('#modal').addEventListener('close',()=>response.remove(),{once:true});
  }else if(op==='probe'){
    await assistAction('capabilities');
  }else if(op==='verify_reference'){
    window.deskWorkbench.reportSource(job.result);
  }else if(op==='compare'){
    result={kind:'compare',title:'모델별 독립 답변과 검토',body:jobReport(job.result)};
    showResult();
  }else if(op==='tool'||op==='evaluate'){
    const kind=op==='evaluate'?'evaluate':req.action;
    const evaluator=['bench','evaluate'].includes(kind)?' · '+models[req.model].title:'';
    result={kind,title:tools[kind][0]+evaluator+' · '+date(Date.now()),body:job.result.text||'',audio:job.result.audio,segments:job.result.segments,recording_sha256:job.result.recording_sha256};
    showResult();
  }else{
    if(op==='start'&&model===selectedAtStart&&model!==req.model){model=req.model;chooseEffort();}
    toast(models[req.model].title+(op==='stop'?' 종료 완료':' 연결 완료'));
  }
 }catch(e){
   if(op==='chat'&&pending&&!draft)draft=pending;
   else if(op==='chat'&&req.question&&!draft)draft=req.question;
   pending='';throw e;
 }finally{
  busy=null;liveText='';delete sessionStorage.task;
  if(page!=='settings')draw();else paintJob();
 }
}
async function start(k){
 const active=modelIds.find(v=>v!==k&&(S.models[v].owned||S.models[v].online||S.models[v].loading||S.models[v].external));
 if(active&&!S.models[active].owned)throw Error(models[active].title+' 외부 실행기를 먼저 종료해 주세요.');
 if(active&&!confirm(models[active].title+'을 종료하고 '+models[k].title+'을 시작할까요? 메모리 캐시가 해제됩니다.'))return false;
 await run('start',{model:k,switch:!!active});return true;
}
function chatRequest(){
 return {model,mode,project,options:chatOptions(),thread:page==='home'&&!editing?0:thread,
  ids:[...ids],effort,question:draft,...requestExtras(),...(window.deskWorkbench?.armed()?{read_aloud:true}:{})};
}
function sendState({image,...request}){
 // 이미지 객체는 교체만 하므로 큰 원문을 두 번 직렬화하지 않고 별도로 비교한다.
 return JSON.stringify({request,page,thread,web,query,config:S.config,prefs:S.prefs});
}
function watchInput(request=chatRequest()){
 const original=sendState(request),photo=picture,branch=editing;
 return ()=>picture===photo&&editing===branch&&!$('#modal').open&&sendState(chatRequest())===original;
}
async function send(){
 if(busy)return;
 if(!draft.trim())return $('#question').focus();
 checkExtras();
 const request=chatRequest();
 if(!S.models[model].online){
  if(!S.models[model].installed||S.models[model].external||S.models[model].loading||S.models[model].error)return modelInfo(model);
  const unchanged=watchInput(request);
  if(!(await start(model)))return;
  if(!unchanged()){
   toast('모델을 불러오는 동안 입력이 바뀌었습니다. 내용을 확인하고 다시 보내세요.');return;
  }
  checkExtras();
 }
 const {options}=request;
 if(options.web_query&&!confirm(providerLabel(options.provider)+'에 다음 검색어만 전송할까요?\n'+options.web_query))return;
 if(options.serena&&!confirm('Serena MCP를 실행할까요? 신뢰하는 프로젝트에서만 사용하세요. 처음에는 언어 서버와 도구 패키지를 내려받을 수 있습니다.'))return;
 await run('chat',request);
}
async function handle(a,k){
 if(window.deskWorkbench&&await window.deskWorkbench.action(a,k))return;
 if(busy?.op==='chat'&&['new','thread','chat-with','talk','use-item','delete-thread'].includes(a))throw Error('응답이 완료된 후 대화를 변경할 수 있습니다.');
 switch(a){
 case 'toggle-menu':document.body.classList.toggle('show-menu');break;
 case 'nav':go(k);break;
 case 'performance':performanceView.showRecent(k);go('stats');break;
 case 'new':resetExtras();thread=0;turns=[];draft='';ids=[];go('chat');$('#question').focus();break;
 case 'threads':modal('대화 목록',S.threads.map(t=>btn('thread',icon('message-square')+'<span>'+esc(t.title)+'</span>','recent',t.id)).join('')||'아직 대화가 없습니다.');break;
 case 'thread':await openThread(Number(k));break;
 case 'delete-thread':
 case 'delete-material':{
   const isThread=a==='delete-thread';
   if(!confirm((isThread?'대화와 해당 성능 기록을':'선택한 공유 자료를')+' 삭제할까요?'))return;
   await api('delete',{table:isThread?'threads':'materials',id:Number(k)});await sync();
   if(isThread){resetExtras();turns=[];thread=0;ids=[];}else ids=ids.filter(id=>id!==Number(k));
   draw();break;
 }
 case 'chat-with':go('chat');break;
 case 'refresh':await sync();if(thread&&page==='chat')useHistory(await api('history',{thread}));draw();toast('로컬 상태를 확인했습니다.');break;
 case 'talk':resetExtras();model=k;chooseEffort();thread=0;turns=[];go('chat');$('#question').focus();break;
 case 'locate':case 'detail':modelInfo(k);break;
 case 'start':await start(k);break;
 case 'stop':if(confirm(models[k].title+' 모델을 종료할까요?'))await run('stop',{model:k});break;
 case 'attach':chooseSource();break;
 case 'detach':case 'attach-one':setAttachment(Number(k),$('#modal').open);break;
 case 'send':await send();break;
 case 'note':addNote();break;
 case 'save-note':await storeNote($('#note-title').value,$('#note-body').value);break;
 case 'read':{
  const item=await api('read',{id:k});
  modal(item.title,'<pre class="read">'+esc(item.body)+'</pre>',(item.recording?btn('saved-transcript','구간·원문 보기','secondary',k):'')+ib('download','download','다운로드',k)+btn('use-item','대화에 첨부','primary',k),true);break;
 }
 case 'use-item':if(!ids.includes(Number(k)))setAttachment(Number(k));go('chat');break;
 case 'copy-answer':await navigator.clipboard.writeText(turns[k].answer);toast('답변을 복사했습니다.');break;
 case 'save-answer':addNote(turns[k].question.slice(0,80),turns[k].answer);break;
 case 'download':saveAs('material-'+k+'.md',$('.read').textContent);break;
 case 'tool':if(busy)throw Error('지금 진행 중인 작업이 있습니다.');toolDialog(k);break;
 case 'queue-add':case 'run-tool':{
  if(k==='searxng'&&!$('#query').value.trim()){
   $('#query').focus();throw Error('검색할 내용을 입력하세요.');
  }
  if(a!=='queue-add'&&result&&!confirm('이전 도구의 미저장 결과를 교체할까요?'))return;
  const args={action:k,path:$('#tool-path')?.value.trim().replace(/^"|"$/g,''),ocr:!!$('#ocr')?.checked,query:$('#query')?.value.trim(),
   url:$('#tool-url')?.value.trim(),text:$('#speech')?.value,model:$('#eval-model')?.value,top_p:$('#top-p')?.value,effort};
  if(k==='whisper')args.playback_metadata=true;
  if(k==='qmd_index'||k==='qmd_search'){
   if($('#index-scope')?.dataset.project!==project)throw Error('프로젝트가 바뀌었습니다. 도구를 다시 열어 주세요.');
   args.project=project;
  }
  if(k==='bge'){
    args.ids=Array.from(document.querySelectorAll('.matcheck:checked'),e=>Number(e.value));
    if(!args.ids.length||args.ids.length>20)throw Error('자료를 1~20개 선택하세요.');
  }
  if(k==='evaluate'){
   if(!S.profiles[args.model].efforts.includes(args.effort))args.effort=S.profiles[args.model].default;
   args.pathway=$('#pathway').value;args.resume=$('#resume-eval').checked;
   const raw=$('#cases').value.trim();args.material=Number($('#context').value);
   try{args.cases=raw.startsWith('[')?JSON.parse(raw):raw.split(/\r?\n/).map(x=>JSON.parse(x));}
   catch(e){throw Error('문항 JSON 형식을 확인하세요.');}
   if(!args.cases.length||args.cases.length>20)throw Error('문항을 1~20개 지정하세요.');
  }
  if(a==='queue-add'){
   await api('queue',{action:'add',request:args,priority:Number($('#eval-priority').value)});
   await showQueue();break;
  }
  await run(k==='evaluate'?'evaluate':'tool',args);break;
 }
 case 'save-audio':{
  const link=document.createElement('a');
  link.href=$('#modal audio').src;link.download='ModelDesk-Piper.wav';link.click();break;
 }
 case 'download-result':saveAs(result.kind+'.md',result.body);break;
 case 'result':showResult();break;
 case 'discard':result=null;paintJob();break;
 case 'copy-result':await navigator.clipboard.writeText(result.body);toast('결과를 복사했습니다.');break;
 case 'use':case 'keep':if(a==='use'&&ids.length>=20)throw Error('첨부 한도 20개입니다. 자료함에 먼저 저장하세요.');await storeNote(result.title,result.body,result.kind,a==='use',result);result=null;if(a==='use')go('chat');else paintJob();break;
 case 'folder-path':case 'file-path':{
  const input=$('#'+k);const r=await api('browse',{file:a==='file-path'});if(r.path)input.value=r.path;break;
 }
 case 'reset-paths':modelIds.forEach(m=>$('#cfg-'+m).value=S.defaults[m]);break;
 case 'diag':{
  const v=await api('state'),capabilities=await api('capabilities');
  saveAs('model-desk-status.json',JSON.stringify({capabilities,checked:new Date().toISOString(),windows:v.windows,memory:v.memory,models:v.models,tools:v.tools,search:v.search&&{managed:v.search.managed,status:v.search.status}},null,2));break;
 }
 case 'save-path':case 'save-settings':{
  const config={...S.config};
  if(a==='save-path')config[k]=$('#model-path').value;
  else{modelIds.forEach(m=>config[m]=$('#cfg-'+m).value);config.max_tokens=Number($('#max-tokens').value);config.native=$('#native').checked;}
  await api('config',config);closeModal();await sync();draw();
  toast(a==='save-path'&&!S.models[k].installed?S.models[k].detail:'설정을 저장했습니다.');break;
 }
 case 'profile':{
  const p=S.profiles[model];
  modal('생성 설정 · '+models[model].title,`<div class="intro">온도 ${p.temperature} · top_p ${p.top_p} · top_k ${p.top_k} · min_p ${p.min_p}</div>`+
    field('최대 출력 토큰','<input id="profile-limit" type="number" min="0" max="131072" value="'+S.config.max_tokens+'">','0이면 엔진의 남은 문맥까지 생성합니다. 세 모델의 웹과 터미널에 공통 적용됩니다.')+
    toggle('profile-native','Glimmer 기본 샘플링 · 온도 1 사용',S.config.native)+
    '<p class="helper">터미널 기본값을 선택하면 이 모델의 추론 강도와 출력 제한을 복원합니다. Glimmer는 정확 모드로 돌아갑니다.</p>',
    btn('terminal-default','터미널 기본값','secondary')+btn('save-profile','저장','primary'));break;
 }
 case 'save-profile':case 'terminal-default':{
  const reset=a==='terminal-default';
  await api('config',{...S.config,max_tokens:reset?0:Number($('#profile-limit').value),native:reset&&model==='glimmer'?false:$('#profile-native').checked});
  await sync();if(reset)effort=S.profiles[model].default;
  closeModal();draw();toast('생성 설정을 저장했습니다.');break;
 }
 case 'close':closeModal();break;
 default:if(!await assistAction(a,k)&&!await workspaceAction(a,k))await studioAction(a,k);break;
 case 'quit':
  if(confirm('제어센터와 여기서 시작한 모델을 종료할까요?')){
    window.deskWorkbench?.stopVoice();await api('quit');clearInterval(timer);document.body.innerHTML='<div class="empty"><h2>제어센터를 종료했습니다.</h2><p>이 탭을 닫아도 됩니다.</p></div>';
  }
 }
}
$('#modal').addEventListener('close',()=>$('#modal audio')?.pause());
document.addEventListener('click',e=>{
 const target=e.target.closest('[data-action]');if(!target)return;
 handle(target.dataset.action,target.dataset.id).catch(warn);
});
document.addEventListener('keydown',e=>{
 if(e.target.id==='question'&&handleSuggestionKey(e))return;
 if(e.target.id==='question'&&e.key==='Enter'&&!e.isComposing&&e.keyCode!==229&&!e.shiftKey){
   e.preventDefault();send().catch(warn);
 }
});
document.addEventListener('input',async e=>{
 if(e.target.id==='question'){
  draft=e.target.value;
  if(tableChoice&&tableChoice.question!==draft){tableChoice=null;$('[data-action=clear-plan]')?.remove();}
  suggest().catch(warn);
 }
 if(e.target.id==='web-query')query=e.target.value;
 if(e.target.id==='find'){
  const q=filter=e.target.value;
  try{
   const res=await api('find',{query:q});
   if(filter===q&&$('#list')){fetched=q?res.items:null;$('#list').innerHTML=libraryRows(res.items);}
  }catch(err){warn(err);}
 }
});
document.addEventListener('change',async e=>{
 try{
  const v=e.target.value;
  if(e.target.id==='model')switchModel(v);
  if(e.target.id==='picture-file'){const f=Array.from(e.target.files);e.target.value='';if(f.length)await addPicture(f);}
  if(e.target.id==='web-provider'){provider=v;paintSearch();}
  if(e.target.id==='default-provider')e.target.nextElementSibling.textContent=providerHint(v);
  if(e.target.id==='managed-search'){
   $('#external-search').hidden=e.target.checked;
   $('#searxng').disabled=e.target.checked;
  }
  if(e.target.id==='qmd')qmd=e.target.checked;
  if(e.target.id==='serena')serena=e.target.checked;
  if(e.target.id==='effort')effort=v;
  if(e.target.id==='case-file'){
    const f=e.target.files[0];if(!f)return;
    if(f.size>8*1024**2)throw Error('8 MiB 이하의 문항 파일을 선택하세요.');
    $('#cases').value=(await f.text()).trim();
  }
  if(e.target.id==='file'){
    const f=e.target.files[0];if(!f)return;
    if(f.size>8*1024**2)throw Error('8 MiB 이하의 텍스트를 선택하세요.');
    if(/\.xlsx$/i.test(f.name)){await importSheets(f);return;}
    const bytes=await f.arrayBuffer();let data;
    try{data=new TextDecoder('utf-8',{fatal:true}).decode(bytes);}catch{data=new TextDecoder('euc-kr').decode(bytes);}
    if(data.includes('\0')||data.startsWith('%PDF'))throw Error('문서 변환 도구를 이용해 주세요.');
    await storeNote(f.name,data,'file');
  }
 }catch(err){warn(err);}
});
let checking=false,lastPulse=Date.now();
const timer=setInterval(async()=>{
 if(!S||checking)return;
 if(S.search?.status!=='starting'&&Date.now()-lastPulse<7800)return;
 lastPulse=Date.now();
 if(busy){paintJob();return;}
 checking=true;
 try{
  const status=await api('pulse');
  if(busy)return;
  // Compare against the displayed state before a new turn replaces S.
  const serviceChanged=JSON.stringify(S.search)!==JSON.stringify(status.search);
  if(status.latest!==(S.logs[0]?.id??null)&&!$('#modal').open){
   const previous=thread;
   const fresh=await api('state');
   if(busy)return;
   S=fresh;
   if(page==='chat'&&thread&&S.logs[0]?.thread===thread){
    const view=await api('history',{thread});
    if(!busy&&previous===thread&&page==='chat'){
     useHistory(view);
     const focus=document.activeElement?.id;
     const selection=focus==='question'?[$('#question').selectionStart,$('#question').selectionEnd]:null;
     draw();
     if(selection){$('#question').focus();$('#question').setSelectionRange(...selection);}
     toast('다른 창의 답변을 불러왔습니다.');
    }
   }else{
    chrome();
    if(page==='home')$('.models').innerHTML=cards();
    if(page==='stats')performanceView.mount($('#performance'),S);
   }
  }
  const changed=JSON.stringify(S.models)!==JSON.stringify(status.models);
  Object.assign(S,status);
  if(serviceChanged)paintSearch();
  if(changed&&page==='home')$('.models').innerHTML=cards();
  if($('#ram'))$('#ram').innerHTML=ram();
  if($('.connected')?.classList.contains('off'))chrome();
 }catch{const el=$('.connected');if(el){el.textContent='연결 끊김';el.classList.add('off');}}
 finally{checking=false;}
},2000);
(async()=>{
 await sync();model=modelIds.find(k=>S.models[k].online)||modelIds.find(k=>S.models[k].installed)||'qwen';
 chooseEffort();draw();
 const current=await api('job');
 if(current.id&&(current.active||current.id===sessionStorage.task))await run(current.op,current,current.id);
})().catch(warn);
