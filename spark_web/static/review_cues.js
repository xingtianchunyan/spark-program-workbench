/* Reading aids only. Never infer a decision or edit the text of a post. */
window.SparkReviewCues=(()=>{
  'use strict';
  // Folded statements show this many characters from their beginning.
  const ROW=180;
  // A payment notice may be folded only when every sentence is routine. Any other sentence, such as
  // a condition, a deadline or a new amount, keeps the whole message open.
  // One installment, optionally expressed by a percentage and one amount.
  const RATE=String.raw`\d+(?:\.\d+)? ?[%％]`,AMOUNT=String.raw`\d[\d,]*(?:\.\d+)? ?(?:ckb|usdi?)`;
  const SUM=String.raw`[:：]? ?(?:${RATE} ?\(${AMOUNT}\)|[（(]?(?:${RATE}[,，]? ?)?(?:${AMOUNT})?[)）]?) ?`;
  const KEY=String.raw`\s*[:：]?\s*(?:\[已隐藏\]|0x[a-f\d]{8,}|ckb1\w+)`;
  const only=list=>RegExp('^(?:'+list.join('|')+')$','i');
  const PAID=only([
    `(?:(?:the )?(?:first|second|third|final) )?(?:install?ment|payment)${SUM}has been (?:sent|disbursed|paid|transferred)`,
    `(?:第[一二三四五\\d]+笔|首笔)?(?:启动资金|资助|款项|资金)?${SUM}已(?:拨付|发放|支付|转账)`
  ]);
  const ROUTINE=only([
    '(?:hi|hello|你好|您好)\\s*(?:@[\\w.-]{1,32})?',
    `the funding has been transferred to the project[’']s multi-?signature wallet(?:, multi-?signature wallet address${KEY})?`,
    `(?:the \\w+ install?ment )?(?:transaction|transfer) hash${KEY}|(?:交易|转账)哈希${KEY}|${KEY}`,
    'please (?:check your account|confirm (?:once received|receipt(?: of the funds)?))(?: and we look forward to your first (?:progress )?update)?',
    '(?:we )?look(?:ing)? forward to your first (?:progress )?update',
    '请(?:及时)?(?:查收|确认到账|确认收款)'
  ]);
  const SIGNED=/\n[ \t]*(?:best(?: regards)?|regards|祝好|此致)[,，]?[ \t]*\n\s*@?[a-z][\w.-]{1,31}[ \t]*\n\s*(?:on behalf of the |代表 ?)Spark Program ?(?:Committee|委员会)\s*$/i;
  function notice(text){
    if(text.length>1000)return false;
    const said=text.replace(SIGNED,'').split(/\n|(?<=[。！])|(?<=[.!])\s|，(?![^(（]*[)）])/)
      .map(s=>s.replace(/^\s+|[\s,.。!！]+$/g,'').replace(/\s+/g,' ')).filter(Boolean);
    const other=said.filter(s=>!ROUTINE.test(s));
    return other.length===1&&PAID.test(other[0]);
  }
  const STAGE=/\b(m(?:ilestones?)?|weeks?|phases?)\s*(\d{1,2})\b|第\s*(\d{1,2})\s*(周|阶段)/gi;
  const named=text=>[...text.matchAll(STAGE)].map(m=>({
    name:m[0],at:m.index,rest:text.slice(m.index+m[0].length),
    key:(m[1]?m[1][0].toLowerCase():m[4]==='周'?'w':'p')+Number(m[2]||m[3])
  }));
  // “M1 and 2”, “Weeks 1-3”, but not a release such as “week6-0.2”.
  function range(n){
    const m=n.rest.match(/^\s*(?:[-–—~～/&、,，至到和与]|and\b)\s*(第|[a-z]+)?\s*\d{1,2}(?![.\d])/i);
    return m&&(!m[1]||m[1]==='第'||m[1][0].toLowerCase()===n.key[0]);
  }
  function reportStage(report){
    const lines=report.split('\n').filter(s=>s.trim()).slice(0,3);
    const names=lines.flatMap(named);
    if(!names.length||names.some(range)||lines.some(s=>s.trimStart().startsWith('>')))return;
    // A report can give both a week and its milestone, e.g. “Week 2 (M1)”.
    // Do not choose between two milestones, even on separate lines.
    const primary=names.find(n=>n.key.startsWith('m'))||names[0];
    const keys=new Set(names.map(n=>n.key));
    if(keys.size===1)return primary;
    if(keys.size===2&&primary.key.startsWith('m')&&names.some(n=>n.key.startsWith('w'))&&
       lines.some(line=>new Set(named(line).map(n=>n.key)).size===2))return primary;
  }
  function stage(text,report){
    const target=reportStage(report);
    if(!target)return;
    const lines=text.split('\n'),parts=[];
    let at=0,active;
    // Plain numbered rows often ARE the deliverables. End only at a peer
    // stage, a total or an explicit section break. Keep duplicate languages.
    function finish(end){
      if(!active)return;
      const body=text.slice(active.index,end).trimEnd();
      if(body.includes('\n'))parts.push({...active,text:body});
      active=null;
    }
    for(const line of lines){
      const t=line.trim(),label=t.replace(/^#+\s*/,'');
      const markers=t.length<=80?named(label):[],token=markers[0];
      const peer=token?.at===0&&token.key[0]===target.key[0]&&!/[.。;；,，]$|[。；]|-->/.test(t);
      if(peer||/^(?:#{1,2}\s+\S|合计|小计|total\b)/i.test(t))finish(at);
      // A range is a boundary but not a match for one of its stages.
      if(peer&&token.key===target.key&&!range(token)&&
         !markers.some(n=>n.key[0]===target.key[0]&&n.key!==target.key)){
        active={label,index:at+line.indexOf(t)};
      }
      at+=line.length+1;
    }
    finish(at);
    if(parts.length)return {name:target.name,parts};
  }
  return {ROW,notice,stage};
})();
