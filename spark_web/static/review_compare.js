/* Compare visible versions within the reader's member-bound thread snapshot. */
window.SparkCompare=(()=>{
  'use strict';
  function add(parent,tag,text='',style=''){
    const el=document.createElement(tag);
    if(style)el.className=style;
    el.textContent=text;
    parent.append(el);
    return el;
  }
  const floor=n=>Number.isSafeInteger(n)&&n>0;
  const version=v=>typeof v==='string'&&/^[a-f0-9]{64}$/.test(v);
  const changes=[['added','新增'],['edited','编辑'],['unavailable','无法核对']];
  function previous(box,meta,query,visit){
    const record=meta.cross_week;
    if(!record)return;
    const panel=add(box,'section','','mi-cross-week');
    add(panel,'strong','我的跨周对照');
    const valid=record.subject===meta.personal.subject;
    const {start,end}=record;
    // The two versions here identify whole threads, never individual posts.
    if(!valid||!record.available||meta.stale||end?.week!==query.week||
       !/^\d{4}-\d\d-\d\d$/.test(start?.week)||start.week>=end.week||
       !version(start.version)||!version(end.version)||!changes.every(([key])=>Array.isArray(record[key])&&record[key].every(floor))){
      add(panel,'p',valid&&record.reason||'没有可核实的跨周版本，无法比较。','muted');
      if(valid&&Array.isArray(record.history))for(const row of record.history){
        if(!row?.week||row.week>=query.week)continue;
        const line=add(panel,'p',row.week+' 当周有历史记录','muted');
        if(floor(row.floor))jump(line,row.floor);
      }
      return;
    }
    const changed=record.added.length||record.edited.length;
    if(changed||record.unavailable.length)
      box.querySelector('summary').append(changed?' · 跨周有变化':' · 跨周有楼层无法核对');
    add(panel,'p',start.week+' 当周表态时可用的版本 → '+end.week+' 当周的最新归档','muted');
    if(!changed&&!record.unavailable.length)add(panel,'p','可核对的楼层未发现变化。');
    for(const [key,label] of changes){
      const numbers=record[key];
      if(!numbers.length)continue;
      const row=add(panel,'p',label+' '+numbers.length+' 楼 ');
      if(key==='unavailable')row.append(numbers.map(n=>'#'+n).join(' '));
      else numbers.forEach(n=>jump(row,n,key==='edited'));
    }
    if(record.edited.length)add(panel,'p','点楼号查看当前原文。跨周记录未指定旧版本，请手动选择历史版本核对。','muted');
    function jump(row,n,edited){
      const button=add(row,'button','#'+n,'mi-read-link');
      button.type='button';
      button.onclick=()=>{box.open=false;visit(n,null,edited?{compare:'cross-week'}:null)};
    }
  }

  // Align complete lines, keeping enough space for an inserted paragraph not
  // to shift every later edit. Bound work for very long or repetitive posts.
  function align(a,b){
    let i=0,j=0,m=a.length,n=b.length;
    while(i<m&&j<n&&a[i]===b[j]){i++;j++}
    while(m>i&&n>j&&a[m-1]===b[n-1]){m--;n--}
    const result=[];
    function range(x,y){
      result.push({prior:a.slice(i,x),latest:b.slice(j,y),left:i+1,right:j+1});
      i=x;j=y;
    }
    const bounded=m!==i&&n!==j&&(m-i+1)*(n-j+1)>200000;
    if(m===i||n===j||bounded){
      range(m,n);
      result[0].wide=bounded;
      return result;
    }
    const stride=n-j+1,base=i*stride+j;
    const lengths=new Uint32Array((m-i+1)*stride);
    const index=(x,y)=>x*stride+y-base;
    for(let x=m-1;x>=i;x--)for(let y=n-1;y>=j;y--){
      const k=index(x,y);
      lengths[k]=a[x]===b[y]?1+lengths[k+stride+1]:Math.max(lengths[k+stride],lengths[k+1]);
    }
    while(i<m||j<n){
      if(i<m&&j<n&&a[i]===b[j]){i++;j++;continue}
      let x=i,y=j;
      while(x<m&&y<n&&a[x]!==b[y]){
        const k=index(x,y);
        if(lengths[k+stride]>=lengths[k+1])x++;else y++;
      }
      if(x===m||y===n)range(m,n);else range(x,y);
    }
    return result;
  }
  // An amount, a date or a word changes as a whole. Marking single characters
  // hides that 200,000 became 20,000.
  const tokens=s=>s.match(/\d+(?:[,.:/-]\d+)*%?|[A-Za-z_]+|\s+|./gsu)||[];
  function words(old,now){
    const parts=[];
    for(const {prior,latest,left,right} of align(old,now)){
      const last=parts.at(-1),x=left-1,y=right-1;
      // A character or two that happen to match inside a rewrite are noise.
      if(last&&old.slice(last.oldEnd,x).join('').trim().length<3)
        Object.assign(last,{oldEnd:x+prior.length,nowEnd:y+latest.length});
      else parts.push({old:x,oldEnd:x+prior.length,now:y,nowEnd:y+latest.length});
    }
    return parts;
  }
  function render(parent,prior,latest){
    add(parent,'p','旧版 '+fmtDate(prior.updated_at||prior.created_at)+' → 当前 '+fmtDate(latest.updated_at||latest.created_at),'muted');
    // The archive masks wallet addresses, so a new payout address looks unchanged.
    const masked=[prior,latest].some(p=>p.text.includes('[已隐藏]'));
    if(masked)add(parent,'p','归档中有内容被隐藏，可能包含收款地址或邮箱。这些内容无法比较，请回原楼核对。','mi-diff-masked');
    if(prior.text===latest.text){
      add(parent,'p',(masked?'其余归档文字相同。':'归档纯文字相同。')+'图片、链接和格式请回原楼核对。');
      return;
    }
    const sections=align(prior.text.split('\n'),latest.text.split('\n'));
    add(parent,'p',sections[0].wide?'原文较长，合并展示首尾两处改动之间的全部文字。':
      '纯文字对照 · '+sections.length+' 组改动。行号按归档原文计算。','muted');
    for(const {prior:a,latest:b,left,right} of sections){
      const region=add(parent,'div','','mi-diff-region');
      const old=tokens(a.join('\n')),now=tokens(b.join('\n')),parts=words(old,now);
      function side(tag,label,row,lines,text,key){
        if(!lines.length)return;
        const span=lines.length===1?row:row+'–'+(row+lines.length-1);
        add(region,'strong',label+' · 第 '+span+' 行','muted');
        const block=add(region,'div','','mi-diff-text');
        let at=0;
        for(const part of parts){
          block.append(text.slice(at,part[key]).join(''));
          const change=text.slice(part[key],part[key+'End']).join('');
          if(change)add(block,tag,change);
          at=part[key+'End'];
        }
        block.append(text.slice(at).join(''));
        if(!text.length)add(block,tag,'（空行）');
      }
      side('del',b.length?'旧版':'已删除的原文',left,a,old,'old');
      side('ins',a.length?'当前':'当前新增',right,b,now,'now');
    }
    // On systems with hidden scrollbars, make long excerpts discoverable.
    const clipped=[...parent.querySelectorAll('.mi-diff-text')].filter(el=>el.scrollHeight>el.clientHeight);
    for(const el of clipped){
      el.previousElementSibling.append(' · 可在框内滚动');
      el.tabIndex=0;
    }
  }
  function mount({box,meta,query,get,visit,active,survives}){
    previous(box,meta,query,visit);
    function article(post,container,compare){
      if(!post.post_id||post.restricted||post.partial||!post.revision||!post.text||meta.stale)return;
      // An edit may have been collected after a ballot. Its forum timestamp
      // cannot establish which version the archive held when the member voted.
      if(compare==='cross-week'){
        add(container,'p','跨周记录未指定这一楼的旧版本。'+(post.revisions?.length>1?
          '请在上方选择历史版本，手动对照。':'没有可对照的历史版本，请回原楼核对。'),'mi-read-warning');
        return;
      }
      const historical=post.current_revision&&post.current_revision!==post.revision;
      if(!historical&&!(meta.personal.available&&meta.personal.edited.includes(post.floor)))return;
      const revision=historical?post.current_revision:post.previous_revision;
      if(!revision||revision===post.revision||(!historical&&!version(revision))){
        add(container,'p','缺少表态时的原文版本，无法比较。','muted');
        return;
      }
      const details=add(container,'details','','mi-version-diff');
      add(details,'summary',historical?'将这个历史版本与当前原文对照':'对照我本周上次表态时的原文');
      const content=add(details,'div');
      content.setAttribute('aria-live','polite');
      let request=0;
      details.ontoggle=async()=>{
        const id=++request;
        content.replaceChildren();
        if(!details.open)return;
        const current=()=>active()&&details.isConnected&&details.open&&request===id;
        content.textContent='核对原文版本…';
        try{
          const data=await get({floor:post.floor,revision});
          if(!current())return;
          const other=data.posts[0];
          const latest=historical?other:post;
          if(data.posts.length!==1||other?.floor!==post.floor||other.post_id!==post.post_id||
             other.restricted||other.partial||!other.text||other.revision!==revision||
             other.current_revision!==latest.revision||data.stale){
            content.textContent='无法核实两版原文，请回原楼核对。';
            return;
          }
          content.replaceChildren();
          render(content,historical?post:other,latest);
        }catch(error){
          if(!current())return;
          if(error.status===404)content.textContent='原文版本缺失或不可见，无法比较。';
          else if(survives(error,false))content.textContent='暂时读不到原文，请收起后重试。';
        }
      };
      details.open=compare==='week'&&!historical;
    }
    return {article};
  }
  return {mount};
})();
