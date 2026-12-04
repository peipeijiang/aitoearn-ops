const {test} = require('node:test');
const assert = require('node:assert/strict');
const {selectMissing} = require('./sync-all');
const since = '2026-12-03T10:00:00.000Z';
const remote = [
  {id:'r1',uid:'u1',type:'tiktok',account:'old',nickname:'old',status:1,createdAt:'2026-12-03T09:00:00.000Z'},
  {id:'r2',uid:'u2',type:'tiktok',account:'new',nickname:'new',status:1,createdAt:'2026-12-03T10:01:00.000Z'},
  {id:'r3',uid:'u3',type:'tiktok',account:'off',nickname:'off',status:0,createdAt:'2026-12-03T10:02:00.000Z'},
];

test('selects only new, usable, unmapped accounts after the cutoff', () => {
  const result = selectMissing(remote, [{relayAccountRef:'r2'}], 'tiktok', since);
  assert.deepEqual(result.candidates, []);
  assert.deepEqual(result.skipped, [{account:'off', reason:'status_unavailable'}]);
  const next = selectMissing(remote, [], 'tiktok', since);
  assert.deepEqual(next.candidates.map(x => x.account), ['new']);
});

test('skips a UID already present under another relay mapping', () => {
  const result = selectMissing(remote, [{type:'tiktok', uid:'u2'}], 'tiktok', since);
  assert.deepEqual(result.candidates, []);
  assert.deepEqual(result.skipped, [
    {account:'new', reason:'uid_conflict'},
    {account:'off', reason:'status_unavailable'},
  ]);
});

test('does not import accounts older than the cutoff', () => {
  const result = selectMissing(remote.slice(0, 1), [], 'tiktok', since);
  assert.deepEqual(result.candidates, []);
});

test('rejects invalid inputs', () => {
  assert.throws(() => selectMissing({}, [], 'tiktok', since));
  assert.throws(() => selectMissing([], [], 'tiktok', 'not-a-date'));
});
