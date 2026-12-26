// «📖 نص»: the student photographs a page (history, an Arabic text, an English or French passage, a poem...) and the blue Nabil:
//   • «اقرالي»   reads it aloud, sentence by sentence, the sentence lit up on screen;
//   • «سمّعلي»   listens while the student reads it and marks each word: right, wrong or skipped;
//   • «استظهار»  the text hidden: the student recites from memory, words appear as he says them; stuck → Nabil gives the next words;
//   • «إملاء»    dictates piece by piece, waits for «كمّل», then reads the photo of the notebook and corrects it.
// Comparing what was heard with the text is done here on the device (free); only reading the photos and the voice cost.
(()=>{'use strict';
const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
const $=s=>document.querySelector(s);
const css=`#rdBtn{background:#6a4fd8}
#rd{position:fixed;inset:0;z-index:50;background:#0b1730f2;display:none;flex-direction:column;padding:10px;gap:8px;color:#fff;font-family:inherit}
#rd.on{display:flex}#rd h3{margin:0;font-size:18px;display:flex;justify-content:space-between;align-items:center}
#rd .x{background:#c0392b;border:0;color:#fff;border-radius:10px;padding:6px 12px;font:inherit}
#rdText{flex:1;overflow:auto;background:#fffdf5;color:#1b1b1b;border-radius:12px;padding:14px;font-size:22px;line-height:2;white-space:pre-wrap}
#rdText[dir=ltr]{font-size:20px;line-height:1.8}
#rdText .w{border-radius:6px;padding:0 2px;transition:background .2s}
#rdText .ok{background:#c8f7c5}#rdText .bad{background:#ffc4c4;text-decoration:underline wavy #c0392b}#rdText .miss{background:#ffe3a3}#rdText .now{background:#cfe3ff}
#rdText .hid{color:transparent;background:#e7e2d5}#rdText .hint{background:#ffe3a3}
#rdEdit{flex:1;font:inherit;font-size:18px;border-radius:12px;padding:10px;display:none}
#rd .bar{display:flex;gap:6px;flex-wrap:wrap}#rd .bar[hidden]{display:none}#rd .bar button{flex:1;min-width:30%;border:0;border-radius:12px;padding:12px 6px;font:inherit;font-weight:700;color:#fff;background:#1f6feb}
#rd .bar button.g{background:#1a8a58}#rd .bar button.y{background:#d4a017;color:#111}#rd .bar button.s{background:#34506e}#rd .bar button.p{background:#6a4fd8}
#rdSay{min-height:24px;font-size:16px;color:#ffe9a8}
#rdRep{background:#14324f;border-radius:12px;padding:10px;font-size:15px;max-height:32vh;overflow:auto;display:none}#rdRep b{color:#ffd54f}`;
document.head.insertAdjacentHTML('beforeend','<style>'+css+'</style>');
document.body.insertAdjacentHTML('beforeend',`<div id="rd"><h3><span>📖 نص من صورة</span><button class="x" id="rdX">✕ سكّر</button></h3>
<div id="rdSay">صوّر صفحة الكتاب أو الدفتر، أو الصق النص.</div>
<div id="rdText" dir="rtl"></div><textarea id="rdEdit" dir="auto" placeholder="الصق النص هون أو صحّح يلي قريته"></textarea>
<div id="rdRep"></div>
<div class="bar" id="rdTop"><button class="p" id="rdPhoto">📷 صوّر النص</button><button class="s" id="rdPaste">✏️ اكتب / صحّح النص</button></div>
<div class="bar" id="rdModes"><button id="rdRead">🔊 اقرالي</button><button class="g" id="rdListen">🎙 سمّعلي</button><button class="y" id="rdRecite">🧠 استظهار</button><button class="s" id="rdDict">✍️ إملاء</button></div>
<div class="bar" id="rdRun" hidden><button class="g" id="rdNext">⏭ كمّل</button><button class="y" id="rdDone">✅ خلصت</button><button class="s" id="rdStop">⏹ وقّف</button></div>
<input type="file" id="rdFile" accept="image/*" hidden></div>`);
const ctl=document.querySelector('.controls');
if(ctl){const b=document.createElement('button');b.id='rdBtn';b.textContent='📖 نص';ctl.appendChild(b);b.onclick=open}
window.nabilReadingOpen=open;

let TEXT='',LANG='ar',WORDS=[],mode='',run=0,rec=null,heard='',finalHeard='',hints=new Set(),stuckT=null,dictPieces=[],dictI=0,afterPhoto=null;
const say=t=>$('#rdSay').textContent=t;
function open(){try{$('#stop')&&$('#stop').click()}catch(_){}$('#rd').classList.add('on');paint();}
function close(){stopAll();$('#rd').classList.remove('on')}
$('#rdX').onclick=close;
// opened from the platform's «📖 قراءة وإملاء» button (?read=1): straight to the text screen; ✕ closes the platform's window too
if(new URLSearchParams(location.search).get('read')==='1'){open();$('#rdX').onclick=()=>{close();try{parent.postMessage({nabil:'readclose'},'*')}catch(_){}}}

// ---------- words ----------
const AR=/[\u0600-\u06FF]/;
function norm(w){return String(w).toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f\u064B-\u065F\u0670\u0640]/g,'')
 .replace(/[أإآٱ]/g,'ا').replace(/ى/g,'ي').replace(/ة/g,'ه').replace(/ؤ/g,'و').replace(/ئ/g,'ي').replace(/[^\p{L}\p{N}]/gu,'')}
