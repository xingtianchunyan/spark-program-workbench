const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(process.argv[2], 'app.js'), 'utf8');
const scenario = JSON.parse(process.argv[3]);
const select = {
  children: [],
  value: '',
  replaceChildren() { this.children = []; },
  append(option) { this.children.push(option); }
};
const stored = new Map();
if (scenario.stored) stored.set('sparkPreReviewWeek', scenario.stored);
const localStorage = {
  getItem: key => {
    if (scenario.storageDenied) throw new Error('storage denied');
    return stored.get(key) || null;
  },
  setItem: (key, value) => {
    if (scenario.storageDenied) throw new Error('storage denied');
    stored.set(key, value);
  }
};
const context = {
  preReviewDecisions: scenario.decisions,
  preReviewWeek: '',
  currentAgendaWeek: scenario.current,
  state: {records: []},
  weeklyAgendaWeek: scenario.weekly,
  preReviewImportJobs: scenario.imports,
  localStorage,
  document: {createElement: tag => {
    assert.equal(tag, 'option');
    return {value: '', textContent: ''};
  }},
  $: selector => {
    assert.equal(selector, '#miPreReviewWeek');
    return select;
  },
  reviewWeekLabel: week => week,
  reviewWeekKey: () => scenario.current
};
const start = source.indexOf('function renderPreReviewWeek()');
const end = source.indexOf("$('#miPreReviewWeek').onchange");
assert.ok(start >= 0 && end > start, 'renderPreReviewWeek source was not found');
const weekSelector = source.slice(start, end);
vm.runInNewContext(weekSelector, context);
if (scenario.initialEmpty) {
  context.preReviewDecisions = [];
  context.currentAgendaWeek = '';
  context.weeklyAgendaWeek = '';
  context.preReviewImportJobs = {};
  vm.runInNewContext('renderPreReviewWeek();', context);
  assert.equal(context.preReviewWeek, '', 'provisional render must not choose a week');
  if (!scenario.storageDenied) {
    assert.equal(localStorage.getItem('sparkPreReviewWeek'), scenario.stored || null,
      'provisional render must not overwrite the saved week');
  }
  context.preReviewDecisions = scenario.decisions;
  context.currentAgendaWeek = scenario.current;
  context.weeklyAgendaWeek = scenario.weekly;
  context.preReviewImportJobs = scenario.imports;
}
vm.runInNewContext('renderPreReviewWeek();', context);
assert.equal(context.preReviewWeek, scenario.expected);
assert.equal(select.value, scenario.expected);
if (!scenario.storageDenied) {
  assert.equal(localStorage.getItem('sparkPreReviewWeek'), scenario.expected);
}
assert.equal(select.children.length, 2);
console.log('PRE_REVIEW_WEEK_TEST_OK');
