'use strict';
// The local app and the offline sample render the same snapshot. No requests here.
const deskPerformance = (()=>{
 const names={qwen:'Qwen4',mistral:'Mistral 5 Nano',glimmer:'Glimmer 1.5'};
 const keys=Object.keys(names);
 const measures={
  decode_rate:{label:'생성 속도',unit:'토큰/초',hint:'엔진이 보고한 초당 생성 토큰 수입니다.'},
  first_visible:{label:'첫 응답',unit:'초',hint:'요청부터 첫 본문이 보이기까지 걸린 시간입니다.'},
  seconds:{label:'전체 시간',unit:'초',hint:'도구 사용, 입력 처리와 추론을 포함한 응답 시간입니다.'},
  cache:{label:'캐시 재사용',unit:'%',hint:'각 요청의 입력 토큰 중 캐시를 재사용한 비율입니다.'}
 };
 const symbol=(key,size=16)=>`<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${shapes[key]}</svg>`;
 const valid=n=>Number.isFinite(n)&&n>=0;
 const format=(n,digits=1)=>valid(n)?n.toLocaleString('ko-KR',{maximumFractionDigits:digits}):'—';
 const date=ms=>new Date(ms).toLocaleString('ko-KR',{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
 const ratio=(n,total)=>valid(n)&&valid(total)&&total>0&&n<=total?100*n/total:null;
 const read=(r,key)=>key==='cache'?ratio(r.cached_tokens,r.prompt):r[key];
 const amount=(n,key)=>valid(n)?format(n,key==='first_visible'?2:1):'—';
 const withUnit=(n,key)=>valid(n)?amount(n,key)+(key==='decode_rate'?' ':'')+measures[key].unit:'—';

 // Keep the desktop CSV column order. A missing counter is blank and a real zero stays zero.
 function download(rows,sample){
  const csv=['시간,모델,입력 토큰,출력 토큰,초,생성 토큰/초,캐시 토큰,초안 토큰,채택 토큰,첫 응답 초'];
  for(const r of rows){
   const values=[r.prompt,r.completion,r.seconds,r.decode_rate,r.cached_tokens,r.draft_tokens,r.accepted_tokens,r.first_visible];
   csv.push([new Date(r.created).toISOString(),r.model,...values.map(n=>valid(n)?n:'')].join(','));
  }
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob(['\ufeff',csv.join('\r\n')],{type:'text/csv;charset=utf-8'}));
  a.download=sample?'model-desk-sample.csv':'model-desk.csv';
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),3000);
 }

 // The dashboard links to the same up-to-ten requests shown in a filtered view.
 function preview(logs,key){
  const recent=logs.filter(x=>x.model===key).slice(0,10).reverse();
  if(!recent.length)return '';
  const top=Math.max(1,...recent.map(x=>valid(x.seconds)?x.seconds:0));
  const bars=recent.map((x,i)=>{
   if(!valid(x.seconds))return '';
   const h=Math.max(1,18*x.seconds/top);
   return `<rect x="${i*6}" y="${19-h}" height="${h}" width="4" rx="1.5"/>`;
  }).join('');
  return `<button class="perf-preview" type="button" data-action="performance" data-id="${key}"
   aria-label="${names[key]} 최근 ${recent.length}건의 응답 시간 보기">
   <svg viewBox="0 0 60 20" width="60" height="20" aria-hidden="true">${bars}</svg>
   최근 응답 <b>${withUnit(recent.at(-1).seconds,'seconds')}</b>${symbol('chevron-right',14)}</button>`;
 }

 function scale(values,key){
  if(key==='cache')return 100;
  const max=Math.max(0,...values);
  if(!max)return 1;
  const unit=10**Math.floor(Math.log10(max/4));
  return Math.ceil(max/4/unit)*unit*4;
 }

 function create({openAnswer}={}){
  const sample=!openAnswer;
  let model='',metric='decode_rate',limit=100,selected=null;
  let root,snapshot,rows;

  function summary(){
   const models=keys.map(key=>{
    const stat=snapshot.stats.find(s=>s.model===key)||{};
    return `<button type="button" class="perf-card ${key}" aria-pressed="${model===key}" data-perf-model="${key}">
     <img src="${sample?'static/':''}${key}.svg" alt="" draggable="false">
     <span class="perf-name"><i></i>${names[key]}</span>
     <span class="perf-rate">${format(stat.rate)} <small>토큰/초</small></span>
     <span class="perf-count">${format(stat.n||0)}건 · ${valid(stat.seconds)?'평균 '+format(stat.seconds)+'초':'기록 없음'}</span>
    </button>`;
   }).join('');
   return `<div class="perf-heading"><h2>모델별 처리량 <small>전체 기록</small></h2>
     <button type="button" class="perf-all" aria-pressed="${!model}" data-perf-model="">${symbol('layers-3')}모든 모델</button></div>
    <div class="perf-models" role="group" aria-label="최근 요청을 모델별로 필터링">${models}</div>
    <p class="perf-note">전체 출력 토큰을 입력 처리와 추론을 포함한 응답 시간으로 나눈 값입니다. 모델을 선택하면 아래 기록을 좁혀 볼 수 있습니다.</p>`;
  }

  function graph(){
   const {label,unit,hint}=measures[metric];
   const values=rows.map(r=>read(r,metric)).filter(valid);
   const count=values.length;
   const avg=count?values.reduce((a,b)=>a+b,0)/count:null;
   const ceiling=scale(values,metric);
   const ticks=[4,3,2,1,0].map(i=>`<span>${format(ceiling*i/4,4)}</span>`).join('');
   const bars=rows.map((r,i)=>{
    const n=read(r,metric);
    const height=valid(n)?Math.max(1,160*n/ceiling):0;
    const content=height?`<rect width="16" y="${160-height}" height="${height}" rx="2"/>`:'<path d="M1 155h14" stroke="currentColor" stroke-width="2" stroke-dasharray="4 3"/>';
    return `<span class="perf-bar ${r.model}" data-bar="${i}" title="${date(r.created)} · ${names[r.model]} · ${withUnit(n,metric)}">
      <svg viewBox="0 0 16 160" preserveAspectRatio="none">${content}</svg></span>`;
   }).join('');
   const tabs=Object.entries(measures).map(([key,v])=>
    `<button type="button" data-perf-metric="${key}" aria-pressed="${metric===key}">${v.label}</button>`).join('');
   const legend=keys.filter(k=>rows.some(r=>r.model===k)).map(k=>
    `<span class="perf-name ${k}"><i></i>${names[k]}</span>`).join('');
   return `<div class="perf-plot">
     <div class="perf-tabs" role="group" aria-label="그래프 지표">${tabs}</div>
     <div class="perf-insight"><span>평균 <b>${amount(avg,metric)}</b> ${unit}</span><span>측정 ${count} / ${rows.length}건</span></div>
     <div class="perf-graph">
      <div class="perf-axis" aria-hidden="true">${ticks}</div>
      <div class="perf-slider" role="slider" tabindex="0" aria-label="${label} · 요청 선택" aria-describedby="perf-help"
       aria-valuemin="1" aria-valuemax="${rows.length}">${bars}</div>
      <div class="perf-dates"><span>${date(rows[0].created)}</span>${rows.length>1?'<span>'+date(rows.at(-1).created)+'</span>':''}</div>
     </div>
     <div class="perf-legend">${legend}</div>
     <p class="perf-note" id="perf-help">${hint} 막대나 좌우 방향키로 요청을 선택하세요.${count<rows.length?' 미측정 값(—)은 평균에서 제외합니다.':''}</p>
    </div>`;
  }

  function details(row){
   const fields=Object.keys(measures).map(k=>`<div><dt>${measures[k].label}</dt><dd>${withUnit(read(row,k),k)}</dd></div>`);
   fields.push(`<div><dt>입력 토큰</dt><dd>${format(row.prompt)}</dd></div>`,`<div><dt>출력 토큰</dt><dd>${format(row.completion)}</dd></div>`);
   return `<div class="perf-inspector ${row.model}"><strong class="perf-name"><i></i>${names[row.model]}</strong>
    <small>${date(row.created)}</small><dl>${fields.join('')}</dl></div>`;
  }

  // Repaint only the linked selection. Keep the slider and controls mounted for keyboard use.
  function select(i){
   const row=rows[i];
   if(!row)return;
   selected=row.id;
   const slider=root.querySelector('.perf-slider');
   slider.setAttribute('aria-valuenow',i+1);
   slider.setAttribute('aria-valuetext',`${i+1}번째 요청 · ${names[row.model]} · ${date(row.created)} · ${withUnit(read(row,metric),metric)}`);
   root.querySelectorAll('[aria-current]').forEach(el=>el.removeAttribute('aria-current'));
   root.querySelector(`[data-bar="${i}"]`).setAttribute('aria-current','true');
   const record=root.querySelector(`[data-row="${i}"]`);
   record.setAttribute('aria-current','true');
   const table=root.querySelector('.perf-table');
   const top=record.getBoundingClientRect().top-table.getBoundingClientRect().top;
   const header=table.querySelector('thead').offsetHeight;
   if(top<header)table.scrollTop+=top-header;
   else if(top+record.offsetHeight>table.clientHeight)table.scrollTop+=top+record.offsetHeight-table.clientHeight;
   root.querySelector('.perf-position').textContent=`${i+1} / ${rows.length}`;
   root.querySelector('[data-perf-action="prev"]').disabled=!i;
   root.querySelector('[data-perf-action="next"]').disabled=i===rows.length-1;
   root.querySelector('.perf-details').innerHTML=details(row);
  }

  function table(){
   const headers=['모델','일시','입력 토큰','출력 토큰','첫 응답','전체 시간','생성 속도','캐시 재사용','캐시 토큰','초안 채택률'];
   const action=openAnswer?'해당 답변 열기':'그래프에서 보기';
   const list=rows.map((r,i)=>{
    const when=date(r.created);
    const values=[format(r.prompt),format(r.completion),withUnit(r.first_visible,'first_visible'),
     withUnit(r.seconds,'seconds'),format(r.decode_rate),withUnit(read(r,'cache'),'cache'),
     format(r.cached_tokens),withUnit(ratio(r.accepted_tokens,r.draft_tokens),'cache')];
    const cells=values.map((v,j)=>`<td><span aria-hidden="true">${headers[j+2]}</span>${v}</td>`).join('');
    return `<tr data-row="${i}" class="${r.model}">
     <td><button type="button" data-perf-row="${i}" class="perf-name" title="${action}" aria-label="${names[r.model]} · ${when} · ${action}">
      <i></i>${names[r.model]} ${symbol('arrow-up-right',13)}</button></td>
     <td>${when}</td>${cells}</tr>`;
   }).reverse().join('');
   return `<div class="box scroll perf-table" role="region" aria-label="요청 기록 표" tabindex="0"><table aria-label="최근 요청부터 시간 역순">
    <thead><tr>${headers.map(h=>'<th scope="col">'+h+'</th>').join('')}</tr></thead>
    <tbody>${list}</tbody></table></div>`;
  }

  function paint(){
   const focus=root.contains(document.activeElement)?document.activeElement:null;
   const keep=['data-perf-model','data-perf-metric','data-perf-action'].find(k=>focus?.hasAttribute(k));
   // The server sends at most 100 newest-first, non-copied turns, across ALL models.
   rows=snapshot.logs.slice(0,100).filter(x=>keys.includes(x.model)&&(!model||x.model===model)).slice(0,limit).reverse();
   const options=[10,30,100].map(n=>`<option value="${n}" ${limit===n?'selected':''}>최근 ${n}건</option>`).join('');
   root.innerHTML=summary()+`<div class="perf-heading"><h2>응답 추이 <small>${names[model]||'모든 모델'} · ${rows.length}건</small></h2>
    <select id="perf-limit" aria-label="표시할 최대 요청 수">${options}</select></div>`+
    (rows.length?`<div class="box perf-explorer">${graph()}
     <div class="perf-detail-panel"><div class="perf-step"><b>요청 상세</b>
       <button type="button" data-perf-action="prev" aria-label="이전 요청">${symbol('chevron-left')}</button>
       <span class="perf-position"></span>
       <button type="button" data-perf-action="next" aria-label="다음 요청">${symbol('chevron-right')}</button></div>
      <div class="perf-details" aria-live="polite" aria-atomic="true"></div>
      ${openAnswer?`<button type="button" class="perf-open" data-perf-action="open">해당 답변 열기 ${symbol('arrow-up-right')}</button>`:''}
     </div></div>
     <div class="perf-heading perf-records"><h2>최근 요청 <small>${rows.length}건</small></h2>
      <button type="button" data-perf-action="export">${symbol('download')}${sample?'예시 ':''}CSV 저장</button></div>
     ${table()}`:
     `<div class="box empty">${symbol('chart-column',32)}<h3>표시할 요청이 없습니다</h3>
      <p>${model?'최근 100건에 이 모델의 기록이 없습니다. 모든 모델을 선택해 보세요.':'첫 대화가 끝나면 응답 추이와 요청 기록이 표시됩니다.'}</p></div>`);
   if(rows.length){
    const current=rows.findIndex(r=>r.id===selected);
    select(current>=0?current:rows.length-1);
   }
   if(keep)root.querySelector(`[${keep}="${focus.getAttribute(keep)}"]`)?.focus({preventScroll:true});
   else if(focus?.id==='perf-limit')root.querySelector('#perf-limit').focus({preventScroll:true});
  }

  function current(){return rows.findIndex(r=>r.id===selected);}
  function click(e){
   const item=e.target.closest('button,[data-bar]');
   if(!item)return;
   const d=item.dataset;
   if(d.perfModel!==undefined){
    model=model===d.perfModel?'':d.perfModel;selected=null;paint();
   }else if(d.perfMetric){
    metric=d.perfMetric;paint();
   }else if(d.bar!==undefined){
    select(Number(d.bar));
   }else if(d.perfRow!==undefined){
    const i=Number(d.perfRow);
    if(openAnswer)openAnswer(rows[i]);
    else{
     select(i);
     root.querySelector('.perf-slider').focus();
     root.querySelector('.perf-explorer').scrollIntoView({block:'center'});
    }
   }else if(d.perfAction==='next')select(current()+1);
   else if(d.perfAction==='prev')select(current()-1);
   else if(d.perfAction==='open')openAnswer(rows[current()]);
   else if(d.perfAction==='export')download([...rows].reverse(),sample);
  }

  function keyboard(e){
   if(!e.target.matches('.perf-slider'))return;
   const i=current();
   const next={ArrowLeft:i-1,ArrowDown:i-1,ArrowRight:i+1,ArrowUp:i+1,Home:0,End:rows.length-1};
   if(!Object.hasOwn(next,e.key))return;
   e.preventDefault();
   select(next[e.key]);
  }

  function mount(node,state){
   root=node;snapshot={logs:state.logs,stats:state.stats};
   root.classList.add('perf');
   root.onclick=click;
   root.onkeydown=keyboard;
   root.onchange=e=>{
    if(e.target.id==='perf-limit'){limit=Number(e.target.value);selected=null;paint();}
   };
   paint();
  }
  function showRecent(key){
   model=key;limit=10;metric='seconds';selected=null;
  }
  return {mount,showRecent};
 }
 return {create,preview,names};
})();
