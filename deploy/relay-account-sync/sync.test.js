const {test} = require('node:test');
const assert = require('node:assert/strict');
const {selectAccount} = require('./sync');
const remote = [{id:'r1',uid:'u1',type:'tiktok',account:'wibly26',nickname:'wibly',status:1}];
test('selects exact account and detects existing mapping', () => {
  assert.equal(selectAccount(remote, [], 'tiktok', 'wibly26').target.id, 'r1');
  assert.ok(selectAccount(remote, [{relayAccountRef:'r1'}], 'tiktok', 'wibly26').existing);
});
test('rejects conflicts, invalid status and ambiguous results', () => {
  assert.throws(() => selectAccount(remote, [{type:'tiktok',uid:'u1'}], 'tiktok', 'wibly26'));
  assert.throws(() => selectAccount([{...remote[0],status:0}], [], 'tiktok', 'wibly26'));
  assert.throws(() => selectAccount([...remote,...remote], [], 'tiktok', 'wibly26'));
  assert.throws(() => selectAccount(remote, [], 'tiktok', 'wibly'));
});
