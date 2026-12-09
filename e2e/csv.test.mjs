// Unit test for src/lib/csv.ts (pure): browser CSV exports never hand Excel a formula (M2, CSV injection).
//   node --experimental-strip-types e2e/csv.test.mjs
import assert from 'node:assert/strict';
const C = await import('../src/lib/csv.ts');
let fails = 0;
const t = (name, fn) => { try { fn(); console.log('OK  ', name); } catch (e) { fails++; console.log('FAIL', name, e.message); } };

t('formula-like values are kept as text', () => {
  for (const v of ['=1+1', '+1', '-1', '@SUM(A1)', '\t=1', '\r=1']) assert.equal(C.safeText(v), "'" + v);
  assert.equal(C.csvCell('=HYPERLINK("https://evil.example","x")'), `"'=HYPERLINK(""https://evil.example"",""x"")"`);
});
t('ordinary values are unchanged', () => {
  assert.equal(C.csvCell('أحمد محمد'), '"أحمد محمد"');
  assert.equal(C.csvCell('a=b'), '"a=b"');
  assert.equal(C.csvCell(45), '"45"');
  assert.equal(C.csvCell(null), '""');
  assert.equal(C.csvCell(undefined), '""');
  assert.equal(C.csvCell('say "hi"'), '"say ""hi"""');
});

console.log(fails ? `${fails} FAILED` : 'ALL PASSED');
process.exitCode = fails ? 1 : 0;
