// Render source text as text only. These helpers never send a draft, vote or publish.
(() => {
  'use strict';
  const find=selector=>document.querySelector(selector);
  const output=find('#draftOutput');
  const values=new WeakMap();
  function node(parent,tag,text='',cls=''){
    const el=document.createElement(tag);
    el.textContent=text;
    if(cls)el.className=cls;
    parent.append(el);
    return el;
  }
  function spans(text){
    const pattern=/https?:\/\/[^\s)\]<>，。；]+|0x[a-f0-9]{16,}|(?:USD[IT]?|CKB|[$＄])?\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:USD[IT]?|CKB|%|％|美元|美金))?/gi;
    return Array.from(text.matchAll(pattern),m=>({text:m[0].trim(),index:m.index+m[0].length-m[0].trimStart().length}));
  }
  function comparison(side,text,other){
    const counts=new Map();
    for(const {text:key} of spans(other))counts.set(key,(counts.get(key)||0)+1);
    const pre=node(side,'pre');
    let start=0,changes=0;
    for(const {text:key,index} of spans(text)){
      if(counts.get(key)){counts.set(key,counts.get(key)-1);continue}
      pre.append(text.slice(start,index));
      node(pre,'mark',key);
      changes++;
      start=index+key.length;
    }
    pre.append(text.slice(start));
    return changes;
  }
  function translate(field,original,translated,current){
    const dialog=node(document.body,'dialog','','writing-preview');
    dialog.id='translationPreview';dialog.setAttribute('aria-labelledby','translationTitle');
    node(dialog,'h2','核对译文').id='translationTitle';
    node(dialog,'p','仅替换本页预览。已保存的草稿和原帖保持不变。','muted');
    const note=node(dialog,'p','','ct-warning');
    const columns=node(dialog,'div','','translation-columns');
    const left=node(columns,'section'), right=node(columns,'section');
    node(left,'h3','原文 · '+Array.from(original).length+' 字');
    node(right,'h3','译文 · '+Array.from(translated).length+' 字');
    const diff=comparison(left,original,translated)+comparison(right,translated,original);
    note.textContent=diff?'高亮处的数字、币种、链接或交易编号有变化，请核对后再替换。':'请核对专有名词和表述，数字检查无法验证译文含义。';
    const actions=node(dialog,'div','','actions');
    const cancel=node(actions,'button','保留原文'),copy=node(actions,'button','复制译文'),apply=node(actions,'button','用译文替换预览','primary');
    cancel.type=copy.type=apply.type='button';
    cancel.onclick=()=>dialog.close();
    copy.onclick=async()=>{
      try{await navigator.clipboard.writeText(translated);copy.textContent='已复制'}
      catch{note.textContent='复制失败，可在右侧选中译文手动复制。'}
    };
    apply.onclick=()=>{
      if(!current()){
        note.textContent='账号、项目、页面或原文已变化，不能替换。请保留原文并重新翻译。';
        apply.disabled=true;return;
      }
      field.value=translated;
      field.dispatchEvent(new Event('input',{bubbles:true}));
      window.SparkEdits?.sync();
      dialog.close();
    };
    return new Promise(resolve=>{
      dialog.onclose=()=>{dialog.remove();resolve()};
      dialog.showModal();cancel.focus();
    });
  }
  function evidence(container,report){
    if(!report?.rows?.length)return;
    const panel=document.createElement('section');panel.className='writing-evidence';
    container.prepend(panel);
    if(container.id==='draftContextContent')values.set(output,output.value);
    node(panel,'strong',report.needs_review?'起草依据 · 待人工核对':'起草依据 · 逐项比对');
    for(const row of report.rows){
      const line=node(panel,'p');
      node(line,'b',row.label+' · '+row.status,row.status==='待人工核对'?'ct-warning':'');
      node(line,'span',[row.detail,(row.source_ids||[]).join('、')].filter(Boolean).join(' · '));
    }
  }
  output?.addEventListener('input',()=>{
    const panel=find('#draftContext .writing-evidence');
    if(panel && values.get(output)!==output.value){
      panel.textContent='正文已更改，生成时的核对结果不再适用。请按原始材料复核。';
      panel.classList.add('ct-warning');
    }
  });

  const form=find('#ecoForm'),query=find('#ecoQuery'),results=find('#ecoResults'),
        hint=find('#ecoStatus'),more=find('#ecoMore'),tab=find('[data-kbtab=ecosystem]');
  let epoch=0,session=null;
  const reset=()=>{
    epoch++;more.hidden=true;results.replaceChildren();
    hint.textContent='仅展示参考候选，不自动关联提案或更改起草目标。';
  };
  function bindSession(){
    if(!form)return;
    tab.hidden=isGuest()||!state?.session?.committee_member;
    if(session!==state?.session){
      session=state?.session;reset();query.value='';
    }
    if(tab.hidden&&tab.classList.contains('active'))find('[data-kbtab=files]').click();
  }
  async function search(offset){
    const term=query.value.trim();
    if(!term||tab.hidden)return;
    if(!offset)reset();
    const ticket=++epoch;
    more.disabled=true;hint.textContent='检索中…';
    try{
      const data=await api('/api/knowledge/ecosystem?'+new URLSearchParams({query:term,offset}));
      if(epoch!==ticket||session!==state.session||query.value.trim()!==term)return;
      if(!data.references_only||data.member!==(session.forum_username||'').trim().replace(/^@/,'').toLowerCase())
        throw Error('请核对登录身份后重新检索。');
      for(const item of data.items){
        const row=node(results,'article');
        if(/^[1-9]\d{0,14}$/.test(String(item.topic_id))){
          const link=node(row,'a',item.title+' ↗');
          link.href='https://talk.nervos.org/t/'+item.topic_id;
          link.target='_blank';link.rel='noopener noreferrer';
        } else node(row,'strong',item.title);
        node(row,'span',[item.source,item.bucket,item.match].filter(Boolean).join(' · '),'muted');
        if(item.excerpt)node(row,'p',item.excerpt);
      }
      hint.textContent=data.total?'已显示 '+results.children.length+' / '+data.total+' 条，按相关性排序。相似项目请核对原帖。':'没有匹配的候选，请换用简称或其他关键词。';
      more.hidden=!(Number.isSafeInteger(data.next_offset)&&data.next_offset>offset);
      more.onclick=()=>search(data.next_offset);
    }catch(e){if(epoch===ticket)hint.textContent='检索失败 · '+e.message}
    finally{if(epoch===ticket)more.disabled=false}
  }
  if(form){
    form.onsubmit=e=>{e.preventDefault();search(0)};
    query.oninput=reset;
  }
  window.WritingReview={translate,evidence,bindSession};
})();