function setText(t,lang){TEXT=String(t||'').trim();LANG=lang||(AR.test(TEXT)?'ar':/[éèêàçùœ]/i.test(TEXT)?'fr':'en');
 WORDS=[];TEXT.split(/(\s+)/).forEach(p=>{if(p&&!/^\s+$/.test(p)){const n=norm(p);WORDS.push({raw:p,n,st:''})}});paint()}
function paint(hide){const box=$('#rdText');box.dir=LANG==='ar'?'rtl':'ltr';
 if(!TEXT){box.innerHTML='<span style="color:#888">ما في نص بعد.</span>';return}
 let i=0;box.innerHTML=TEXT.split(/(\s+)/).map(p=>{if(!p||/^\s+$/.test(p))return p.replace(/\n/g,'<br>');const w=WORDS[i++];
  const cls=w.st||(hide&&w.n?'hid':'');return `<span class="w ${cls}" data-i="${i-1}">${esc(w.raw)}</span>`}).join('')}
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function lev(a,b){if(a===b)return 0;const m=a.length,n=b.length;if(!m||!n)return Math.max(m,n);let p=Array.from({length:n+1},(_,j)=>j);
 for(let i=1;i<=m;i++){const c=[i];for(let j=1;j<=n;j++)c[j]=Math.min(p[j]+1,c[j-1]+1,p[j-1]+(a[i-1]===b[j-1]?0:1));p=c}return p[n]}
const near=(a,b)=>a===b||(a.length>3&&b.length>3&&lev(a,b)<=Math.max(1,Math.floor(Math.max(a.length,b.length)/5)))||(a.length>2&&b.length>2&&(a.startsWith('و'+b)||b.startsWith('و'+a)||a==='ال'+b||b==='ال'+a));
// align what was heard with the text: each text word → ok / bad (another word said there) / miss (skipped); upTo = how far the reading got
function align(h){const T=WORDS.map(w=>w.n),H=h.map(norm).filter(Boolean),m=T.length,n=H.length;
 const D=Array.from({length:m+1},()=>new Int32Array(n+1)),B=Array.from({length:m+1},()=>new Int8Array(n+1));
 for(let i=1;i<=m;i++){D[i][0]=i;B[i][0]=1}for(let j=1;j<=n;j++){D[0][j]=j;B[0][j]=2}
 for(let i=1;i<=m;i++)for(let j=1;j<=n;j++){const s=D[i-1][j-1]+(near(T[i-1],H[j-1])?0:1),d=D[i-1][j]+1,a=D[i][j-1]+1;
  if(s<=d&&s<=a){D[i][j]=s;B[i][j]=0}else if(d<=a){D[i][j]=d;B[i][j]=1}else{D[i][j]=a;B[i][j]=2}}
 // the reading may stop anywhere: end on the best row for all that was heard
 let best=m,bc=Infinity;for(let i=0;i<=m;i++){const c=D[i][n]-0.6*i;if(c<bc){bc=c;best=i}}
 const st=new Array(m).fill('');let i=best,j=n;
 while(i>0||j>0){const b=i>0&&j>0?B[i][j]:(i>0?1:2);if(b===0){st[i-1]=near(T[i-1],H[j-1])?'ok':'bad';i--;j--}else if(b===1){st[i-1]='miss';i--}else j--}
 return {st,upTo:best}}

