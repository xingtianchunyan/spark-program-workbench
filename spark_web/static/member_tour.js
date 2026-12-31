// Practice snapshots use fictional records and the original workbench / panel styles.
// No session object, API client, browser-extension capability or live editor is passed in.
(() => {
'use strict';

const names=['agenda','minutes','review','panel'];
const views=['meeting-items','meetings','review'];
const sectionFor={overview:'desk','meeting-items':'meeting',meetings:'meeting',review:'reply'};
const sectionNames={desk:'工作台',projects:'项目',meeting:'会议',reply:'回复',funds:'资金',more:'更多'};
const titles=[['上会项目','调整事项后提交意见'],['会议纪要','查找原话和最终决议'],['审阅队列','对照、批注、完成审阅'],['扩展侧栏','跟随原帖，处理两类待办']];
const launchers=()=>document.querySelectorAll('button[data-spark-tour]');
let dialog, identity='', role='guest', surface, cleanup;

function stateFor(key){
  let value;
  try{value=JSON.parse(localStorage.getItem(key))}catch{}
  const state={seen:value?.seen===true,done:[],records:new Set(),current:null};
  if(Array.isArray(value?.records)){
    for(const record of value.records){
      if(typeof record==='string'&&/^[0-3]:[0-9]{1,2}$/.test(record))state.records.add(record);
    }
  }
  if(Array.isArray(value?.done)){
    state.done=names.map((_,i)=>i).filter(i=>value.done.includes(i));
  }
  const c=value?.current?.chapter,n=value?.current?.pos;
  if(Number.isInteger(c)&&titles[c]&&Number.isInteger(n)&&n>=0&&n<64)state.current={chapter:c,pos:n};
  return state;
}
function markSeen(seen){
  for(const b of launchers())b.dataset.new=String(!seen);
}
function bind(options){
  const key='spark.memberTour.scenes.v1:'+JSON.stringify([options.surface,options.account,options.role]);
  if(key!==identity){
    leave();
    identity=key;
    role=options.role;
    surface=options.surface;
    markSeen(stateFor(key+':'+(role==='liaison'?'liaison':'voter')).seen);
  }
  for(const b of launchers())b.onclick=role==='guest'?null:()=>open(b.dataset.sparkTour);
}
function leave(){
  if(!dialog)return;
  cleanup?.();
  cleanup=null;
  const old=dialog;
  dialog=null;
  if(old.open)old.close();
  old.remove();
}
function open(id='auto'){
  if(!identity||role==='guest'||dialog?.open)return;
  const selected=document.querySelector('.view.active')?.id.replace(/^view-/,'');
  const preferred=names.includes(id)?names.indexOf(id):Math.max(0,views.indexOf(selected));
  dialog=document.createElement('dialog');
  dialog.id='sparkTraining';
  dialog.setAttribute('aria-label','Spark 新手教程 · 离线实景练习');
  dialog.innerHTML='<div id="stPractice"></div><div class="st-directory" hidden></div>';
  document.body.append(dialog);
  // Never forward draft shortcuts, forms, text entry or votes to the host page.
  dialog.addEventListener('keydown',e=>{
    e.stopPropagation();
    if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s')e.preventDefault();
    if(e.key==='Escape'&&!e.isComposing){e.preventDefault();leave()}
  });
  for(const name of ['keyup','click','dblclick','copy','input','change','submit']){
    dialog.addEventListener(name,e=>{
      e.stopPropagation();
      if(name==='submit')e.preventDefault();
    });
  }
  dialog.addEventListener('cancel',e=>{e.preventDefault();leave()});
  dialog.addEventListener('close',e=>{if(dialog===e.target)leave()});
  dialog.showModal();
  cleanup=practice(dialog,preferred);
}
globalThis.SparkTour=Object.freeze({bind,open,leave,active:()=>!!dialog?.open});

function sheet(source){
  const css=new CSSStyleSheet();
  css.replaceSync(source);
  return css;
}
function practice(host,preferred){
const root=host.querySelector('#stPractice').attachShadow({mode:'open'});
root.innerHTML='<div class="stage"><div id="screen"></div></div><div id="coach"></div>';
const stage=root.querySelector('.stage'), screen=root.querySelector('#screen');
const shadow=root.querySelector('#coach').attachShadow({mode:'open'});
const directory=host.querySelector('.st-directory');
const lifecycle=new AbortController(), signal=lifecycle.signal;
const skin=sheet(layout.practiceCSS);
shadow.adoptedStyleSheets=[sheet(layout.coachCSS)];
const q=s=>s?screen.querySelector(s):null, $=s=>shadow.getElementById(s);
const selection=()=>root.getSelection?.()||window.getSelection();
const encode=s=>String(s??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[x]);
const ctx={escape:encode,liaison:false,note:'',comment:'',panelNote:''};
ctx.liaison=role==='liaison';
let state,storeKey;
let chapter=0,pos=0,sequence,step,aim,field,destination,main,disagree,folded=false,mode='',anim=0,dragged=false,idle=0,prevSurface='',roleView=false;
const done=()=>state.done;
const has=(parent,n)=>n&&parent&&parent.contains(n);
const thread=`<div id="talk" aria-label="离线模拟论坛"><div class="talk-rail"><div class="talk-brand">Nervos Talk</div><span class="talk-flag">模拟原帖</span></div>
<div class="talk-content"><div class="talk-title">Spark Program ｜ 风向标</div><span class="talk-tag"><i></i>Spark Program</span><span class="talk-tag">In-Progress</span>
<div class="post"><div class="avatar">W</div><div class="talk-copy"><div><span class="talk-meta">#1　12 月 2 日</span><strong>wind_lab</strong></div>
<div>我们希望把不同网络环境下的测试记录放在一起，方便社区复现。</div><div class="talk-muted">每周三更新测试进展，另行申请阶段验收。</div></div></div>
<div class="post"><div class="avatar">W</div><div class="talk-copy"><div><span class="talk-meta">#5　12 月 23 日</span><strong>wind_lab</strong></div><div>本周完成两组测试，已附步骤和截图。暂不申请阶段验收或拨款。</div><div class="talk-muted">附件　测试步骤与截图</div></div></div></div></div>`;
function threadSwitch(render){
 const items=render(ctx);
 if(ctx.liaison)return items;
 const where=items.findIndex(s=>s.beforeSwitch);
 if(where>=0)items.splice(where+1,0,...render({...ctx,liaison:true}).filter(x=>x.liaisonOnly));
 return items;
}
function route(){
 if(chapter===0){
   const list=threadSwitch(agenda);
   const {title,question}=fireflyPractice(ctx);
   const home=`<div class="panel"><div class="panel-head"><h2>${ctx.liaison?'联络员总览':'我的评审'}</h2><button>更新待办</button></div>
     <div class="stack"><strong>${ctx.liaison?'待我跟进':'待我表决'}</strong>
     <div class="item"><div><strong>${title} · #9001</strong><p>申请人追问 · 原帖 #8</p>${question}</div></div></div></div>`;
   return [{view:'overview',body:home,target:'#nav [data-section="meeting"]',title:'从「会议」打开上会项目',
     tip:'工作台先看「待办」，完整项目列表在「项目」。这次练习先点「会议」，查看萤火地图的追问。'},
    ...list,{view:'meeting-items',body:list.at(-1).body,target:'#sectionNav [data-view="meetings"]',
     title:'到「会议纪要」看最终答复',tip:'记住评审期是 12 月 16 日至 22 日。现在时间来到下一周，点「会议」下的「会议纪要」查看当时的决议。'}];
 }
 if(chapter===1)return minutes(ctx);
 if(chapter===2)return review(ctx);
 const queue=review(ctx);
 return [{view:'review',body:queue.at(-1).body,target:'#extensionStoreOpen',title:'找到扩展入口',tip:'正式使用时，在「帮助与账号」里点「安装/更新扩展」，再到浏览器工具栏打开侧栏。练习中点击即可模拟打开，不会访问商店。'},
 ...threadSwitch(panel),
 {view:'review',body:queue[0].body.replace('请通过私信提交测试结果，录屏可选。','请在原帖回复测试结果，录屏可选。').replace(/\bV1\b/g,'V2'),target:'#reviewTitle',read:true,title:'已回到工作台的审阅队列',tip:'这里模拟联络员改稿后重新送审。核对「萤火地图 · 回复 #2」和正文里的「原帖」。实际点击待审稿会优先复用已打开的工作台。'}];
}
function loadRole(){
 storeKey=identity+':'+(ctx.liaison?'liaison':'voter');
 state=stateFor(storeKey);
 state.seen=true;
 save();
}
function save(){
 // Persist step numbers only. Practice input dies with the modal.
 try{localStorage.setItem(storeKey,JSON.stringify({...state,records:[...state.records]}))}catch{}
 markSeen(true);
}
function pageEntry(){
 if(surface!=='web')return null;
 const selectors=chapter===3?['#accountTools:not([open]) > summary','#extensionStoreOpen']:[
  '#sectionNav [data-view="'+views[chapter]+'"]',
  '#nav .workspace-link[data-section="'+sectionFor[views[chapter]]+'"]'
 ];
 for(const selector of selectors){
   const target=document.querySelector(selector);
   if(target&&!target.hidden&&target.getClientRects().length)return target;
 }
 return null;
}
function locate(){
 const target=pageEntry();
 if(!target)return;
 leave();
 target.focus({preventScroll:true});
 target.scrollIntoView({block:'nearest',inline:'nearest'});
 target.classList.add('st-entry-highlight');
 target.addEventListener('blur',()=>target.classList.remove('st-entry-highlight'),{once:true});
}
function menu(end=false){
 stopAnimation();mode='menu';folded=false;
 $('tip').hidden=$('spot').hidden=$('mini').hidden=$('cover').hidden=true;
 stage.inert=true;
 const count=state.done.length;
 const recommended=state.current?.chapter??preferred;
 const tip=ctx.liaison?'联络员可以调整事项。模拟表态不计票，留言可单独提交。':
  role==='unknown'?'这是模拟委员视角，正式评审以已登录账号的权限为准。':
  '委员路线包含联络员切换事项的示范，正式操作以登录权限为准。';
 const resume=!!state.current&&!end;
 const entry=step&&pageEntry();
 const label=chapter===3?(entry?.matches('summary')?'帮助与账号':'安装/更新扩展'):
  entry?.matches('.workspace-link')?sectionNames[sectionFor[views[chapter]]]:titles[chapter][0];
 const locateButton=entry?'<button class="st-link" data-act="locate">退出并标出「'+label+'」入口</button>':'';
 directory.hidden=false;
 directory.innerHTML=`<div class="st-scroll${end?' st-finish':''}">
  <div class="st-row"><span class="st-label">SPARK PROGRAM · 实景练习</span><button data-exit class="st-link st-x" aria-label="退出教程" title="退出教程（Esc）">×</button></div>
  <h2 tabindex="-1">${end?(count===4?'四章练习都完成了':'本次练习结束，可以补练其他章节'):'委员新手教程'}</h2>
  <div class="st-row"><span class="st-kicker">${ctx.liaison?'联络员':'委员'}练习 · ${count}/4 已完成</span>
  ${role==='liaison'?'<button data-act="role" class="st-link">体验'+(ctx.liaison?'委员':'联络员')+'视角</button>':''}</div>
  <p>练习使用虚构提案，不会提交真实评审。${tip}</p>
  ${titles.map(([name,goal],i)=>`<button class="st-chapter${i===recommended?' st-recommended':''}" data-go="${names[i]}">
   <b>0${i+1}</b><span><strong>${views[i]?sectionNames[sectionFor[views[i]]]+' → ':''}${name}</strong><small>${goal}</small></span>
   <span>${state.done.includes(i)?'✓ 完成':i===recommended?'推荐起点':'进入 ›'}</span></button>`).join('')}
  <div class="st-row st-demos">重看事项切换<button data-demo="0" class="st-link">工作台</button><button data-demo="3" class="st-link">扩展侧栏</button></div>
  <small>仅在本机记录进度。关闭练习后不会保留输入的文字。</small>
  <div class="st-start"><button class="st-primary" data-go="${names[recommended]}" data-start>${resume?'继续练习':count===4?'再练一次':'开始练习'} · ${titles[recommended][0]}</button>${locateButton}</div>
 </div>`;
 directory.querySelector('h2').focus({preventScroll:true});
}
directory.onclick=e=>{
 const b=e.target.closest('button');
 if(!b)return;
 if(b.hasAttribute('data-exit'))return leave();
 if(b.dataset.act==='locate')return locate();
 if(b.dataset.act==='role'&&role==='liaison'){
   ctx.liaison=!ctx.liaison;
   ctx.note=ctx.comment=ctx.panelNote='';
   loadRole();step=null;prevSurface='';
   screen.replaceChildren();menu();return;
 }
 if(b.dataset.demo){
   chapter=Number(b.dataset.demo);
   return go(chapter,route().findIndex(s=>s.beforeSwitch));
 }
 if(b.dataset.go){
   const c=names.indexOf(b.dataset.go);
   if(c<0)return;
   const n=b.hasAttribute('data-start')&&state.current?.chapter===c?state.current.pos:0;
   if(step&&step===sequence[pos]&&b.hasAttribute('data-start')&&state.current&&chapter===c&&pos===n){
     directory.hidden=true;directory.replaceChildren();stage.inert=false;mode='';paint();refresh(true);return;
   }
   go(c,n);
 }
};

shadow.innerHTML=`<div id="spot" hidden></div>
<section id="tip" aria-label="离线引导" aria-live="polite">
 <div class="row"><span id="chapter"></span><span class="space"></span><span id="role"></span><button class="link" id="shrink" title="暂时收起引导，查看完整页面" aria-label="收起引导">−</button><button id="exit" class="link" title="退出教程（Esc）" aria-label="退出教程">×</button></div>
 <div class="meter" id="meter"></div><h2 id="title" tabindex="-1"></h2><p id="words"></p><p id="feedback" hidden></p>
 <div id="extras"></div><div id="tools" class="row"><button class="link" id="catalog">目录</button><button class="link" id="back">上一步</button>
 <button class="link" id="skip">跳过</button><button class="link" title="重新定位这一步的操作位置" id="instruction">点击高亮处</button><button id="continue" class="primary">继续</button></div>
</section><button id="mini" hidden>离线练习 · 继续引导</button><div id="cover" hidden></div>
<svg id="pointer" viewBox="0 0 24 30" hidden><path d="M2 2v23l6-6 5 10 5-2-5-10h9Z" fill="white" stroke="#172312" stroke-width="1.8"/></svg>`;
function confirmSwitch(){
 mode='confirm';$('cover').hidden=false;$('tip').hidden=$('spot').hidden=true;
 $('cover').innerHTML=`<div id="confirmBox" role="alertdialog" aria-label="确认切换评审事项"><h3>离线工作台提示</h3><p>${encode(step.confirm)}</p><div class="row"><span class="space"></span><button id="cancel">取消</button><button id="yes" class="primary">确定</button></div></div>`;
 $('cancel').onclick=()=>{go(chapter,pos);feedback('已取消，仍在第 1 轮。可以重新选择。')};
 $('yes').onclick=()=>next();$('yes').focus({preventScroll:true});
}

function next(skip=false){
 const key=chapter+':'+pos;
 const marks=state.records;
 if(!skip)marks.add(key);
 if(pos+1<sequence.length)return go(chapter,pos+1);
 state.current=null;
 if(!done().includes(chapter)&&sequence.every((s,i)=>marks.has(chapter+':'+i)))done().push(chapter);
 save();
 if(chapter===3){menu(true);return}
 go(chapter+1,0);
}
function previous(){if(pos>0)go(chapter,pos-1);else if(chapter>0)go(chapter-1,-1)}
function noteKey(){return chapter===3?'panelNote':chapter===2?'comment':'note'}
function go(c,n){
 stopAnimation();mode='';folded=false;
 directory.hidden=true;directory.replaceChildren();stage.inert=false;
 chapter=c;sequence=route();pos=n<0?sequence.length-1:n>=sequence.length?0:n;
 state.current={chapter,pos};
 step=sequence[pos];roleView=ctx.liaison||!!step.liaisonOnly;
 $('cover').hidden=true;$('cover').replaceChildren();
 const view=step.view||['meeting-items','meetings','review','panel'][chapter];
 const old=prevSurface===view;
 const accountOpen=q('#accountTools')?.open??(innerWidth>740);
 const offsets=old?[...screen.querySelectorAll('[id]')].filter(el=>el.scrollTop||el.scrollLeft).map(el=>[el.id,el.scrollTop,el.scrollLeft]):[];
 prevSurface=view;
 const isPanel=view==='panel';
 stage.classList.toggle('in-panel',isPanel);
 const css=isPanel?'panelCSS':'webCSS';
 if(stage.dataset.source!==css){root.adoptedStyleSheets=[sheet(layout[css]),skin];stage.dataset.source=css}
 if(isPanel)screen.innerHTML=thread+step.body;
 else {
 screen.innerHTML=layout.nav+`<section class="view active" id="view-${view}">${step.body}</section></main></div>`;
 // Only the three workspaces used by these lessons need simulated secondary controls.
 const section=sectionFor[view];
 q('#nav [data-section="'+section+'"]').classList.add('active');
 const tabs={
   desk:[['overview','待办'],['tasks','任务管理']],
   meeting:[['meeting-items','上会项目'],['meetings','会议纪要']],
   reply:[['draft','AI 起草'],['review','审阅队列'],['templates','回复模板']]
 };
 q('#sectionNav').innerHTML=tabs[section].map(([id,name])=>
  `<button class="nav-item${id===view?' active':''}" data-view="${id}">${name}</button>`).join('');
 q('#sectionTitle').textContent=sectionNames[section];
 q('#accountTools').open=accountOpen||step.target==='#extensionStoreOpen';
 if(section==='reply')q('#sectionNav [data-view=review]').append(q('#reviewNavBadge'));
 q('#userBadge').textContent=roleView?'liaison · 联络员':'maple · 委员';
 if(q('#reviewPendingTab')?.textContent.includes('（0）'))q('#reviewNavBadge').hidden=true;
 }
 for(const link of screen.querySelectorAll('a')){link.removeAttribute('target');link.setAttribute('href','#')}
 if(!old)stage.scrollTo(0,0);
 for(const [key,y,x] of offsets)root.getElementById(key)?.scrollTo(x,y);
 main=q(step.target);field=q(step.input);destination=q(step.action);disagree=q(step.disagree);dragged=false;
 if(!main)throw Error('缺少定位元素 '+step.target);
 if(field)field.value=ctx[noteKey()];
 if(step.selectText)destination.disabled=true;
 if(step.choose&&destination)destination.disabled=true;
 paint();refresh(true);save();
}
function paint(){
 $('mini').hidden=!folded||!!mode;
 $('tip').hidden=$('spot').hidden=folded||!!mode;
 $('role').className=roleView?'host':'';
 $('role').textContent=step.liaisonOnly&&!ctx.liaison?'联络员演示':roleView?'联络员':'委员';
 $('chapter').textContent='离线 · '+titles[chapter][0]+'　'+(pos+1)+' / '+sequence.length;
 $('title').textContent=step.title;$('words').textContent=step.tip;
 $('meter').innerHTML=sequence.map((_,i)=>'<i class="'+(i===pos?'now':i<pos?'past':'')+'"></i>').join('');
 $('feedback').hidden=true;$('feedback').textContent='';$('extras').replaceChildren();
 $('back').disabled=chapter===0&&pos===0;
 $('continue').hidden=!step.read;$('instruction').hidden=!!step.read;
 $('continue').textContent=pos===sequence.length-1&&chapter===3?'完成练习':step.beforeSwitch?'看切换位置':'继续';
 $('instruction').textContent=step.choose?'展开下拉框':step.input?'输入意见':step.selectText?'拖选正文':'点击高亮处';
 const add=(id,label,fn)=>{const b=document.createElement('button');b.id=id;b.textContent=label;b.onclick=fn;$('extras').append(b)};
 if(step.sample)add('sample','填入示例',()=>{
  if(step.choose&&!chosen()){feedback('先选择「'+step.choose+'」，再填写。');point(main,true);return}
  field.value=step.sample;field.dispatchEvent(new Event('input',{bubbles:true}));point(destination,true);
 });
 if(step.selectText)add('drag','看拖选演示',demoDrag);
 if(step.target==='.mi-opinion-week'||step.target==='.execution > .accent')add('replay','回看上下两个位置',showBoth);
 $(folded?'mini':'title').focus({preventScroll:true});
}
function stopAnimation(){anim++;$('pointer').hidden=true}
function feedback(text='',good=false){
 $('feedback').textContent=text;$('feedback').className=good?'good':'';
 $('feedback').hidden=!text;place();
}
function bounds(el){
 let {left,top,right,bottom}=el.getBoundingClientRect();
 for(let p=el.parentElement;p&&p!==stage;p=p.parentElement){
  const css=getComputedStyle(p),r=p.getBoundingClientRect();
  if(css.overflowY!=='visible'&&r.height){top=Math.max(top,r.top);bottom=Math.min(bottom,r.bottom)}
  if(css.overflowX!=='visible'&&r.width){left=Math.max(left,r.left);right=Math.min(right,r.right)}
 }
 const header=q('.topbar');
 if(header&&getComputedStyle(header).position==='sticky'&&!el.closest('.sidebar,.topbar,dialog')){
 const edge=header.getBoundingClientRect().bottom;
 if(edge<innerHeight*.5)top=Math.max(edge,top);
 }
 return {left:Math.max(0,left),top:Math.max(0,top),right:Math.min(innerWidth,right),bottom:Math.min(innerHeight,bottom)};
}
function point(el,scroll=false,soft=false){
 if(!el)return;
 aim?.removeAttribute('data-spotlight');aim=el;aim.setAttribute('data-spotlight','');
 if(scroll){
 const r=el.getBoundingClientRect(),v=bounds(el);
 const off=v.bottom-v.top<Math.min(r.height-1,innerHeight*.66)||v.right-v.left<r.width-2;
 if(off||soft)el.scrollIntoView({block:'center',inline:'nearest',behavior:soft&&!matchMedia('(prefers-reduced-motion: reduce)').matches?'smooth':'instant'});
 }
 place();schedule();
}
function schedule(){if(!idle)idle=requestAnimationFrame(()=>{idle=0;place()})}
function place(){
 if(folded||mode||!aim?.isConnected)return;
 const spot=$('spot'),tip=$('tip'),w=stage.classList.contains('in-panel')?innerWidth:stage.clientWidth,h=innerHeight;
 const r=bounds(aim),pad=5;
 const visible=r.right>r.left&&r.bottom>r.top;
 spot.hidden=!visible;
 if(!step.read){
  if(!visible&&$('instruction').textContent!=='定位操作位置'){
   $('instruction').dataset.old=$('instruction').textContent;$('instruction').textContent='定位操作位置';
  }else if(visible&&$('instruction').textContent==='定位操作位置')$('instruction').textContent=$('instruction').dataset.old||'点击高亮处';
 }
 const x=Math.max(2,r.left-pad),y=Math.max(2,r.top-pad),end=Math.min(w-2,r.right+pad),bottom=Math.min(h-2,r.bottom+pad);
 Object.assign(spot.style,{left:x+'px',top:y+'px',width:Math.max(1,end-x)+'px',height:Math.max(1,bottom-y)+'px'});
 const gap=16,margin=11;
 const lockLeft=stage.classList.contains('in-panel')&&w-390>=tip.offsetWidth+gap+margin;
 const a=tip.offsetWidth,b=Math.min(h-24,tip.scrollHeight+2);
 let top=(y+bottom-b)*.5,left=(x+end-a)*.5,max=h-24;
 if(!visible){left=w-a-margin;top=h-b-margin}
 else if(step.selectText&&x>a+gap+margin&&w>=1030){left=margin;top=margin}
 else if(lockLeft)left=w-390-gap-a;
 else if(end+gap+a+margin<=w)left=end+gap;
 else if(x-a-gap>=margin)left=x-a-gap;
 else {
  const up=y-gap-margin,down=h-bottom-gap-margin;
  if(down>=b||down>=up){top=bottom+gap;max=down}
  else {max=up;top=y-gap-Math.min(max,b)}
  if(max<107){max=h-24;top=y+bottom>h?margin:h-b-margin}
 }
 tip.style.maxHeight=Math.max(105,max)+'px';
 const clamp=(n,min,max)=>Math.min(Math.max(n,min),Math.max(max,min));
 tip.style.left=Math.round(clamp(left,margin,w-a-margin))+'px';
 tip.style.top=Math.round(clamp(top,margin,h-tip.offsetHeight-margin))+'px';
}
function chosen(){return !step.choose||main.selectedOptions[0]?.textContent.trim()===step.choose}
function refresh(initial=false){
 $('feedback').hidden=true;$('feedback').textContent='';
 const ready=chosen(),filled=!field||!!field.value.trim();
 if(step.choose){
  if(q('.mi-scene-hint'))q('.mi-scene-hint').textContent=main.value==='milestone'?'':'当前仍按「阶段性交付评审」评审。确认后所有委员同步切换。';
  if(q('#reviewCommentLabel')){
    q('#reviewCommentLabel').textContent=ready?'批注内容':'修改说明';
    q('#reviewCommentHint').textContent=ready?'保存讨论意见，不修改正文。需要采纳时再选择替换或改写。':'请核对用途。仅讨论可以保留原文。';
  }
  if($('sample'))$('sample').disabled=!ready;
 }
 if(field){
 ctx[noteKey()]=field.value;
 if(q('#panelNote')&&ctx.liaison){const follow=q('#follow'); follow.disabled=filled;follow.textContent=filled?'已锁定':'跟随 Talk';follow.setAttribute('aria-pressed',String(!filled))}
 }
 if(destination)destination.disabled=!ready||!filled||!!step.selectText&&!dragged;
 if(disagree&&disagree.checked){
  feedback('这里还有待核对的批注。请取消「同意草稿」，再完成审阅。');point(disagree,true);return;
 }
 const focus=!ready?main:!filled?field:destination&&!destination.disabled?destination:main;
 if(destination)$('instruction').textContent=!ready?'选择「'+step.choose+'」':!filled?'填写意见':step.selectText&&!dragged?'拖选正文':'点击高亮按钮';
 point(focus,initial||focus!==destination||!field);
 if(!initial&&!ready&&step.choose)feedback('这次请选择「'+step.choose+'」。');
 if(!initial&&step.choose&&ready&&!field)feedback('还未生效。请点「切换事项」并确认。',true);
 if(!initial&&step.selectText&&dragged)feedback('已选中「私信」，现在点「添加批注」。',true);
 if(field&&filled&&!initial&&focus===destination){
  const r=bounds(focus);
  if(r.bottom-r.top<12)point(focus,true);
 }
}
function syncSelection(){
 if(!step?.selectText||mode||folded||!main.isConnected)return;
 const sel=selection();
 const correct=sel&&has(main,sel.anchorNode)&&has(main,sel.focusNode)&&sel.toString().trim()===step.selectText;
 if(dragged!==!!correct){dragged=!!correct;refresh()}
}
function demoDrag(){
 stopAnimation();const ticket=anim;
 point(main,true);
 const node=main.firstChild,from=node.data.indexOf(step.selectText),to=from+step.selectText.length;
 if(from<0)return;
 const xAt=k=>{let a=document.createRange();a.setStart(node,k);a.collapse(true);return a.getBoundingClientRect()};
 const cursor=$('pointer'),sel=selection();
 const start=performance.now();sel.removeAllRanges();dragged=false;
 const draw=now=>{
 if(ticket!==anim||signal.aborted)return;
 const time=matchMedia('(prefers-reduced-motion: reduce)').matches?1:Math.min(1,(now-start)/1550);
 const fraction=Math.max(0,(time-.22)/.78)*step.selectText.length;
 const k=from+Math.floor(fraction),a=xAt(k),b=xAt(Math.min(k+1,to));
 cursor.hidden=false;
 cursor.style.left=(a.x+(b.x-a.x)*(fraction%1)+2)+'px';cursor.style.top=(a.y+a.height*.65)+'px';
 const range=document.createRange();range.setStart(node,from);range.setEnd(node,Math.min(k,to));sel.removeAllRanges();sel.addRange(range);
 if(time<1)requestAnimationFrame(draw);else{cursor.hidden=true;syncSelection()}
 };
 requestAnimationFrame(draw);
}
function showBoth(){
 stopAnimation();const ticket=anim;
 const upper=q(chapter===0?(ctx.liaison?'.mi-scene-edit':'.mi-opinions .execution-card .wm-line'):(ctx.liaison?'#panelScene':'.execution > .accent'));
 const lower=q(chapter===0?'.mi-opinion-buttons':'.execution-votes');
 feedback('① 上方是本轮事项。联络员切换后，全体委员进入新一轮。',true);point(upper,true,true);
 setTimeout(()=>{if(ticket!==anim||signal.aborted)return;feedback('② 下方是个人表态。这里的按钮由上方事项决定。',true);point(lower,true,true)},2300);
}
screen.addEventListener('submit',e=>e.preventDefault());
screen.addEventListener('pointerdown',e=>{if(step.selectText&&has(destination,e.target))e.preventDefault()});
screen.addEventListener('mousedown',e=>{if(step.selectText&&has(destination,e.target))e.preventDefault()});
document.addEventListener('selectionchange', syncSelection,{signal});
screen.addEventListener('input',e=>{if(e.target===field)refresh()});
screen.addEventListener('change',e=>{
 if(e.target===main&&step.choose){
  if(chosen()&&!destination)return next();
  refresh();
 }else if(e.target===disagree)refresh();
});
screen.addEventListener('click',e=>{
 const target=e.target;
 if(target.closest('a,button'))e.preventDefault();
 if(mode||folded)return;
 if(target.closest('#memberGuide,.tour-launch'))return menu();
 if(target.closest('.mi-opinion-jump button')&&!main.closest('.execution-card'))return point(main,true);
 if(target.closest('#accountTools > summary')&&step.target==='#extensionStoreOpen'){
   e.preventDefault();point(main,true);return;
 }
 if(target.closest('#reviewCommentCancel,#confirm button[value="cancel"]'))return previous();
 if(target===disagree||target.closest('#reviewApprovalControl')&&disagree)return;
 if(has(destination,target)){
  if(step.choose&&!chosen()||field&&!field.value.trim()||step.selectText&&!dragged)return refresh();
  if(step.confirm)return confirmSwitch();
  next();return;
 }
 if(has(main,target)){
  if(!step.read&&!step.selectText&&!step.choose&&!step.input){
    if(disagree?.checked)return refresh();
    e.preventDefault();next();
  }
  return;
 }
 if(has(field,target))return;
 for(const [selector,message] of Object.entries(step.wrong||{}))if(target.closest(selector)){
   e.preventDefault();feedback(message);return;
 }
 if(target.closest('summary'))return;
 if(target.closest('input,button,select,a,textarea,label')){
   e.preventDefault();feedback('这一步请先完成「'+step.title+'」。');point(aim,true);
 }
});
$('instruction').onclick=()=>{point(aim,true,true);if(aim.matches('select,textarea'))aim.focus({preventScroll:true})};
$('exit').onclick=leave;
$('back').onclick=previous;$('skip').onclick=()=>next(true);$('continue').onclick=()=>next();
$('catalog').onclick=()=>menu();$('shrink').onclick=()=>{folded=true;stopAnimation();paint()};
$('mini').onclick=()=>{folded=false;paint();refresh(true)};

window.addEventListener('resize',schedule,{signal});
root.addEventListener('scroll',schedule,true);
loadRole();
menu();
return ()=>{
  lifecycle.abort();
  stopAnimation();
  if(idle)cancelAnimationFrame(idle);
  root.replaceChildren();
};
}

function fireflyPractice(ctx) {
  const title='萤火地图', question='测试结果应该发在哪里？需要附上完整录屏吗？';
  const sample='建议在原帖回复测试结果，方便大家复核。录屏可选。';
  const decision='请在原帖回复测试结果，录屏可选。';
  const week='2026年12月16日 至 12月22日';
  const people=[
    ['river','回应问题','2026/12/22 14:01:32','原帖可以保留测试过程，建议在原帖回复。'],
    [ctx.liaison?'liaison':'maple',ctx.liaison?'':'回应问题','2026/12/22 14:02:15',ctx.escape(ctx.note||sample)]
  ];
  const card=(old=false,edit=false)=>`
    <div class="execution-card">
      <div class="wm-line"><strong>${edit?'本次评审事项':old?'阶段性交付评审':'日常项目跟进'}</strong>${old?'':'<span class="wm-meta">已手动指定</span>'}${edit?'<button class="execution-settings">跟进规则</button>':''}</div>
      ${edit?`<div class="mi-scene-edit"><select aria-label="调整评审事项"><option value="progress" ${old?'':'selected'}>日常项目跟进</option><option value="milestone" ${old?'selected':''}>阶段性交付评审</option><option value="final">最终交付评审</option></select><button type="button" disabled>切换事项</button></div><div class="mi-scene-hint wm-hint" role="status"></div>`:''}
      <div class="wm-line execution-focus"><strong>本轮事项</strong><a class="wm-link">#8</a><strong>追问</strong><span class="wm-meta">申请人提出问题</span></div>
      <div class="execution-posts" data-section="active"><div class="wm-source execution-post">
        <div class="execution-post-heading"><a class="wm-link">#8</a><strong>追问</strong><span class="wm-meta">待处理</span></div>
        <div class="execution-excerpt">${question}</div></div>
      </div>
      ${old?'':'<div class="wm-ready">建议 · 回应问题</div>'}
      <details data-section="evidence"><summary>查看依据与资金</summary><div class="wm-meta">立项总额待核对</div></details>
    </div>`;
  return {title,question,sample,decision,week,people,card};
}

function agenda(ctx) {
  const {title,question,sample,week,people,card}=fireflyPractice(ctx);
  const preview=!!ctx.liaison, submit=preview?'提交留言':'提交评审';
  const votes=['肯定与鼓励','提醒更新','回应问题','暂无沟通','关停项目'];
  const groups=[
    ['in_progress','In-Progress',[
      [title,'日常项目跟进 · 回应问题 · firefly · '+question,'待评审'],
      ['风向标','阶段性交付评审 · wind_lab · 已提交第一阶段测试报告','待讨论'],
      ['轻舟钱包 · 测试网体验优化','日常项目跟进 · 提醒更新 · skiff · 补充进度和下周计划','待评审'],
      ['海盐浏览器插件','最终交付评审 · salt · 仓库已更新，申请验收','待审阅']]],
    ['pending','Pending',[
      ['纸鹤 · 链上票据查询工具','crane · 申请人补充测试方案与工期','待评审'],
      ['Lighthouse · 节点健康监控','light · 新增运行成本估算','待评审'],
      ['微光日志','mist · 申请人已调整交付范围','待讨论']]],
    ['pre_review','预审项目',[
      ['一页读懂链上数据','leaf · 申请制作中文学习手册','待评审'],
      ['云帆 · 开源事件订阅器','sail · 首次提交申请','待评审']]]
  ];
  function draw(step){
    const old=step<2, open=step>0, selected=step>=3, done=step===4;
    const majority=done&&!preview, count=majority?2:1;
    const choices=old?['通过评审','待补充说明','关停并部分拨款','关停且不再拨款']:votes;
    const columns=groups.map(([key,label,rows],index)=>`
      <div class="mi-col" id="miCol-${key}"><h3>${label} <span id="miCount-${key}" class="muted">(${rows.length})</span></h3>
        <div id="mi-${key}" class="mi-list">${rows.map(([name,summary,tag],j)=>`
          <button type="button" class="mi-item" data-topic="${9001+index*10+j}"><strong>${name}</strong><small>${old&&name===title?summary.replace('日常项目跟进 · 回应问题','阶段性交付评审'):summary}</small>
          <span class="record-badges"><span class="tag">${majority&&name===title?'多数意见 · 回应问题':tag}</span></span></button>`).join('')}</div></div>`).join('');
    const reviews=old?'<li class="muted">暂无委员意见</li>':people.slice(0,done?2:1).map(([name,vote,date,note],i)=>`
      <li><strong>${name}${i?'（我）':''} · ${vote||'已留言'} · ${date}</strong><p class="pre-wrap">${note}</p></li>`).join('');
    return `<section id="cycleBar" aria-label="本期会议安排"><div class="cycle-line">
       <select aria-label="会议所属评审期"><option>本期 12/16 – 12/22</option></select><b>计划会议</b><span class="muted">2026-12-22 15:00 北京时间</span></div>
       ${preview?'<div class="cycle-line"><button>调整会议时间</button><button>临时取消会议</button><button>结束本期评审</button></div><button class="cycle-reconcile-open">跨周评审归并</button>':''}</section>
      <div class="toolbar">
        <div class="live-entry"><button type="button" id="liveEnter" class="live-enter">会议模式</button>
          <label class="live-opt"><input type="checkbox" class="check" id="liveLink" checked>联动原帖</label>
          <label class="live-opt" ${preview?'':'hidden'}><input type="checkbox" class="check" id="liveAuto">自动起草已就绪项目（可能计费）</label>
          <span id="liveHint" role="status">本周 · ${preview?'自动':'举手'}主持</span></div>
        <button id="miRefresh" class="primary">🔄 刷新上会项目</button><span id="miAgendaWeek" class="muted">素材周 · ${week}</span>
        <span id="miStatus" class="muted">最后分析：2026/12/22 13:50:00</span>
      </div>
      <div id="recordProgress" class="actions" aria-label="项目进度，可多状态重叠">
        <button class="active">全部项目 9</button>${majority?'<button>多数意见 · 回应问题 1</button>':''}<button>待评审 ${majority?5:6}</button><button>待讨论 2</button><button>待审阅 1</button>
      </div>
      <div class="mi-view-controls" role="group" aria-label="上会项目显示栏">
        <button type="button" data-mi-focus="all" aria-pressed="true" aria-controls="miLayout">全部</button>
        ${groups.map(([key,label])=>`<button type="button" data-mi-focus="${key}" aria-pressed="false" aria-controls="miCol-${key}">${label}</button>`).join('')}
        <button type="button" data-mi-focus="detail" aria-pressed="false" aria-controls="miDetailSlot">项目详情</button>
      </div>
      <div id="miLayout" class="mi-layout" data-focus="all"><div class="mi-lists">${columns}</div>
      <div id="miDetailSlot" class="mi-detail-slot"><aside class="mi-detail panel" id="miDetail" aria-label="上会项目详情">
        <div id="miDetailHeader" class="mi-detail-head" ${open?'':'hidden'}>
          <h2 id="miDetailTitle">${title}</h2>
          <div class="actions"><a id="miDetailTopic">打开原帖 ↗</a><button id="miDetailFloat" type="button">浮窗查看</button></div>
          <div id="miDetailFloors" class="mi-detail-floors" role="group" aria-label="相关楼层"><a>#8</a></div>
          <div id="miFollowControl" class="mi-follow-control" hidden><label class="inline-check"><input id="miFollowTalk" class="check" type="checkbox" checked> 跟随 Talk</label>
            <span id="miFollowStatus" role="status">等待切换到 Talk 帖子</span><a id="miFollowInstall">安装/更新扩展 ↗</a>
          </div>
        </div>
        <div id="miDetailBody" ${open?'data-topic="9001" data-quick="true" data-pre-review="false"':''}>${open?`
          <div class="mi-opinion-jump"><button type="button">写意见</button></div>
          <p class="muted">分类：In-Progress · 作者：firefly</p>
          <div class="mi-agreement-slot" hidden></div>
          <p class="mi-update"><a>申请人更新 #8</a> ${question}</p>
          <details><summary>项目记录 · 2 周</summary><p class="pre-wrap">${week} · 第 ${old?1:2} 轮</p></details>
          <section class="mi-opinions">${card(old,preview)}
            <div class="panel-head"><h3>委员会快速评审</h3><button type="button" class="mi-reload-opinions">刷新意见</button></div>
            <p class="muted mi-opinion-week">${week} · 第 ${old?1:2} 轮 · 供委员参考</p>
            <div class="mi-editor-head"><strong>${old?'阶段性交付评审':'日常项目跟进'} · #8</strong><span>项目 #9001 · ${week} · 第 ${old?1:2} 轮</span></div>
            <label class="mi-note-field">我的具体意见<textarea rows="3" maxlength="4000" class="mi-own-opinion">${done?people[1][3]:''}</textarea></label>
            <p class="mi-preview-hint" ${preview?'':'hidden'}>联络员本地预览，不计票、不保存。只有「提交留言」会发送具体意见。</p>
            <div class="mi-opinion-buttons">${choices.map((label,n)=>`<button type="button" aria-pressed="${selected&&(!done||!preview)&&n===2}">${label}</button>`).join('')}</div>
            <div class="mi-choice" ${selected&&(!done||!preview)?'':'hidden'}><label class="inline-check" hidden><input type="checkbox" class="check mi-lean"><span></span></label><strong aria-live="polite">${preview?'模拟表态 · ':'本票计为'}回应问题</strong></div>
            <label hidden>建议拨款（选填，比例按立项总额）<input class="mi-vote-budget" disabled></label>
            <div class="actions mi-preview-actions" ${preview?'':'hidden'}><button type="button" class="mi-preview-submit" ${selected&&!done?'':'disabled'}>提交评审</button><span class="muted mi-preview-status" role="status"></span></div>
            <div class="actions"><button type="button" class="primary mi-save-opinion${preview?' mi-submit-note':''}" ${selected?'':'disabled'}>${submit}</button>
              <span class="muted mi-opinion-status" role="status">${done?'已提交':selected&&!preview?'尚未提交':step===2&&preview?'已切换至「日常项目跟进」':''}</span></div>
            <p class="mi-tally muted" ${old?'hidden':''}>已提交 · 回应问题 ${count} 票 ｜ ${majority?'多数意见 · 回应问题':'未达两票'}</p>
            <ul class="mi-opinion-list" aria-label="委员意见">${reviews}</ul>${old?'':'<details class="mi-rounds"><summary>历次快速评审 · 1 轮</summary><p class="pre-wrap">第 1 轮 · 联络员调整评审事项：日常跟进</p></details>'}
            ${preview?'<button type="button" class="mi-restart">开启新一轮评审</button>':''}
          </section>`:'<p class="muted">单击左侧条目查看详情，双击直接打开帖子</p>'}</div>
      </aside></div></div>`;
  }
  return [
    {body:draw(0),target:'#mi-in_progress .mi-item[data-topic="9001"]',title:'单击「萤火地图」',tip:'在 In-Progress 栏找到它。单击看详情，双击会打开原帖。异步评审直接在详情里完成。',wrong:{'#liveEnter':'异步评审不用进入会议模式。单击项目名即可。','.mi-item':'这次练习跟进「萤火地图」，请看 In-Progress 栏。'}},
    {body:draw(1),target:'.mi-opinions .execution-card',title:'先核对上方的评审事项',tip:preview?'第 8 楼只问结果放哪里、是否需要录屏。当前却选了阶段性交付评审，先在上方纠正事项。':'第 8 楼问的是测试结果放哪里、是否需要录屏。上方却显示阶段性交付评审。遇到这种情况，先请联络员调整。',read:true,beforeSwitch:true},
    ...(preview?[{body:draw(1),target:'.mi-scene-edit select',choose:'日常项目跟进',action:'.mi-scene-edit button',title:'联络员切换评审事项',tip:'在详情上方选「日常项目跟进」，点旁边的「切换事项」。确认后所有委员进入第 2 轮，原有意见会归档。',liaisonOnly:true,confirm:week+' · 项目 #9001\n切换为「日常项目跟进」并开启第 2 轮？\n所有委员将同步切换。',wrong:{'.mi-opinion-buttons button':'这里是个人表态。请在上方「本次评审事项」处调整。','.mi-scene-edit button':'先在左边的下拉框选「日常项目跟进」。'}}]:[]),
    {body:draw(2),target:'.mi-opinion-week',title:'核对「委员会快速评审」的事项和轮次',tip:preview?'第 2 轮已开启。上方的事项决定所有人的评审选项，这里的按钮仅供联络员预览。':'点详情顶部的「写意见」可直接到这里。核对 12 月 16 日至 22 日第 2 轮，事项已换成日常项目跟进。',read:true},
    {body:draw(2),target:'.mi-opinion-buttons button:nth-child(3)',title:preview?'预览「回应问题」':'选择「回应问题」',tip:preview?'核对 12 月 16 日至 22 日第 2 轮。联络员可以试选，但模拟表态不计票。':'平时可以先写意见，也可以先选表态。这次练习先选「回应问题」，提交后才计票。',wrong:{'.mi-opinion-buttons button':'申请人希望委员会回答具体问题，请选「回应问题」。'}},
    {body:draw(3),target:'.mi-own-opinion',input:'.mi-own-opinion',sample,action:'.mi-save-opinion',title:`填写理由，点「${submit}」`,tip:preview?'写下建议和理由，点「提交留言」。「提交评审」只在本地预览。':'选中后仍显示「尚未提交」。练习中请写明结果发在哪里、录屏是否必需以及理由。',wrong:{'.mi-preview-submit':'这里仅预览。请使用「提交留言」。'}},
    {body:draw(4),target:'.mi-opinion-list li:last-child',title:'找到带「（我）」的记录',tip:preview?'核对自己的留言。上方仍是 1 票，联络员留言不计票。':'核对自己的表态和理由。上方票数反映委员意见，最终决议请到对应期的会议纪要查看。',read:true}
  ];
}

function minutes(ctx){
  const {title,week,card,decision,people}=fireflyPractice(ctx);
  const manager=!!ctx.liaison;
  const weeks=[
    ['2026-12-23','2026年12月23日 至 12月29日',5,0],
    ['2026-12-16',week,9,0],
    ['2026-12-09','2026年12月9日 至 12月15日',11,2],
    ['2026-12-02','2026年12月2日 至 12月8日',13,1],
    ['2026-11-25','2026年11月25日 至 12月1日',9,0],
    ['2026-11-18','2026年11月18日 至 11月24日',12,0],
    ['2026-11-11','2026年11月11日 至 11月17日',10,0],
    ['2026-11-04','2026年11月4日 至 11月10日',9,0],
    ['2026-10-28','2026年10月28日 至 11月3日',14,0],
    ['2026-10-21','2026年10月21日 至 10月27日',11,0],
    ['2026-10-14','2026年10月14日 至 10月20日',9,0]
  ];
  const raw=people.map(([name,vote,when,note])=>`<div class="wm-opinion"><strong>${name}</strong><span class="wm-vote">${vote||'仅具体意见'}</span><span class="wm-meta">${when}</span><div class="wm-text">${note}</div></div>`).join('');
  const prior=[
    [9002,'风向标','阶段性交付评审',1,'待补充说明','请补充两种网络环境下的对比数据。','已发布',2],
    [9001,title,'日常项目跟进',2,'回应问题',decision,'已起草',2],
    [9003,'轻舟钱包 · 测试网体验优化','日常项目跟进',3,'提醒更新','请补充本周进度和后续计划。','已发布',3],
    [9004,'海盐浏览器插件','最终交付评审',3,'通过并结项','验收材料已复核。','已发布',2],
    [9011,'纸鹤 · 链上票据查询工具','待定项目',1,'待定','等待补充测试方案。','已发布',2],
    [9012,'Lighthouse · 节点健康监控','待定项目',2,'暂无沟通','暂不需要再次回复。','无需回复',2],
    [9013,'微光日志','待定项目',1,'未决','需要进一步讨论交付范围。','待核对',2],
    [9021,'一页读懂链上数据','预审项目',1,'通过','请按模板补充提案。','已发布',2],
    [9022,'云帆 · 开源事件订阅器','预审项目',1,'待定','等申请人补充预算。','已发布',2]
  ];
  const current=[prior[0],prior[2],prior[4],prior[6],prior[8]].map(([id,name,phase,round])=>[id,name,phase,id===9002?1:round+1,'未决','等待本轮评审意见。','待核对',0]);
  const heads=['','项目 · 委员意见','决议 / 金额','决议说明','起草状态','操作'];
  function draw(step){
    const prev=step>0, open=step>1, history=step>2, which=prev?1:0;
    const list=weeks.map(([key,label,n,can],i)=>`<button data-week="${key}" class="${which===i?'active':''}" aria-pressed="${which===i}"><strong>${label}</strong><br><small>${n} 项 · ${can} 项可起草</small></button>`).join('');
    const details=`<div class="wm-detail">
      <div class="wm-line"><strong>${title}</strong><a class="wm-link">打开主帖 ↗</a></div>
      <div class="wm-hint">本期已有草稿，请到审阅队列查看</div>
      <div class="wm-text">${decision}</div>
      ${card()}
      <strong class="wm-label">委员原始意见（2）</strong><div class="wm-originals">${raw}</div>
      <details class="wm-history" data-section="history" ${history?'open':''}><summary>本周评审历史与草稿</summary>
        <div class="wm-text">2026-12-22 · 会议决议 · 回应问题 · ${decision}</div>
        <div>回复 #2 · 待审阅 0/3</div>
      </details>
    </div>`;
    function render([id,name,phase,round,vote,note,status,n]){
      const key=`topic-${id}`, active=id===9001&&open, pending=status==='待核对';
      return `<article class="wm-row${active?' is-open':''}" data-key="${key}">
        <div class="wm-grid">
          <input class="wm-select" type="checkbox" data-key="${key}" aria-label="勾选起草 · ${name}" disabled>
          <div class="wm-project"><button class="wm-toggle" type="button" title="查看委员原始意见和历史 · ${name}" aria-expanded="${active}"><span>${name}</span></button><div class="wm-meta">${phase} · 第 ${round} 轮 · ${pending?'评审中':'确认决议'} · ${n} 条意见</div></div>
          <div class="wm-choice"><strong>${vote}</strong>${id===9013&&n?'<span class="wm-hint">表态有分歧</span>':''}</div>
          <div class="wm-summary" title="${note}">${note}</div><div class="wm-state"><strong class="${pending?'wm-hint':''}">${status}</strong></div>
          <div class="wm-action">${manager?'<button class="wm-edit" aria-haspopup="dialog">编辑</button>'+(pending?'<button class="wm-confirm">核对</button>':''):''}</div>
        </div>
        ${active?details:''}
      </article>`;
    }
    const rows=prev?prior:current;
    const groups=[['in_progress','进行中 · In-progress',9000],['pending','待定 · Pending',9010],['pre_review','预审项目',9020]];
    const byPhase=groups.map(([key,name,start])=>{
      const section=rows.filter(([id])=>id>start&&id<start+10);
      return `<h4 class="wm-phase" data-phase="${key}">${name}（${section.length}）</h4>${section.map(render).join('')}`;
    }).join('');
    const schedule=manager?`<section id="weeklyCycle" aria-label="本期会议和补评"><div class="cycle-line"><b>${prev?'本期评审已结束':'计划会议'}</b><span class="muted">2026-12-${prev?'22':'29'} 15:00 北京时间</span>${prev?'':'<button>临时取消会议</button><button>调整会议时间</button>'}</div></section>`:'';
    const disabled=manager?'':'disabled';
    return `<div class="toolbar"><button id="newMeeting" ${disabled}>＋ 新建手动纪要</button>
      <button id="importMeetingText" type="button" aria-haspopup="dialog" ${disabled}>📥 导入纪要文本</button>
      <button id="importMeetings" ${disabled}>导入 JSON</button><button id="exportMeetings">导出全部 JSON</button></div>
    <div class="split">
      <section class="panel list-pane"><div id="meetingList" class="menu-list">${list}</div></section>
      <section class="panel editor-pane">
        <section id="weeklyPanel" aria-labelledby="weeklyHeading">
          <div class="week-head"><div><h2 id="weeklyHeading">委员会周纪要 · <span>${weeks[which][1]}</span></h2>
            <small id="weeklyCounts">${rows.length} 项 · 0 项可起草 · ${prev?1:5} 项待核对</small></div>
            <div class="week-tools"><button id="copyWeekMd" type="button">复制整周纪要 (MD)</button><button id="exportMeetingMd" type="button">下载完整 .md</button>
              <button id="weeklyReconcile" type="button" ${manager?'':'hidden'}>跨周评审归并</button><button id="weeklyRefresh">刷新纪要</button>
            </div></div>${schedule}
          <div class="actions week-actions"><button id="weeklyAll" disabled>全选可起草</button>
            <button id="weeklyGenerate" class="primary" disabled>批量生成草稿（0）</button><button id="weeklyReview">进入审阅队列 →</button></div>
          <details class="week-guide"><summary>各阶段决议选项</summary><p>已有明确结论，可直接「编辑」本周决议。选择「暂无沟通」会跳过起草。</p></details>
          <div id="weeklyMessage" role="status"></div>
          <div id="weeklyTable"><div class="wm-list"><div class="wm-grid wm-head">${heads.map(h=>`<span>${h}</span>`).join('')}</div>${byPhase}</div></div>
        </section>
        <details id="meetingEditor" ${manager?'':'hidden'}><summary>原始纪要与手动编辑</summary></details>
      </section>
    </div>`;
  }
  return [
    {body:draw(0),target:'#meetingList button[data-week="2026-12-16"]',title:'回到 12 月 16 日至 22 日',tip:'现在打开的是 12 月 23 日至 29 日。按刚才快速评审显示的评审期，在左侧选择上一期。',wrong:{'#meetingList button':'请核对评审期的起始日，这次是 12 月 16 日。','#weeklyReview':'这里会打开当前选中周的队列，请先切换到上一期。'}},
    {body:draw(1),target:'.wm-row[data-key="topic-9001"] .wm-toggle',title:'点「萤火地图」展开纪要',tip:'找到第 2 轮，横向看决议、决议说明和起草状态。行首复选框用于起草，点项目名才会展开详情。',wrong:{'.wm-toggle':'请展开「萤火地图」的第 2 轮。','.wm-edit':'查看意见不需要编辑，直接点项目名。'}},
    {body:draw(2),target:'.wm-detail .wm-originals',title:'对照委员原始意见',tip:'这里保留每个人的原话。汇总表确认的答复是「请在原帖回复测试结果，录屏可选。」遇到「待核对」时先等决议确认。',read:true},
    {body:draw(2),target:'.wm-detail .wm-history summary',title:'展开「本周评审历史与草稿」',tip:'核对这次决议对应的回复编号和审阅进度。「已起草」表示已有草稿，尚未公开发布。'},
    {body:draw(3),target:'#weeklyReview',title:'进入这一期的审阅队列',tip:'点顶部的「进入审阅队列 →」。队列会列出所选周的全部待审草稿，打开后还要核对项目名。',wrong:{'.wm-edit':'草稿已经生成，直接进入审阅队列即可。'}}
  ];
}

function review(ctx) {
  // Mirror the review section and comment dialog from static/index.html. No live handlers.
  const week='2026年12月16日 至 12月22日';
  const question='测试结果应该发在哪里？需要附上完整录屏吗？';
  const decision='请在原帖回复测试结果，录屏可选。';
  const author=ctx.liaison?'liaison':'maple';
  const note=ctx.escape(ctx.note||'建议在原帖回复测试结果，方便大家复核。录屏可选。');
  const sample='纪要写的是在原帖回复，这里写成了私信。请核对提交方式。';
  const hide=b=>b?' hidden':'',off=b=>b?' disabled':'';
  const meetingBody=`起草时的记录

申请人诉求 · 第 8 楼
${question}

会议决议
2026-12-22
委员会周纪要 · ${week}
结论：回应问题
轮次：2
日常项目跟进

本轮决议备注
${decision}

会前意见 · ${week}
river · 回应问题
原帖可以保留测试过程，建议在原帖回复。

会前意见 · ${week}
${author} · ${ctx.liaison?'仅具体意见':'回应问题'}
${note}`;
  const paragraphs=[
    ['@firefly 你好！','称呼 · 提案主帖','主帖申请人 @firefly'],
    ['感谢你同步萤火地图的测试进展。','申请人诉求 · 第 8 楼',question],
    ['请通过私信提交测试结果，录屏可选。','本轮决议备注',decision],
    ['Spark Program 委员会','模板署名','日常跟进']
  ];
  const draft=paragraphs.map(row=>row[0]).join('\n\n');
  const basis=`<details><summary>起草依据 · 综合整理（自动）</summary><p>口吻 联络员 · 署名 Spark Program 委员会 · 回应问题 · 先表态</p></details>`+
    paragraphs.map(([text,label,evidence],i)=>{
      const start=draft.indexOf(text);
      return `<div class="review-basis-row">
        <div class="review-basis-side"><div class="review-evidence-card"><div class="review-evidence-entry">
          <strong>${label}</strong><p class="review-basis-text">${evidence}</p>${i<2?'<a class="review-basis-link">打开原文 ↗</a>':''}
        </div></div></div>
        <p class="review-paragraph" data-start="${start}" data-end="${start+text.length}"${i===2?' id="reviewPracticeQuote"':''}>${text}</p>
      </div>`;
    }).join('');
  const dialog=`<dialog open id="reviewCommentDialog" class="comment-dialog" aria-labelledby="reviewCommentTitle">
  <form id="reviewCommentForm">
    <h3 id="reviewCommentTitle">添加批注</h3>
    <blockquote id="reviewCommentQuote">私信</blockquote>
    <label>批注用途
      <select id="reviewCommentKind">
        <option value="rewrite">按说明改写</option>
        <option value="replace">直接替换</option>
        <option value="note">仅讨论</option>
      </select>
    </label>
    <label><span id="reviewCommentLabel">修改说明</span><textarea id="reviewCommentText" required rows="4" aria-describedby="reviewCommentHint"></textarea></label>
    <p id="reviewCommentHint" class="comment-hint">采纳时将选段、少量上下文和修改说明发送给已配置的 AI，只改写选段。失败时保留原稿。</p>
    <p id="reviewCommentError" role="alert"></p>
    <div class="actions"><button type="button" id="reviewCommentCancel">取消</button><button type="button" id="reviewCommentSave" class="primary">保存批注</button></div>
  </form>
</dialog>`;
  function draw(state){
    const meeting=state!=='draft',editing=false;
    const reviewed=state==='reviewed',empty=state==='empty',done=reviewed||empty;
    const saved=state==='saved'||reviewed;
    const stage=saved||empty?'待改或复审':'待我审阅';
    const comment=`<article class="review-comment" data-comment-id="1">
      <small>#1 · ${author} · 2026/12/23 16:24:00</small>
      <button type="button" class="review-comment-quote" title="定位到正文">私信</button>
      <strong>仅讨论</strong><p>${ctx.escape(ctx.comment||sample)}</p>
      <div class="review-comment-actions">
        ${ctx.liaison?'<button type="button" class="comment-manual" data-manual-apply>手动采纳</button>':''}
        <button type="button">不采纳</button>
        ${reviewed?'':'<button type="button">编辑</button><button type="button" class="danger">删除</button>'}
      </div></article>`;
    return `  <details id="publicationWork">
    <summary id="publicationSummary"><strong>全部未办 · 1</strong><span class="muted">待起草 0　未发布 1</span></summary>
    <div id="publicationList"><section><strong>${stage} · 1</strong><button type="button"><span>#9001 萤火地图</span><small class="muted">${week} · 回复 #2 · 日常跟进 · ${stage}</small></button></section></div>
  </details>
  <div class="review-queue-tabs subtabs">
    <button id="reviewPendingTab" data-review-queue="pending" class="${reviewed?'':'active'}">待审阅（${done?0:1}）</button>
    <button id="reviewReviewedTab" data-review-queue="reviewed" class="${reviewed?'active':''}">已审阅（${done?1:0}）</button>
    <button id="reviewPublishedTab" data-review-queue="published">已发布（0）</button>
    <span class="muted">每位成员独立审阅；待审满 7 天后自动归入本人的已审阅列表。</span>
  </div>
  <div class="review-week-bar">
    <span class="muted">按评审期查看（周三至周二，北京时间）</span>
    <button id="reviewWeekPrev" type="button">← 上一周</button>
    <select id="reviewWeek" aria-label="选择要查看的周"><option value="*">全部评审期</option><option value="2026-12-23">2026年12月23日 至 12月29日（本周）</option><option value="2026-12-16" selected>${week}</option><option value="2026-12-09">2026年12月9日 至 12月15日</option></select>
    <button id="reviewWeekNext" type="button">下一周 →</button>
    <span id="reviewWeekInfo" class="muted"></span>
    <select id="publishedWeek" hidden aria-label="按实际发帖周筛选"></select>
    <label for="reviewCategory">帖子分类</label>
    <select id="reviewCategory" aria-label="按帖子标签分类筛选"><option value="">全部分类（${empty?0:1}）</option><option value="in_progress"${off(empty)}>In-Progress（${empty?0:1}）</option><option disabled>Pending（0）</option><option disabled>预审项目（0）</option></select>
  </div>
  <div class="review-header">
    <div class="review-title-box"><strong id="reviewCounter">${empty?"0 / 0":"1 / 1"}</strong><span id="reviewReplyCategory" class="tag"${hide(empty)}>In-Progress</span><span id="reviewLamp" role="status" data-color="${saved?'orange':'red'}"${hide(empty)}>${saved?'待处理批注 1 条':'等待审阅'} · ${reviewed?1:0}/3</span><small id="reviewVersion">${empty?"":"V1"}</small><span id="reviewTitle">${empty?"该周暂无待审草稿":"萤火地图 · 回复 #2 · 模板 日常跟进"}</span><button id="reviewFloat" type="button">项目浮窗</button><a id="reviewOpenOriginal" target="_blank" rel="noreferrer">打开原帖 ↗</a><a id="reviewPublishedLink" target="_blank" rel="noreferrer" hidden></a><span id="reviewPublicationCandidates" class="muted" hidden></span></div>
    <div class="review-actions">
      <span class="review-mode-group" id="reviewModeGroup"><button data-review-mode="all">全部对照</button><button data-review-mode="proposal">提案对照</button><button data-review-mode="meeting" class="${meeting?'active':''}">会议对照</button><button data-review-mode="draft" class="${meeting?'':'active'}">仅草稿</button></span>
      <button id="reviewAddManual">＋ 手动添加</button><button id="reviewPhrases">✎ 常用句式</button><button id="reviewPrev" disabled>← 上一份</button><label id="reviewApprovalControl"${hide(empty)} class="inline-check" title="只表态，不会完成审阅或跳到下一份"><input type="checkbox" class="check" id="reviewApprove">同意草稿</label><button id="reviewMark" class="primary"${off(empty)}>${reviewed?"↩ 退回我的待审":"✓ 完成审阅并继续"}</button><button id="reviewNext" disabled>下一份 →</button><button id="reviewDelete"${hide(empty)} class="danger">删除草稿</button><button id="reviewPublicationOpen" type="button"${hide(!reviewed)}>标记为已发布</button><button id="reviewClose">返回</button>
    </div>
  </div>
  <div id="publicationSchedule"${hide(empty)}>
    <span id="publicationState">${week} · ${stage}</span><span id="publicationDate" class="muted">明示同意 0 人</span>
    <form id="publicationPlan">
      <label>计划发帖（北京）<input type="date" id="publishOn"></label>
      <button type="submit">保存计划</button>
      <button type="button" id="clearPublishOn" disabled>清除</button>
      <small class="muted">仅提醒，不会自动发布</small>
    </form>
  </div>
  <div id="reviewPeers" class="review-peers"${hide(empty)}>${reviewed?'<span class="review-peer-mine">我的状态：完成审阅 · 2026/12/23 16:25:00</span>':''}<span class="muted">暂无其他成员完成明确审阅。</span></div>
  <div id="reviewEmpty" class="review-empty"${hide(!empty)}><strong>该周暂无待审草稿，可切换到全部评审期查看</strong><p class="muted">你仍可切换待审和已审阅列表，或点击「手动添加」放入新草稿。</p></div>
  <div class="review-panes mode-${meeting?'meeting':'draft'}" id="reviewPanes"${hide(empty)}>
    <div class="review-pane" id="reviewPaneProposal" hidden><h4>提案原文（Nervos Talk）</h4><div id="reviewProposal" class="review-body"></div></div>
    <div class="review-pane" id="reviewPaneDraft">
      <h4>回复草稿</h4>
      <div class="review-edit-actions"><button id="reviewEditMode" type="button"${off(done)}>${editing?'返回逐段对照':'编辑正文'}</button><button id="reviewSave" disabled>保存修改</button><button id="reviewApprovalRewrite" type="button" aria-haspopup="dialog" aria-controls="approvalDialog" hidden>核对立项并重写</button><button id="reviewNewRound" type="button"${hide(empty)}>提交新一轮审阅</button><button id="reviewCopyDraft" type="button"${hide(!reviewed)}>复制草稿</button><button id="reviewCommentAdd"${off(state!=='select'&&state!=='dialog')}>添加批注</button><button id="reviewApplyOpen" type="button" class="primary" aria-haspopup="dialog" aria-controls="reviewApplyDialog"${hide(!saved||!ctx.liaison)}>按批注修改</button><button id="reviewCommentsToggle" aria-controls="reviewCommentsPane" aria-expanded="true">${saved?"批注（1） · 1 待处理":"批注（0）"}</button><span id="reviewEditStatus" class="muted" role="status"></span></div>
      <p id="recordWarning" class="pre-wrap" role="status" hidden></p>
      <div class="review-editor-layout">
        <section id="reviewBasis" class="review-basis" aria-label="正文和逐段起草依据"${hide(editing)}>
          <div class="review-basis-header"><span>起草依据</span><span>正文</span></div>
          <div id="reviewBasisContent">${basis}</div>
        </section>
        <textarea id="reviewDraft" aria-label="编辑回复草稿正文" spellcheck="false" readonly${hide(!editing)}>${draft}</textarea>
        <aside id="reviewCommentsPane" aria-label="草稿批注"><div id="reviewComments">${saved?comment:"选中草稿中的文字，即可添加批注。"}</div><div id="roundHistory"></div></aside>
      </div>
    </div>
    <div class="review-pane" id="reviewPaneMeeting"${hide(!meeting)}>
      <h4>会议决议与委员意见</h4>
      <div id="reviewMeeting" class="review-body">${meetingBody}</div>
      <details id="reviewArchive" hidden>
        <summary>历史转写</summary>
        <select id="reviewMeetingSel" class="review-meeting-sel" aria-label="选择历史转写"></select>
        <div class="review-filter-row"><label class="inline-check"><input id="reviewFilterToggle" class="check" type="checkbox" checked> 只看本项目</label><input id="reviewFilterKw" placeholder="关键词（留空用项目名）"><span id="reviewFilterCount" class="muted"></span></div>
        <div id="reviewTranscript" class="review-body"></div>
      </details>
    </div>
  </div>
  <p class="muted review-hint">快捷键：选中正文后可添加批注 · Ctrl / ⌘ + S 保存 · Esc 返回起草页</p>
  <button id="reviewBackToTop" type="button" hidden>↑ 回到顶部</button>
`+(state==='dialog'?dialog:'');
  }
  const premature={
    '#reviewApprovalControl':'草稿把原帖写成了私信。请先保留异议，暂不勾选同意。',
    '#reviewMark':'先把需要核对的地方留给其他委员，再完成审阅。',
    '#reviewEditMode':'这次只提意见。直接拖选「正文」栏的文字即可，无需改稿。'
  };
  return [
    {body:draw('draft'),target:'#reviewModeGroup [data-review-mode="meeting"]',
      title:'点「会议对照」',tip:'先核对萤火地图和 12 月 16 日至 22 日这一期。切换到「会议对照」，把决议和草稿放在一起看。',
      wrong:{...premature,'[data-review-mode="proposal"]':'提案对照用于查看原帖，这一步请选「会议对照」。','[data-review-mode="draft"]':'仅草稿看不到完整的决议。请点「会议对照」。'}},
    {body:draw('select'),target:'#reviewPracticeQuote',selectText:'私信',action:'#reviewCommentAdd',
      title:'选中「私信」，点「添加批注」',tip:'决议要求在原帖回复。拖选「正文」里的「私信」两个字，再点草稿上方的「添加批注」。',
      wrong:{...premature,'.review-basis-side':'这是起草依据。请在「正文」栏中选中「私信」。'}},
    {body:draw('dialog'),target:'#reviewCommentKind',choose:'仅讨论',input:'#reviewCommentText',action:'#reviewCommentSave',sample,
      title:'选「仅讨论」，写下疑问',tip:'说明草稿和决议哪里不一致，然后点「保存批注」。这条意见会留给其他成员核对，正文保持原样。'},
    {body:draw('saved'),target:'#reviewMark',disagree:'#reviewApprove',
      title:'保留异议，完成审阅',tip:'批注已保存。「同意草稿」表示认可当前措辞。先保持未勾选，再点「完成审阅并继续」记录你的进度。',
      wrong:{'#reviewNewRound':'这里只需要完成自己的审阅，不需要提交新一轮。','#reviewApplyOpen':'请保留讨论意见，暂不修改草稿。','#reviewDelete':'草稿仍要留给其他成员审阅。'}},
    {body:draw('empty'),target:'#reviewReviewedTab',
      title:'去「已审阅」找回草稿',tip:'本期唯一的待审草稿移到了你的「已审阅」。点击这个标签，确认个人状态和批注。',wrong:{'#reviewPublishedTab':'完成审阅不会自动发帖。请打开「已审阅」。'}},
    {body:draw('reviewed'),target:'#reviewPeers .review-peer-mine',read:true,
      title:'核对「我的状态」',tip:'你的状态是「完成审阅」，批注仍待处理，草稿尚未发布。需要再审时，可点「退回我的待审」。'}
  ];
}

// Offline snapshots of panel.html, panel.js and proposal.js. No extension API or forum links.
function panel(ctx) {
  const liaison=!!ctx.liaison, identity=liaison?'liaison · 联络员':'maple';
  const note=ctx.escape(ctx.panelNote||'');
  const update='本周完成两组测试，已附步骤和截图。暂不申请阶段验收或拨款。';
  const first='阶段性交付评审', next='日常项目跟进';
  const heading=liaison?'申请人跟进':'待表决';
  const sample='测试步骤和截图都很清晰，便于复现，建议继续保持。';
  const launch='<button type="button" class="tour-launch" data-spark-tour="panel" aria-haspopup="dialog">新手教程</button>';
  const floor=(n,text='#'+n)=>'<a class="talk-floor" title="在 Nervos Talk 定位第 '+n+' 楼">'+text+'</a>';
  const tabs=(proposal=false)=>`<div id="panelTabs" role="tablist" aria-label="侧栏视图">
    <button type="button" role="tab" id="reviewTab" aria-selected="${!proposal}" aria-controls="main">我的评审</button>
    <button type="button" role="tab" id="proposalTab" aria-selected="${proposal}" aria-controls="proposalPane">提案详情</button></div>`;
  function header(project=false,dirty=false) {
    return tabs()+`<header>
       <div class="row"><button class="flat" id="home">${project?'‹ ':''}我的待办</button>${launch}<span class="space"></span><button id="follow" class="flat" aria-pressed="${!dirty}" ${dirty?'disabled':''}>${dirty?'已锁定':'跟随 Talk'}</button><button id="reload" class="flat">刷新</button></div>
       <div class="row meta" id="member"><span id="who">${identity}</span><span class="space" id="place">${project?'当前第 5 楼':'2026-12-23 起'}</span><button id="logout" class="flat">退出</button></div>
       <section id="room" aria-label="委员会会议"><div class="row"><button id="meet" class="primary">${liaison?'主持会议':'举手主持'}</button>
         <span id="chair">本周会议尚未开始</span><label id="linkLabel"><input id="link" type="checkbox" checked>联动原帖</label></div></section></header>`;
  }
  const login=`<header><div class="row"><button class="flat" id="home">Spark 委员会</button>${launch}<span class="space"></span><button id="reload" class="flat">刷新</button></div></header>
      <main id="main"><h1>连接委员会工作台</h1><p>请在工作台窗口中用已绑定的钱包签名。完成后可关闭窗口，直接在论坛旁评审。</p>
      <button class="primary" id="wallet">打开钱包登录</button>
      <p class="meta">侧栏使用当前 Chrome 的登录会话。若已登录仍无法连接，请确认使用同一浏览器配置并允许扩展访问工作台。</p></main>`;
  const notice=text=>`<div id="notice" role="status">${text}</div>`;
  const main=body=>`<main id="main" role="tabpanel" aria-labelledby="reviewTab">${body}</main>`;
  const footer=(text,off=false)=>`<footer id="actions"><button class="primary" ${off?'disabled':''}>${text}</button></footer>`;
  function tasks(saved=false) {
    const due=liaison||!saved;
    const item=liaison?`<div class="card followup current"><button id="wind"><span>风向标</span><small>当前帖子 · In-Progress · 需回复 · 仅跟进</small></button>${floor(5,'#5 申请人')}</div>`:
        '<button class="card current" id="wind">风向标<small>当前帖子 · In-Progress · 需回复 · 第 1 轮 · 申请人 #5</small></button>';
    return header()+(saved?notice('已提交 · 风向标 · '+(liaison?'仅留言':'计入肯定与鼓励')):'')+main(`
        <p class="meta">本期例会 · 2026-12-29 15:00 北京时间</p>
        <nav><button class="flat" aria-pressed="true">待办 ${due?2:1}</button><button class="flat" aria-pressed="false">全部项目</button><button class="flat" aria-pressed="false">已处理</button></nav>
        ${due?`<h2>${heading} · 1</h2>${item}`:''}
        <h2>待审稿 · 1</h2><button class="card" id="draft">萤火地图<small>2026-12-16 · 回复 #2 · 待审阅</small></button>`)+footer('继续当前帖子 →');
  }
  const agendaNote='<div class="agenda-note"><strong class="accent">需回复</strong></div>';
  function evidence(changed=false,editable=false,picked=false) {
    const select=`<div class="row"><select id="panelScene" aria-label="调整评审事项">${[next,first,'最终交付评审'].map((name,i)=>`<option value="${['progress','milestone','final'][i]}" ${name===(changed||picked?next:first)?'selected':''}>${name}</option>`).join('')}</select>
      <button id="switchScene" ${picked?'':'disabled'}>切换事项</button></div>`;
    return `<section class="box execution"><strong class="accent">${changed?next:first}</strong>
      ${changed?'<small>已手动调整</small>':''}${editable?select:''}
      ${changed?'<p class="meta">原建议 · 阶段性交付评审</p>':''}
      <div class="review-focus"><div class="row">本轮事项 ${floor(5)}<span class="brief-label">进度更新</span></div><p class="meta">申请人发布了新进展</p></div>
      <div class="brief-list review-list"><div class="review-item"><div class="row">${floor(5)}<span class="brief-label">进度更新</span><span class="review-state">待处理</span></div><div class="brief-text">${update}</div></div></div>
      <section class="update-agreement"><div class="schedule-head"><strong>更新约定</strong><span class="accent">已确认</span></div>
        <div class="schedule-row"><span class="meta">原约定</span><span>每周三 北京时间</span></div>
        <div class="schedule-row"><span class="meta">北京时间</span><span class="schedule-beijing">每周三</span></div>
        <div class="schedule-row"><span class="meta">首次更新</span><span>2026-12-09</span></div>
        <details><summary>查看依据与提醒模拟</summary><p class="meta">只读模拟 · 北京时间 · 不自动发送</p><p>上次更新　2026-12-23</p></details>
      </section>
      <details><summary>查看依据与资金</summary><section data-evidence-section="originals"><h2>原提案与跟进要求</h2><div class="brief-list"><div class="brief-row">${floor(1)}<span class="brief-text">每周三更新测试进展，另行申请阶段验收。</span></div></div></section></details></section>
      <div class="box applicant-brief">${floor(5,'#5 申请人更新')}<span class="brief-text">${update}</span></div>`;
  }
  const proposal=tabs(true)+`<section id="proposalPane" role="tabpanel" aria-labelledby="proposalTab">
    <div id="proposalControls"><select id="proposalPicker" aria-label="选择提案"><option>跟随当前 Talk</option><option>#9002 · 风向标</option></select>
      <div class="row"><small id="proposalTarget">当前 Talk · #9002 · 第 5 楼 · 只读</small>${launch}<button id="refreshProposal" class="flat link">刷新详情</button></div></div>
    <div id="proposalBody" tabindex="0" aria-label="提案资料"><h1>风向标</h1><p class="meta">In-Progress · @wind_lab · 第 1 轮</p>${agendaNote}${floor(1,'#1 主帖')}${evidence()}
      <h2>本轮委员意见</h2><p class="meta">2026-12-23</p><p class="meta">暂无委员意见</p><details><summary>项目记录 · 3 周</summary><p>每周三提交测试记录。</p></details>
    </div></section>`;
  const confirm=`<dialog open id="confirm"><form method="dialog"><h2 id="question">切换评审事项？</h2>
    <p id="info">#9002 · 2026-12-23 起 · 第 1 轮\n将「阶段性交付评审」切换为「日常项目跟进」，所有委员将进入新一轮评审。</p>
    <div class="row"><button value="cancel">取消</button><button class="primary" value="yes">确认</button></div></form></dialog>`;
  function project({changed=false,ask=false,choice=false,simulated=false,justChanged=false}={}) {
    const choices=changed?['肯定与鼓励','提醒更新','回应问题','暂无沟通','关停项目']:['通过评审','待补充说明','关停并部分拨款','关停且不再拨款'];
    const buttons=`<div class="execution-votes">${choices.map((name,i)=>`<button type="button" aria-pressed="${choice&&i===0}">${name}</button>`).join('')}</div>`;
    const hint=liaison?(simulated?'模拟完成 · 肯定与鼓励 · 未发送，不计票':choice?'模拟票向 · 肯定与鼓励':''):(choice?'本票计为肯定与鼓励':'仅留言不计票');
    const controls=buttons+`<div class="row" id="${liaison?'practiceHint':'preview'}"><strong class="accent" aria-live="polite">${hint}</strong></div>`;
    const ballot=liaison?`<section class="box practice" aria-label="委员评审预览"><h2>委员评审 · 仅预览，不计票</h2><p class="meta">选择和模拟金额仅在本页显示。下方留言可单独发送。</p>${controls}<button id="simulate" type="button" ${choice?'':'disabled'}>模拟提交评审</button></section>`:
        '<h2>我的表态</h2>'+controls;
    const typed=choice&&(!liaison||simulated)&&note;
    return header(true,choice&&!liaison||!!typed)+(justChanged?notice('已切换到「日常项目跟进」 · 第 2 轮'):'')+main(`
      <h1>风向标</h1><div class="row meta"><span>In-Progress · 第 ${changed?2:1} 轮${liaison?' · 仅跟进':''}</span>${floor(1,'#1 主帖')}</div>
      ${agendaNote}${changed?'<p class="warn">联络员调整评审事项：日常跟进</p>':''}
      ${evidence(changed,liaison,ask)}${ballot}
      <h2>${liaison?'联络员留言':'我的具体意见'}</h2>
      <section class="panel-voice" aria-label="个人语音输入"><div class="row">
        <button class="pv-mic" aria-pressed="false">语音输入</button><select aria-label="听写方式"><option>Gemini 实时</option><option>Win + H</option></select><button class="pv-polish">整理意见</button></div>
        <div class="row pv-tools"><button class="flat">麦克风授权与检测</button><button class="flat">Gemini 试音</button></div></section>
      <textarea id="panelNote" aria-label="${liaison?'联络员留言':'我的具体意见'}" maxlength="4000" rows="5" placeholder="记录理由、具体问题或建议">${typed||''}</textarea>`)+
      footer(choice&&!liaison?'提交第 2 轮评审':'提交留言',!typed&&(!choice||liaison))+(ask?confirm:'');
  }
  const locked='上面的事项决定整轮可用选项，下方按钮只表达个人意见。';
  return [
    {body:login,login:true,target:'#wallet',title:'模拟连接工作台',tip:'点「打开钱包登录」。这里直接进入离线练习，无需签名。正式使用时，侧栏与工作台需在同一浏览器配置下登录。'},
    {body:tasks(),target:'#wind',title:'从「'+heading+'」打开风向标',tip:'在侧栏点击风向标卡片，打开第 1 轮评审。点击楼层链接可以查看原帖。',wrong:{'#draft':'待审稿会跳到工作台。先处理风向标。','#meet':'平时可以直接异步评审，无需主持会议。','.talk-floor':'楼层链接用来定位原文，点击项目名进入评审。'}},
    {body:project(),target:'#proposalTab',title:'切到「提案详情」核对原话',tip:'你已经在「我的评审」里。上方写着阶段性交付评审，先去详情看看申请人第 5 楼到底说了什么。'},
    {body:proposal,target:'#reviewTab',title:'第 5 楼只是在更新进度',tip:'申请人明确说暂不申请验收或拨款。详情页只读，点左上「我的评审」回到原项目。',wrong:{'#proposalPicker':'这里只改变查阅的资料。切回「我的评审」核对当前轮次。'}},
    {body:project(),target:'.execution-votes',read:true,beforeSwitch:true,title:'先看下方的阶段评审选项',tip:liaison?'这里有「通过评审」，没有「肯定与鼓励」。下方只模拟投票，切换事项要回到卡片上部。':'这里没有「肯定与鼓励」。普通委员要请联络员核对事项，接下来看看联络员在上方如何调整。'},
    ...(liaison?[
      {body:project(),target:'#panelScene',choose:next,action:'#switchScene',liaisonOnly:true,title:'在上方切换本轮事项',tip:'联络员在「我的评审」上部改为「日常项目跟进」，再点旁边的「切换事项」。这一步会影响所有委员。',wrong:{'.execution-votes button':locked,'#proposalTab':'详情只读。请在「我的评审」上部调整。'}},
      {body:project({ask:true}),target:'#confirm button[value="yes"]',liaisonOnly:true,title:'核对项目和轮次再确认',tip:'确认后风向标将进入第 2 轮。如果已有旧表态和留言，系统会归档，委员需要重新评审。',wrong:{'#confirm button[value="cancel"]':'实际工作中有疑问时应取消。这里已核对第 5 楼，练习中请点确认。'}}
    ]:[]),
    {body:project({changed:true,justChanged:liaison}),target:'.execution > .accent',read:true,title:'核对第 2 轮的事项',tip:liaison?'这里已经变成「日常项目跟进」，项目分类仍为 In-Progress。接下来回到下方看按钮。':'回到委员视角。联络员已完成切换，重新打开后核对第 2 轮和「日常项目跟进」。'},
    {body:project({changed:true}),target:'.execution-votes button:first-child',title:liaison?'在下方预览「肯定与鼓励」':'在下方选择「肯定与鼓励」',tip:'原来的「通过评审」已换成日常跟进选项。申请人附上了两组可复现的测试，试试肯定与鼓励。',wrong:{'.execution-votes button':'这次要表扬具体进展。选「肯定与鼓励」。','#panelScene':locked}},
    ...(liaison?[{body:project({changed:true,choice:true}),target:'#simulate',title:'试一次「模拟提交评审」',tip:'联络员的选择只用于预览。先看模拟反馈，再单独写留言。'}]:[]),
    {body:project({changed:true,choice:true,simulated:liaison}),target:'#panelNote',input:'#panelNote',action:'#actions .primary',sample,title:liaison?'另写一句留言':'写明值得肯定的地方',tip:liaison?'模拟表态不会发出。写下具体意见，点底部「提交留言」，只会记录文字。':'确认「本票计为肯定与鼓励」。输入理由，再点底部「提交第 2 轮评审」。',wrong:{'#simulate':'只模拟不会发送留言，请用底部的「提交留言」。','.panel-voice':'练习不调用麦克风或 AI。可以直接打字。'}},
    {body:tasks(true),target:'#draft',title:'从「待审稿」回到工作台',tip:(liaison?'顶部写着「仅留言」，跟进任务仍保留。':'顶部显示「计入肯定与鼓励」。')+'点「萤火地图」，模拟复用工作台标签页，定位审阅队列中的草稿。',wrong:{'#wind':'这是刚处理的项目。找下方「待审稿」中的萤火地图。','#actions button':'这个按钮回到当前论坛帖子。要审阅草稿，请点「待审稿」下的卡片。'}}
  ];
}

// Static styles and frame markup from the approved offline practice. No live DOM is cloned.
const sectionIcons={
 desk:'M3 6l2 2 4-4M12 6h9M3 16l2 2 4-4M12 16h9',
 projects:'M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z M3 10h18',
 meeting:'M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z M7 3v4m10-4v4M3 10h18M8 15h3',
 reply:'M20 5H4a1 1 0 0 0-1 1v11a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1Z M3 6l9 7 9-7',
 funds:'M20 8V6a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V8H5a2 2 0 0 1-2-2M21 12h-6v4h6',
 more:'M5 12h.01M12 12h.01M19 12h.01'
};
const layout={
nav: String.raw`
<aside class="sidebar"><div class="brand"><span class="brand-dot"></span><div><strong>Spark Program</strong><small>Operations Workbench</small></div></div>
<nav id="nav" aria-label="主导航">
  ${Object.entries(sectionNames).map(([id,name])=>
   `${id==='projects'?'<span class="workspace-caption">按业务查找</span>':''}
   <button class="workspace-link" data-section="${id}">
    <svg aria-hidden="true" width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="${id==='more'?4:1.65}"><path d="${sectionIcons[id]}"/></svg>
    <span>${name}</span>${id==='reply'?'<i id="reviewNavBadge">待审 1</i>':''}
   </button>`).join('')}
</nav>
<details id="accountTools" class="sidebar-foot">
  <summary><span id="userBadge">maple · 委员</span><span>帮助与账号</span></summary>
  <div class="account-actions">
  <button type="button" id="memberGuide" data-committee-only data-spark-tour="auto" aria-haspopup="dialog">
    <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14"/></svg>新手教程
  </button>
  <a id="extensionStoreOpen" class="button-link" href="#"  rel="noopener noreferrer" aria-label="安装/更新扩展" data-committee-only><svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6V4a3 3 0 0 1 6 0v2h5v5h1a2.5 2.5 0 0 1 0 5h-1v5h-6v-1a2.5 2.5 0 0 0-5 0v1H3v-6h1a2.5 2.5 0 0 0 0-5H3V6z"/></svg>安装/更新扩展</a>
  <button id="logout" type="button">退出钱包登录</button></div>
</details></aside>
<div class="shell"><header class="topbar"><h1 id="sectionTitle">工作台</h1>
  <nav id="sectionNav" aria-label="当前工作区"></nav>
  <div class="top-actions"><span id="connection" class="badge">离线练习</span><button id="refresh">扫描新提案和更新</button></div>
</header><main>
`,
webCSS: String.raw`:host{color-scheme:dark;--bg:#1e2226;--side:#202428;--panel:#25282c;--panel2:#303338;--line:rgba(244,245,246,.16);--text:#f4f5f6;--muted:#b8bbc2;--accent:#8b7cff;--green:#baaefe;--blue:#c4bcff;--red:#ff7285;--amber:#ffd06a;--radius:12px}
*{box-sizing:border-box}
.stage{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 system-ui,"PingFang SC","Microsoft YaHei",sans-serif}
.sidebar{position:fixed;inset:0 auto 0 0;width:208px;background:var(--side);border-right:1px solid var(--line);padding:20px 14px 12px;display:flex;flex-direction:column;overflow:auto;z-index:5}
.brand{display:flex;gap:11px;align-items:center;padding:8px 8px 28px}
.brand-dot{width:9px;height:9px;margin:0 12px 11px 0;background:var(--accent);box-shadow:11px 0 var(--accent),0 11px var(--accent),11px 11px var(--accent)}
.brand div{display:grid}
.brand strong{font-size:16px}
.brand small{color:var(--muted);font-size:10px;letter-spacing:.6px}
#nav{display:flex;flex-direction:column;flex:1 0 auto;gap:5px;padding-bottom:14px}
.workspace-caption{margin:14px 10px 3px;padding-top:18px;border-top:1px solid var(--line);font-size:12px;color:var(--muted)}
#nav .workspace-link{display:flex;align-items:center;gap:12px;padding:12px 14px;min-height:46px;border-radius:9px;color:#d6d8de;background:none;border:none;font-size:15px;font-weight:550;white-space:nowrap}
#nav .workspace-link.active{background:#8b7cff23;color:var(--text);box-shadow:inset 3px 0 var(--accent)}
#nav .workspace-link.active svg{color:var(--blue)}
#nav [data-section=more]{margin-top:auto}
#reviewNavBadge{color:var(--blue);font:600 11px/17px system-ui,sans-serif;white-space:nowrap}
#accountTools{margin:0;padding:10px 4px;border-top:1px solid var(--line);color:var(--muted);font-size:12px}
#accountTools summary{display:flex;align-items:center;flex-wrap:wrap;gap:2px 6px;padding:6px;cursor:pointer;list-style:none;overflow-wrap:anywhere}
#accountTools summary::-webkit-details-marker{display:none}
#accountTools summary::after{content:"";display:block;width:6px;height:6px;margin:0 4px 3px auto;border:solid currentColor;border-width:0 1.5px 1.5px 0;transform:rotate(45deg)}
#accountTools[open] summary::after{margin-bottom:-3px;transform:rotate(225deg)}
#userBadge{color:var(--text);font-size:13px;font-weight:550;flex-basis:100%}
.account-actions{display:grid;gap:2px;margin-top:3px}
#accountTools :is(button,.button-link){display:inline-flex;align-items:center;gap:6px;min-height:34px;color:var(--muted);border:0;background:none;padding:6px;white-space:nowrap;font-weight:500;font-size:13px;text-decoration:none}
#accountTools svg{color:inherit}
#sectionNav{display:flex;flex-wrap:wrap;gap:0 18px}
#sectionNav .nav-item{display:flex;align-items:center;gap:6px;background:none;border:0;border-radius:0;color:var(--muted);padding:9px 1px;font-weight:600;white-space:nowrap}
#sectionNav .nav-item.active{color:var(--text);box-shadow:inset 0 -2px var(--accent)}
.shell{margin-left:208px;min-height:100vh}
.topbar{display:flex;gap:10px 18px;min-height:76px;align-items:center;flex-wrap:wrap;padding:12px 30px;border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--bg);z-index:4}
.topbar h1{margin:0;font-size:23px}
.topbar #refresh{border-radius:40px;font-size:13px;padding:8px 12px;border:1px solid #7c7e84;background:none;color:var(--text)}
.top-actions,.actions,.toolbar,.panel-head,.form-row{display:flex;align-items:center;gap:10px}
.toolbar{margin-bottom:16px}
.toolbar input{max-width:420px}
.top-actions{margin-left:auto;flex-wrap:wrap}
main{max-width:1500px;margin:auto;padding:28px 30px 80px}
.view{display:none}
.view.active{display:block}
.metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:18px}
.metrics.small{grid-template-columns:repeat(3,minmax(160px,240px))}
.metrics article{border:1px solid var(--line);background:linear-gradient(145deg,#181b23,#12151b);border-radius:var(--radius);padding:18px}
.metrics span{display:block;color:var(--muted);font-size:12px}
.metrics strong{display:block;font-size:34px;margin-top:7px;color:var(--green)}
.grid-2{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-bottom:18px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:18px;margin-bottom:18px}
.panel h2{font-size:15px;margin:0}
.panel-head{justify-content:space-between;margin-bottom:14px}
.stack{display:grid;gap:9px}
.item,.card{border:1px solid var(--line);background:var(--panel2);border-radius:11px;padding:13px}
.item{display:flex;justify-content:space-between;gap:14px;align-items:flex-start}
.item strong,.card h3{display:block;margin:0 0 3px;font-size:13px}
.item p,.card p{margin:0;color:var(--muted);font-size:12px;white-space:pre-wrap}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px}
.card .meta{display:flex;gap:6px;flex-wrap:wrap;margin-top:11px}
.badge,.tag{display:inline-flex;align-items:center;border:1px solid var(--line);border-radius:999px;padding:4px 9px;color:var(--muted);font-size:11px}
.tag.verified{color:var(--green);border-color:#4a6a2e}
.tag.conflict,.tag.failed{color:var(--red);border-color:#70404a}
.tag.pending,.tag.queued,.tag.ready,.tag.partial,.tag.needs_input{color:var(--amber);border-color:#6b5b34}
button,input,select,textarea{font:inherit}
button{border:1px solid var(--line);background:var(--panel2);color:var(--text);border-radius:9px;padding:8px 12px;cursor:pointer;font-weight:650}
button:hover{border-color:#596276}
button.primary{background:var(--accent);color:#12101f;border-color:var(--accent)}
button.danger{background:#3a2027;color:#ffb4be;border-color:#71404a}
button.wide{width:100%;padding:12px}
input,select,textarea{width:100%;border:1px solid var(--line);background:var(--bg);color:var(--text);border-radius:9px;padding:10px 11px;outline:none}
input:focus,select:focus,textarea:focus{border-color:#687386}
textarea{resize:vertical;min-height:220px;line-height:1.55}
textarea.short{min-height:100px}
textarea.medium{min-height:160px}
.output{min-height:480px}
.mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px}
label{display:grid;gap:6px;color:var(--muted);font-size:12px;margin-bottom:12px}
.form-row>*{flex:1}
.table-wrap{padding:0;overflow:auto}
table{border-collapse:collapse;width:100%;min-width:760px}
th,td{padding:12px 14px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:11px;color:var(--muted);letter-spacing:.5px;background:#11141a;position:sticky;top:0}
td small{color:var(--muted)}
tr:last-child td{border-bottom:0}
.task-title{font-weight:700}
.check{width:18px;height:18px;accent-color:var(--green)}
.subtabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:16px}
.subtabs button.active{background:#343b49;border-color:#657086}
.split{display:grid;grid-template-columns:280px 1fr;gap:18px}
.list-pane{padding:10px}
.editor-pane{min-width:0}
.menu-list{display:grid;gap:5px;max-height:70vh;overflow:auto}
.menu-list button{background:transparent;text-align:left;border-color:transparent;padding:10px}
.menu-list button:hover,.menu-list button.active{background:#252a35;border-color:var(--line)}
.link-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px}
.link-card{display:block;text-decoration:none;color:var(--text);border:1px solid var(--line);background:var(--panel);padding:18px;border-radius:var(--radius)}
.link-card strong{display:block;margin-bottom:6px}
.link-card span{color:var(--blue);font-size:12px;word-break:break-all}
.kb-pane{display:none}
.kb-pane.active{display:grid}
.muted{color:var(--muted)}
.compact-table{display:grid;gap:7px}
.compact-row{display:grid;grid-template-columns:110px 1fr 120px;gap:12px;padding:8px 0;border-bottom:1px solid var(--line)}
.compact-row:last-child{border:0}
.manual{margin-top:18px}
.facts{display:grid;gap:8px}
.facts div{display:flex;justify-content:space-between;border-bottom:1px solid var(--line);padding:9px 0}
.settings-panel{max-width:720px}
details{margin-top:12px;color:var(--muted)}
dialog{width:min(650px,calc(100vw - 30px));border:1px solid var(--line);border-radius:16px;background:var(--panel);color:var(--text);padding:22px}
dialog::backdrop{background:#000b}
.toast{position:fixed;right:24px;bottom:24px;max-width:620px;z-index:20;padding:14px 18px;background:#222733;border:1px solid #586174;border-radius:11px;box-shadow:0 18px 60px #000a;white-space:pre-wrap}
.empty{padding:30px;text-align:center;color:var(--muted)}
a{color:var(--blue)}
@media(max-width:1100px){
.sidebar{width:128px;padding:16px 8px 10px}
.brand{justify-content:center;padding:10px 0 22px}
.brand div{display:none}
#nav .workspace-link{flex-wrap:wrap;gap:2px 8px;padding:12px 9px;font-size:14px}
#nav #reviewNavBadge{margin-left:27px}
#accountTools :is(button,.button-link){padding:4px 0;font-size:12px;gap:3px}
.shell{margin-left:128px}}
@media(max-width:1000px){
.metrics{grid-template-columns:1fr 1fr}
.split,.grid-2{grid-template-columns:1fr}
.list-pane{max-height:260px}
.topbar,main{padding-left:18px;padding-right:18px}}
@media(min-width:741px) and (max-height:750px){
  .sidebar{padding-block:8px;overflow-y:auto}
  .brand{padding-block:4px 12px}
  #nav{padding-bottom:8px;gap:2px;flex:1 0 auto}
  #nav .workspace-link{padding-block:9px;min-height:40px}
  .workspace-caption{margin-block:6px 2px;padding-top:9px}
  #accountTools{padding-top:4px}
  #accountTools :is(button,.button-link,#memberGuide){padding-block:6px}
}
@media(max-width:740px){
.sidebar{position:static;width:auto;height:auto;padding:6px 10px 0;border:none;border-bottom:1px solid var(--line)}
.brand,.workspace-caption{display:none}
#nav{flex:none;flex-direction:row;gap:0;padding:0}
#nav .workspace-link{flex:1;flex-direction:column;justify-content:flex-start;gap:4px;padding:9px 0 7px;font-size:12px;min-width:0}
#nav .workspace-link.active{box-shadow:inset 0 -2px var(--accent)}
#nav [data-section=more]{margin:0}
#nav #reviewNavBadge{margin-left:0}
#accountTools{border:0;padding:0}
#accountTools summary{gap:6px;min-height:32px}
#accountTools summary::after{margin-left:1px}
#userBadge{flex:1;font-size:12px;color:var(--muted)}
.account-actions{display:flex;flex-wrap:wrap;gap:4px;justify-content:space-around;margin:0 0 6px}
#accountTools :is(button,.button-link){min-height:38px}
#sectionNav{order:3;width:100%;gap:0 14px}
#sectionNav .nav-item{padding:8px 1px;font-size:13px}
.shell{margin:0}
.topbar{position:static;min-height:auto;gap:6px 12px;padding:10px 12px}
.topbar h1{font-size:18px}}
@media(max-width:620px){
.metrics{grid-template-columns:1fr 1fr}
.top-actions .badge{display:none}
main{padding:18px 12px}
.compact-row{grid-template-columns:90px 1fr}
.compact-row>*:last-child{display:none}}

/* ===== 功能对齐桌面版新增组件 ===== */
.quick-add{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px}
.quick-add-btn{padding:6px 10px;font-size:12px;font-weight:600}
.batch-bar{display:flex;align-items:center;gap:10px;border:1px solid var(--line);background:var(--panel);border-radius:11px;padding:9px 12px;margin-bottom:12px}
.inline-check{display:inline-flex;align-items:center;gap:6px;color:var(--muted);font-size:12px;margin:0;cursor:pointer}
.inline-check .check{width:15px;height:15px}
.flex-spacer{flex:1}
.sel-col{width:34px}
.task-detail{margin-top:14px}
.task-detail .pre-wrap,.pre-wrap{white-space:pre-wrap;color:var(--muted);font-size:12px}
.board-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:8px;margin-bottom:12px}
.stat-card{border:1px solid var(--line);background:var(--panel2);border-radius:10px;padding:10px 12px}
.stat-card span{display:block;color:var(--muted);font-size:11px}
.stat-card strong{font-size:20px;color:var(--green)}
.wl-bar{display:flex;align-items:center;gap:10px;border:1px solid var(--line);background:var(--panel);border-radius:11px;padding:9px 12px;margin-bottom:14px}
.wl-bar select{width:auto;min-width:170px}
.wl-bar strong{font-size:12px}
.board-prefix{font-size:11px;font-weight:700;border-radius:6px;padding:2px 6px;margin-right:4px}
.board-prefix.wl{color:var(--amber);border:1px solid #6b5b34}
.board-prefix.official{color:var(--blue);border:1px solid #3c5480}
.board-prefix.prop{color:var(--green);border:1px solid #4a6a2e}
.board-prefix.non{color:var(--red);border:1px solid #70404a}
.res-table{display:grid;gap:6px;margin-bottom:12px}
.res-row{display:grid;grid-template-columns:auto 1.4fr 104px 56px 90px 1.6fr 1.4fr 1.6fr;gap:6px;align-items:center;border:1px solid var(--line);background:var(--panel2);border-radius:9px;padding:6px}
.res-row input,.res-row select{padding:6px 8px;font-size:12px;width:100%}
.res-talk{display:flex;gap:4px;align-items:center}
.res-talk button{padding:5px 8px;font-size:13px}
.res-talk small{white-space:nowrap}
.mi-view-controls{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 12px}
.mi-view-controls button[aria-pressed="true"]{color:var(--blue);border-color:var(--blue)}
.mi-layout{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,380px);gap:18px;flex:1;min-height:260px}
.mi-layout[data-focus]:not([data-focus="all"]){grid-template-columns:minmax(0,1fr)}
.mi-layout :is(.mi-lists,.mi-col,.mi-detail-slot)[hidden]{display:none}
.mi-lists{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;min-height:0}
.mi-layout:not([data-focus="all"]) .mi-lists{grid-template-columns:minmax(0,1fr)}
.mi-col{display:flex;flex-direction:column;min-width:0;min-height:0}
.mi-col h3{font-size:13px;margin:0 0 8px;color:var(--blue)}
.mi-list{display:grid;align-content:start;gap:6px;flex:1;min-height:0;overflow:auto;overflow-wrap:anywhere}
#miPreArchive{margin-top:16px;color:var(--muted);font-size:13px}
#miPreArchive summary{cursor:pointer;overflow-wrap:anywhere}
#miPreArchiveBody details{border-top:1px solid var(--line);padding:10px 0;color:var(--text)}
#boardPreReviewTools{flex-wrap:wrap}
#boardPreReviewTools[hidden]{display:none}
#boardPreReviewTools .inline-check{margin:0}
.mi-detail-slot{min-width:0;min-height:0;scroll-margin-top:95px}
.mi-opinions{border-top:1px solid var(--line);margin:14px 0;padding-top:10px}
.mi-opinions .panel-head h3{font-size:13px;margin:0;color:var(--text)}
.mi-opinions .panel-head button{font-size:11px}
.mi-opinion-week{font-size:11px;margin:0 0 6px}
.mi-own-opinion{min-height:78px}
.mi-opinion-buttons{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}
.mi-opinion-buttons button[aria-pressed="true"]{border-color:var(--blue);color:var(--blue)}
.mi-preview-hint{color:var(--blue);font-size:12px;line-height:1.6;margin:8px 0}
.mi-preview-actions[hidden],.mi-preview-hint[hidden]{display:none}
.mi-preview-actions{padding-bottom:12px;margin-bottom:12px;border-bottom:1px solid var(--line)}
.mi-opinion-list{list-style:none;padding:0;margin:8px 0 0;display:grid;gap:6px}
.mi-opinion-list li{background:var(--panel2);border-radius:6px;padding:7px 9px;overflow-wrap:anywhere;font-size:12px}
.mi-opinion-list p{margin:4px 0 0}

.mi-item{border:1px solid var(--line);background:var(--panel2);border-radius:9px;padding:8px 10px;text-align:left;overflow-wrap:anywhere}
.mi-item:hover{border-color:#596276}
.mi-item strong{display:block;font-size:12px}
.mi-item small{color:var(--muted);font-size:11px}
.mi-empty{padding:10px;color:var(--muted);font-size:12px}
.mi-detail{height:100%;margin:0;overflow:auto;overflow-wrap:anywhere}
.mi-detail-head{position:sticky;top:-18px;z-index:1;background:var(--panel);margin:-18px -18px 0;padding:12px 18px 9px;border-bottom:1px solid var(--line);display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px}
.mi-detail-head[hidden]{display:none}
.mi-detail-head .actions{flex-wrap:wrap;font-size:12px}
.mi-detail-floors,.mi-follow-control{flex-basis:100%;display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap;margin:0;font-size:12px}
.mi-detail-floors{max-height:58px;overflow:auto}
.mi-detail-floors[hidden],.mi-follow-control[hidden]{display:none}
.mi-detail-floors a{white-space:nowrap}
.mi-current-floor{font-weight:700}
.mi-detail .mi-update,.mi-detail .mi-weekly-line{font-size:13px;line-height:1.55;margin:6px 0}
.mi-detail .mi-update a,.mi-weekly-line a,.wm-source a{display:inline;white-space:nowrap;font-weight:600}
.wm-source{color:#d9e3f2;font-size:12px;line-height:1.55;white-space:pre-line;overflow-wrap:anywhere}
.wm-source + .wm-source{margin-top:5px}
.mi-follow-control .check{width:16px;height:16px;margin:0}
.mi-follow-control span{flex:1}

.mi-detail-head [role="status"]{flex-basis:100%;font-size:12px}
.mi-floating-detail .mi-detail{max-height:100dvh;height:100dvh;margin:0;border:0;border-radius:0}
.chain-preview{display:grid;gap:6px;max-height:340px;overflow:auto;margin-top:10px}
.chain-row{border:1px solid var(--line);background:var(--panel2);border-radius:9px;padding:8px 10px;font-size:12px}
.chain-row strong{font-size:12px}
.chain-row .muted{font-size:11px}
.chain-summary{display:flex;gap:10px;flex-wrap:wrap;align-items:center;border:1px solid var(--line);background:var(--panel2);border-radius:9px;padding:8px 10px;font-size:12px}
.chain-summary strong{color:var(--green)}
.mi-detail h2{font-size:15px;margin-top:0}
.mi-detail h3{font-size:12px;color:var(--muted);margin-bottom:4px}
.button-link{display:inline-block;text-decoration:none;border:1px solid var(--line);background:var(--panel2);color:var(--text);border-radius:9px;padding:8px 12px;font-weight:650}
.timeline-toolbar{flex-wrap:wrap}
.timeline-toolbar #timelineSearch{flex:1 1 220px;min-width:180px}
.timeline-toolbar #timelineLimit{width:72px;flex:0 0 72px;padding:8px 6px}
.timeline-toolbar button{white-space:nowrap;flex:none}
.timeline-toolbar #timelineFoldStatus{white-space:nowrap}
/* Tracking stays inside the workbench but can use the full width of a large display. */
main:has(#view-timeline.active){max-width:none}
#timelineTrackingPane [hidden],#trackingConfirm [hidden]{display:none}
.tracking-actions,.tracking-filters,.tracking-sync,.tracking-buttons,.tracking-field-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.tracking-actions button,.tracking-filters label{white-space:nowrap}
.tracking-actions .muted,#trackingStatusText,.tracking-sync{font-size:12px}
#openTrackingTools,#trackingStatusText{margin-left:auto}
.tracking-filters{margin-bottom:10px}
.tracking-filters input[type=search]{flex:1 1 245px;max-width:390px}
.tracking-filters select{width:auto;min-width:125px}
.tracking-sync{gap:4px 20px;margin-bottom:14px;font-variant-numeric:tabular-nums}
.tracking-wrap{max-height:72dvh}
.tracking-table{min-width:1120px;font-size:13px;border-collapse:separate;border-spacing:0}
.tracking-table :is(th,td){padding:10px;vertical-align:middle;font-variant-numeric:tabular-nums}
.tracking-table th{white-space:nowrap;z-index:1}
.tracking-table td:first-child{min-width:170px;max-width:clamp(185px,15vw,360px)}
.tracking-table td[data-field]{min-width:98px;overflow-wrap:anywhere}
.tracking-table td[data-field] small{padding:1px 6px;margin-top:3px;font-size:11px}
.tracking-table td[data-field] .muted{padding-left:0}
.tracking-table td:not([data-field]) small,#trackingDetail li small{display:block;color:var(--muted);overflow-wrap:anywhere;margin-top:3px;font-size:12px}
.tracking-table .tracking-schedule{max-width:218px;min-width:135px;overflow-wrap:anywhere}
.tracking-schedule div{display:flex;flex-wrap:wrap;gap:5px;align-items:center;font-size:12px}
.tracking-weekday{width:auto;max-width:100%;padding:4px}
.agreement-open{display:block;text-align:left;width:100%;border:0;background:none;padding:0;font-size:13px;color:var(--blue)}
.agreement-open:hover span{text-decoration:underline}
.agreement-open small{font-weight:400}
.tracking-table .agreement-open.flagged small{color:var(--amber)}
.tracking-schedule .legacy-weekday{font-size:11px;color:var(--muted)}
.agreement-open+.legacy-weekday{margin-top:5px}
.update-agreement{padding:10px 12px;margin:10px 0;border:1px solid #354865;background:#101824;border-radius:9px;font-size:12px;line-height:1.5;color:var(--text);overflow-wrap:anywhere}
.agreement-heading,.agreement-dates{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}
.agreement-heading strong{color:#c8ddff;font-size:13px}
.agreement-heading .tag{padding:1px 7px}
.agreement-facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(185px,100%),1fr));gap:3px 14px;margin:7px 0}
.agreement-facts>div{display:flex;gap:8px}
.agreement-facts>div>span:first-child{min-width:4em;color:#a7b3c6}
.agreement-facts strong,.agreement-evidence a{color:#9bc2ff}
.agreement-notice{color:var(--amber);margin:3px 0}
.agreement-simulation{border-top:1px solid #354157;margin-top:7px;padding-top:6px}
.agreement-simulation>strong{font-weight:500;color:#b1bfd2}
.agreement-dates{margin:3px 0}
.agreement-evidence{border-top:1px solid #354157;max-height:85px;overflow:auto;color:#bac4d5;margin-top:6px;padding-top:4px}
.agreement-evidence>div+div{margin-top:4px}
.mi-agreement-slot[hidden],.agreement-floors[hidden]{display:none}
#trackingAgreement>details{margin:12px 0;border:1px solid #34445e;border-radius:10px;padding:12px}
#trackingAgreement summary{cursor:pointer;color:#aacaff;font-size:13px}
#trackingAgreement .update-agreement{font-size:13px}
.agreement-editor p{font-size:12px;margin:5px 0 12px}
.agreement-inputs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(145px,100%),1fr));gap:8px}
.agreement-inputs label{display:block;min-width:0;color:#b3bfd4;font-size:12px}
.agreement-inputs :is(input,select){display:block;min-width:0;height:36px;margin-top:4px;padding:6px;font-size:13px}
.agreement-inputs input:disabled{opacity:.5}
.agreement-floors{border:1px solid var(--line);border-radius:7px;margin:10px 0;padding:6px 10px;min-width:0;color:#bccae0;font-size:12px}
.agreement-floors label{margin:2px 14px 2px 0}
.agreement-editor+details{margin-top:15px}
#agreementConfirm h2{margin-top:0;font-size:17px}
#agreementSummary{font-size:13px;padding:12px;background:var(--side);border-radius:8px;line-height:1.8;white-space:pre-line;overflow-wrap:anywhere;margin-bottom:14px}
#agreementError{color:var(--red)}
#agreementConfirm .actions{justify-content:flex-end}
.tracking-table.hide-schedule .tracking-schedule,.tracking-table.hide-money .tracking-money{display:none}
.tracking-table td:nth-last-child(2){max-width:160px;overflow-wrap:anywhere}
.tracking-table td.tracking-money:has(.funding-open){min-width:132px;max-width:190px}
.funding-open{display:block;text-align:left;background:none;padding:2px 0;border:0;font-size:12px;line-height:1.45;overflow-wrap:anywhere;width:100%;white-space:normal}
.funding-line,.funding-extra{display:block;font-variant-numeric:tabular-nums}
.funding-extra{font-weight:500;color:#c8ddff}
.funding-manual{font-size:11px;font-weight:500;color:var(--green)}
.funding-action{color:var(--blue);font-size:11px}
.funding-open:hover .funding-action,.funding-open:focus-visible .funding-action{text-decoration:underline}
#trackingFunding{width:min(540px,calc(100vw - 28px));overflow-wrap:anywhere;max-height:90dvh}
#trackingFunding h2{margin:0;font-size:17px}
#trackingFunding .muted{font-size:13px;line-height:1.55}
.funding-item{border-top:1px solid var(--line);padding:12px 0}
.funding-item .muted{margin-top:4px}
.funding-inputs{display:grid;grid-template-columns:minmax(0,1fr) 84px;gap:8px;margin-top:10px}
.funding-inputs label{min-width:0;margin:0}
.funding-inputs :is(input,select){min-width:0;font-size:14px;padding:8px}
.funding-inputs :disabled{opacity:.55}
.funding-reset{display:flex;align-items:center;margin:8px 0 0;color:var(--text)}
.funding-reset input{width:auto;accent-color:var(--green)}
.funding-receipts h3{font-size:15px;margin:8px 0 4px}
.funding-receipts ul{list-style:none;margin:0;padding:0;font-variant-numeric:tabular-nums}
.funding-receipts li{padding:9px 0;border-top:1px solid var(--line)}
.funding-receipts strong{color:var(--amber);margin-right:5px}
.funding-receipts [data-result="已核"]{color:var(--green)}
.funding-receipts [data-result="金额不符"]{color:var(--red)}
#fundingError{flex-basis:100%;margin:0;color:var(--red);font-size:13px}
#fundingError:empty{display:none}
#fundingForm .actions{position:sticky;bottom:-22px;padding:10px 0 16px;justify-content:flex-end;flex-wrap:wrap;background:var(--panel);border-top:1px solid var(--line)}
.tracking-table td:last-child{white-space:nowrap}
.tracking-table tr:hover td,.tracking-freeze .tracking-table tr:hover td:first-child{background:#20252f}
.tracking-proposal{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:600}
.tracking-open,.tracking-buttons button,#trackingDetail li button{padding:5px 9px;font-size:12px;white-space:nowrap}
.tracking-open{color:var(--blue);border-color:#34445e}
.tracking-open.flagged{color:var(--amber);background:#30291d;border-color:#6b5b34}
.tracking-open:hover,.tracking-buttons button:hover{border-color:currentColor}
.tracking-alert{color:var(--amber)}
.tracking-success{color:var(--green)}
#trackingDetail{width:min(940px,calc(100vw - 28px));max-height:90dvh;padding:0;overflow-wrap:anywhere}
#trackingDetail .panel-head{position:sticky;top:0;padding:16px 22px;border-bottom:1px solid var(--line);background:var(--panel)}
#trackingDetail .panel-head button{flex:none}
#trackingDetailBody{padding:4px 22px 20px}
#trackingDetail h2,#trackingTools h2,#trackingConfirm h2{margin:0;font-size:17px}
#trackingDetail h3{font-size:15px;margin-bottom:8px}
#trackingDetail ul,#trackingDetail ol{padding-left:18px}
#trackingDetail li{margin-bottom:6px}
.tracking-sources{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));background:#0e1117;border-radius:10px;gap:12px;padding:14px;color:var(--muted);font-size:12px}
.tracking-sources strong{display:block;color:var(--text);font-size:13px;margin-top:4px}
.tracking-field{border:1px solid var(--line);padding:14px;margin:10px 0;border-radius:10px}
#trackingDetail .tracking-field-head h3{margin:0}
.tracking-field-head span{color:var(--muted)}
.tracking-field-head span:first-of-type{margin-left:auto}
.tracking-field-head b{color:var(--text);font-weight:600}
.tracking-field p{margin:7px 0;font-size:13px}
.tracking-evidence{font-size:13px;padding:5px 10px;margin:5px 0;background:#11141a;border-left:2px solid #546e93}
.tracking-evidence small{display:block;color:var(--muted);font-size:12px;margin-top:3px}
.tracking-buttons{margin-top:10px}
.tracking-buttons [data-action=accept]{color:var(--blue);border-color:#455a77}
.tracking-history summary{cursor:pointer;color:var(--blue)}
.tracking-history div{display:flex;flex-wrap:wrap;gap:8px;align-items:baseline;padding:7px 0;border-bottom:1px solid var(--line)}
.tracking-history small{color:var(--muted);flex:1 1 240px}
.tracking-history .tag{padding:2px 6px}
#trackingConfirm label{margin:10px 0}
#trackingConfirm :is(input,textarea){margin-top:5px}
#trackingConfirmError{color:var(--red)}
#trackingConfirm .actions{justify-content:flex-end}
@media(max-width:720px){
  #openTrackingTools,#trackingStatusText,.tracking-field-head span:first-of-type{margin-left:0}
  #trackingDetailBody,#trackingDetail .panel-head{padding:10px}
  .tracking-actions .muted{order:1;flex-basis:100%}
  .tracking-table td:first-child{min-width:122px;max-width:140px}
}
.tracking-date{padding:2px 5px;font-size:10px;margin:4px 0 0;white-space:nowrap}
/* ===== Notion 网页预览 ===== */
.preview-hint{font-size:12px;color:var(--muted);text-decoration:none}
.preview-tab{display:inline-flex;align-items:center;gap:2px}
.preview-open-link{font-size:12px;color:var(--muted);text-decoration:none;padding:0 4px;border-radius:6px}
.preview-open-link:hover{color:var(--blue)}
.preview-pane{margin-top:8px;flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden}
#previewTabs{flex:none}
#previewFrames{flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden}
.preview-pane>.preview-meta{flex:none}
.preview-pane>.preview-scroll{flex:1;min-height:0}
.split-row{display:flex;gap:12px;align-items:stretch;height:calc(70vh + 104px)}
.split-row>.split-main{flex:3 1 0;min-width:0;display:flex;flex-direction:column;overflow:hidden}
.split-row>.split-side{flex:2 1 0;min-width:280px;display:flex;flex-direction:column;overflow:hidden}
.split-row>.split-side #notionSources{overflow-y:auto;flex:1;min-height:0;margin-top:8px}
.compact-row[data-pid]{cursor:default}
.compact-row[data-pid]:hover{background:#242934}
.preview-table tr.row-highlight td{background:#fff1a8!important}
@media(max-width:1100px){.split-row{flex-direction:column;height:auto}
.split-row>.split-main,.split-row>.split-side{flex:none;width:100%}}
.preview-table td.cell-edit{cursor:text}
.cell-editor{width:100%;min-width:120px;padding:2px 4px;border:1px solid var(--blue);border-radius:6px;font:inherit;background:#fff;color:#1f2328}
.preview-loading{padding:24px;text-align:center;color:var(--muted)}
.preview-error{margin-top:10px;padding:10px 12px;border:1px solid #6b5b34;background:#2a2416;color:var(--amber);border-radius:10px;font-size:12px}
.preview-meta{display:flex;align-items:center;gap:8px;margin:6px 0;font-size:12px}
.preview-incomplete{color:var(--amber)}
.preview-scroll{overflow:auto;border:1px solid var(--line);border-radius:10px;background:#fff}
.preview-table{border-collapse:collapse;width:100%;font-size:13px;color:#1f2328}
.preview-table th,.preview-table td{border:1px solid #e3e2e0;padding:6px 8px;text-align:left;vertical-align:top;min-width:96px}
.preview-table thead th{position:sticky;top:0;background:#f7f6f3;color:#5a5854;font-weight:600;z-index:1;white-space:nowrap}
.preview-table td{word-break:break-word}
.preview-table td a{color:#2383e2;text-decoration:none}
.preview-table td a:hover{text-decoration:underline}
.preview-table tbody tr:nth-child(even) td{background:#fbfaf9}
.preview-empty{padding:24px;text-align:center;border:1px dashed var(--line);border-radius:10px;color:var(--muted)}
details.panel>summary.panel-head{cursor:pointer;list-style:none}
details.panel>summary.panel-head::-webkit-details-marker{display:none}
details.panel>summary.panel-head h2{margin:0}
details.panel[open]>summary.panel-head{margin-bottom:12px}
#view-meeting-items.active{display:flex;flex:1;flex-direction:column;min-height:0}
@media(min-width:1201px){
  .shell:has(#view-meeting-items.active){height:100dvh}
}
.shell:has(#view-meeting-items.active .mi-layout:not([data-focus="all"])){height:100dvh}
.shell:has(#view-meeting-items.active){display:flex;flex-direction:column}
.shell:has(#view-meeting-items.active) .topbar{flex:none}
.shell:has(#view-meeting-items.active) main{display:flex;flex:1;flex-direction:column;width:100%;min-height:0;margin:0 auto;padding-bottom:18px;overflow:auto}
@media(max-width:1200px){
  .mi-layout,.mi-lists{grid-template-columns:minmax(0,1fr)}
  .mi-layout[data-focus="all"] :is(.mi-list,.mi-detail){max-height:65dvh}
}
@media(max-width:1200px){.res-row{grid-template-columns:auto 1fr 104px;grid-auto-rows:auto}
.res-row input,.res-row select{grid-column:span 1}}
.timeline-track-row,#boardGrid .card{cursor:pointer}
.timeline-track-row:hover,#boardGrid .card:hover{background:#242b36}
.card-track,.timeline-track-title{border:0;background:none;color:var(--blue);padding:0;text-align:left;font:inherit;font-weight:650;cursor:pointer}
.card-track:hover,.timeline-track-title:hover{text-decoration:underline;border:0}
.shell:has(#view-review.active) .topbar{position:static}
#view-review.view.active{display:flex;flex-direction:column}
#reviewBackToTop{position:fixed;right:clamp(12px,2vw,30px);bottom:clamp(12px,2vh,24px);z-index:10;box-shadow:0 2px 12px #0006}
.review-header{flex:none;display:flex;justify-content:space-between;flex-direction:column;align-items:stretch;gap:12px;flex-wrap:wrap;border-bottom:1px solid var(--line,#2a3340);padding-bottom:10px;margin-bottom:10px}
.review-title-box{display:flex;align-items:center;gap:12px;flex-wrap:wrap;min-width:0}
#reviewCounter{background:var(--accent);color:#12101f;border-radius:12px;padding:2px 10px;font-size:13px;white-space:nowrap}
#reviewTitle{font-weight:650;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:52vw}
.review-week-bar label,.opinion-draft-toolbar label{margin:0}
#reviewCategory,#opinionDraftWeek{width:auto;max-width:100%}
.opinion-draft-toolbar{margin-bottom:12px;align-items:center;flex-wrap:wrap}
.meeting-draft-note details{margin:4px 0}
.meeting-draft-note details p{overflow-wrap:anywhere}
.review-actions{display:flex;gap:8px;flex-wrap:wrap}
.review-panes{display:grid;gap:12px;align-items:start;min-height:0}
.review-pane[hidden]{display:none}
.review-panes.mode-all{grid-template-columns:minmax(0,1fr) minmax(0,2.3fr) minmax(0,1fr)}
.review-panes.mode-proposal{grid-template-columns:minmax(0,1fr) minmax(0,2fr)}
.review-panes.mode-meeting{grid-template-columns:minmax(0,1fr) minmax(0,2fr)}
.review-panes.mode-meeting #reviewPaneMeeting{order:1}
.review-panes.mode-meeting #reviewPaneDraft{order:2}
.review-panes.mode-draft{grid-template-columns:minmax(0,1280px);justify-content:center}
.review-mode-group{display:inline-flex;gap:0;border:1px solid var(--line);border-radius:9px;overflow:hidden}
.review-mode-group button{border:0;border-radius:0;background:transparent;color:var(--muted);padding:8px 10px;font-size:12px}
.review-mode-group button+button{border-left:1px solid var(--line)}
.review-mode-group button.active{background:#343b49;color:var(--text)}
.review-pane{display:flex;flex-direction:column;min-width:0;min-height:0;background:#151a22;border:1px solid var(--line,#2a3340);border-radius:8px;padding:10px}
#reviewPaneDraft{container-type:inline-size}
.review-pane h4{margin:0 0 8px;font-size:13px;color:var(--muted,#8b95a5)}
.review-body{white-space:pre-wrap;word-break:break-word;font-size:13px;line-height:1.65;padding-right:6px}
#reviewDraft{flex:1;width:100%;field-sizing:content;resize:vertical;background:#10151c;color:inherit;border:1px solid var(--line,#2a3340);border-radius:6px;padding:8px;font:inherit;font-size:13px;line-height:1.65}
.review-edit-actions{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
#reviewApprovalRewrite{background:#1b304a;border-color:#416693;color:#d5e7ff}
#reviewApprovalRewrite:hover:enabled{background:#244570}
.review-editor-layout{display:flex;align-items:flex-start;gap:8px}
#reviewDraft{min-width:0;min-height:12rem}
#reviewCommentsPane{flex:0 0 clamp(168px,23%,260px);min-width:0;padding:4px 4px 4px 8px;border-left:1px solid var(--line)}
.review-comment{border-bottom:1px solid var(--line);padding:6px 0 10px;overflow-wrap:anywhere}
.review-comment p{white-space:pre-wrap;margin:4px 0}
.review-comment button{width:100%;text-align:left;white-space:normal;overflow-wrap:anywhere}
.review-quote-mirror{position:fixed;inset:0 auto auto -9999px;visibility:hidden;white-space:pre-wrap;box-sizing:border-box}
#reviewCommentQuote{max-height:24vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere}
#toast{z-index:450}
.review-hint{margin:8px 0 0;font-size:12px}
.nav-badge{position:absolute;top:2px;right:5px;background:var(--accent);color:#12101f;border-radius:999px;min-width:16px;height:16px;padding:0 4px;font-size:10px;font-style:normal;font-weight:800;line-height:16px;text-align:center;pointer-events:none}
#reviewArchive summary{margin:12px 0 8px;color:var(--blue);cursor:pointer}
.review-meeting-sel{margin-bottom:8px;padding:6px 9px;font-size:12px}
.review-filter-row{display:flex;align-items:center;gap:10px;margin-bottom:8px;flex-wrap:wrap}
.review-filter-row input[type=text],.review-filter-row input:not([type]){max-width:200px;padding:6px 9px;font-size:12px}
@media(max-width:1100px){.review-panes:not(.mode-draft){grid-template-columns:minmax(0,1fr)}}
@container(max-width:625px){.review-editor-layout{flex-direction:column;align-items:stretch}
#reviewCommentsPane{flex:0 0 auto;border-left:0;border-top:1px solid var(--line);padding:4px 0}}
.tracking-freeze .tracking-table thead th{z-index:3}
.tracking-freeze .tracking-table :is(th,td):nth-child(1){position:sticky;left:0;box-shadow:inset -1px 0 0 var(--line)}
.tracking-freeze .tracking-table th:nth-child(1){z-index:4;background:#11141a}
.tracking-freeze .tracking-table td:nth-child(1){z-index:2;background:var(--panel)}
.review-queue-tabs{flex:none;align-items:center;margin-bottom:10px}
.review-queue-tabs .muted{margin-left:auto;font-size:12px}
.review-peers{flex:none;display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:8px 10px;margin-bottom:10px;border:1px solid var(--line);border-radius:9px;background:var(--panel)}
.review-peer{display:inline-flex;align-items:center;gap:7px;padding:4px 8px;border-radius:8px;background:var(--panel2);font-size:12px}
.review-peer button{padding:4px 8px;font-size:11px}
.review-peer-mine{color:var(--green);font-size:12px}
.review-empty{flex:1;min-height:0;place-content:center;text-align:center;border:1px dashed var(--line);border-radius:12px;background:var(--panel);padding:36px}
.review-empty:not([hidden]){display:grid}
.review-empty strong{font-size:18px}
.review-empty p{margin:10px 0 0}
.review-comment small{display:block;color:var(--muted)}
.review-comment.deleted{opacity:.72}
.review-comment-actions{display:flex;gap:6px;margin-top:7px}
.review-comment .review-comment-actions button{width:auto;padding:4px 8px;font-size:11px}
#reviewDraft[readonly]{background:#11151b;color:#c6cdd8}
@media(max-width:670px){.review-queue-tabs .muted{width:100%;margin-left:0}
.review-peers{max-height:120px;overflow:auto}}
.meeting-draft-plan{margin-top:16px}
.meeting-draft-table{max-height:58vh;overflow:auto}
.meeting-draft-table table{min-width:1480px}
.meeting-draft-table thead th{position:sticky;top:0;z-index:1;background:var(--panel)}
.meeting-draft-table td{vertical-align:top;font-size:12px}
.meeting-draft-table td:nth-child(2){min-width:190px;max-width:260px}
.meeting-draft-table td:nth-child(8){min-width:220px;max-width:340px}
.meeting-draft-note{min-width:220px;max-width:360px;white-space:pre-wrap;overflow-wrap:anywhere}
.meeting-draft-template{min-width:175px;padding:6px;font-size:12px}
.template-original{margin-top:12px;padding:10px 0;border-top:1px solid var(--line)}
.template-original summary{cursor:pointer;color:var(--muted)}
#templateEndingFields[hidden],#templateFormatLabel[hidden]{display:none}
.meeting-draft-warning{color:var(--amber)}
.meeting-draft-status{font-weight:650;white-space:nowrap}
.status-success .meeting-draft-status{color:var(--green)}
.status-failed .meeting-draft-status{color:var(--red)}
.status-blocked .meeting-draft-status{color:var(--amber)}
.status-skipped .meeting-draft-status{color:var(--muted)}
.status-generating .meeting-draft-status{color:var(--blue)}
.meeting-draft-actions{align-items:center;flex-wrap:wrap}
.review-basis{flex:1;min-width:0;background:#10151c;border:1px solid var(--line);border-radius:8px}
.review-basis-header,.review-basis-row{display:grid;grid-template-columns:minmax(145px,30%) minmax(0,1fr)}
.review-basis-header{background:var(--panel2);color:var(--muted);font-size:12px;font-weight:650;user-select:none}
.review-basis-header>span,.review-basis-side,.review-paragraph{padding:9px 12px;min-width:0}
.review-basis-row,.review-basis-header{border-bottom:1px solid var(--line)}
.review-basis-row:last-child{border-bottom:0}
.review-basis-side,.review-basis-header>span:first-child{border-right:1px solid var(--line)}
.review-basis-side{background:#151b25;font-size:12px;user-select:none}
.review-paragraph{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px;line-height:1.65}
.review-evidence-card{margin:0;font-size:12px;overflow-wrap:anywhere}
details.review-evidence-card>summary{cursor:pointer;color:var(--blue)}
.review-evidence-entry{padding:2px 0;color:var(--muted)}
.review-evidence-entry+.review-evidence-entry{margin-top:6px;border-top:1px solid var(--line);padding-top:6px}
.review-evidence-entry strong{color:var(--text);font-weight:600}
.review-basis-text{margin:2px 0;white-space:pre-wrap;max-height:224px;overflow:auto;user-select:text}
.review-basis-link{display:inline-block;margin:2px 8px 0 0}
.review-shared-basis-button{color:var(--muted);background:transparent;font-size:12px;padding:3px 7px}
#reviewSharedBasisDialog h2{font-size:16px;margin:0}
#reviewSharedBasis{display:grid;gap:6px;max-height:55vh;overflow:auto}
#reviewSharedBasis>.review-evidence-card{border:1px solid var(--line);border-radius:6px;padding:6px 9px}
@container(max-width:480px){
  .review-basis-header{display:none}
  .review-basis-row{grid-template-columns:minmax(0,1fr)}
  .review-basis-side{grid-row:2;border-right:0;padding-top:5px;padding-bottom:5px}
  .review-paragraph{grid-row:1}
}
#manualDraftDialog{width:min(980px,calc(100vw - 30px));max-height:90vh;overflow:auto}
#manualDraftDialog[open]{display:block}
.manual-dialog-footer{justify-content:flex-end;margin-top:12px}
.manual-import-rows{display:grid;gap:12px;max-height:48vh;overflow:auto;margin:14px 0;padding-right:4px}
.manual-import-row{border:1px solid var(--line);border-radius:11px;background:var(--panel2);padding:12px}
.manual-import-row.has-error{border-color:#70404a}
.manual-import-row.is-saved{border-color:#4a6a2e;opacity:.82}
.manual-import-row-head{display:flex;align-items:center;gap:9px;margin-bottom:10px}
.manual-import-row-head strong{flex:1}
.manual-import-row textarea{min-height:120px;font-size:12px}
.manual-import-error{color:var(--red);white-space:pre-wrap;margin:8px 0 0;font-size:12px}
.manual-import-success{color:var(--green);font-size:12px}
@media(max-width:620px){.manual-import-rows{max-height:none;overflow:visible}
#manualDraftDialog{max-height:94vh}}

.phrase-layer{position:fixed;inset:0;pointer-events:none;z-index:15}
.phrase-toolbar{pointer-events:auto;position:absolute;top:96px;left:252px;right:auto;max-width:calc(100vw - 276px);display:flex;align-items:center;gap:10px;flex-wrap:wrap;background:#1a1e28f2;border:1px solid #465064;border-radius:12px;padding:10px 14px;box-shadow:0 14px 44px #0009}
.phrase-toolbar .muted{font-size:12px}
.phrase-toolbar #phraseStatus{max-width:320px}
#phraseCards{position:absolute;inset:0}
.phrase-card{pointer-events:auto;position:absolute;width:340px;max-width:calc(100vw - 40px);background:var(--panel2);border:1px solid #465064;border-radius:12px;box-shadow:0 16px 48px #000a;display:flex;flex-direction:column;overflow:hidden}
.phrase-head{display:flex;align-items:center;gap:8px;padding:8px 10px;background:#222737;border-bottom:1px solid var(--line);cursor:grab;user-select:none;touch-action:none}
.phrase-head:active{cursor:grabbing}
.phrase-title{flex:1;font-weight:700;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.phrase-head .muted{font-size:11px;white-space:nowrap}
.phrase-content{width:100%;min-height:110px;border:0;border-radius:0;background:#10131a;padding:10px;font-size:12px;line-height:1.55}
.phrase-content:focus{border:0;outline:1px solid #465064}
.phrase-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap;padding:8px 10px;border-top:1px solid var(--line)}
.phrase-actions button{padding:5px 9px;font-size:12px}
.phrase-share{display:inline-flex;align-items:center;gap:5px;color:var(--muted);font-size:11px;margin:0;cursor:pointer}
.phrase-share .check{width:14px;height:14px}
.phrase-error{color:var(--red);font-size:11px;white-space:pre-wrap;margin-left:auto}
.phrase-empty{pointer-events:auto;position:absolute;top:170px;left:252px;color:var(--muted);font-size:13px;background:var(--panel);border:1px dashed var(--line);border-radius:12px;padding:18px 22px}
@media(max-width:1000px){.phrase-toolbar,.phrase-empty{left:96px}}
@media(max-width:620px){.phrase-toolbar{left:12px;right:auto;max-width:calc(100vw - 24px);top:auto;bottom:12px}
.phrase-empty{left:12px}
.phrase-card{width:calc(100vw - 24px)}}

.review-week-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px}
.review-week-bar select{width:auto;min-width:160px;padding:7px 10px}
.review-week-bar button{padding:7px 10px}
.review-week-bar .muted{font-size:12px}

.draft-context{white-space:pre-wrap;overflow-wrap:anywhere;padding:10px 0}

.template-list-header,.template-list-tabs{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
#view-templates [hidden]{display:none!important}
#view-templates .split{grid-template-columns:minmax(215px,24%) minmax(0,1fr);align-items:start}
#view-templates .list-pane{max-height:none}
#view-templates .template-list-header,#templatePane>.panel-head,#templatePane .actions{flex-wrap:wrap}
.template-list-tabs button{background:transparent;border-color:transparent;color:var(--muted)}
.template-list-tabs button[aria-pressed="true"]{background:#202c41;color:#b8d5ff;border-color:#425c83}
#minutesTemplateHint,#archiveTemplateHint,#draftTemplateHint{margin:-3px 0 14px;font-size:13px}
#templateList{gap:3px;max-height:calc(100vh - 248px);min-height:150px;scrollbar-width:thin}
#templateList h3{margin:8px 10px 1px;font-size:12px;color:var(--muted);font-weight:500}
#templateList h3:first-child{margin-top:4px}
#templateList button{padding:7px 10px;font-size:13px;line-height:1.5;overflow-wrap:anywhere}
#templateList button.active{box-shadow:inset 3px 0 var(--green);color:var(--green)}
#templatePane{overflow-wrap:anywhere}
#templatePane h2{font-size:17px}
#templatePane .form-row{flex-wrap:wrap;align-items:flex-end}
#templatePane .form-row>*{min-width:0;flex-basis:180px}
#templatePane label span{font-weight:600;color:var(--text)}
#templatePane textarea{min-height:74px}
#templatePane textarea.medium{min-height:114px}
#templatePane #templateDesc{min-height:52px}
#templatePane .actions{gap:7px}
#templateTools{padding-top:12px}
#templatePreview{font-size:13px;line-height:1.75}
#templatePreview>details,#templatePreview>section{padding:11px 0;border-top:1px solid var(--line)}
#templatePreview>details summary{cursor:pointer;color:var(--blue)}
#templatePreview .template-rule{white-space:pre-wrap;color:#cdd5e1;margin-top:4px}
#templatePreview .template-desc,#templateGuide p{margin:0 0 14px;white-space:pre-wrap}
#templateGuide{font-size:13px;color:#b4bfd0}
.template-variants{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin:0 0 12px}
.template-variants strong{font-weight:500;margin-right:4px}
.template-variants span{padding:3px 8px;background:#202836;border-radius:5px;color:#bad5ff}
#view-draft .draft-grid>.panel,#view-draft .draft-grid .form-row>*{min-width:0}
#view-draft .draft-grid select{min-width:0;max-width:100%;text-overflow:ellipsis}
#draftTemplateHint{overflow-wrap:anywhere}
@media(min-width:841px) and (max-height:805px){
  #templateList{gap:1px}
  #templateList button{padding-block:5px}
  #templateList h3{margin-block:6px 1px}
}
@media(max-width:840px){
  #view-templates .split{grid-template-columns:minmax(0,1fr);gap:0}
  #templateList{max-height:216px;min-height:0}
  #view-templates .template-list-header button,#templatePane .actions button{padding:7px 9px;font-size:13px}
  #templatePane{padding:14px}
}
.role-template-sources{font-size:12px;margin-bottom:12px}
.role-template-sources ul{margin:5px 0 0;padding-left:19px}
.draft-situation-choices{margin:0 0 12px}
.nav-item[hidden], [data-committee-only][hidden] { display: none; }
.guest-access #view-overview .grid-2 { grid-template-columns: minmax(0, 1fr); }

#extensionStatus{font-size:12px;color:#aab4c7;margin-left:6px}
#extensionStatus.connected{color:var(--green)}
.team-login { width: min(440px, calc(100vw - 32px)); }
.team-login .login-error:empty { display: none; }
.wallet-picker { inset: 0; width: 100%; height: 100%; max-width: none; max-height: none; margin: 0; padding: 0; border: 0; border-radius: 0; background: transparent; }
.team-login #walletLogin { width: 100%; margin-top: 16px; min-height: 42px; }
.team-login .login-error { color: #ff97a6; margin-bottom: 0; }
.wallet-loading::backdrop, .wallet-picker::backdrop {
  background: rgb(6 9 16 / 86%);
  backdrop-filter: blur(6px);
}
.wallet-loading {
  width: min(360px, calc(100vw - 32px));
  border-color: #57657e;
  box-shadow: 0 24px 64px #0008;
}
.wallet-loading[open], .wallet-loading [role=status] {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.wallet-loading [role=status]::before {
  content: "";
  width: 16px;
  height: 16px;
  border: 2px solid #536379;
  border-top-color: var(--green);
  border-radius: 50%;
  animation: wallet-spin .8s linear infinite;
}
@keyframes wallet-spin { to { transform: rotate(360deg) }
 }
/* CCC reads these properties inside each wallet scene's shadow root. */
.wallet-picker ccc-connector {
  color: #f3f6fc;
  outline: none;
  --background: #191f2a;
  --divider: #3d4a5f;
  --btn-primary: #2b3547;
  --btn-primary-hover: #40526a;
  --btn-secondary: #344057;
  --btn-secondary-hover: #465970;
  --btn-color: #f4f7ff;
  --btn-color-hover: #fff;
  --tip-color: #bdc9da;
  --tip-color-hover: #e5f8ca;
  --icon-primary: var(--green);
  --icon-secondary: #9daec5;
}
.wallet-picker ccc-connector::part(panel) {
  outline: 1px solid #57657e;
  box-shadow: 0 24px 64px #0009;
  /* Wallets discovered after initial render can outgrow CCC's inline height. */
  height: auto !important;
  max-height: calc(100dvh - 24px);
  overflow-y: auto;
}
.wallet-picker ccc-connector:focus-visible::part(panel) { outline-color: #7489a7; }
/* CCC supplies its own close icon. Keep an accessible return key for tab users. */
.wallet-picker-dismiss { position: fixed; top: 12px; right: 12px; z-index: 1; }
.wallet-picker-dismiss:not(:focus-visible) { clip-path: inset(50%); }
/* The connector uses a fixed minimum width of 22.6rem including padding. */
@media (max-width: 24rem) { .wallet-picker ccc-connector::part(panel) { zoom: .9; }
 }
@media (max-width: 22rem) { .wallet-picker ccc-connector::part(panel) { zoom: .81; }
 }
@media (prefers-reduced-motion: reduce) {
  .wallet-loading [role=status]::before { animation: none; }
  .wallet-picker ccc-connector::part(panel) { transition: none; }
}
#reviewOpenOriginal,#reviewPublishedLink{white-space:nowrap}

#recordProgress,.record-badges{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:6px 0}
.record-badges .mi-onboarding{background:#24384f;color:#bddcff;border:1px solid #456285}
.mi-agenda-hint{margin:6px 0;padding:7px 10px;border-left:3px solid var(--blue);background:#182335;color:#c7dfff;font-size:12px;line-height:1.6}
#recordProgress button{font-size:12px;padding:4px 9px}
#recordProgress .active{color:var(--blue);border-color:currentColor}
.record-link{color:#bbef73;font-size:12px;text-decoration:underline}
.record-detail,#recordTasks{padding:9px 12px;margin:6px 0;border:1px solid var(--line);border-radius:8px;overflow-wrap:anywhere}
.record-detail summary,#recordTasks summary{cursor:pointer;font-size:13px}
#recordWarning{color:#ffca80;padding:6px 10px;border-left:3px solid currentColor}
#reviewVersion,#reviewLamp{font-size:12px;color:var(--muted);white-space:nowrap}
#reviewLamp::before{content:"";display:inline-block;width:9px;height:9px;border-radius:50%;background:var(--lamp);margin-right:6px}
#reviewLamp[data-color=red]{--lamp:#ff6875}
#reviewLamp[data-color=blue]{--lamp:#68aaff}
#reviewLamp[data-color=orange]{--lamp:#ffa64a}
/* Draft comments, targeted edits and revision history */
#reviewCommentsPane{flex-basis:clamp(205px,26%,308px);padding:0 0 0 10px}
.review-comment{padding:10px 0 14px}
.review-comment:first-child{padding-top:0}
.review-comment:last-child{border:0}
.review-comment .review-comment-quote,.comment-dialog blockquote{
  display:block;padding:8px 11px;margin:6px 0 10px;font-size:13px;line-height:1.55;
  color:#d5deed;background:#0f141d;border:0;border-left:3px solid #6987b5;border-radius:2px 7px 7px 2px;
  font-weight:400;white-space:pre-wrap;overflow-wrap:anywhere;max-height:17vh;overflow:auto
}
.review-comment .review-comment-quote:disabled{border-left-color:#545f70;opacity:.85;cursor:auto}
.review-comment .review-comment-quote:enabled:hover{background:#202c40;border-color:var(--blue)}
.review-comment strong,.review-applied summary{color:var(--blue);font-size:12px;font-weight:650}
.review-comment p,.review-applied p{font-size:13px;line-height:1.6;margin:4px 0 8px;max-height:24vh;overflow:auto;unicode-bidi:plaintext}
.review-comment small,.review-applied small{font-size:12px;line-height:1.55;color:#aab5c8}
.review-comment small{white-space:pre-line}
.review-comment .comment-alert{color:var(--amber)}
.review-comment-actions{flex-wrap:wrap;align-items:center}
.review-comment .review-comment-actions button{font-size:12px;padding:5px 9px;text-align:center}
.review-comment-actions .comment-manual{color:#cfddff;background:#1d304b;border-color:#466493}
.review-comment-actions details{width:100%}
.review-comment-actions details button{margin:6px 5px 6px 0}
.review-comment-actions summary,.review-applied summary{cursor:pointer}
.review-comment-actions summary{color:var(--blue);font-size:13px}
.review-applied{margin-top:8px;padding:7px 9px;border-radius:7px;background:#1a261e}
.review-applied summary,#roundHistory .review-applied summary{color:#b3e790}
.review-applied small{display:block;margin-top:6px}
#reviewLamp[data-color=orange]{color:#ffd29d}
#reviewEditStatus{font-size:13px;overflow-wrap:anywhere}
#recordWarning{margin:0 0 10px;background:#29241c;overflow-wrap:anywhere}
.comment-dialog{width:min(590px,calc(100vw - 26px));max-height:90dvh;padding:20px 22px;overflow:auto;border-color:#45526a}
.comment-dialog form,.comment-dialog fieldset{min-width:0;margin:0;padding:0;border:0}
.comment-dialog h3{margin:0 0 16px;font-size:18px}
.comment-dialog [hidden]{display:none!important}
.comment-dialog label{display:block;color:#c8d2e0;margin:12px 0 8px;font-size:13px}
.comment-dialog textarea,.comment-dialog select{display:block;width:100%;min-width:0;max-width:100%;margin-top:5px;font-size:14px}
.comment-dialog textarea{min-height:94px;max-height:34vh}
.comment-dialog [readonly]{background:#101a25}
.comment-dialog .actions{display:flex;gap:9px;justify-content:flex-end;margin-top:16px}
.comment-dialog .comment-hint,.comment-dialog [role=alert],.comment-dialog [role=status]{
  margin:8px 0;font-size:13px;line-height:1.6;color:#abb8ca;overflow-wrap:anywhere
}
.comment-dialog [role=alert]{color:var(--red)}
.comment-dialog [role=status]{color:var(--amber)}
.comment-dialog :is([role=alert],[role=status]):empty{display:none}
#reviewApplyWarning{color:#f4dfb6;background:#31271b;border:1px solid #664e2c;border-radius:8px;padding:9px 11px;font-size:13px}
#reviewApplyWarning strong{color:var(--amber);font-size:12px}
#reviewApplyWarning p{white-space:pre-wrap;overflow-wrap:anywhere;max-height:13vh;overflow:auto;margin:6px 0 0}
#reviewApplyLegacy{color:#ffd29d}
#reviewApplyUsd{padding:12px 14px;border:1px solid #71552e;border-radius:10px;background:#292217;color:#e5d6bd;font-size:13px;overflow-wrap:anywhere}
#reviewApplyUsd strong{color:var(--amber)}
#reviewApplyUsd p{margin:6px 0}
#reviewApplyUsdAmount{font-size:19px;font-weight:650;font-variant-numeric:tabular-nums;color:#fff0ce}
#reviewApplyUsdPreview{white-space:pre-wrap;max-height:18vh;overflow:auto;padding:7px 9px;border-radius:6px;background:#181712;color:#fff}
#reviewApplyUsd label{display:flex;align-items:flex-start;gap:8px;margin:10px 0 0;color:#ffedc6;cursor:pointer}
#reviewApplyConfirmUsd{flex:none;width:17px;height:17px;margin:1px 0 0;accent-color:var(--green)}
#reviewApplySubmit:disabled{background:#323845;border-color:#464f5f;color:#acb6c5;opacity:1;cursor:not-allowed}
#reviewApplyFields:has(#reviewApplyUsd:not([hidden])) #reviewApplyBody{height:46px;min-height:46px}
@container(max-width:625px){
  #reviewCommentsPane{flex-basis:auto;padding:12px 0 0}
}
@media(max-width:520px){
  .comment-dialog{padding:16px 14px;max-height:94dvh}
  .comment-dialog h3{margin-bottom:12px}
  #reviewApplyTitle{margin-bottom:6px}
  #reviewApplyFields>label{margin:6px 0}
  #reviewApplyFields .actions{margin-top:10px}
  #reviewApplyUsd{padding:9px 10px}
  #reviewApplyUsd p{margin:4px 0}
  #reviewLamp{white-space:normal}
}
#roundHistory details{padding:8px 0;border-top:1px solid var(--line);overflow-wrap:anywhere}
#roundHistory summary{cursor:pointer;color:var(--muted);font-size:12px}
#roundHistory p{white-space:pre-wrap;font-size:13px;line-height:1.6}
.mi-update small,.mi-update a,.mi-item>small{display:block;margin-top:4px}
.mi-update a{font-size:12px}

/* Wallet-only committee delegation and private suggestions. */
#aiAccess[hidden],#aiInbox[hidden],#aiDialog:not([open]){display:none}
#aiAccess code,#aiDialog{overflow-wrap:anywhere}
#aiAccess .aiHeading{justify-content:space-between;margin:0 0 10px}
#aiAccess .aiHeading label{display:flex;align-items:center;gap:10px;margin:0;white-space:nowrap;color:#c3cbd8}
#aiAccess .aiHeading select{width:auto;max-width:100%;padding:6px 10px;font-size:13px}
#aiAccess h3{font-size:14px;margin:0}
#aiAccess button{font-size:13px;white-space:nowrap}
#aiAccess .aiAddress,#aiAccess .aiStarter{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:10px 12px;gap:12px}
#aiAccess .aiAddress code,#aiAccess .aiStarter p{flex:1 1 285px;min-width:0;user-select:all;overflow-wrap:anywhere}
#aiAccess .aiAddress code{font-size:13px}
#aiAccess .aiStarter{margin:14px 0 18px}
#aiAccess .aiStarter p,#aiAccess .aiPrivacy,#aiGrants p{font-size:13px;color:#bbc4d4;margin:0}
#aiAccess #aiSteps{margin:12px 0}
#aiTokenSetup summary{color:var(--blue);cursor:pointer}
#aiConfig{padding:12px;background:var(--bg);white-space:pre-wrap;overflow-wrap:anywhere;color:var(--text);user-select:all;border-radius:8px}
#aiGrants .aiRow{border-top:1px solid var(--line);padding-top:10px;justify-content:space-between;font-size:13px}
#aiGrants span{overflow-wrap:anywhere}
#aiDialog label{color:#c3cbd8;font-size:13px}
@media(max-width:480px){
  #aiAccess,#aiDialog{padding:14px}
  #aiAccess .aiHeading label{width:100%}
  #aiAccess .aiHeading select{flex:1;min-width:0}
}
#aiDialog{width:min(680px,94vw);max-height:86vh;overflow:auto;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:14px;padding:22px}
#aiDialog::backdrop{background:rgba(0,0,0,.68)}
#aiDialog h2{font-size:18px;margin:0 0 14px}
#aiDialog p,#aiAccess p{font-size:14px;line-height:1.65;white-space:pre-wrap}
#aiDialog input:not([type=checkbox]),#aiDialog select{width:100%}
#aiDialog .aiText{background:var(--bg);padding:12px;border-radius:8px;white-space:pre-wrap;unicode-bidi:plaintext}
#aiDialog .aiError{color:var(--red)}
.aiRow{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0}
.aiCard{border-top:1px solid var(--line);padding:12px 0}
.aiCard strong{color:var(--green)}
#aiInbox.hasPending{border-color:var(--green);color:var(--green)}

#reviewApprovalControl{display:inline-flex;align-items:center;gap:7px;padding:7px 10px;margin:0;cursor:pointer;background:var(--panel2);border:1px solid var(--line);border-radius:8px;font-size:13px;color:var(--text)}
#reviewApprovalControl[hidden],#miFollowInstall[hidden]{display:none}
#reviewApprovalControl:has(:checked){color:var(--green);border-color:var(--green)}
#reviewApprovalControl:focus-within{outline:2px solid var(--blue);outline-offset:2px}
#reviewApprove{width:16px;height:16px;margin:0;accent-color:var(--green);cursor:pointer}
#reviewFloat{padding:5px 9px;font-size:12px}
.review-agreement{color:var(--green)}

.mi-choice:not([hidden]){display:flex;align-items:center;flex-wrap:wrap;gap:6px 14px;margin:5px 0 10px;font-size:13px}
.mi-choice .inline-check[hidden]{display:none}
.mi-choice .inline-check{margin:0;cursor:pointer}
.mi-choice strong{color:var(--green);font-size:12px}
.mi-opinions .mi-tally{font-size:12px;line-height:1.65;margin:10px 0}
.mi-opinion-buttons button{flex:1}

.liaison-corpus{display:flex;align-items:center;flex-wrap:wrap;gap:10px 24px;padding:13px 18px;font-size:13px}
.liaison-corpus>div{min-width:0;overflow-wrap:anywhere}
.liaison-corpus [role=status]{flex:1 1 240px}
.liaison-corpus .muted{display:block;margin-top:2px;font-size:12px}
.liaison-corpus button:disabled{opacity:.65;cursor:wait}
.liaison-style{margin:6px 0;font-size:12px;overflow-wrap:anywhere}
.liaison-style summary,#approvalEvidence summary{cursor:pointer;color:var(--blue)}
.liaison-style p{white-space:pre-wrap;margin:5px 0;color:var(--muted)}
.liaison-style a{display:inline-block;margin:4px 18px 4px 0}
.review-basis .liaison-style{padding:0 12px}

#approvalDialog{width:min(620px,calc(100vw - 24px));padding:0;overflow:hidden}
#approvalForm{display:grid;grid-template-rows:auto minmax(0,1fr) auto;max-height:calc(100dvh - 42px);font-size:13px}
#approvalForm header,#approvalForm footer{padding:14px 18px}
#approvalForm header{border-bottom:1px solid var(--line)}
#approvalTitle{font-size:17px;margin:0}
#approvalProject{margin:3px 0 0;overflow-wrap:anywhere;color:var(--muted);max-height:10dvh;overflow:auto}
.approval-body{display:grid;grid-template-columns:minmax(0,1fr);gap:13px;padding:14px 18px;overflow:auto;overscroll-behavior:contain}
.approval-body p,.approval-body label{margin:0}
#approvalWarnings,#approvalNotes,#approvalReviewNotes{white-space:pre-wrap;overflow-wrap:anywhere}
#approvalWarnings{padding:9px 12px;background:#352c22;color:var(--amber);border-radius:8px}
#approvalNotes{margin-top:7px;line-height:1.65}
#approvalReview{padding:10px 12px;background:#101b29;border:1px solid #2c4462;border-radius:8px}
#approvalReview strong{color:#afd1ff}
#approvalReview p,#approvalBudgetOnlyHint,#approvalScopeHint{font-size:12px;line-height:1.55;color:#a7b4c6}
#approvalReview p{margin:3px 0 8px}
#approvalReviewNotes{line-height:1.6;max-height:15dvh;overflow:auto;border-top:1px solid #2c4462;padding-top:6px}
#approvalBudgetOnlyField .inline-check{color:var(--text);font-size:13px;font-weight:600}
.approval-conditions{display:flex;flex-wrap:wrap;gap:6px 18px}
.approval-conditions input{margin:0;accent-color:var(--green)}
#approvalBudgetOnlyHint{margin:3px 0 0 21px}
#approvalScopeField[hidden]{display:none}
.approval-fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
#approvalSplit:not([hidden]){display:grid;gap:6px}
#approvalSplit>div{display:flex;gap:9px;align-items:center}
#approvalFirstPercent{min-width:0;width:78px;font-variant-numeric:tabular-nums}
#approvalFirstPercent[aria-invalid=true]{border-color:var(--red)}
#approvalRemainingPercent{font-variant-numeric:tabular-nums;white-space:nowrap;color:#c6dbff}
@media(min-width:606px){
  .approval-funding:has(#approvalSplit:not([hidden])){grid-template-columns:minmax(0,1fr) minmax(0,1fr) minmax(0,1.15fr)}
}
.approval-fields label{grid-template-columns:minmax(0,1fr)}
#approvalLocked{color:var(--amber)}
#approvalForm :is(input,textarea,select){padding:8px;font-size:13px}
#approvalForm :is(input:read-only:not([type=checkbox]),select:disabled){color:var(--muted);cursor:default}
#approvalScope{min-height:84px}
.approval-quote,#approvalPrevious:not([hidden]){display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 12px;border:1px solid var(--line);border-radius:8px}
#approvalPrevious{padding:6px 12px;background:#111721;color:#b4c1d5;font-size:12px;overflow-wrap:anywhere}
#approvalUsePrevious{padding:7px 10px;font-size:12px;flex:none}
.approval-quote{background:#111a18;border-color:#344831}
#approvalConversion{font-size:12px;overflow-wrap:anywhere;color:#cae1c5;margin:0 0 3px}
.approval-quote strong{font-variant-numeric:tabular-nums;color:var(--green);overflow-wrap:anywhere}
.approval-quote small{display:block;margin-top:3px;color:#a8b7ac}
.approval-quote button{flex:none}
.approval-checks{display:flex;gap:8px 20px;flex-wrap:wrap}
.approval-checks .inline-check{color:var(--text)}
.approval-checks .check{margin:0}
#approvalForm footer{border-top:1px solid var(--line)}
#approvalForm .actions{flex-wrap:wrap;justify-content:flex-end}
#approvalForm .actions span{margin-right:auto;font-size:12px}
#approvalError{margin:0 0 9px;color:var(--red)}
@media(max-width:605px){
  .approval-fields{grid-template-columns:minmax(0,1fr)}
  #approvalForm header,#approvalForm footer,.approval-body{padding:11px 13px}
  #approvalForm .actions span{width:100%}
  .approval-quote,#approvalPrevious:not([hidden]){gap:8px;padding:9px}
  .approval-quote button{font-size:12px;padding:8px}
}

#importMeetingDialog{max-height:92dvh;padding-bottom:0;overflow:auto;overflow-wrap:anywhere;scroll-padding-bottom:76px}
#importMeetingDialog h2{margin:0 0 14px;font-size:18px}
#importMeetingDialog fieldset{padding:0;margin:0;border:0;min-width:0}
#importMeetingDialog .actions{flex-wrap:wrap}
#importMeetingDialog .wm-actions{position:sticky;bottom:0;justify-content:flex-end;padding:14px 0;background:var(--panel);border-top:1px solid var(--line)}
#importMeetingDialog label,#importStatus{color:#c1ccde}
#importMeetingDialog textarea,#importMeetingDialog input{font-size:14px;min-width:0}
#importMeetingDialog button:disabled{cursor:default;opacity:.6}
#importPreview label{flex:1 1 160px;min-width:0}
#importPreview label:last-child{flex-grow:3}
#importResolutions>div{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:12px;padding:9px 4px;border-top:1px solid var(--line);font-size:13px}
#importResolutions .wm-summary{white-space:pre-wrap}
#importResolutions button{padding:6px 10px}

.week-guide { margin: .65rem 0; font-size: .85rem; line-height: 1.6; }
.week-guide summary { color: #abcaff; cursor: pointer; width: fit-content; }
.week-guide table { width: 100%; table-layout: fixed; margin: .5rem 0; }
.week-guide :is(th,td) { padding: .25rem .45rem; text-align: left; white-space: normal; overflow-wrap: anywhere; }
.week-guide p { margin: .25rem 0; }

/* Cross-week publication worklist and reminder, beside the personal review tabs. */
#publicationWork{margin:0 0 12px;padding:10px 14px;border:1px solid var(--line);border-radius:11px;background:var(--panel)}
#publicationSummary{font-size:13px;cursor:pointer}
#publicationSummary span{margin-left:16px}
#publicationList{max-height:40vh;overflow:auto;font-size:13px}
#publicationList section{margin-top:12px}
#publicationList strong{display:block;padding-bottom:5px;color:var(--blue)}
#publicationList button{display:grid;text-align:left;gap:3px;width:100%;overflow-wrap:anywhere;background:transparent;border:0;border-top:1px solid var(--line);border-radius:0;font-size:13px}
#publicationList button:hover{background:var(--panel2)}
#publicationList small{font-weight:400;font-size:12px}
#publicationSchedule,#publicationPlan,#publicationPlan label{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0}
#publicationSchedule{margin-bottom:10px;font-size:12px}
#publicationPlan{margin-left:auto}
#publicationPlan button,#publicationPlan input{font-size:12px;padding:5px 8px;width:auto}
#publicationSchedule[hidden],#publicationPlan[hidden]{display:none}
.publish-due{color:var(--amber);font-weight:600}

#draftCompletion {margin:12px 0;overflow-wrap:anywhere}
#draftCompletion article {padding:12px;border:1px solid var(--border,#414958);border-radius:9px;margin-top:9px}
#draftCompletion p {margin:6px 0 10px}
#draftCompletion .actions {display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}
#draftCompletion .actions button {white-space:normal}

/* The same controls travel with the card into the detached window. */
.spark-voice { min-width:0; margin:8px 0; font-size:12px; line-height:1.55; color:var(--text); overflow-wrap:anywhere }
.spark-voice [hidden], .sv-paragraph[hidden], #sv-review[hidden] {display:none!important}
.spark-voice .sv-row { display:flex;align-items:center;flex-wrap:wrap;gap:6px }
/* Keep the foreground/background pair from button.primary on confirmation actions. */
.spark-voice button,.sv-paragraph { font-size:12px; padding:5px 9px; line-height:1.5 }
.spark-voice .sv-mic,#sv-review,.sv-paragraph {display:inline-flex;align-items:center;justify-content:center;gap:5px}
.spark-voice .sv-mic {border-color:#45679e;color:#c0d6ff;background:#1a2b45}
.spark-voice[data-state="on"] .sv-mic {border-color:#63904e;color:var(--green);background:#1d301f}
.spark-voice .sv-status { color:var(--muted); font-size:12px; margin:5px 0 0 }
.spark-voice .sv-status[data-warn="true"] {color:var(--amber)}
.spark-voice .sv-subtle,.sv-paragraph { background:transparent; color:var(--blue); border-color:transparent; padding:4px }
.spark-voice .sv-subtle:hover,.sv-paragraph:hover { border-color:var(--line); background:var(--panel2) }
.sv-paragraph { display:flex; margin:5px 0 0; font-size:11px; color:#aebddb }
.spark-voice progress { width:52px; height:6px; accent-color:var(--green) }
.spark-voice .sv-box { margin:7px 0; padding:9px; border:1px solid var(--line); border-radius:8px; background:var(--panel2) }
.spark-voice .sv-box > * + * {margin-top:7px}
.spark-voice .sv-box label { display:grid; gap:4px; margin:0; color:#c4cedf;font-size:12px }
.spark-voice .sv-box select,.spark-voice .sv-box input { min-width:0; max-width:100%; width:100%; padding:6px; font-size:12px }
.spark-voice input::placeholder { color:var(--muted); opacity:1 }
.spark-voice .sv-box .sv-row label { flex:1 1 86px; min-width:0 }
.spark-voice .sv-box textarea { font-size:13px; width:100%; margin:0; min-height:76px }
.spark-voice .sv-box p { margin:6px 0 0; color:#b9c2d4 }
.spark-voice .sv-terms,.spark-voice .sv-original,.spark-voice .sv-preview { white-space:pre-wrap; overflow-y:auto; max-height:8em; user-select:text }
.spark-voice .sv-preview { background:var(--bg); border-inline-start:3px solid var(--blue); padding:7px 9px; margin-top:5px; font-size:13px }
.spark-voice .sv-preview em { color:#a1abc1; font-style:italic }
.spark-voice .sv-original { color:var(--text); font-size:13px }
.spark-voice .sv-terms { max-height:6em; color:#bdcef0 }
#reviewCommentDialog:has(.spark-voice) {max-height:90vh;overflow-y:auto}

/* Shared by the board, review queue and the detached project panel. */
#view-meeting-items > .toolbar{flex-wrap:wrap}
.live-entry:not([hidden]),.live-line,.live-buttons,.live-lead,.live-opt:not([hidden]){
  display:flex;align-items:center;flex-wrap:wrap;gap:7px 10px;min-width:0
}
.live-entry,.live-strip,.live-dialog{overflow-wrap:anywhere}
.live-entry .live-enter{background:var(--panel);border-color:var(--line);color:var(--green)}
.live-entry .live-enter:hover{border-color:var(--green)}
.live-entry .live-opt,.live-dialog .live-opt{margin:0;font-size:12px;cursor:pointer;color:#c5cddd}
.live-opt input.check{width:16px;height:16px;margin:0;accent-color:var(--green);flex-shrink:0}
.live-entry[hidden],.live-opt[hidden],.live-dialog label[hidden],.live-strip[hidden],
.mi-detail.live-locked #miFollowControl{display:none}
#liveHint,.live-status,#liveDraftProgress,.live-warning{font-size:12px}
#liveHint{color:#a7b4ca;max-width:100%}
.live-strip{
  flex:none;min-width:0;margin:0 0 14px;padding:10px 13px;border-radius:10px;
  border:1px solid #354842;background:#141e22;color:var(--text);text-align:left
}
.live-main,.live-lead,.live-buttons{max-width:100%}
.live-lead{font-size:12px}
.live-lead b{color:var(--green);display:inline-flex;align-items:center;gap:6px}
.live-lead b::before{content:"";width:7px;height:7px;background:currentColor;border-radius:50%}
.live-lead progress{height:5px;width:68px;border:none;border-radius:3px;accent-color:var(--green);overflow:hidden}
.live-lead progress::-webkit-progress-bar{background:#38433b}
.live-lead progress::-webkit-progress-value{background:var(--green)}
.live-topic{flex:1 1 170px;min-width:0;font-weight:600;font-size:13px}
.live-buttons{gap:6px}
.live-line .live-buttons{margin-left:auto}
.live-strip button{padding:6px 9px;font-size:12px;min-height:30px}
.live-strip .live-skip{padding-inline:14px;background:#1c3348;color:#c6e4ff;border-color:#5988b3;font-weight:600}
.live-strip .live-skip:enabled:hover{background:#294864;border-color:#95c8f5}
.live-strip .live-end{color:#ffb2b5;border-color:#623846}
.live-strip .live-retry,.live-warning{color:var(--amber)}
.live-status,#liveDraftProgress:not(:empty),.live-warning:not(:empty){display:block;margin-top:5px}
.live-status{color:#c2cdd9}
#liveDraftProgress{color:#acd3ff}
.live-mini{display:none;margin:12px 0 8px}
.mi-floating-detail .live-mini:not([hidden]){display:block}
.live-mini .live-buttons:not(:empty){margin-top:8px}
.mi-item[aria-current=step]{border-color:var(--green);background:#1c2921;box-shadow:inset 3px 0 var(--green)}
.mi-item[aria-disabled=true]{cursor:default}
.live-dialog{width:min(540px,calc(100vw - 22px))}
.live-dialog .live-opinions{max-height:25dvh;overflow:auto;padding:0 10px;margin:10px 0;background:var(--bg);border-radius:8px;font-size:13px;white-space:pre-wrap}
.live-dialog .live-opinions b{color:var(--blue)}
.live-dialog .live-opt{gap:7px;color:var(--amber)}
.live-dialog label input[name=budget]{display:block;width:100%;margin-top:5px}
.live-dialog .actions{flex-wrap:wrap}
.live-dialog::backdrop{background:#02050aba}
@media(max-width:650px){
  .live-line .live-buttons{margin-left:0}
  .live-strip{padding:10px}
  .live-topic{flex-basis:100%}
  .live-entry{width:100%}
}
/* Reserve the board for the live agenda, even if the browser refuses PiP. */
#view-meeting-items.live-running > :is(.toolbar,#recordProgress,#miPreArchive,.mi-view-controls){display:none}
.live-schedule{padding-left:24px}
.live-schedule li{padding:6px 2px;color:#bec9db}
.live-schedule li[aria-current=step]{color:var(--green);font-weight:600}
.live-summary{font-size:12px;color:#afbdd1}
.live-summary button{padding:5px 9px;font-size:12px;color:#c5ddff;border-color:#405b84}
.live-consent button{margin-left:6px}
.live-summary-text{white-space:pre-wrap;overflow:auto;max-height:23dvh;margin:7px 0;padding:9px 12px;background:#101a25;color:var(--text);border-radius:7px}

/* Shared schedule stays outside the meeting cursor and the material filters. */
#cycleBar,#cycleSettings,.cycle-line{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
#cycleBar,#cycleSettings{justify-content:space-between}
#cycleBar{background:var(--panel,#151a22);border:1px solid #333d50;border-radius:10px;padding:10px 12px;margin:12px 0}
#cycleBar[hidden],#cycleSettings[hidden],.live-running #cycleBar{display:none}
#cycleBar button,#cycleBar select{font-size:13px;padding:6px 10px;width:auto;min-height:32px}
.cycle-line b,.cycle-prev{color:#b3d4ff}
.cycle-line .cycle-soon{color:#baf664}
.cycle-dialog{width:min(450px,94vw)}
.cycle-dialog form{display:grid;gap:14px}
.cycle-dialog label{display:grid;gap:6px}
.cycle-dialog p{margin:0;line-height:1.65}
.cycle-dialog .actions{justify-content:flex-end}
.cycle-error{color:#ffd383}
.cycle-error:empty{display:none}

/* Compare adjacent material weeks without losing the selected agenda. */
#cycleBar .cycle-reconcile-open{color:#bfdbff;border-color:#445d80}
.cycle-reconcile{width:min(1100px,96vw);height:min(780px,94dvh);max-width:96vw;max-height:94dvh;padding:0;overflow:hidden}
.cycle-reconcile[open]{display:flex;flex-direction:column}
.cycle-reconcile :is(h3,h4,p){margin:0}
.cycle-reconcile :is(button,input,select){min-width:0;max-width:100%;font-size:13px}
.cycle-reconcile button:disabled{opacity:.6;cursor:wait}
.cr-heading,.cr-tools,.cr-buttons,.cr-status{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.cr-heading{justify-content:space-between;padding:14px 18px 0}
.cr-heading h3{font-size:18px}
.cr-tools{padding:12px 18px}
.cr-tools :is(select,input){width:auto;flex:1 1 auto;min-height:36px}
.cr-tools input{flex:1 1 150px}
.cr-notice:not(:empty){padding:8px 18px;color:var(--green);background:#162420}
.cr-notice[role=alert]:not(:empty){color:#ffcc96;background:#35252b}
.cr-main{display:grid;grid-template-columns:260px minmax(0,1fr);min-height:0;flex:1;border-top:1px solid var(--line)}
.cr-list,.cr-details{min-height:0;overflow:auto;overscroll-behavior:contain;overflow-wrap:anywhere}
.cr-list{padding:8px;background:#0f1219;border-right:1px solid var(--line)}
.cr-list button{display:block;text-align:left;width:100%;padding:9px 10px;margin-bottom:3px;background:none;border-color:transparent;font-weight:500}
.cr-list button:hover{background:#1a2030}
.cr-list button[aria-current=true]{background:#222e42;border-color:#54739a}
.cr-list button strong{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;line-height:1.45}
.cr-list button span{display:block;margin-top:4px;font-size:12px}
.cr-details{padding:16px 18px}
.cr-details h4{font-size:16px;line-height:1.45}
.cr-status{margin:8px 0;color:#c8d3e7;font-size:13px}
.cr-status strong{font-weight:600;border-radius:5px;background:#253144;padding:2px 7px}
.cr-active{color:#b8ee82}
.cr-check{color:#ffce85}
.cr-locked{color:#a5b1c5}
.cr-columns{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:14px}
.cr-period{border:1px solid #323b4d;border-radius:10px;background:#10141b;padding:12px;font-size:13px;min-width:0}
.cr-buttons[hidden]{display:none}
.cr-period .muted,.cr-details .muted{color:#a4afc1;font-size:12px}
.cr-period p,.cr-period summary,.cr-vote{margin-top:6px}
.cr-vote{padding-top:10px;border-top:1px solid var(--line)}
.cr-vote + .cr-vote{margin-top:12px}
.cr-period :is(summary,a){color:#99bfff}
.cr-period summary{cursor:pointer}
.cr-period details p{white-space:pre-wrap;line-height:1.65;color:#d0d9e7}
.cr-confirm,.cr-buttons{margin-top:14px}
.cr-confirm{padding:12px;border:1px solid #77603a;border-radius:9px;background:#251f16}
.cr-confirm p{color:#ffe2a9;line-height:1.65}
.cr-buttons{justify-content:flex-end}
.cr-buttons .cr-undo{color:#ffc798;border-color:#755440}
@media(max-width:810px){
  .cr-main{grid-template-columns:200px minmax(0,1fr)}
  .cr-columns{grid-template-columns:minmax(0,1fr)}
}
@media(max-width:600px){
  .cr-main{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(68px,18dvh) minmax(0,1fr)}
  .cr-list{border:0;border-bottom:1px solid var(--line)}
  .cr-list button{margin-bottom:1px;padding:6px}
  .cr-list button strong{-webkit-line-clamp:1}
  .cr-heading{padding:8px 10px 0}
  .cr-details,.cr-tools{padding:10px}
  .cr-tools :is(select,input){padding:6px 8px;min-height:32px}
  .cr-tools input{flex-basis:85px}
  .cr-period{padding:10px}
}

#weeklyCycle{margin:10px 0;padding:10px 12px;border-radius:9px;background:#121922;border:1px solid #303c4c}
#weeklyCycle[hidden]{display:none}
#weeklyCycle button,.cycle-window button{font-size:13px;min-height:32px;padding:6px 10px}
.cycle-window,.cycle-issues{flex-basis:100%;min-width:0;margin-top:8px;line-height:1.55;font-size:13px}
.cycle-window summary,.cycle-issues summary{cursor:pointer;color:#b3d4ff}
.cycle-issues summary{color:#ffd383}
.cycle-window label{display:grid;gap:4px;min-width:0}
.cycle-window input{max-width:100%;min-width:0;font-size:14px}
.cycle-window .cycle-line{align-items:end;gap:12px}
.cycle-results:not(:empty),.cycle-window .cycle-error:not(:empty){margin-top:10px}
.cycle-window-list{padding:0;margin:8px 0;max-height:min(290px,40vh);overflow:auto;list-style:none}
.cycle-window-list li{padding:6px 2px;border-top:1px solid #303c4c;overflow-wrap:anywhere}
.cycle-window-list small{display:block;font-size:12px}

/* Weekly minutes live beside the week picker, so use the panel's available width. */
.wm-list {
  container-type:inline-size;
  border:1px solid var(--line);
  border-radius:10px;
  overflow:hidden;
}
.wm-list, .wm-dialog {
  font-size:13px;
  line-height:1.55;
  overflow-wrap:anywhere;
}
.wm-grid {
  display:grid;
  grid-template-columns:20px minmax(0,1.25fr) 85px minmax(0,1fr) 88px 56px;
  align-items:center;
  gap:6px 12px;
  padding:12px;
}
.wm-head, .wm-empty {
  color:#aab4c5;
  font-size:12px;
  background:#10131a;
  padding:9px 12px;
}
.wm-empty {padding:24px;text-align:center}
.wm-phase {
  margin:0;
  padding:8px 12px;
  background:#1e2a3c;
  color:#c7dcff;
  border-top:1px solid var(--line);
  font-size:13px;
  line-height:1.5;
}
.wm-prior {margin-top:12px}
.wm-prior > summary {cursor:pointer;font-size:13px;color:#b9d3ff;padding:8px 0}
.wm-prior .wm-select {visibility:hidden}
.wm-prior .wm-state > a {display:block;white-space:normal}
.wm-row {border-top:1px solid var(--line)}
.wm-row:hover > .wm-grid, .wm-row.is-open > .wm-grid {background:var(--panel2)}
.wm-row:has(.wm-select:checked) > .wm-grid {background:#1c2a22;box-shadow:inset 3px 0 var(--green)}
.wm-grid .wm-select {width:17px;height:17px;margin:0;accent-color:var(--green);cursor:pointer}
.wm-grid .wm-select:disabled {cursor:default;opacity:.6}
.wm-list button, .wm-dialog button {padding:6px 10px;font-size:13px}
.wm-list button.wm-toggle {
  display:flex;
  width:100%;
  align-items:baseline;
  padding:0;
  text-align:left;
  border:none;
  background:none;
  color:var(--text);
  line-height:1.45;
}
.wm-toggle::before {content:'▸';flex:0 0 15px;color:var(--blue)}
.wm-toggle[aria-expanded=true]::before {content:'▾'}
.wm-toggle:hover span {color:var(--blue)}
.wm-toggle span, .wm-summary {
  display:-webkit-box;
  -webkit-box-orient:vertical;
  -webkit-line-clamp:2;
  overflow:hidden;
}
.wm-summary {color:#cbd3e0;-webkit-line-clamp:3}
.wm-list .wm-project .wm-meta {padding:4px 0 0 15px}
.wm-project .wm-first-notice {display:flex;flex-wrap:wrap;gap:0 8px;font-variant-numeric:tabular-nums}
.wm-first-notice .wm-link {white-space:normal}
.wm-meta {color:#a3adc0;font-size:12px}
.wm-meta, .wm-line, .wm-opinion, .wm-choice {min-width:0}
.wm-choice {display:grid;gap:2px}
.wm-money, .wm-hint {color:var(--amber);font-size:12px}
.wm-ready {color:var(--green)}
.wm-state {font-size:12px;color:#b6c0d2}
.wm-state > div {margin-top:4px}
.wm-action {text-align:right}
.wm-action button {width:100%}
.wm-action .wm-edit {border-color:#526b95;color:#b9d3ff;background:#1e2d46}
.wm-action .wm-edit:hover {border-color:var(--blue)}
.wm-list :is(input, button, summary):focus-visible, .wm-dialog :focus-visible, .wm-prior > summary:focus-visible {
  outline:2px solid var(--blue);
  outline-offset:2px;
}
.wm-detail {padding:14px 18px 16px 44px;background:#10131a;border-top:1px solid var(--line)}
.wm-line, .wm-opinion {display:flex;align-items:center;flex-wrap:wrap;gap:4px 12px}
.wm-line + .wm-hint, .wm-line + .wm-text, .wm-hint + .wm-text {margin-top:8px}
.wm-link, .wm-vote {font-size:12px;color:#98beff}
.wm-link {white-space:nowrap}
.wm-label {display:block;margin-top:14px}
.wm-originals {margin-top:6px}
.wm-opinion {border-left:2px solid #586b89;padding:4px 0 4px 12px;margin:8px 0}
.wm-text {white-space:pre-wrap;color:#d6deec;flex-basis:100%}
.wm-history {margin-top:12px;color:#b6c0d2;font-size:12px}
.wm-history summary {color:#98beff;cursor:pointer}
.wm-history > * + * {margin-top:6px}
.wm-history > a {display:inline-block;margin-right:8px}
dialog.wm-dialog {max-height:90dvh;overflow:auto;background:var(--panel)}
dialog.wm-dialog[open] {display:flex;flex-direction:column}
.wm-dialog-body {overflow:auto;overscroll-behavior:contain;scrollbar-width:thin;margin:-5px;padding:5px}
.wm-dialog h3 {margin:0 0 8px;font-size:18px}
.wm-dialog .wm-hint:not(:empty) {margin-top:8px}
.wm-dialog .wm-originals {max-height:25vh;overflow:auto;margin:10px 0 14px}
.wm-dialog .wm-fields {display:flex;gap:12px;flex-wrap:wrap}
.wm-fields > label:first-child {flex-basis:215px}
.wm-dialog label {color:#c1ccde;flex:1 1 160px;min-width:0}
.wm-dialog input, .wm-dialog select, .wm-dialog textarea {font-size:14px}
.wm-dialog textarea {min-height:112px}
.wm-dialog .wm-preview:not([hidden]) {
  display:grid;
  gap:8px;
  justify-items:start;
  padding:12px;
  margin-top:10px;
  border-radius:8px;
  background:#10131a;
}
.wm-dialog .wm-footer {
  margin-top:14px;
  padding-top:12px;
  border-top:1px solid var(--line);
}
.wm-dialog .wm-footer .wm-hint:not(:empty) {margin:0 0 10px}
.wm-dialog .wm-actions {justify-content:flex-end}
.wm-dialog button.primary {background:var(--green);color:#10130b}
.wm-dialog button:disabled, .wm-list button:disabled {cursor:default;opacity:.65}
@container (max-width:720px) {
  .wm-head {display:none}
  .wm-row:first-of-type {border-top:0}
  .wm-grid {
    grid-template-columns:20px minmax(0,1fr) 85px 56px;
    gap:7px;
  }
  .wm-project {grid-column:2 / -1}
  .wm-choice {grid-column:2;display:flex;flex-wrap:wrap;gap:3px 8px;align-items:center}
  .wm-state {grid-column:3}
  .wm-summary {grid-row:3;grid-column:2 / -1}
  .wm-detail {padding:12px 12px 12px 39px}
}
@container (max-width:390px) {
  .wm-grid {grid-template-columns:20px minmax(0,1fr) 56px}
  .wm-choice {grid-column:2 / -1}
  .wm-state {grid-column:2;grid-row:4}
  .wm-action {grid-column:3;grid-row:4}
  .wm-detail {padding:12px}
}
@media (max-width:560px) {
  dialog.wm-dialog {padding:14px}
}

#view-meetings .split {grid-template-columns:minmax(204px,23%) minmax(0,1fr);gap:16px}
#meetingList {overflow:auto;max-height:calc(100vh - 210px);scrollbar-width:thin}
#meetingList button {line-height:1.6;overflow-wrap:anywhere}
#meetingList button small, #weeklyCounts {color:#b1b9c7;font-weight:400}
#weeklyPanel .week-head {display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
#weeklyPanel .week-tools {display:flex;align-items:center;gap:8px;flex-wrap:wrap}
#weeklyPanel #copyWeekMd {background:#203545;color:#e0f4ff;border-color:#537d9a}
#weeklyPanel #copyWeekMd:hover:not(:disabled) {background:#2a495e}
#weeklyPanel .week-tools button:disabled {opacity:.65;cursor:default}
#weekCopyDialog textarea {height:34vh;font:13px/1.6 ui-monospace,monospace}
#weekCopyHint {color:#cbd4e5;font-size:14px;line-height:1.6}
@media(max-width:480px){
  #weeklyPanel .week-tools {gap:6px}
  #weeklyPanel .week-tools button {padding:9px 7px;font-size:13px}
  #weeklyHeading span {display:inline-block}
}
#weeklyPanel h2 {font-size:17px;margin:0 0 5px}
#weeklyPanel .week-actions {flex-wrap:wrap;gap:8px;margin:16px 0 12px}
#weeklyMessage:not(:empty) {color:#cbd4e5;font-size:13px;margin:10px 0;overflow-wrap:anywhere}
#weeklyPanel:not([hidden]) + #meetingEditor {margin-top:20px;padding-top:14px;border-top:1px solid var(--line)}
#meetingEditor summary {color:#c2cbd8;cursor:pointer;font-size:13px}
#meetingEditor[open] summary {margin-bottom:12px}
#meetingEditor .actions {flex-wrap:wrap}
#meetingEditor .res-remove {padding:4px 7px}
#meetingEditor #meetingSource {max-width:100%}
@media(max-width:1000px){
  #view-meetings .split {grid-template-columns:minmax(0,1fr)}
  #meetingList {max-height:150px}
}

.wm-action {display:grid;gap:5px}
.wm-action .wm-confirm {color:#d5e9ba;border-color:#516241}
dialog.wm-resolution {width:min(650px,calc(100vw - 26px));padding:22px;border-color:#45526a}
.wm-resolution .wm-history {margin:8px 0}
.wm-resolution .wm-text {margin-top:8px}
.wm-edit-fields {
  display:grid;
  grid-template-columns:minmax(0,1.6fr) minmax(0,.8fr) minmax(0,1fr);
  gap:12px;
  margin-top:16px;
}
.wm-edit-fields label {display:grid;gap:5px;margin:0}
.wm-edit-fields :is(.wm-field-project-input,.wm-field-note) {grid-column:1/-1}
.wm-edit-fields .wm-field-talk {grid-column:2/-1}
.wm-edit-fields:has(.wm-field-budget[hidden]) .wm-field-round {grid-column:2/-1}
.wm-edit-fields :is(input,select,textarea) {min-width:0;width:100%;margin:0}
.wm-edit-fields input[readonly] {background:#161c26;color:#b1bfd4}
.wm-reply-options:not([hidden]) {
  grid-column:1/-1;
  flex:1 0 100%;
  display:grid;
  grid-template-columns:repeat(auto-fit,minmax(min(155px,100%),1fr));
  align-items:end;
  gap:10px;
  min-width:0;
  padding:12px;
  background:#10151f;
  border:1px solid #35445b;
  border-radius:9px;
}
.wm-fields .wm-reply-options {margin-bottom:12px}
.wm-reply-options label {margin:0}
.wm-reply-options :is(select,input) {min-width:0;background:#171e29;border-color:#435068}
.wm-reply-help {grid-column:1/-1;font-size:12px;color:#b9d3ff}
.wm-dialog label[hidden] {display:none}
.wm-dialog label.wm-combine:not([hidden]) {
  display:flex;
  min-height:40px;
  gap:8px;
  align-items:center;
  color:var(--text);
  cursor:pointer;
}
.wm-dialog .wm-combine input {width:17px;height:17px;margin:0;accent-color:var(--green)}
#resolutionRows .res-options {grid-column:1/-1;justify-self:start;color:#c0d8ff;font-size:12px;padding:5px 8px}
#resolutionRows .res-note {min-height:32px;min-width:0;padding:6px 8px;font-size:12px}
.wm-resolution .wm-help:not(:empty) {margin-top:14px;line-height:1.6;color:#bac9dd}
.wm-resolution .wm-actions {gap:10px}
.wm-resolution .wm-actions button {padding:8px 16px}
@media(max-width:520px) {
  dialog.wm-resolution {padding:14px}
  .wm-edit-fields {grid-template-columns:repeat(2,minmax(0,1fr))}
  .wm-edit-fields :is(.wm-field-decision,.wm-field-main,.wm-field-talk),
  .wm-edit-fields:has(.wm-field-budget[hidden]) .wm-field-round {grid-column:1/-1}
}

/* The same review fields are used in the week, the meeting and the floating panel. */
.execution-card {
  padding:10px 12px;
  background:#101821;
  border:1px solid #32475b;
  border-radius:9px;
  color:#d9e3f2;
  margin:9px 0 12px;
  line-height:1.6;
  font-size:12px;
  overflow-wrap:anywhere;
}
.execution-card > * + *, .execution-card details > * + * {margin-top:6px}
.execution-card > .wm-line > strong {color:#b5d7ff}
.execution-card .execution-focus {
  border-left:3px solid var(--green);
  background:#182531;
  padding:6px 9px;
  gap:4px 8px;
}
.execution-focus .wm-meta {color:#c5d1e0}
.execution-posts .execution-post + .execution-post {border-top:1px solid #29384a;padding-top:5px}
.execution-post-heading {display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 10px}
.execution-post-heading strong {color:#d9e3f2}
.execution-excerpt {color:#c2cedd}
.wm-evidence {
  min-width:0;
  margin-top:6px;
  padding-top:7px;
  border-top:1px solid #32475b;
  font-size:12px;
  line-height:1.6;
  overflow-wrap:anywhere;
}
.wm-evidence > h4 {margin:0 0 4px;font-size:13px;color:#b5d7ff}
.wm-evidence > .wm-text {font-variant-numeric:tabular-nums}
.wm-evidence > .wm-text + .wm-source {margin-top:5px}
.wm-evidence .wm-source:not([data-floor]) .wm-link {white-space:normal}
.execution-card summary, .execution-options summary {cursor:pointer;color:#b3ceff}
.execution-card .execution-settings {margin-left:auto;font-size:12px;padding:4px 8px}
.execution-card .mi-scene-edit {display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.mi-scene-edit select {flex:1 1 150px;min-width:0;color:#d9e3f2}
.mi-scene-edit :is(select,button) {font-size:12px;padding:6px 8px}
.mi-scene-edit button:enabled {background:var(--green);color:#11190b}
.mi-scene-edit button:disabled {opacity:.65}
.mi-scene-hint:empty {display:none}
.execution-card ~ .mi-opinion-buttons {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,120px),1fr))}
.mi-opinions label[hidden], .wm-dialog .execution-options[hidden], .live-dialog .wm-reply-options[hidden],
.execution-options label[hidden] {display:none}
.mi-opinions input.mi-vote-budget {width:100%;min-width:0;margin:6px 0}
.wm-dialog .execution-scene, .execution-upgrade {grid-column:1/-1}
.wm-dialog .execution-scene select:disabled, .live-dialog .execution-scene select:disabled {opacity:1;color:#aacdf6}
.execution-options .execution-wide {grid-column:1/-1;overflow-wrap:anywhere}
.execution-options:not([hidden]) {grid-template-columns:repeat(2,minmax(0,1fr))}
.execution-options .execution-preview {color:#c4eca0;font-size:13px;line-height:1.6}
.execution-check {font-size:13px;border-block:1px solid #32475b;padding-block:10px}
.execution-check-fields {display:grid;grid-template-columns:minmax(0,1fr);gap:10px;padding-top:12px}
.execution-check-fields .wm-hint:empty {display:none}
.execution-check-fields button {font-size:12px;padding:7px 12px}
.execution-check-fields .check-add {color:#dcfba7;background:#24331b;border-color:#587441}
.execution-check-fields .check-reset {color:#d2deec}
.execution-options textarea, .wm-dialog .execution-options textarea {min-height:4.6em;resize:vertical}
.live-dialog .wm-reply-options {margin-top:10px}
.live-dialog .wm-reply-options :is(input,textarea,select){display:block;width:100%;min-width:0;margin-top:4px}
.live-dialog .wm-reply-options label {color:#c1ccde;font-size:13px}
.live-dialog form .wm-reply-help {grid-column:1/-1}
.live-dialog[open] {max-height:91dvh;overflow:auto}
.live-dialog form .actions {position:sticky;bottom:0;background:var(--panel);padding:10px 0;box-shadow:0 18px 0 var(--panel)}
.live-dialog [role=alert]:not(:empty) {color:#ffc787;position:sticky;bottom:54px;background:var(--panel);padding:6px 0}

/* One compact grant breakdown for the vote, chair and weekly editor. */
.partial-head,.partial-box,.partial-condition,.partial-proof{min-width:0;grid-column:1/-1}
.partial-box[hidden],.partial-head[hidden],.partial-condition[hidden],.partial-proof[hidden]{display:none!important}
.partial-head:not([hidden]),.partial-condition:not([hidden]){display:flex;align-items:center;flex-wrap:wrap;gap:7px}
.partial-head select,.partial-condition select{min-width:0;max-width:100%;width:auto;flex:1 1 155px}
.partial-box:not([hidden]){background:#101820;border:1px solid #354657;border-radius:10px;padding:10px;display:grid;gap:7px;font-size:13px;overflow-wrap:anywhere}
.partial-note{color:#b6c4d9;font-size:12px;line-height:1.65}
.partial-note summary,.partial-proof summary{color:#add2ff;cursor:pointer}
.partial-error{color:#ffcd77;font-size:13px}
.partial-bar{display:flex;overflow:hidden;border-radius:4px;height:8px;gap:2px}
.partial-bar i{background:#94bbec}
.partial-bar i.add{background:#baf568}
.partial-bar i.cut{background:#ffc279}
.partial-bar i.held{background:#c9b5ff}
.partial-values{display:flex;gap:6px;flex-wrap:wrap}
.partial-values div{flex:1 1 68px;color:#cdd9ea;line-height:1.6;font-size:12px}
.partial-values strong{display:block;font-size:16px;color:#f0f6fd;font-variant-numeric:tabular-nums}
.partial-values .add strong{color:#baf568}
.partial-proof[open]>div{margin:9px 0;display:grid;gap:9px;grid-template-columns:repeat(auto-fit,minmax(min(170px,100%),1fr))}
.partial-fix{font-size:13px;white-space:normal}
`,
panelCSS: String.raw`:host{color-scheme:dark;--bg:#11151c;--surface:#1c222d;--line:#30394a;--fg:#eef2fa;--sub:#acbacf;--lime:#bcf36a;--blue:#92bfff;--warn:#ffc17c;font:14px/1.6 system-ui,"Microsoft YaHei",sans-serif;background:var(--bg);color:var(--fg)}
*{box-sizing:border-box}
.stage{height:100dvh;margin:0;display:flex;flex-direction:column}
[hidden]{display:none!important}
header,footer,main,dialog{padding:12px 16px}
header{border-bottom:1px solid var(--line)}
main{overflow:auto;flex:1;overscroll-behavior:contain;overflow-wrap:anywhere;scrollbar-width:thin;padding-bottom:24px}
footer{background:#161c24;border-top:1px solid var(--line);display:grid;gap:10px}
.row{display:flex;gap:9px;align-items:center;flex-wrap:wrap}
.space{flex:1;text-align:right}
.meta,small{font-size:12px;color:var(--sub);font-weight:450}
#member{margin-top:3px}
h1,h2,p{margin:0 0 9px}
h1{font-size:19px;line-height:1.45}
h2{font-size:14px;margin-top:18px}
button,textarea{font:inherit}
button{font-weight:600;color:var(--fg);background:#222934;border:1px solid #3a4558;border-radius:8px;cursor:pointer;padding:7px 11px;min-height:36px}
button:hover{border-color:var(--blue);background:#263242}
button:disabled{opacity:.48;cursor:default}
button[aria-pressed=true]{color:var(--lime);border-color:#91bf50;background:#283523}
button.flat{border:0;background:none;color:var(--sub);min-height:28px;padding:2px 0}
button.flat:hover,.link,summary{color:var(--blue)}
#home{font-size:15px;color:var(--fg)}
.tour-launch{position:relative;flex:none;min-height:28px;padding:2px 6px;font-size:12px;color:var(--blue);background:#19283d;border-color:#3c5570}
.tour-launch[data-new=true]:not(:disabled)::after{content:"";position:absolute;top:-2px;right:-2px;width:6px;height:6px;border-radius:50%;background:var(--lime)}
#follow[aria-pressed=true],.accent{color:var(--lime)}
button.primary{flex:1;background:var(--lime);border-color:var(--lime);color:#142000;min-height:41px}
button:focus-visible,textarea:focus-visible,summary:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
nav{display:flex;gap:17px;border-bottom:1px solid var(--line)}
nav button.flat{padding:0 0 10px;border-radius:0}
nav button.flat[aria-pressed=true]{color:var(--lime);box-shadow:inset 0 -2px var(--lime)}
.card,.box{display:block;width:100%;text-align:left;border:1px solid var(--line);border-radius:10px;background:var(--surface);padding:12px;margin:9px 0}
.card small{display:block;margin-top:4px}
.card.current{background:#1d2922;border-color:#5a7847}
.card.followup{position:relative;padding:0}
.card.followup button{width:100%;overflow-wrap:anywhere;text-align:left;background:none;border-color:transparent;padding:8px 10px}
.card.followup button:hover{border-color:var(--blue)}
.card.followup button span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden}
.card.followup button:not(:last-child) small{padding-right:86px}
.card.followup .talk-floor{position:absolute;right:9px;bottom:2px;padding:7px 2px;max-width:82px;overflow-wrap:anywhere;white-space:normal;font-size:12px}
.box p,.quote,p{white-space:pre-wrap}
.box p:last-child{margin:0}
details{padding:9px 0;border-bottom:1px solid var(--line)}
summary{cursor:pointer;font-size:13px}
label{display:flex;align-items:center;gap:7px}
input{accent-color:var(--lime);width:16px;height:16px;margin:0}
.split button{flex:1}
#preview,#practiceHint{padding:8px 0;min-height:37px}
textarea{display:block;padding:11px;width:100%;resize:vertical;border-radius:8px;background:#0d1016;color:var(--fg);border:1px solid #43536b}
#copy{font-size:15px;line-height:1.7;min-height:200px;field-sizing:content;max-height:54vh}
.quote{display:block;text-align:left;white-space:pre-wrap;font-weight:400;color:var(--warn);border:0;border-left:2px solid var(--warn);border-radius:0;background:transparent;margin:8px 0;overflow-wrap:anywhere}
#notice{padding:8px 16px;background:#253143;color:var(--blue);font-size:13px}
#notice.error,.warn{color:var(--warn)}
dialog{width:calc(100% - 32px);max-width:400px;color:var(--fg);background:var(--surface);border:1px solid #485368;border-radius:12px;overflow-wrap:anywhere}
dialog::backdrop{background:#0009}
dialog h2{margin-top:0}
:disabled{pointer-events:none}
::selection{background:#547396;color:white}

/* Keep the active topic and ballot accessible at compact side panel widths. */
header{padding:9px 13px;max-height:47dvh;overflow:auto}
footer{padding:10px 14px}
#home:disabled{opacity:1;color:var(--fg)}
#room{background:#192331;border:1px solid #344458;border-radius:10px;margin-top:7px;padding:9px 10px;color:var(--fg);font-size:12px}
#room .row{gap:5px 9px}
#room button{padding:4px 8px;min-height:30px;font-size:12px}
#room button.flat{padding:2px;color:#bfd0e7}
#room button.primary{flex:0 1 auto}
#room #chair{flex:1;min-width:80px;font-weight:600;color:#d6e6ff}
#room #linkLabel{gap:4px;white-space:nowrap}
#room input{height:14px;width:14px}
#progress{display:block;accent-color:var(--lime);height:5px;width:100%;margin:5px 0 8px}
#room [hidden]{display:none!important}
#tally{color:#d9e3f5;line-height:1.45;overflow-wrap:anywhere}
#chairActions{margin-top:8px;justify-content:space-between}
#room #end{color:var(--warn)}
#room #skip{color:var(--blue);border-color:#536781}
.agenda-note{display:flex;gap:2px 8px;flex-wrap:wrap;align-items:baseline;margin:6px 0;font-size:13px}
.agenda-note strong{color:var(--blue)}
.agenda-note strong.accent{color:var(--lime)}
#syncError{color:var(--warn);margin:6px 0 0}
#saved{margin:0;padding:7px 14px;max-height:26dvh;overflow:auto;overflow-wrap:anywhere}
#saved summary{color:var(--warn)}
#actions button.primary:disabled{background:#2b3542;color:#d7e0ee;border-color:#455870;opacity:1}
#main>h1{font-size:17px;margin-bottom:5px}
#main>h2{margin:12px 0 6px}
#main>.meta button.link{color:var(--blue)}
#roomOpinions .box{white-space:pre-wrap}
#preview,#practiceHint{gap:5px}
:where(main,footer) :is(select,input,textarea){color:var(--fg)}
textarea::placeholder,input::placeholder{color:#a4b5c8}
.execution {display:grid;grid-template-columns:minmax(0,1fr);gap:6px}
.execution p {margin-bottom:0;line-height:1.5}
.execution .row {gap:6px}
.execution select,.vote-budget input {
  min-width:0;width:100%;height:auto;border:1px solid #536177;border-radius:8px;
  padding:6px 8px;font:inherit;background:#0d1016;color:var(--fg)
}
.execution select {flex:1;width:auto}
.execution details {padding:4px 0 0;border:0}
.execution details small {display:block;margin-top:8px}
.execution summary,.execution button.link {color:var(--blue)}
.execution-votes {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,130px),1fr));gap:6px}
.execution-votes button {font-size:13px;padding:6px 4px;line-height:1.4}
.vote-budget {display:grid;gap:5px;margin-top:9px;font-size:13px}
.execution select:focus-visible,.vote-budget input:focus-visible {outline:2px solid var(--blue);outline-offset:2px}

/* Keep the editor and all live voice callbacks mounted while reading proposal details. */
#panelTabs {display:grid;grid-template-columns:1fr 1fr;gap:5px;padding:8px 12px;background:#161c24;border-bottom:1px solid var(--line)}
#panelTabs button {border-color:transparent;background:none;color:#b8c7df;font-size:13px}
#panelTabs button[aria-selected=true] {background:#26364c;border-color:#526a8b;color:#f5f8ff}
.viewing-proposal > :is(header,#main,#actions,#saved,#notice) {display:none}
#proposalPane {display:flex;flex:1;flex-direction:column;min-height:0}
#proposalControls {padding:9px 14px 7px;border-bottom:1px solid var(--line);max-height:38dvh;overflow:auto}
#proposalPicker {width:100%;display:block;height:36px;padding:5px 8px;margin-bottom:5px;border-radius:8px;border:1px solid #475976;background:#18202c;color:var(--fg);font:inherit;font-size:13px}
#proposalMode {margin-bottom:7px}
#proposalMode button {flex:1;font-size:13px;min-height:32px;padding:4px 8px}
#proposalTarget {flex:1;min-width:115px;overflow-wrap:anywhere}
#proposalControls button.flat,#proposalBody button.flat {color:var(--blue);font-size:13px}
#proposalEditing {font-size:12px;margin:3px 0 0;overflow-wrap:anywhere}
#proposalBody {padding:14px 16px 26px;overflow:auto;overscroll-behavior:contain;overflow-wrap:anywhere;scrollbar-width:thin;flex:1}
#proposalBody:focus-visible,#proposalPicker:focus-visible {outline:2px solid var(--blue);outline-offset:-2px}
#proposalBody h1 {font-size:17px}
#proposalBody details>p {margin-top:6px}
#proposalBody details details {margin-left:9px;border-bottom:0}

.practice {border-color:#526a8b}
.practice h2 {margin-top:0;color:var(--blue)}
.practice>button {width:100%;color:var(--blue)}

/* The forum stays beside the panel. Reserve the narrow column for review. */
.talk-floor{display:inline-block;color:var(--blue);font-weight:650;line-height:1.65;text-decoration:underline;text-decoration-color:#557197;text-underline-offset:3px;white-space:nowrap;cursor:pointer}
.talk-floor:hover{color:#d4e6ff;text-decoration-color:currentColor}
.talk-floor:focus-visible{outline:2px solid var(--blue);outline-offset:2px;border-radius:3px}
.brief-list,.applicant-brief,.fund-row{font-size:13px;line-height:1.5;overflow-wrap:anywhere}
.applicant-brief{padding:9px 11px}
.brief-list{display:grid;gap:0}
.brief-row{padding:4px 0;min-width:0}
.brief-row+.brief-row{border-top:1px solid var(--line)}
.brief-label{color:var(--sub);font-size:12px;font-weight:550}
.brief-row>*+*,.applicant-brief>*+*{margin-inline-start:6px}
.brief-text{white-space:pre-line}
.review-focus{margin:2px 0 1px;padding:7px 10px;border-left:3px solid var(--lime);background:#141b25;border-radius:3px 7px 7px 3px;font-size:13px;font-weight:600}
.review-focus .meta{margin-top:2px}
.review-item{min-width:0;padding:6px 0}
.review-item+.review-item{border-top:1px solid var(--line)}
.review-item .row{align-items:baseline}
.review-item .brief-text,.review-item .meta{margin-top:2px}
.review-state{margin-inline-start:auto;font-size:12px;color:var(--sub)}
.fund-row{display:flex;align-items:baseline;justify-content:space-between;gap:8px;font-variant-numeric:tabular-nums;padding:2px 0}
.fund-row .meta{flex:none}
.fund-row span:last-child{text-align:right}
.execution details[open] summary{margin-bottom:6px}
.execution details .brief-list{margin-top:5px}
.execution [data-evidence-section]{margin-top:8px;min-width:0}
.execution [data-evidence-section]+[data-evidence-section]{border-top:1px solid var(--line);padding-top:9px}
.execution [data-evidence-section] h2{margin:0 0 4px;color:var(--fg);font-size:13px}
.execution [data-evidence-section] .brief-list+.brief-list{border-left:2px solid var(--blue);padding-left:8px}
.execution [data-evidence-section="funds"] .brief-text{font-variant-numeric:tabular-nums}
.update-agreement {
  background:#141b25;border:1px solid var(--line);border-radius:8px;padding:9px 10px;
  font-size:13px;line-height:1.5;font-variant-numeric:tabular-nums;overflow-wrap:anywhere
}
.schedule-head {display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;gap:4px;margin-bottom:5px}
.schedule-head span {font-size:12px}
.schedule-row {display:grid;grid-template-columns:4em minmax(0,1fr);align-items:baseline;gap:7px;margin-top:3px}
.schedule-beijing {font-weight:600;color:#c5ddff}
.update-agreement p {margin-top:5px}
.update-agreement summary {line-height:1.7}
.schedule-evidence {padding-top:6px;margin-top:7px;border-top:1px solid var(--line)}
.schedule-evidence .meta {margin-inline-start:6px}

.panel-voice{font-size:13px;line-height:1.55;margin:6px 0 10px;overflow-wrap:anywhere}
.panel-voice .row{gap:6px}
.panel-voice button{font-size:13px;min-height:32px;padding:4px 8px}
.panel-voice select{max-width:100%;min-width:0;flex:1;padding:5px 4px;min-height:32px;color:var(--fg);font:inherit;background:#10151d;border:1px solid #43536b;border-radius:8px}
.panel-voice .pv-mic{color:#c3dcff;background:#1b2c46;border-color:#5279a9}
.panel-voice .pv-mic[aria-pressed=true]{background:#283923;color:var(--lime);border-color:#91bf50}
.panel-voice button:disabled,.panel-voice select:disabled{color:#aebbcf;background:#1c222d;border-color:#30394a;opacity:1}
.panel-voice .pv-status{color:var(--sub);margin:6px 0 0;font-size:12px}
.panel-voice .pv-status.warn{color:var(--warn)}
.panel-voice .pv-stage{padding:10px;background:var(--surface);border:1px solid #43536b;border-radius:10px;margin:7px 0}
.panel-voice .pv-stage .row{margin-top:7px}
.panel-voice .pv-stage button.primary{color:#142000;background:var(--lime);opacity:1}
.panel-voice .pv-stage label{margin-bottom:6px}
.panel-voice .pv-stage textarea{font-size:13px}
.panel-voice .pv-history,.panel-voice .pv-preview{max-height:7em;overflow:auto;white-space:pre-wrap;user-select:text}
.panel-voice .pv-preview{border-left:2px solid var(--blue);padding:4px 8px;margin-top:7px;color:var(--blue)}
.panel-voice details{padding-bottom:2px;border:none}
.panel-voice .pv-tools{margin-top:5px;flex-wrap:wrap}
.panel-voice .pv-tools button{color:#bfd7fa;text-decoration:underline;text-underline-offset:3px;padding:2px 5px}
.panel-voice .pv-tools button:disabled{color:var(--sub);text-decoration:none}
.panel-voice .pv-sample{max-height:8em;overflow:auto;white-space:pre-wrap;user-select:text;background:#14271e;color:#e6f9d5;border-left:3px solid var(--lime);margin:6px 0;padding:6px 9px}
.panel-voice .pv-sample::before{content:"试音结果 · 仅预览";display:block;font-size:12px;color:var(--lime)}
.panel-voice [hidden]{display:none!important}
.panel-voice .pv-config{font-size:12px;color:var(--warn);margin:6px 0}

dialog.host-dialog {
  width:min(440px,calc(100vw - 18px));max-height:calc(100dvh - 20px);
  padding:15px;overflow:auto;overscroll-behavior:contain;color:var(--fg);
  background:var(--surface);border-color:#536177;
}
.host-dialog form,.host-dialog .host-field {display:grid;grid-template-columns:minmax(0,1fr);gap:9px}
.host-dialog form,.host-dialog > p.warn,.host-dialog .box {margin-top:10px}
.host-dialog .host-field {gap:4px;font-size:13px}
.host-dialog select,.host-dialog input:not([type=checkbox]) {
  font:inherit;font-size:14px;border-radius:8px;background:#0d1016;border:1px solid #536177;
  width:100%;height:auto;min-width:0;min-height:40px;padding:7px 9px;color:var(--fg)
}
.host-dialog textarea,.host-dialog button {font-size:14px;line-height:1.5}
.host-dialog ::placeholder {color:var(--sub);opacity:1}
.host-dialog select:focus-visible,.host-dialog input:focus-visible {outline:2px solid var(--blue);outline-offset:2px}
.host-dialog input[type=checkbox] {flex-shrink:0}
.host-dialog button.primary {color:#142000;background:var(--lime);flex:1 1 auto}
.host-dialog button:disabled {opacity:1;color:#c7cfdc;border-color:#536177;background:#30394a}
.host-dialog button+button {margin-inline-start:4px}
.host-dialog .row {gap:6px}
.host-dialog p:empty,.host-dialog section:empty,.host-dialog [hidden] {display:none}
.host-dialog p,.host-dialog .box {font-size:13px;margin-bottom:0}
.host-dialog section p {padding-block:5px}
.host-dialog .host-fields {display:grid;grid-template-columns:minmax(0,1fr);gap:7px}
.host-dialog .host-fields input:read-only {background:#202b3b;color:#cadbf5}
.host-dialog .host-fields details .host-field {margin-top:6px}

/* One compact grant breakdown for the vote, chair and weekly editor. */
.partial-head,.partial-box,.partial-condition,.partial-proof{min-width:0;grid-column:1/-1}
.partial-box[hidden],.partial-head[hidden],.partial-condition[hidden],.partial-proof[hidden]{display:none!important}
.partial-head:not([hidden]),.partial-condition:not([hidden]){display:flex;align-items:center;flex-wrap:wrap;gap:7px}
.partial-head select,.partial-condition select{min-width:0;max-width:100%;width:auto;flex:1 1 155px}
.partial-box:not([hidden]){background:#101820;border:1px solid #354657;border-radius:10px;padding:10px;display:grid;gap:7px;font-size:13px;overflow-wrap:anywhere}
.partial-note{color:#b6c4d9;font-size:12px;line-height:1.65}
.partial-note summary,.partial-proof summary{color:#add2ff;cursor:pointer}
.partial-error{color:#ffcd77;font-size:13px}
.partial-bar{display:flex;overflow:hidden;border-radius:4px;height:8px;gap:2px}
.partial-bar i{background:#94bbec}
.partial-bar i.add{background:#baf568}
.partial-bar i.cut{background:#ffc279}
.partial-bar i.held{background:#c9b5ff}
.partial-values{display:flex;gap:6px;flex-wrap:wrap}
.partial-values div{flex:1 1 68px;color:#cdd9ea;line-height:1.6;font-size:12px}
.partial-values strong{display:block;font-size:16px;color:#f0f6fd;font-variant-numeric:tabular-nums}
.partial-values .add strong{color:#baf568}
.partial-proof[open]>div{margin:9px 0;display:grid;gap:9px;grid-template-columns:repeat(auto-fit,minmax(min(170px,100%),1fr))}
.partial-fix{font-size:13px;white-space:normal}
`,
coachCSS: String.raw`:host{--mint:#baaefe;--bg:#25282c;--fg:#f4f5f6;--line:#45484c;--muted:#b8bbc2;color:var(--fg);font:14px/1.58 system-ui,"Microsoft YaHei",sans-serif;text-align:left;letter-spacing:normal;pointer-events:none;color-scheme:dark}
*{box-sizing:border-box}
*[hidden]{display:none!important}
button{border:1px solid var(--line);font:inherit;font-size:13px;font-weight:610;background:#303338;border-radius:8px;color:inherit;padding:7px 11px;cursor:pointer}
button:hover{background:#393b43;border-color:#8392a7}
button:focus-visible{outline:2px solid #c4bcff;outline-offset:2px}
button[disabled]{opacity:.45;pointer-events:none}
button.primary{background:var(--mint);border-color:var(--mint);color:#12101f}
button.primary:hover{background:#c4bcff}
button.link{border-color:transparent;background:none;color:#c4bcff;padding:5px}
button.link:hover{color:white;background:#27303d}
#spot{position:fixed;border:2px solid var(--mint);border-radius:10px;box-shadow:0 0 0 100vmax #01040b68,0 0 0 5px #baaefe23;z-index:2}
#spot.alert{border-color:#ffd388}
#tip,#mini,#confirmBox{position:fixed;pointer-events:auto;background:var(--bg);border:1px solid #55585c;border-radius:15px;box-shadow:0 10px 42px #0009;z-index:4}
#tip{padding:15px 17px 13px;width:min(344px,calc(100vw - 22px));overflow-y:auto;max-height:calc(100dvh - 24px);scrollbar-width:thin}
#mini{right:14px;bottom:18px;color:var(--mint);background:#2b293e;border-color:#8b7cff}
.row{display:flex;align-items:center;gap:8px}
.space{flex:1}
#chapter{color:var(--mint);font-size:13px;font-weight:680}
#role{color:#cad4e3;font-size:12px;font-weight:500}
#role.host{color:#ffd184}
#tip #shrink{line-height:14px;padding:2px 4px;font-size:17px;color:var(--muted)}
.meter{display:flex;gap:4px;margin:10px 0 12px}
.meter i{height:3px;flex:1;background:#364051;border-radius:2px}
.meter .past{background:#8b7cff}
.meter .now{background:var(--mint)}
h2,h3,p{margin:0}
h2{font-size:18px;line-height:1.42;letter-spacing:.1px}
h3{font-size:17px}
#words{color:#d2dbea;font-size:14px;margin-top:6px;line-height:1.65}
#feedback{color:#ffd391;font-size:13px;margin-top:9px}
#feedback.good{color:#b8e1ca}
#extras{margin-top:10px;display:flex;gap:6px;flex-wrap:wrap}
#extras:empty{display:none}
#extras button{padding:6px 10px;background:#34333f;border-color:#605886;color:#d7d1ff}
#extras button:hover{background:#443f62}
#tools{border-top:1px solid #333d4b;padding-top:10px;margin-top:13px;gap:5px}
#tools button{white-space:nowrap}
#tools .link{color:var(--muted)}
#tools #continue{margin-left:auto;padding:6px 12px}
#instruction{color:#c4bcff;font-weight:600;font-size:13px;margin-left:auto}
#cover{position:fixed;inset:0;display:grid;place-items:center;background:#010307b8;pointer-events:auto;z-index:8}
#confirmBox{position:relative;width:min(480px,94vw);max-height:90vh;overflow:auto;padding:24px}
#confirmBox{background:#24262d}
#confirmBox p{white-space:pre-wrap;line-height:1.7;color:#e0e6ee;margin:16px 0 22px}
#confirmBox .primary{background:#baaefe;border-color:transparent;color:#10233a}
#pointer{position:fixed;z-index:5;width:24px;height:30px;filter:drop-shadow(0 2px 3px #000);pointer-events:none}
@media(max-width:650px),(max-height:560px){#tip{padding:10px 12px}
#words{font-size:13px;line-height:1.5;margin-top:4px}
h2{font-size:16px}
.meter{margin:6px 0 8px}
#tools{margin-top:9px;padding-top:7px}
#tools button,#instruction{font-size:12px}
#extras{margin-top:6px}
#tools #continue{padding:5px 8px}
#chapter{font-size:12px}}

#tools #instruction{font-size:13px;white-space:normal;line-height:1.45;color:#c4bcff;text-align:right}
#tools #instruction:hover{text-decoration:underline}
@media(max-width:380px){#tools{gap:0}
#tools #instruction{font-size:12px}}
#tip #exit{line-height:15px;padding:2px 4px;font-size:18px;color:#b6c5d8}
#chapter{min-width:0}
#role{flex-shrink:0}
@media(max-width:360px){#tip .row{gap:3px}
#chapter,#role{font-size:11px}}
`,
practiceCSS: String.raw`#screen{display:contents}
:host{background:#1e2226;scroll-behavior:auto}
#coach{display:block;position:fixed;inset:0;z-index:2147483000;pointer-events:none;isolation:isolate}
.stage.in-panel{position:fixed;top:0;right:0;width:min(390px,100vw);border-left:1px solid #343c4b;background:#11151c}
.stage.in-panel #talk{position:fixed;inset:0 min(390px,100vw) 0 0;overflow:hidden;background:#171819;color:#fafafa;line-height:1.65;font-size:16px}
#talk .talk-rail{padding:13px max(20px,6%);display:flex;gap:16px;align-items:center;border-bottom:1px solid #363a40;box-shadow:0 1px 7px #0004;background:#1b1d1e}
#talk .talk-brand{font:bold 21px/1.4 system-ui;margin-right:auto;letter-spacing:.2px}
#talk .talk-content{max-width:920px;padding:32px 6%;margin:0 auto}
#talk .talk-title{font-weight:730;font-size:24px;line-height:1.4}
#talk .talk-tag{font-size:14px;display:inline-block;color:#b1b8bc;margin:10px 12px 20px 0}
#talk .talk-tag i{display:inline-block;width:10px;height:10px;background:#79b7d4;margin-right:7px}
#talk .post{display:flex;gap:15px;padding:25px 0;border-top:1px solid #3b4046}
#talk .avatar{border-radius:50%;width:42px;height:42px;text-align:center;flex:none;line-height:42px;font-size:20px;background:#527974;color:#fff}
#talk .talk-muted{color:#b5bdc6;font-size:14px}
#talk .talk-copy{flex:1}
#talk .talk-copy div{margin-bottom:12px}
#talk .talk-meta{float:right;font-size:14px;color:#a7adba}
#talk .talk-flag{font-size:13px;border:1px solid #4b555e;border-radius:6px;padding:3px 9px;color:#b8c3ce}
#screen dialog[open]{position:fixed;margin:auto;inset:0;max-width:min(620px,94vw);max-height:94dvh;overflow:auto;z-index:100004;box-shadow:0 0 0 100vmax #03050ba6,0 14px 65px #000a}
.in-panel #screen dialog[open]{width:min(360px,94vw);right:0;left:auto;margin:auto min(15px,3vw)}
#screen a{cursor:pointer}
#screen ::selection{background:#426cad;color:white}
#screen [data-spotlight]{scroll-margin:16px}
@media(max-width:710px){#talk .talk-rail,#talk .talk-content{display:none}}
@media(max-width:425px){.stage.in-panel{width:100%;border:0}
#talk{display:none}}

.stage{overflow:auto;overscroll-behavior:contain;height:100dvh;min-width:0;scrollbar-width:thin}
.stage:not(.in-panel){width:100%;position:relative}
#screen [data-spotlight]:focus-visible{outline:0}
`
};
})();
