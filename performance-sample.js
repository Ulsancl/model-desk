'use strict';
// Fictional requests only. This file is not part of the Model Desk server or installer.
(()=>{
 const rates=[
  [48,53,44,61,57,49,65,68,55,59,64,52,47,66],
  [38,46,43,35,48,41,37,45,51,44,39,42,53,46],
  [58,55,63,49,53,69,59,61,72,66,52,68,57,64]
 ];
 const waits=[1.3,1.6,0.9,1.2,0.57,1.15,0.73,0.81,null,1.28,1.13,0.92,2.4,0.72];
 const logs=[],stats=[];
 for(const [offset,model] of ['qwen','mistral','glimmer'].entries()){
  const ratesForModel=rates[offset];
  let secondsTotal=0,tokensTotal=0;
  for(const [n,rate] of ratesForModel.entries()){
   const index=3*n+offset;
   const prompt=2100+index%8*468,completion=191+(index*79)%388;
   const first=offset?0.62+(index*37%160)/100:waits[n];
   const seconds=Math.round((completion/rate+(first??1)+index%4*0.6)*10)/10;
   secondsTotal+=seconds;tokensTotal+=completion;
   logs.push({
    id:index+1,model,created:new Date(2026,5,14,9,index*11).getTime(),seconds,
    prompt,completion,first_visible:first,decode_rate:index===13?null:rate,
    cached_tokens:Math.round(prompt*((index*17)%92)/100),
    draft_tokens:500,accepted_tokens:278+index*29%200
   });
  }
  stats.push({model,n:ratesForModel.length,seconds:secondsTotal/ratesForModel.length,rate:tokensTotal/secondsTotal});
 }
 logs.sort((a,b)=>b.id-a.id);
 deskPerformance.create().mount(document.getElementById('performance'),{logs,stats});
})();
