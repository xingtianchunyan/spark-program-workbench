/* Shared by the workbench and review panel. The original locked grant is the
   only conversion rate. Ballot amounts are proposals, never authorizations. */
(() => {
  'use strict';
  const decision='部分通过并结项';
  const labels={total:'累计核定',add:'本次补发',cut:'不再发放',legacy:'旧建议 · 金额口径待核'};
  const amountRE=/^(?:(USD|\$)\s*)?(\d{1,9}(?:\.\d{1,2})?)\s*(USD|[%％])?$/i;
  function parse(value,n,limit=21){
    if(!new RegExp('^\\d{1,'+limit+'}(?:\\.\\d{1,'+n+'})?$').test(String(value??'')))return null;
    const [whole,part='']=String(value).split('.');
    return BigInt(whole+part.padEnd(n,'0'));
  }
  function fmt(x,n=2){
    const digits=String(x).padStart(n+1,'0');
    return digits.slice(0,-n)+('.'+digits.slice(-n)).replace(/0+$/,'').replace(/\.$/,'');
  }
  function formatted(value,currency){
    const [whole,part]=value.split('.');
    return BigInt(whole).toLocaleString('en-US')+(part?'.'+part:'')+' '+currency;
  }
  const ckb=x=>formatted(fmt(x,8),'CKB');
  // Keep optional payment advice aligned with payment_advice.fields, including
  // grouped input. Zero is a valid ledger quantity, but not a payment proposal.
  function normalizeAmount(raw,currency){
    const scale=currency==='CKB'?8:currency==='USD'?2:0;
    const match=String(raw??'').trim().replace(/，/g,',').match(/^(0|[1-9]\d{0,23}|[1-9]\d{0,2}(?:,\d{3}){1,7})(?:\.(\d{1,8}))?$/);
    if(!scale||!match||(match[2]||'').length>scale)return null;
    const fraction=(match[2]||'').replace(/0+$/,'');
    return match[1].replace(/,/g,'')+(fraction?'.'+fraction:'');
  }
  function formatAmount(raw,currency){
    const value=normalizeAmount(raw,currency);
    return value===null?'待核':formatted(value,currency);
  }
  function paymentHint(funds,raw='',currency=''){
    const units=(value,unit='CKB')=>parse(normalizeAmount(value,unit),unit==='CKB'?8:2,24);
    const grant=units(funds?.grant_ckb),paid=units(funds?.paid_ckb),reserved=units(funds?.reserved_ckb);
    if(!grant||paid===null||reserved===null||paid+reserved>grant)return {balance:'待核',warning:''};
    const available=grant-paid-reserved,amount=units(raw,currency),usd=units(funds.grant_usd,'USD');
    const exceeds=amount&&(currency==='USD'?usd&&(amount>usd||grant*amount/usd>available):amount>available);
    const warning=exceeds?
      (currency==='USD'?'按立项比例折算后，':'')+'建议金额超过可用余额，请核对。仍可提交建议。':'';
    return {balance:ckb(available),warning};
  }
  const nearest=(value,divisor)=>(2n*value+divisor)/(2n*divisor);
  function quote(funds,basis,raw){
    const g=parse(funds.grant_usd,2), s=parse(funds.grant_ckb,8);
    const p=parse(funds.paid_ckb,8), r=parse(funds.reserved_ckb,8);
    if(!g||!s||p==null||r==null)return {missing:true,error:'请核对立项和历史款项。未核实的余额不能按零计算。'};
    if(p+r>s)return {error:'已付与已批未付超过立项总额，请核对。'};
    const old=nearest((p+r)*g,s), left=g-old, available=s-p-r;
    const result={g,s,p,r,old,left,available,approx:(p+r)*g%s!==0n};
    if(basis==='legacy')return {...result,error:'旧建议没有注明金额口径，请核实后选择填写方式。'};
    if(!raw)return result;
    const match=raw.match(amountRE), ratio=match&&/[%％]$/.test(raw);
    if(!match||match[1]&&match[3]||ratio&&basis!=='add')
      return {...result,error:'请输入美元金额，最多两位小数。按比例补发请选「本次补发」。'};
    const amount=parse(match[2],2);
    const add=ratio ? nearest(g*amount,10000n) :
      basis==='total'?amount-old:basis==='cut'?left-amount:amount;
    if(!ratio&&basis==='add'&&add>left&&add>old&&add<g)result.fix=fmt(add-old);
    if(!ratio&&add<=0n)return {...result,error:'累计额须超过此前已付与已批未付合计 $'+fmt(old)+'，请勿重复批准。'};
    const grant=ratio ? s*amount/10000n : s*add/g;
    if(grant>available||(!ratio&&add>left))return {...result,error:'尚未批准余额仅 $'+fmt(left)+'，请核对填写方式。'};
    if(grant===available||(!ratio&&add===left))return {...result,error:'这将用完全部余额。如全部验收，请选择「通过并结项」。'};
    if(!grant)return {...result,error:'本次补发不足最小转账单位。'};
    const approximate=result.approx||ratio&&g*amount%10000n!==0n;
    return {...result,add,total:old+add,cut:left-add,grant,budget:basis==='add'?raw:fmt(add),
      approximate,ratio,canSwitch:!ratio||(!approximate&&s*add/g===grant)};
  }
  // A ballot proposes an increment. Only a partial settlement must leave a remainder.
  function proposalHint(funds,raw,choice){
    const q=quote(funds||{},'add','');
    if(q.missing)return {text:'立项或历史款项待核，暂时无法核算余额。'};
    const input=String(raw??'').trim();
    if(q.error)return input?{text:'余额待核',error:q.error}:{text:q.error};
    const balance='可用余额 '+ckb(q.available);
    if(!input)return {text:balance};
    const match=input.match(amountRE);
    if(!match||match[1]&&match[3])return {text:balance,error:'请填美元金额或立项总额的百分比，最多两位小数。'};
    const amount=parse(match[2],2), denominator=/[%％]$/.test(input)?10000n:q.g;
    const grant=q.s*amount/denominator;
    if(!grant)return {text:balance,error:'本次建议须至少为 0.00000001 CKB。'};
    const text='本次建议 '+ckb(grant)+' · '+balance;
    if(amount>denominator||grant>q.available)return {text,error:'本次建议超过可用余额，请核对已付和已批未付的款项。'};
    if(grant===q.available&&(choice===decision||choice==='关停并部分拨款'))
      return {text,error:'这会用完全部余额，正式决议不接受全额作为部分拨款。请调低金额或核对表态。'};
    return {text};
  }
  function label(item){
    if(!item?.budget)return '';
    const units=/^\d+(\.\d+)?$/.test(item.budget)?' USD':'';
    const title=item.decision===decision?labels[item.budget_basis]||labels.legacy:'建议';
    return title+' '+item.budget+units;
  }
  function node(tag,cls,text){
    const e=document.createElement(tag); e.className=cls;
    if(text)e.textContent=text;
    return e;
  }
  // This widget only edits the visible amount. Saving a decision still requires
  // the incremental USD/percentage, original input, and server-side verification.
  function editor(input,getFunds,{vote=false,changed,correct=null,paid=()=>false}={}){
    const owner=input.parentElement, original=owner.firstChild.textContent, placeholder=input.placeholder;
    const mode=node('select','partial-mode');
    mode.setAttribute('aria-label',vote?'建议金额填写方式':'结项金额填写方式');
    for(const [key,text] of Object.entries(labels)) mode.add(new Option(text,key));
    const legacy=mode.lastElementChild;
    legacy.disabled=true;
    const head=node('label','partial-head','填写方式');
    head.append(mode);
    const box=node('div','partial-box execution-wide');
    box.setAttribute('aria-live','polite');
    owner.before(head);owner.after(box);
    let enabled=false,last,previous;
    function reset(active,basis='total'){
      enabled=active;
      head.hidden=box.hidden=!active;
      if(!active){
        owner.firstChild.textContent=original; input.placeholder=placeholder;
        input.removeAttribute('aria-invalid');last=null;
        return;
      }
      legacy.hidden=basis!=='legacy';
      mode.value=labels[basis]?basis:'total';
      previous=mode.value;
      refresh();
    }
    function refresh(){
      if(!enabled)return null;
      mode.disabled=input.disabled||input.readOnly;
      const basis=mode.value,raw=input.value.trim();
      owner.firstChild.textContent=(vote?'建议':'')+labels[basis]+(vote?'（选填）':'（USD）');
      input.placeholder=basis==='total'?'含此前已付及已批未付，USD':basis==='cut'?'从原立项额中扣减，USD':'新增 USD 或立项比例';
      const q=last=quote(getFunds(),basis,raw);
      box.replaceChildren();
      if(q.g)box.append(node('div','partial-note','立项 $'+fmt(q.g)+' · 此前已付 '+ckb(q.p)+' · 已批未付 '+ckb(q.r)));
      if(q.grant){
        const bar=node('div','partial-bar'),values=node('div','partial-values');
        const paidUsd=nearest(q.p*q.g,q.s);
        for(const [cls,caption,amt,token] of [
          ['old','已付',paidUsd,q.p],['held','已批未付',q.old-paidUsd,q.r],
          ['add',paid()?'本次待核实付':'本次拟补发',q.add,q.grant],['cut','不再发放',q.cut,q.available-q.grant]]){
          if(!token&&cls==='held')continue;
          const part=node('i',cls);part.style.flex=String(token);bar.append(part);
          const cell=node('div',cls);
          cell.append(node('span','',caption),node('strong','',(q.approximate?'≈ ':'')+'$'+fmt(amt)));
          values.append(cell);
        }
        box.append(bar,values,node('div','partial-note','累计核定 '+(q.approximate?'≈ ':'')+'$'+fmt(q.total)+
          ' · 本次 '+ckb(q.grant)+(q.approximate?' · 美元按立项比例折算到分，以 CKB 明细为准。':'')));
        const details=node('details','partial-note');
        details.append(node('summary','','精确核算明细'),node('div','','立项 '+ckb(q.s)+' · 累计核定 '+ckb(q.p+q.r+q.grant)+
          ' · 不再发放 '+ckb(q.available-q.grant)+'。此前已批未付单独保留。'));
        box.append(details);
      }else if(q.error){
        box.append(node('div','partial-error',q.error));
        if(q.fix){
          const button=node('button','partial-fix','改为累计核定，本次补发 $'+q.fix);
          button.type='button';button.onclick=()=>{mode.value='total';refresh();changed()};
          box.append(button);
        }
      }else if(q.g)box.append(node('div','partial-note','含此前已付与已批未付合计 '+(q.approx?'≈ ':'')+'$'+fmt(q.old)+' · 尚未批准 $'+fmt(q.left)));
      input.setAttribute('aria-invalid',String(!!q.error&&!!raw&&!q.missing));
      return q;
    }
    mode.onchange=()=>{
      if(last?.grant&&!last.canSwitch){
        mode.value=previous;
        box.append(node('div','partial-error','此比例换算到美分会改变 CKB 数量。如需改变填写方式，请先清空原值。'));
        return;
      }
      if(last?.grant)input.value=fmt(last[mode.value]);
      previous=mode.value;
      refresh();changed();
    };
    function basis(){return enabled&&input.value.trim()?mode.value:''}
    function proposal(){
      if(!basis())return {};
      if(basis()==='legacy')return {error:'旧建议口径待核，请选择填写方式或清空金额。'};
      const result=refresh();
      if(result?.error&&!result.missing)return {error:result.error};
      if(basis()!=='add'&&/[%％]$/.test(input.value.trim()))return {error:'百分比按立项总额计算，请选择「本次补发」。'};
      return {budget_basis:basis()};
    }
    input.addEventListener('input',()=>{
      if(!enabled)return;
      // Percentages have always meant a new installment against the original grant.
      if(/[%％]$/.test(input.value.trim())&&mode.value!=='legacy')previous=mode.value='add';
      refresh();
    });
    let condition;
    if(!vote){
      const line=node('label','partial-condition execution-wide','报告是否需要补正？');
      condition=node('select','partial-timing');
      for(const [key,title] of [['none','无需补充材料'],['after','结项后补正报告，不影响尾款批准'],['before','先补齐材料，再决定结项或付款']])
        condition.add(new Option(title,key));
      line.append(condition);
      const hint=node('span','partial-error','请改选「待补充说明」或暂缓本项。本次不能结项或批准尾款。');
      line.append(hint);
      correct.prepend(line);
      condition.onchange=()=>{hint.hidden=condition.value!=='before';changed()};
      line.hidden=hint.hidden=true;
    }
    function showCondition(active,val){
      if(!condition)return;
      condition.parentElement.hidden=!active;
      if(val!=null)condition.value=val||'none';
      condition.nextElementSibling.hidden=condition.value!=='before';
    }
    function read(){
      const q=refresh();
      if(!q)return {};
      if(condition.value==='before')return {error:'请改选「待补充说明」或暂缓本项，先核实补件。'};
      if(!q.grant)return {error:q.error||'请核对结项金额。'};
      return {budget:q.budget,settlement_basis:basis(),settlement_input:input.value.trim(),settlement_condition:condition.value};
    }
    reset(false);
    return {refresh,reset,showCondition,basis,read,proposal,condition};
  }
  globalThis.PartialSettlement=Object.freeze({quote,proposalHint,paymentHint,normalizeAmount,formatAmount,editor,label,decision});
})();
