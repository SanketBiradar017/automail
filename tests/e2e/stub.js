
window.__spoken=[]; window.__recs=[]; window.__perm='prompt';
class U{constructor(t){this.text=t;this.rate=1}}
window.SpeechSynthesisUtterance=U;
Object.defineProperty(window,'speechSynthesis',{configurable:true,value:{getVoices:()=>[],speak(u){window.__spoken.push(u.text);this._u=u},cancel(){this._u=null},pause(){},resume(){},addEventListener(){},
  finish(){const u=this._u;this._u=null;u&&u.onend&&u.onend()}}});
class R{constructor(){window.__recs.push(this);this.started=false}
  start(){ if(window.__denyMic){setTimeout(()=>this.onerror&&this.onerror({error:'not-allowed'}),0);return} this.started=true }
  stop(){this.started=false;setTimeout(()=>this.onend&&this.onend(),0)} abort(){this.started=false}
  interim(t){this.onresult&&this.onresult({resultIndex:0,results:[Object.assign([{transcript:t}],{isFinal:false})]})}
  emit(t){this.onresult&&this.onresult({resultIndex:0,results:[Object.assign([{transcript:t}],{isFinal:true})]})}}
window.SpeechRecognition=R;
window.__live=()=>window.__recs.filter(r=>r.started);
Object.defineProperty(navigator,'permissions',{configurable:true,value:{query:async()=>({state:window.__perm})}});
