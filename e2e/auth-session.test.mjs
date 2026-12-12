// Unit test for src/lib/authSession.ts (pure): session decisions of the learners' app and the admin portal.
//   node --experimental-strip-types e2e/auth-session.test.mjs
import assert from 'node:assert/strict';
const A = await import('../src/lib/authSession.ts');
let fails = 0;
const t = async (name, fn) => { try { await fn(); console.log('OK  ', name); } catch (e) { fails++; console.log('FAIL', name, e.message); } };

await t('startup: only 401/403 mean signed out', () => {
  assert.equal(A.restoreOutcome(401), 'out');
  assert.equal(A.restoreOutcome(403), 'out');
  for (const s of [0, 500, 502, 503, 504, 429]) assert.equal(A.restoreOutcome(s), 'offline', String(s));
});

await t('many requests answering 401 at once sign out exactly once', async () => {
  let ran = 0;
  const gate = A.signedOutGate(() => { ran++; });
  gate.arm();
  // Ten requests in flight when the session ends: each answers 401 on its own tick.
  const request = (ms) => new Promise((r) => setTimeout(() => r(gate.hit()), ms));
  const results = await Promise.all(Array.from({ length: 10 }, (_, i) => request(i % 3)));
  assert.equal(ran, 1);
  assert.equal(results.filter(Boolean).length, 1);
  assert.equal(gate.armed, false);
});

await t('signing in again re-arms the gate; a deliberate sign-out never triggers it', () => {
  let ran = 0;
  const gate = A.signedOutGate(() => { ran++; });
  assert.equal(gate.hit(), false);           // never signed in: a 401 is just "no session"
  gate.arm(); gate.hit(); gate.hit();
  gate.arm(); gate.hit();                    // signed in again, ended again
  assert.equal(ran, 2);
  gate.arm(); gate.disarm(); gate.hit();     // sign-out: the server's 401s afterwards are expected
  assert.equal(ran, 2);
});

await t('sign-in endpoints are not treated as an ended session', () => {
  for (const p of ['/api/v1/auth/login', '/api/v1/auth/logout', 'api/v1/admin/auth/login', '/api/v1/auth/password/change'])
    assert.equal(A.isAuthPath(p), true, p);
  for (const p of ['/api/v1/me', '/api/v1/notifications', '/api/v1/admin/users', '/api/v1/teacher/sessions'])
    assert.equal(A.isAuthPath(p), false, p);
});

await t('a late session opens the app only before the person starts signing in (C4)', () => {
  const blank = { email: '', pw: '', loading: false };
  for (const s of ['splash', 'intro', 'login']) assert.equal(A.canAutoEnter(s, blank), true, s);
  assert.equal(A.canAutoEnter('login', { ...blank, email: 's' }), false);
  assert.equal(A.canAutoEnter('login', { ...blank, pw: 'x' }), false);
  assert.equal(A.canAutoEnter('login', { ...blank, loading: true }), false);
  assert.equal(A.canAutoEnter('signup', blank), false);
  assert.equal(A.canAutoEnter('home', blank), false);
});

await t('offline retries back off and are capped at a minute', () => {
  assert.deepEqual([0, 1, 2, 3, 4, 5, 10].map(A.retryDelay), [3000, 6000, 12000, 24000, 48000, 60000, 60000]);
});

if (fails) { console.log(`${fails} failed`); process.exit(1); }
console.log('all passed');
