// Unit test for src/lib/poll.ts (pure): the minute inbox poll pauses while the app is hidden (M7).
//   node --experimental-strip-types e2e/poll.test.mjs
import assert from 'node:assert/strict';
const P = await import('../src/lib/poll.ts');
let fails = 0;
const t = (name, fn) => { try { fn(); console.log('OK  ', name); } catch (e) { fails++; console.log('FAIL', name, e.message); } };

t('visible learner apps poll', () => {
  for (const role of ['student', 'teacher', 'parent']) assert.equal(P.shouldPoll(role, 'visible'), true);
});
t('hidden apps do not poll', () => {
  assert.equal(P.shouldPoll('student', 'hidden'), false);
  assert.equal(P.shouldPoll('teacher', 'prerender'), false);
});
t('signed out and admin never poll', () => {
  assert.equal(P.shouldPoll(null, 'visible'), false);
  assert.equal(P.shouldPoll(undefined, 'visible'), false);
  assert.equal(P.shouldPoll('admin', 'visible'), false);
});
t('no document (not a browser): role decides', () => assert.equal(P.shouldPoll('student', undefined), true));

console.log(fails ? `${fails} FAILED` : 'ALL PASSED');
process.exitCode = fails ? 1 : 0;