// ---------- voice ----------
let audio=null;
function speak(t,lang,rate){return new Promise(res=>{const my=run;
 fetch('/api/tts?v=gemini&t='+encodeURIComponent(String(t).slice(0,1400))).then(r=>{if(!r.ok)throw 0;return r.blob()}).then(b=>{
  if(my!==run)return res(false);audio=new Audio(URL.createObjectURL(b));audio.playbackRate=rate||1;
  audio.onended=()=>res(true);audio.onerror=()=>res(false);audio.play().catch(()=>{say('اكبس على الشاشة لتسمع نبيل');res(false)})}).catch(()=>{say('الصوت ما وصل هلّق');res(false)})})}
const srLang=()=>LANG==='ar'?'ar-LB':LANG==='fr'?'fr-FR':'en-US';
function listen(onText){if(!SR){say('هالمتصفح ما بيسمع الصوت، جرّب Chrome.');return false}
 const my=run;rec=new SR();rec.lang=srLang();rec.continuous=true;rec.interimResults=true;
 rec.onresult=e=>{let fin='',tmp='';for(let k=e.resultIndex;k<e.results.length;k++){const r=e.results[k];if(r.isFinal)fin+=r[0].transcript+' ';else tmp+=r[0].transcript+' '}
  finalHeard+=fin;heard=finalHeard+tmp;onText(heard)};
 rec.onend=()=>{if(my===run&&mode&&rec)try{rec.start()}catch(_){}};rec.onerror=e=>{if(e.error==='not-allowed'){say('اسمح للمايكروفون من إعدادات المتصفح.');stopAll()}};
 try{rec.start()}catch(_){}return true}
function stopAll(){run++;mode='';clearTimeout(stuckT);if(rec){const r=rec;rec=null;try{r.onend=null;r.abort()}catch(_){}}if(audio){try{audio.pause()}catch(_){}audio=null}
 $('#rdRun').hidden=true;$('#rdModes').hidden=false;$('#rdTop').hidden=false}
function running(m,next){stopAll();mode=m;heard='';finalHeard='';hints=new Set();WORDS.forEach(w=>w.st='');$('#rdRep').style.display='none';
 $('#rdRun').hidden=false;$('#rdModes').hidden=true;$('#rdTop').hidden=true;$('#rdNext').hidden=!next}
const need=()=>{if(!TEXT){say('صوّر النص أول، أو اكتبه.');return false}return true};

// ---------- the photo ----------
$('#rdPhoto').onclick=()=>{afterPhoto=null;$('#rdFile').click()};
$('#rdFile').onchange=async e=>{const f=e.target.files&&e.target.files[0];e.target.value='';if(!f)return;
 say('عم صغّر الصورة…');let b64;try{b64=await small(f)}catch(_){say('ما قدرت إفتح الصورة.');return}
 if(afterPhoto)return afterPhoto(b64);
 say('نبيل عم يقرا الصورة…');
 try{const r=await fetch('/api/reading/read',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({image_b64:b64,image_type:'image/jpeg'})});
  const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(typeof j.detail==='string'?j.detail:(j.detail&&j.detail.message)||'ما زبط');
  setText(j.text,j.lang);say((j.title?'«'+j.title+'» — ':'')+'قريتها ✅ شوف إذا في شي بدو تصحيح، وبعدين اختار: اقرالي، سمّعلي، استظهار أو إملاء.')}
 catch(err){say(String(err.message||err))}};
function small(f){return new Promise((res,rej)=>{const im=new Image();im.onload=()=>{const k=Math.min(1,1700/Math.max(im.width,im.height)),c=document.createElement('canvas');
 c.width=Math.round(im.width*k);c.height=Math.round(im.height*k);c.getContext('2d').drawImage(im,0,0,c.width,c.height);URL.revokeObjectURL(im.src);res(c.toDataURL('image/jpeg',.85))};
 im.onerror=rej;im.src=URL.createObjectURL(f)})}
