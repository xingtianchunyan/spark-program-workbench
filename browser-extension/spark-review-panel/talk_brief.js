// Shared with the Spark Committee panel. These are display excerpts only.
// Always derive a jump from a validated topic and a Discourse post number.
(() => {
  'use strict';
  const number = value => /^[1-9]\d{0,14}$/.test(String(value)) ? String(value) : '';
  const reference = /(?:[#＃]([1-9]\d{0,14})(?![\w])|第\s*([1-9]\d{0,14})\s*楼)|https:\/\/talk\.nervos\.org\/t\/(?:(?!\d+\/)[^\s/]+\/)?([1-9]\d{0,14})\/([1-9]\d{0,14})(?=$|[\s/?#，。)])/g;
  const prefix = /^(?:(?:[-*•]|\d+[.、])\s*)?(?:(?:申请人?|发帖人|立项通知|立项|委员会|原帖|更新|跟帖|回复|楼层|依据|来源)\s*[：:]?\s*)?$/;
  const metadata = /^(原提案，须核对最终约定|申请人提交，待核验|委员会范围调整，待核对|委员会立项通知)\s*·\s*/;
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

  function groups(facts,topic) {
    const rows=[], byFloor=new Map();
    for (const fact of facts) {
      const fallback=number(fact.floor);
      const label=String(fact.label || '');
      const unlinked=[];
      for (const line of String(fact.text || '').split(/\r?\n/)) {
        if (!line.trim() && !fallback) continue;
        let text=line.trim(), floor=fallback;
        const parts=references(text,topic);
        const ref=parts.find(p=>p.floor);
        const lead=parts[0]?.floor ? '' : parts[0]?.text || '';
        if (ref && prefix.test(lead.trim()) && (!fallback || !lead.trim() || fallback===ref.floor)) {
          floor=ref.floor;
          text=trim(text.slice(lead.length+ref.text.length));
        }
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
  globalThis.TalkBrief = Object.freeze({number,brief,groups,references,reviewItems});
})();
