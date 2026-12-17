/* The selected historical week must never repopulate the live committee agenda. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(process.argv[2], 'app.js'), 'utf8');
const week = '2026-12-16';
const previous = '2026-12-09';
const labels = {in_progress:'In-Progress', pending:'Pending', pre_review:'预审项目'};
const item = id => ({post_id:String(id), title:'Topic ' + id});
const candidate = id => ({topic_id:String(id), title:'Topic ' + id, bucket:'pre_review', new_main:true, entries:[]});
const formal = {in_progress:[item(1), item(2)], pending:[item(3)], pre_review:[]};
const old = [1,2,3,4].map(id => ({...candidate(id), week:previous, phase:'pre_review', history:[{}], drafts:[]}));
const state = {records:old};
const context = {
  state, currentAgendaWeek:week, weeklyAgendaWeek:previous, forumWeeklyAgenda:[candidate(4)], TALK_ORIGIN:'https://talk.nervos.org',
  lastMeetingItems:{items:formal}, MEETING_BUCKET_LABELS:labels,
  localStorage:{getItem(){throw new Error('the live agenda must not use historical week preferences')}}
};
let expected;
switch (process.argv[3]) {
  case 'projection':
    state.agenda = {week, items:formal};
    context.lastMeetingItems = {items:{pre_review:[item(1),item(5)]}};
    expected = [['1','2'], ['3'], []];
    break;
  case 'empty':
    state.agenda = {week, items:{in_progress:[], pending:[], pre_review:[]}};
    expected = [[], [], []];
    break;
  case 'new':
    context.weeklyAgendaWeek = week;
    expected = [['1','2'], ['3'], ['4']];
    break;
  case 'duplicate':
    context.lastMeetingItems = {items:{...formal, pre_review:[item(1),item(2),item(3)]}};
    expected = [['1','2'], ['3'], []];
    break;
  default:
    throw new Error('Unknown agenda scenario');
}
const start = source.indexOf('function meetingAgendaItems(');
const end = source.indexOf('function renderMeetingItems(', start);
assert.ok(start >= 0 && end > start);
const items = vm.runInNewContext(source.slice(start, end) + '\nmeetingAgendaItems()', context);
assert.deepEqual(Object.keys(labels).map(key => Array.from(items[key], row => String(row.post_id))), expected);
