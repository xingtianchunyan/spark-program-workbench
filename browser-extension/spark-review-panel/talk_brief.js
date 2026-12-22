// Shared with the Spark Committee panel. These are display excerpts only.
// Always derive a jump from a validated topic and a Discourse post number.
(() => {
  'use strict';
  const number = value => /^[1-9]\d{0,14}$/.test(String(value)) ? String(value) : '';
  const reference = /(?:[#＃]([1-9]\d{0,14})(?![\w])|第\s*([1-9]\d{0,14})\s*楼)|https:\/\/talk\.nervos\.org\/t\/(?:(?!\d+\/)[^\s/]+\/)?([1-9]\d{0,14})\/([1-9]\d{0,14})(?=$|[\s/?#，。)])/g;
  const prefix = /^(?:(?:[-*•]|\d+[.、])\s*)?(?:(?:申请人?|发帖人|立项通知|立项|委员会|原帖|更新|跟帖|回复|楼层|依据|来源)\s*[：:]?\s*)?$/;
  const metadata = /^(原提案，须核对最终约定|申请人提交，待核验|委员会范围调整，待核对|委员会立项通知)(?:\s*·\s*|$)/;
  const trim = value => value.replace(/^[\s·:：、|]+|[\s·|]+$/g,'');
  const distinct = values => [...new Set(values.filter(Boolean))];

  // Amounts, code hashes and link dumps aren't useful as standalone excerpts.
  // Actual funding fields and warnings are displayed separately, without truncation.
  function brief(text, limit=90) {
    const raw = String(text || '').replace(/https?:\/\/[^\s，。；]+/gi, ' ')
      .replace(/\b(?:0x)?[0-9a-f]{32,}\b/gi,' ').replace(/\*\*|\x60/g,'');
    const lines = distinct(raw.split(/\r?\n/).map(s=>trim(s.replace(/\s+/g,' ')))
      .filter(s=>/[\p{L}\p{N}]/u.test(s) &&
        !/^(?:Hi|Dear|Hello|Hey)\b[^,.!?，。！？]{0,100}[,，!！]$/i.test(s) &&
        !/^(?:链接|官网|仓库|代码仓库|code_hash|交易哈希|模块|github|demo|explorer|link|url)[ :：]*$/i.test(s)));
    const result=lines.join(' · ');
    const chars=Array.from(result);
    if (chars.length<=limit) return result;
    let part=chars.slice(0,limit-1).join('');
    const end=part.search(/(?:[。！？!]|\?(?![\w.-]+=))(?=[^。！？!?]*$)/);
    if (end>limit/2) return part.slice(0,end+1);
    if (/\w$/.test(part) && /\w/.test(chars[limit-1])) part=part.replace(/\s+\S{1,20}$/,'');
    return part.replace(/[\s，,、·]+$/,'')+'…';
  }

  function references(text,topic) {
    const s=String(text || '');
    const parts=[];
    let start=0;
    for (const match of s.matchAll(reference)) {
      if (match[3] && match[3]!==number(topic)) continue;
      const before=s.slice(start,match.index);
      // Do not turn identifiers like PR #123, URL fragments or dollar amounts into floors.
      if (match[1] && !prefix.test(before.trim()) && !/[\s，。、；;：:（(]$/.test(before)) continue;
      if (match[1] && /(?:PR|issue|pull request)\s*$/i.test(before)) continue;
      if (before) parts.push({floor:'',text:before});
      parts.push({floor:match[1] || match[2] || match[4],text:match[0]});
      start=match.index+match[0].length;
    }
    if (start<s.length) parts.push({floor:'',text:s.slice(start)});
    return parts;
  }

  function leadingFloor(line,topic,fallback='') {
    const parts=references(line,topic);
    const ref=parts.find(p=>p.floor);
    const lead=parts[0]?.floor ? '' : parts[0]?.text || '';
    if (ref && prefix.test(lead.trim()) && (!fallback || !lead.trim() || fallback===ref.floor))
      return {floor:ref.floor,text:trim(line.slice(lead.length+ref.text.length))};
    return {floor:fallback,text:line};
  }

  function groups(facts,topic) {
    const rows=[], byFloor=new Map();
    for (const fact of facts) {
      const fallback=number(fact.floor);
      const label=String(fact.label || '');
      const unlinked=[];
      for (const line of String(fact.text || '').split(/\r?\n/)) {
        if (!line.trim() && !fallback) continue;
        let {text,floor}=leadingFloor(line.trim(),topic,fallback);
        if (!floor) {
          // Tracking metadata is independent of the preceding post. Show the
          // destination host without printing a long path or making a floor.
          const resource=fact.resources && text.match(/^(仓库|演示) · (https:\/\/\S+)$/);
          if (resource) {
            try {
              const url=new URL(resource[2]);
              if (!url.username && !url.password) {
                rows.push({floor:'',label:resource[1],text:url.hostname,url:url.href});
                continue;
              }
            } catch { /* retain the original value as plain text */ }
          }
          unlinked.push(text);
          continue;
        }
        let row=byFloor.get(floor);
        if (!row) {
          row={floor,labels:[],texts:[],notes:new Map()};
          byFloor.set(floor,row);
          rows.push(row);
        }
        const source=text.match(metadata);
        if (source) text=text.slice(source[0].length);
        if (fact.keep && text) {
          // Preserve explicit review instructions even after a long excerpt
          // from this same floor. Keep one link and one heading per source.
          if (!row.notes.has(label)) row.notes.set(label,[]);
          row.notes.get(label).push(text);
        } else {
          row.labels.push(source ? source[1] : label);
          if (text) row.texts.push(text);
        }
      }
      if (unlinked.length) rows.push({floor:'',label,text:unlinked.join('\n')});
    }
    return rows.map(row=>{
      if (!row.floor) return row;
      const labels=distinct(row.labels).filter(label=>label!=='申请' || !row.labels.includes('申请人提交，待核验'));
      const notes=Array.from(row.notes,([heading,lines])=>[heading,distinct(lines).join(' · ')].filter(Boolean).join(' '));
      const text=[brief(row.texts.join('\n'),80),...notes].filter(Boolean).join('\n');
      return {floor:row.floor,label:labels.join(' · '),text};
    });
  }
  // The workbench includes its financial provenance as *prefixed lines* in
  // evidence. Only parse the leading source, never a quoted amount in a post.
  const approval=/^(委员会立项公告|已核定立项通知|历史立项通知|委员会立项通知|立项通知)(?:\s*·\s*|$)/;
  const receipt=/^(链上收款输出|历史打款通知|打款通知)(?:\s*·\s*|$)/;
  const scopeLabel='委员会范围调整，待核对';
  const originalLabel='原提案，须核对最终约定';
  const amounts=text=>(text.match(/(?:[$¥￥]\s*\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:,\d{3})*(?:\.\d+)?\s*(?:CKB\b|USD[IT]?\b|美元|[%％]))/gi)||[])
    .map(value=>value.toUpperCase().replace(/[,\s]/g,''));
  // Discourse puts the preview's dimensions and file size into the excerpt.
  // Leave actual deliverable sizes and the text of the source post alone.
  const materialText=text=>text.replace(/\bimage\d{1,6}×\d{1,6}\s+\d+(?:\.\d+)?\s+(?:KB|MB)\b/gi,'[图片]');

  // Compare only the visible, unambiguous outputs. Never infer a balance
  // from notices, change a payment's status or override a ledger warning.
  function receiptCheck(ex, funds) {
    if (ex.budget_conflict || /冲突|收款|拨款|实付|付款|交易|余额|金额|资金/.test(ex.warning || '')) return '';
    if (funds.some(row=>/打款通知/.test(row.label))) return '';
    const outputs=funds.filter(row=>row.label==='链上收款输出');
    if (!outputs.length) return '';
    function shannons(text) {
      const match=/^(\d{1,20})(?:\.(\d{1,8}))?$/.exec(text);
      return match ? BigInt(match[1]+(match[2]||'').padEnd(8,'0')) : null;
    }
    let total=0n;
    for (const row of outputs) {
      const [amount,...notes]=row.text.split('\n');
      if (!amount.endsWith(' CKB') || notes.some(note=>note!=='底稿已修订，按发布正文与已核收款输出核算')) return '';
      const value=shannons(amount.slice(0,-4));
      if (value===null || value===0n) return '';
      total+=value;
    }
    return total===shannons(ex.paid_ckb) ? '收款输出合计与实付一致' : '';
  }

  // Same snapshot, topic and floor only. Do not fall back to an aggregated
  // request_summary, which can refer to several unrelated posts.
  function samePost(ex,topic,floor) {
    if (!number(topic) || !number(floor) || !Array.isArray(ex?.review_items)) return '';
    if (ex.topic_id!=null && String(ex.topic_id)!==String(topic)) return '';
    const matches=ex.review_items.filter(item=>item && ['number','string'].includes(typeof item.floor) &&
      number(item.floor)===String(floor) && (item.topic_id==null || String(item.topic_id)===String(topic)));
    return matches.length===1 && typeof matches[0].summary==='string' ? materialText(matches[0].summary) : '';
  }

  function evidenceSections(ex={},topic) {
    const sections={funds:[],materials:[],originals:[],notes:[]};
    const rows=new Map(), resources=[];
    function rowFor(floor) {
      if (!rows.has(floor)) rows.set(floor,{floor,labels:[],facts:[],excerpts:[],notes:[]});
      return rows.get(floor);
    }
    const lines=text=>String(text || '').split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
    for (const line of lines(ex.grant_source)) {
      const {floor,text}=leadingFloor(line,topic);
      if (!floor) {
        sections.funds.push({floor:'',label:'立项依据',text});
        continue;
      }
      const row=rowFor(floor);
      row.grant=true;
      if (text) row.facts.push(text);
    }
    for (const line of lines(ex.evidence)) {
      const {floor,text}=leadingFloor(line,topic);
      if (!floor) {
        const unlinked=groups([{label:'待核材料',resources:true,text:line}],topic)[0];
        if (unlinked?.url) resources.push(unlinked);
        else if (unlinked) sections.materials.push(unlinked);
        continue;
      }
      const row=rowFor(floor);
      const grant=text.match(approval), payment=text.match(receipt);
      if (grant || payment) {
        const kind=grant || payment;
        if (grant) row.grant=true;
        if (payment) row.payment=true;
        const label=kind[1];
        if (payment || label==='历史立项通知' || label==='已核定立项通知') row.labels.push(label);
        const value=text.slice(kind[0].length);
        if (value) (label==='委员会立项通知'?row.excerpts:row.facts).push(value);
      } else if (text.startsWith('底稿已修订，')) {
        row.payment=true;
        row.notes.push(text);
      } else {
        const meta=text.match(metadata);
        if (meta) row.labels.push(meta[1]);
        row.excerpts.push(meta?text.slice(meta[0].length):text);
      }
    }
    for (const [label,value] of [['核验要求',ex.checklist],['后续跟进',ex.follow_up]]) {
      const loose=[];
      for (const line of lines(value)) {
        const {floor,text}=leadingFloor(line,topic);
        if (!floor) loose.push(line);
        else rowFor(floor).notes.push([label,text].filter(Boolean).join(' · '));
      }
      if (loose.length) sections.notes.push({floor:'',label,text:loose.join('\n')});
    }
    const ordered=[...rows.values()].sort((a,b)=>Number(!!b.grant)-Number(!!a.grant) || Number(b.floor)-Number(a.floor));
    for (const row of ordered) {
      const {floor,labels,facts,excerpts,notes}=row;
      const isOriginal=floor==='1' || labels.includes(originalLabel);
      const isFund=row.grant || row.payment || labels.includes(scopeLabel);
      const group=isFund?'funds':isOriginal?'originals':excerpts.length?'materials':'notes';
      if (row.grant && !labels.some(s=>s.endsWith('立项通知'))) labels.unshift('立项通知');
      if (!labels.length && isOriginal) labels.push('原提案');
      if (!labels.length && group==='materials') labels.push('待核材料');
      const raw=materialText(excerpts.join('\n'));
      let excerpt=brief(raw,90);
      if (group==='materials') {
        const other=brief(samePost(ex,topic,floor),220);
        if (other && !excerpt) excerpt=other;
        // A demo excerpt may omit an important payout condition from this
        // same post. Quote it as a request, never a verified amount.
        else if (other && !excerpt.includes(other) &&
            (/[：:]$/.test(excerpt) || amounts(other).some(value=>!amounts(excerpt).includes(value)))) {
          if (other.includes(excerpt)) excerpt=other;
          else notes.unshift('同楼摘录 · '+other);
        }
      }
      if (!excerpt && !facts.length && !notes.length) {
        excerpt=/https?:\/\//i.test(raw)?'仅链接，请查看原帖':'查看原帖';
      }
      const headings=distinct(labels);
      if (row.grant && headings.includes(scopeLabel)) {
        headings.splice(headings.indexOf(scopeLabel),1);
        notes.push(scopeLabel);
      }
      sections[group].push({floor,label:headings.join(' · '),
        text:distinct([...facts,excerpt,...notes]).join('\n')});
    }
    sections.originals.push(...resources);
    return sections;
  }

  // The primary floor is chosen by the committee workflow. Keep it independent
  // of the order of the excerpts, even on older servers that sort by priority.
  function reviewItems(ex,topic) {
    const byFloor=new Map();
    const validFloor=value=>['number','string'].includes(typeof value) ? number(value) : '';
    const primary=validFloor(ex.request_floor);
    const structured=Array.isArray(ex.review_items);
    const items=structured ? ex.review_items : ex.requests;
    for (const item of Array.isArray(items) ? items : []) {
      const floor=validFloor(item?.floor);
      if (!floor || byFloor.has(floor) || (item.topic_id!=null && String(item.topic_id)!==String(topic))) continue;
      const row=structured ? item : {scene:item.scene,status:item.waiting?'waiting':'open'};
      const summary=item.summary || (floor===primary && ex.primary_summary) || '';
      byFloor.set(floor,{...row,floor,text:brief(summary,floor===primary?220:90)});
    }
    if (structured && primary && !byFloor.has(primary) && ex.primary_summary)
      byFloor.set(primary,{floor:primary,text:brief(ex.primary_summary,220)});
    if (!structured) {
      // A legacy summary may include more floors than its truncated requests
      // array, or contain a single free-form note without a floor number.
      for (const row of groups([{floor:ex.request_floor,text:ex.request_summary}],topic)) {
        const match=byFloor.get(row.floor);
        if (!match) byFloor.set(row.floor,row);
        else if (row.text.length>match.text.length && row.text.startsWith(match.text)) match.text=row.text;
      }
    }
    return [...byFloor.values()].sort((a,b)=>Number(b.floor)-Number(a.floor));
  }
  globalThis.TalkBrief = Object.freeze({number,brief,groups,references,reviewItems,evidenceSections,samePost,receiptCheck});
})();
