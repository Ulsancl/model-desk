"""네트워크 없이 실제 화면 스크립트에서 전송, 분기, 승인 순서를 재현한다."""
from pathlib import Path
import subprocess


STATIC = Path(__file__).resolve().parents[1] / "static"
STUB = """
'use strict';
const assert=require('node:assert/strict');
const shapes={},deskPerformance={names:{},create:()=>({})};
const controls={'#modal':{addEventListener(){},close(){},querySelectorAll:()=>[]},
 '#question':{focus(){}},'#calc-result':{dataset:{},isConnected:true},'meta[name=session]':{}};
const document={addEventListener(){},querySelector:s=>controls[s]||null};
const window={addEventListener(){}},setInterval=()=>{};
// 초기 상태 조회를 보류하고 이후 요청도 모의 응답으로 제한한다.
let fetch=()=>new Promise(()=>{});
"""
CHECKS = """
(async()=>{
 let count=0,seen=[],prompts=[],approve=true,duringStart;
 const originalRun=run;
 draw=paintJob=paintStream=hideSuggestions=go=toast=()=>{};
 run=async(op,req)=>{
  if(op==='start'){await Promise.resolve();duringStart();S.models.qwen.online=true;}
  else {assert.equal(op,'chat');seen.push(req);}
 };
 globalThis.confirm=message=>{prompts.push(message);return approve;};
 function setup(){
  seen=[];prompts=[];approve=true;duringStart=()=>{};
  S={models:{qwen:{installed:true},mistral:{},glimmer:{}},materials:[{id:1},{id:2}],
     config:{max_tokens:0,native:false},profiles:{qwen:{default:'high'}},prefs:{memory:true}};
  resetExtras();model='qwen';thread=3;page='chat';mode='docs';effort='high';project='demo';
  turns=[{id:7,question:'초안',sources:[{id:1}],details:{mode:'docs'}}];
  ids=[1];draft='초안';files=['a.py'];qmd=serena=false;
 }
 async function check(name,fn){
  setup();
  try{await fn();count++;}
  catch(e){console.error(name,e.stack);process.exitCode=1;}
 }
 const profile={adapter:'stock',budget:64,sampling:'stock'};
 const choice={id:1,question:'초안',plan:{value:'수량',op:'sum',filters:[]}};
 for(const [name,change] of Object.entries({
   '첨부 교체':()=>{setAttachment(1);setAttachment(2);},
   '첨부 추가':()=>ids.push(2),'파일 교체':()=>files.splice(0,1,'b.py'),
   '추론 강도':()=>effort='low','표 조건':()=>tableChoice=choice,
   '어댑터':()=>qwenChoice=profile,'요약':()=>compact=true,'색인':()=>qmd=true,
   '웹 활성화':()=>web=true,'검색어':()=>query='수정','검색 서비스':()=>provider='auto',
   '출력 제한':()=>S.config.max_tokens=2000,'이미지':()=>picture={url:'사진',photos:[{}]},
   '초안':()=>draft='바꿈','대화':()=>thread=2,'프로젝트':()=>project='다른 폴더',
   '모드':()=>mode='chat','모델':()=>model='mistral','페이지':()=>page='home',
   '분기':()=>editing={index:0,id:7},'Serena':()=>serena=true,
   '공통 기억 설정':()=>S.prefs.memory=false,
 })){
  await check(name,async()=>{
   if(name==='검색어'||name==='검색 서비스'){web=true;query='공개';provider='wiki';}
   if(name==='Serena')mode='agent';
   duringStart=change;await send();
   assert.deepEqual(seen,[]);assert.deepEqual(prompts,[]);
  });
 }
 await check('변경 없는 시작과 다중 첨부',async()=>{
  ids.push(2);picture={photos:[{url:'사진1'},{url:'사진2'}]};qwenChoice=profile;
  await send();assert.equal(seen.length,1);assert.deepEqual(seen[0].ids,[1,2]);
  assert.deepEqual(seen[0].image,['사진1','사진2']);assert.deepEqual(seen[0].qwen_profile,profile);
 });
 await check('첨부 해제 후 재선택',async()=>{
  tableChoice=choice;setAttachment(1);setAttachment(1);
  assert.equal(chatOptions().table_plan,undefined);
 });
 await check('승인 거부 및 다시 전송',async()=>{
  query=' 공개 검색어 ';provider='wiki';web=true;approve=false;
  await send();assert.equal(seen.length,0);assert.equal(query,' 공개 검색어 ');
  approve=true;await send();assert.equal(seen.length,1);
  assert.deepEqual(seen[0].ids,[1]);assert.equal(seen[0].options.web_query,'공개 검색어');
  assert.equal(prompts.length,2);assert.ok(prompts.every(m=>m.endsWith('공개 검색어')&&!m.includes(draft)));
 });
 await check('분기 격리',async()=>{
  qwenChoice=profile;tableChoice=choice;editPast(0);
  assert.equal(tableChoice,null);assert.equal(qwenChoice,null);
 });
 await check('연속 분기 취소',async()=>{
  qwenChoice=profile;tableChoice=choice;query='원본';web=true;compact=true;
  editPast(0);tableChoice=null;editPast(0);
  tableChoice={...choice,plan:{value:'금액'}};qwenChoice={...profile,budget:1};
  model='mistral';loadingImage=Symbol();
  await workspaceAction('cancel-branch');
  assert.deepEqual(chatOptions().table_plan,choice.plan);assert.deepEqual(requestExtras().qwen_profile,profile);
  assert.equal(model,'qwen');assert.equal(loadingImage,0);assert.equal(query,'원본');assert.equal(compact,true);
 });
 await check('분기 프로필과 계산 조건 적용 후 취소',async()=>{
  editPast(0);
  controls['#calc-result'].dataset={source:'1',plan:JSON.stringify(choice.plan)};
  controls['#q-budget']={value:'64'};controls['#q-adapter']={value:'stock'};controls['#q-experiment']={checked:false};
  await assistAction('use-plan');await assistAction('adapter-use');
  assert.deepEqual(chatOptions().table_plan,choice.plan);assert.deepEqual(requestExtras().qwen_profile,profile);
  await workspaceAction('cancel-branch');
  assert.equal(chatOptions().table_plan,undefined);assert.equal(requestExtras().qwen_profile,undefined);
 });
 await check('새 대화',async()=>{
  qwenChoice=profile;tableChoice=choice;web=qmd=serena=true;query='이전 검색';
  await handle('talk','qwen');
  assert.ok(!qmd&&!serena&&!web&&!query&&!tableChoice&&!qwenChoice);
 });
 for(const action of ['table','recommend','adapter']){
  await check('이전 분기 응답 무시 · '+action,async()=>{
   let displayed=false;modal=()=>{displayed=true;};S.models.qwen.online=true;
   fetch=async()=>({ok:true,json:async()=>({summary:'자료 1',registered:[],model:'qwen'})});
   editPast(0);
   const wait=assistAction(action);await workspaceAction('cancel-branch');await wait;
   assert.equal(displayed,false);
  });
 }
 await check('표 미리보기 지연',async()=>{
  let displayed=false;modal=()=>{displayed=true;};
  const wait=assistAction('table');ids=[2];await wait;
  assert.equal(displayed,false);
 });
 await check('링크 차이 표시',async()=>{
  assert.ok(jobReport({results:[],warnings:[],different_sources:true}).includes('출처·링크 차이 있음'));
 });
 await check('전송 접수 중 새 입력 유지',async()=>{
  S.models.qwen.online=true;web=true;query='공개';
  globalThis.sessionStorage={};
  fetch=async url=>{
   if(url==='/api/chat'){draft='다음 초안';query='다음 검색';}
   return {ok:true,json:async()=>({
    '/api/chat':{id:'a'},'/api/job':{id:'a',result:{cancelled:true}},'/api/state':S
   })[url]};
  };
  await originalRun('chat',chatRequest());assert.equal(query,'다음 검색');assert.equal(draft,'다음 초안');
 });
 await check('승인된 검색어 소진',async()=>{
  run=originalRun;S.models.qwen.online=true;web=true;query='공개';
  globalThis.sessionStorage={};
  fetch=async url=>({ok:true,json:async()=>({
   '/api/chat':{id:'a'},'/api/job':{id:'a',result:{cancelled:true}},'/api/state':S
  })[url]});
  await send();assert.equal(query,'');assert.equal(draft,'초안');assert.equal(prompts.length,1);
 });
 console.log(count+'개 화면 시나리오 통과');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


if __name__ == "__main__":
    sources = [(STATIC / name).read_text("utf-8") for name in ("lab.js", "studio.js", "desk.js")]
    result = subprocess.run(["node", "-"], input="\n".join([STUB, *sources, CHECKS]),
                            encoding="utf-8", timeout=30)
    raise SystemExit(result.returncode)