$('#rdPaste').onclick=()=>{const ed=$('#rdEdit'),on=ed.style.display!=='block';
 if(on){ed.value=TEXT;ed.style.display='block';$('#rdText').style.display='none';$('#rdPaste').textContent='💾 خلص'}
 else{ed.style.display='none';$('#rdText').style.display='block';$('#rdPaste').textContent='✏️ اكتب / صحّح النص';setText(ed.value);say(TEXT?'تمام، النص جاهز.':'')}};

// ---------- «اقرالي» ----------
function sentences(){const out=[];let cur=[];WORDS.forEach((w,i)=>{cur.push(i);if(/[.!?؟؛:…]$|[.!?؟]["»”)]?$/.test(w.raw)||cur.length>=24){out.push(cur);cur=[]}});if(cur.length)out.push(cur);return out}
$('#rdRead').onclick=async()=>{if(!need())return;running('read');const my=run;say('نبيل عم يقرا…');
 for(const s of sentences()){if(my!==run)return;WORDS.forEach(w=>w.st='');s.forEach(i=>WORDS[i].st='now');paint();
  const el=$('#rdText [data-i="'+s[0]+'"]');el&&el.scrollIntoView({block:'center',behavior:'smooth'});
  await speak(s.map(i=>WORDS[i].raw).join(' '),LANG)}
 if(my===run){WORDS.forEach(w=>w.st='');paint();stopAll();say('خلصت القراءة. بدك تقراها إنت؟ اكبس «سمّعلي».')}};

// ---------- «سمّعلي» and «استظهار» ----------
function live(hide){const a=align(heard.trim().split(/\s+/));
 WORDS.forEach((w,i)=>w.st=i<a.upTo?(a.st[i]==='ok'?(hints.has(i)?'hint':'ok'):a.st[i]==='bad'?'bad':'miss'):(hints.has(i)?'hint':''));
 paint(hide);const el=$('#rdText [data-i="'+Math.max(0,a.upTo-1)+'"]');el&&el.scrollIntoView({block:'center'});return a}
$('#rdListen').onclick=()=>{if(!need())return;running('listen');say('اقرا النص بصوت واضح… نبيل عم يسمعك 🎧');
 const my=run;listen(()=>{const a=live(false);if(a.upTo>=WORDS.length&&WORDS.length&&a.st[WORDS.length-1]==='ok')setTimeout(()=>my===run&&finish(),900)})};
$('#rdRecite').onclick=()=>{if(!need())return;running('recite',true);$('#rdNext').textContent='💡 ساعدني';paint(true);
 say('سمّع غيب… الكلمات بتطلع وإنت عم تقولها. إذا علقت، نبيل بيذكّرك.');
 const my=run;let last=0;const arm=()=>{clearTimeout(stuckT);stuckT=setTimeout(()=>my===run&&hint(),6500)};
 listen(()=>{const a=live(true);if(a.upTo!==last){last=a.upTo;arm()}if(a.upTo>=WORDS.length&&WORDS.length)setTimeout(()=>my===run&&finish(),900)});arm()};
// stuck: the next two words, said and shown in yellow; what he says then goes on from there
async function hint(){if(mode!=='recite')return;const a=align(heard.trim().split(/\s+/)),i=a.upTo;if(i>=WORDS.length)return;
 const ws=[i,i+1].filter(k=>k<WORDS.length);ws.forEach(k=>hints.add(k));
 finalHeard+=' '+ws.map(k=>WORDS[k].raw).join(' ')+' ';heard=finalHeard;live(true);say('💡 '+ws.map(k=>WORDS[k].raw).join(' ')+' …');
 const r=rec;rec=null;if(r)try{r.onend=null;r.abort()}catch(_){}await speak(ws.map(k=>WORDS[k].raw).join(' ')+'…',LANG,0.9);
 if(mode==='recite'){const my=run;let last=0;listen(()=>{const b=live(true);if(b.upTo!==last){last=b.upTo;clearTimeout(stuckT);stuckT=setTimeout(()=>my===run&&hint(),6500)}if(b.upTo>=WORDS.length)setTimeout(()=>my===run&&finish(),900)});
  clearTimeout(stuckT);stuckT=setTimeout(()=>my===run&&hint(),6500)}}
$('#rdNext').onclick=()=>{if(mode==='recite')hint();else if(mode==='dict')dictNext()};
$('#rdDone').onclick=()=>{if(mode==='dict')dictPhoto();else if(mode)finish()};
$('#rdStop').onclick=()=>{const was=mode;stopAll();WORDS.forEach(w=>w.st='');paint();say(was?'وقّفنا. اختار شو بدك.':'')};
async function finish(){if(mode!=='listen'&&mode!=='recite')return;const m=mode,a=align(heard.trim().split(/\s+/));
 WORDS.forEach((w,i)=>w.st=a.st[i]==='ok'?(hints.has(i)?'hint':'ok'):a.st[i]==='bad'?'bad':'miss');stopAll();paint();
 const bad=WORDS.filter(w=>w.st==='bad'),miss=WORDS.filter(w=>w.st==='miss'),hint=WORDS.filter(w=>w.st==='hint'),n=WORDS.length,ok=WORDS.filter(w=>w.st==='ok').length;
 const pct=Math.round(100*ok/Math.max(1,n));
 const list=(t,a)=>a.length?`<div><b>${t} (${a.length}):</b> ${a.slice(0,30).map(w=>esc(w.raw)).join('، ')}</div>`:'';
 $('#rdRep').innerHTML=`<div><b>${pct}%</b> من الكلمات صح (${ok} من ${n})</div>`+list('🔴 قريتها غلط',bad)+list(m==='recite'?'🟠 نسيتها':'🟠 نطّيتها',miss)+list('💡 ذكّرتك فيها',hint)
  +'<div style="color:#9ecbff;margin-top:6px">🟢 صح · 🔴 غلط · 🟠 ناقصة · 💡 بتذكير. ملاحظة: نبيل بيسمع عبر المايك، فإذا الكلمة صح وطلعت غلط، يمكن ما سمعها منيح.</div>';
 $('#rdRep').style.display='block';
 const top=[...bad,...miss].slice(0,4).map(w=>w.raw).join('، ');
 const errs=bad.length+miss.length,hw=hint.slice(0,4).map(w=>w.raw).join(' ');
 const msg=!errs&&!hint.length?(m==='recite'?'برافو! سمّعت النص كلّه بلا ولا غلطة. عن جد ممتاز!':'برافو! قريت النص كلّه صح. عن جد ممتاز!')
  :!errs?`ممتاز! سمّعت النص كلّه، بس ذكّرتك بـ: ${hw}. سمّعو مرة تانية لحالك وبتصير كاملة.`
  :pct>=75?`منيح كتير! انتبه بس لهالكلمات: ${top}. جرّب مرة تانية وبتصير كاملة.`
  :`لا بأس، منكمّل تمرين. ركّز على: ${top}. ${m==='recite'?'اقرا النص مرّتين، وبعدين سمّع من جديد.':'خلّينا نقراه سوا: اكبس «اقرالي» وبعدين «سمّعلي».'}`;
 say(msg);run++;await speak(msg,'ar')}

// ---------- «إملاء» ----------
function pieces(){const out=[];let cur=[];WORDS.forEach((w,i)=>{cur.push(i);if(/[.!?؟؛:،,…]$/.test(w.raw)&&cur.length>=3||cur.length>=6){out.push(cur);cur=[]}});if(cur.length)out.push(cur);return out}
$('#rdDict').onclick=async()=>{if(!need())return;running('dict',true);$('#rdNext').textContent='⏭ كمّل';dictPieces=pieces();dictI=-1;paint(true);
 say('جهّز دفترك وقلمك ✍️ رح أملي عليك قطعة قطعة. بعد ما تكتب، قول «كمّل» أو اكبس ⏭.');
 await speak(LANG==='ar'?'جهّز دفترك وقلمك. رح أملي عليك قطعة قطعة، وبعد ما تكتب قول كمّل.':LANG==='fr'?'Prépare ton cahier. Je vais te dicter morceau par morceau. Quand tu as fini, dis suivant.':'Get your notebook ready. I will dictate piece by piece. When you finish, say next.','ar');
 dictNext()};
async function dictNext(){if(mode!=='dict')return;dictI++;
 if(dictI>=dictPieces.length){say('خلص الإملاء ✅ هلّق صوّر يلي كتبته واكبس «✅ خلصت».');await speak(LANG==='ar'?'خلص الإملاء. صوّر يلي كتبته لصحّحلك.':LANG==='fr'?'La dictée est finie. Prends une photo de ce que tu as écrit.':'The dictation is over. Take a photo of what you wrote.','ar');return}
 const p=dictPieces[dictI],t=p.map(i=>WORDS[i].raw).join(' ');say(`القطعة ${dictI+1} من ${dictPieces.length}… اكتب، وبعدين «كمّل»`);
 const r=rec;rec=null;if(r)try{r.onend=null;r.abort()}catch(_){}
 await speak(t,LANG,0.85);if(mode!=='dict')return;await new Promise(z=>setTimeout(z,1200));if(mode!=='dict')return;await speak(t,LANG,0.85);if(mode!=='dict')return;
 // waits for «كمّل» (or «أعيد» to hear it again)
 heard='';finalHeard='';const my=run,at=dictI;listen(h=>{if(my!==run||at!==dictI)return;const s=norm(h);
  if(/كمل|كمّل|التالي|بعدو|يلا|next|suivant|continue/i.test(h)||/كمل|التالي/.test(s)){dictNext()}
  else if(/عيد|اعيد|مره تانيه|again|repete|répète/i.test(h)){dictI--;dictNext()}})}
function dictPhoto(){afterPhoto=async b64=>{afterPhoto=null;say('نبيل عم يصحّح… ⏳');
 try{const r=await fetch('/api/reading/dictation',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({image_b64:b64,image_type:'image/jpeg',original:TEXT,lang:LANG})});
  const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(typeof j.detail==='string'?j.detail:'ما زبط التصحيح');
  stopAll();WORDS.forEach(w=>w.st='');paint();
  $('#rdRep').innerHTML=(j.score!=null?`<div><b>العلامة: ${j.score} / 10</b></div>`:'')+(j.mistakes.length?j.mistakes.map(m=>`<div>❌ كتبت «<bdi>${esc(m.written||'—')}</bdi>» والصح <b>«<bdi>${esc(m.expected)}</bdi>»</b> <span style="color:#9ecbff">(<bdi>${esc(m.kind)}</bdi>)</span><br><span dir="auto" style="display:block">💡 ${esc(m.tip)}</span></div>`).join('<hr style="border-color:#22476b">'):'<div>🎉 ولا غلطة!</div>')
   +(j.unclear&&j.unclear.length?`<div style="color:#ffd54f">ما قدرت إقرا: ${j.unclear.map(esc).join('، ')}</div>`:'');
  $('#rdRep').style.display='block';const fb=j.feedback||(j.mistakes.length?'في كم غلطة، شوفهن تحت وجرّب تكتبهن مرة تانية.':'ممتاز! ولا غلطة.');say(fb);await speak(fb,'ar')}
 catch(err){say(String(err.message||err)+' — صوّر مرة تانية.');afterPhoto=null;$('#rdRun').hidden=false}};
 say('📷 صوّر الصفحة يلي كتبت عليها…');$('#rdFile').click()}

// voice or typed: «سمّعلي / اقرالي / بدي سمّع / املي علي» opens it
window.nabilReadingIntent=t=>{if(String(t).length>70)return false;const s=String(t).toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f\u064B-\u065F\u0640]/g,'').replace(/[أإآ]/g,'ا').replace(/ى/g,'ي').replace(/ة/g,'ه');
 if(/(سمعلي|سمعني|بدي سمع|بدي اسمع غيب|استظهار|اسمعلي|اقرالي|اقرلي|اقرا لي|املي|املاء|املا علي|read (it )?to me|dictation|dictee|dictée|recite)/.test(s)||/(read to me|dictation|dict[ée]e|r[ée]citer)/i.test(t)){open();
  if(TEXT){if(/اقرا|read/.test(s))$('#rdRead').click();else if(/املا|dict/.test(s))$('#rdDict').click();else if(/غيب|استظهار|recit/.test(s))$('#rdRecite').click();else $('#rdListen').click()}
  else say('تمام! صوّر النص أول 📷 وبعدين منبلّش.');return true}return false};
})();
