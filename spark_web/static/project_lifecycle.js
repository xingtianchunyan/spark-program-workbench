/* Lazy, read-only project history. A new detail dialog owns its own request. */
window.SparkLifecycle=(()=>{
  const groups=[
    ['资料与阶段','history proposal post post_revision stage'],
    ['事项与意见','round matter merge opinion'],
    ['决议与回复','decision minutes draft review comment reply'],
    ['资金与凭证','approval proof void reference']
  ];
  function el(tag,text,cls){
    const node=document.createElement(tag);
    node.textContent=text;
    if(cls)node.className=cls;
    return node;
  }
  const when=stamp=>{
    if(!stamp)return '时间待核实';
    if(/^\d{4}-\d\d-\d\d$/.test(stamp))return stamp;
    const instant=new Date(/[+-]\d\d:\d\d$|Z$/.test(stamp)?stamp:stamp.replace(' ','T')+'+08:00');
    return isNaN(instant)?'时间待核实':instant.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
  };
  function draw(root,data){
    const {stage,forum,contact,events,topic_id:topic}=data;
    const index=new Map(events.map(e=>[e.id,e]));
    root.replaceChildren(el('p',stage+' · '+events.length+' 条记录 · 北京时间'));
    const warnings=[...data.warnings];
    if(!forum.complete)warnings.push('论坛材料不完整，不能据此判断没有新申请。');
    if(contact.source_floors.length)warnings.push('联系方式线索待核实 · 楼层 '+contact.source_floors.join('、'));
    for(const text of warnings)root.append(el('p',text,'tracking-alert'));
    const filter=el('select',''), list=el('section','');
    filter.setAttribute('aria-label','筛选项目历史');
    filter.add(new Option('全部记录',''));
    for(const [name,kinds] of groups){
      const count=events.filter(e=>kinds.split(' ').includes(e.kind)).length;
      if(count)filter.add(new Option(name+' · '+count,kinds));
    }
    root.append(filter,list);
    function render(){
      list.replaceChildren();
      const visible=new Map();
      for(const e of events){
        if(filter.value&&!filter.value.split(' ').includes(e.kind))continue;
        const item=el('details','','tracking-history');
        visible.set(e.id,item);
        const label=[when(e.at),e.title,e.actor,e.week,e.round?'第 '+e.round+' 轮':'',e.floor?'#'+e.floor:'',e.warning].filter(Boolean);
        item.append(el('summary',label.join(' · ')));
        if(e.detail)item.append(el('p',e.detail));
        for(const vote of e.opinion_snapshot||[]){
          item.append(el('p',[vote.actor,vote.decision||'仅留言',when(vote.at)].join(' · ')));
        }
        if(e.tx)item.append(el('p',e.tx+(e.output==null?'':' · 输出 '+e.output),'mono'));
        item.append(el('p',[e.source,e.material_version||e.version].filter(Boolean).join(' · '),'muted'));
        if(e.url&&Number.isSafeInteger(e.floor)&&e.floor>0){
          const a=el('a','查看 Talk 第 '+e.floor+' 楼 ↗');
          a.href='https://talk.nervos.org/t/'+topic+'/'+e.floor;
          a.target='_blank';
          a.rel='noopener noreferrer';
          item.append(a);
        }
        for(const id of e.related||[]){
          const related=index.get(id);
          if(!related)continue;
          const b=el('button','关联 · '+related.title,'secondary');
          b.type='button';
          b.onclick=()=>{
            let target=visible.get(id);
            if(!target){filter.value='';target=render().get(id);}
            target.open=true;
            target.querySelector('summary').focus();
          };
          item.append(b);
        }
        list.append(item);
      }
      if(!events.length)list.append(el('p','暂无可核实的历史记录。'));
      return visible;
    }
    filter.onchange=render;
    render();
  }
  function allowed(id){
    const s=state?.session,topic=String(id);
    return /^[1-9]\d{0,14}$/.test(topic)&&(state.config?.team_mode ?
      s?.committee_member&&['operator','approver','administrator'].includes(s.role):s?.role==='administrator');
  }
  function mount(root,id){
    if(!allowed(id))return;
    const s=state.session,topic=String(id);
    const detail=el('details','','tracking-history'),body=el('section','');
    detail.append(el('summary','项目时间线 · 评审、回复与资金'),body);
    root.insertBefore(detail,root.querySelector('#trackingAgreement'));
    let request=0;
    detail.ontoggle=async()=>{
      const ticket=++request,current=captureReadSession();
      const fresh=()=>ticket===request&&detail.open&&detail.isConnected&&current()&&s===state.session;
      body.replaceChildren();
      if(!detail.open||!fresh())return;
      body.textContent='正在读取项目历史…';
      try{
        const data=await api('/api/projects/lifecycle?topic_id='+topic);
        if(!fresh())return;
        if(data.topic_id!==topic)throw Error();
        draw(body,data);
      }catch{
        if(fresh())body.textContent='无法核对项目历史，请收起后重试。';
      }
    };
    const dialog=root.closest('dialog');
    function clear(){
      if(!detail.isConnected||!dialog.open){
        dialog.removeEventListener('close',clear);
        detail.open=false;
        body.replaceChildren();
      }
    }
    dialog?.addEventListener('close',clear);
    return detail;
  }
  function boardButton(card){
    const id=card.dataset.topic;
    if(!allowed(id))return;
    const button=el('button','项目时间线','secondary');
    button.type='button';
    button.onclick=()=>{
      if(!allowed(id))return;
      const body=document.getElementById('trackingDetailBody');
      document.getElementById('trackingDetailName').textContent='#'+id+' '+card.querySelector('.card-track').textContent;
      body.replaceChildren();
      body.onclick=null;
      mount(body,id).open=true;
      document.getElementById('trackingDetail').showModal();
    };
    card.querySelector('.actions').append(button);
  }
  return {mount,boardButton};
})();
