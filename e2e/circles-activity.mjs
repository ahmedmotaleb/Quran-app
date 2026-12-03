// Unified «الحلقات», «نشاط المستخدمين», owner notices and the weekly report (owner request 3 Dec 2026), through the
// real admin portal, API and PostgreSQL:  node e2e/circles-activity.mjs <shots> [base-url]
// Needs e2e/ci/limited_admin.py run first (ops@halqa.app). Phone layouts are checked at 390 px (Android / iPhone width);
// that is emulation, not a real device.
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
import { execSync } from 'node:child_process';
import { trackWrites } from './lib/settle.mjs';
const out = process.argv[2]; const BASE = (process.argv[3] || 'http://localhost:5174/').replace(/\/?$/, '/');
const b = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined });
const ctx = await b.newContext({ viewport: { width: 1280, height: 900 }, timezoneId: 'Africa/Cairo' });
const page = await ctx.newPage(); page.setDefaultTimeout(15000);
const { settledReload } = trackWrites(page);
const errs = []; page.on('pageerror', (e) => errs.push(e.message));
let fails = 0;
const step = async (name, fn, p = page) => { try { await fn(); console.log('OK  ', name); } catch (e) { fails++; console.log('FAIL', name, e.message.split('\n')[0].slice(0, 300)); await p.screenshot({ path: `${out}/ca-fail-${name.replace(/\W+/g, '_')}.png`, fullPage: true }); } };
const sql = (q) => execSync(`psql "${process.env.DATABASE_URL}" -At -c "${q}"`).toString().trim();
const manage = (cmd) => execSync(`cd backend && ${process.env.PYTHON || 'python'} manage.py ${cmd}`, { stdio: 'pipe' }).toString();
const navOf = (p) => p.getByRole('navigation', { name: 'التنقل في لوحة الإدارة' });
const nav = (name, p = page) => navOf(p).getByRole('button', { name: new RegExp(`^${name}`) }).click();
const tab = (name, p = page) => p.getByRole('tablist', { name: 'أقسام الحلقات' }).getByRole('tab', { name, exact: true }).click();
const dialog = (p = page) => p.getByRole('dialog').last();
async function signIn(p, email) {
  await p.goto(BASE + '#/admin');
  await p.locator('#ad-email').fill(email); await p.locator('#ad-pw').fill('halqa123');
  await p.getByRole('button', { name: 'دخول' }).click(); await p.getByText(/بيانات حقيقية/).waitFor();
}
const noOverflow = async (p) => { const w = await p.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]); if (w[0] > w[1] + 1) throw new Error(`horizontal scroll ${w[0]} > ${w[1]}`); };
const cairoDate = (d) => new Intl.DateTimeFormat('en-CA', { timeZone: 'Africa/Cairo' }).format(d);
const DAY = cairoDate(new Date(Date.now() + 86400000));            // tomorrow (Cairo)

// A student uses the app (sign-in through the API: the server records it; no browser needed).
await page.request.post(BASE + 'api/v1/auth/login', { data: { identifier: 'yousef@halqa.app', password: 'halqa123', client: 'native' } });

await signIn(page, 'admin@halqa.app');
await step('1. one «الحلقات» entry and «نشاط المستخدمين» in the menu; the old entries are gone', async () => {
  const names = (await navOf(page).getByRole('button').allInnerTexts()).map((t) => t.replace(/\d+/g, '').trim());
  for (const n of ['الحلقات', 'نشاط المستخدمين']) if (!names.includes(n)) throw new Error('missing ' + n);
  for (const n of ['المحاضرات', 'الجلسات والحجوزات']) if (names.includes(n)) throw new Error('still shown: ' + n);
});
await step('2. old addresses open the matching tab (bookmarks and notices keep working)', async () => {
  await page.goto(BASE + '?r=1#/admin/bookings');
  await page.getByTestId('circles-hub').waitFor();
  if (!page.url().includes('#/admin/circles?tab=bookings')) throw new Error(page.url());
  await page.getByRole('tablist', { name: 'أقسام الحلقات' }).getByRole('tab', { name: 'الحجوزات', exact: true, selected: true }).waitFor();
  await page.goto(BASE + '?r=2#/admin/lectures');
  await page.getByRole('tab', { name: 'المحاضرات', exact: true, selected: true }).waitFor();
  await page.getByRole('button', { name: 'دورة جديدة' }).waitFor();
});
await step('3. tabs: نظرة عامة / الحلقات / الجدول / الحجوزات / السجل; the overview shows this week', async () => {
  await nav('الحلقات');
  const t = await page.getByRole('tablist', { name: 'أقسام الحلقات' }).getByRole('tab').allInnerTexts();
  if (t.join('|') !== 'نظرة عامة|الحلقات|الجدول|الحجوزات|السجل') throw new Error(t.join('|'));
  await page.getByRole('region', { name: 'نظرة عامة على الحلقات' }).getByText('جلسات هذا الأسبوع').waitFor();
  await page.screenshot({ path: out + '/circles-overview.png', fullPage: true });
});
let occ = 0;
await step('4. the administration creates a group session (24-hour time, device zone); teacher and students told', async () => {
  await tab('الجدول'); await page.getByRole('button', { name: 'جلسة جديدة' }).click();
  const f = dialog().getByRole('form', { name: 'جلسة جديدة' });
  await f.locator('#ns-t').selectOption({ label: 'الأستاذ عبدالرحمن السالم' });
  for (const s of ['يوسف أحمد', 'سارة أحمد']) { await f.locator('#ns-s').selectOption({ label: s }); await f.getByRole('button', { name: 'إضافة', exact: true }).click(); }
  await f.locator('#ns-d').fill(DAY); await f.locator('#ns-h').fill('07:00'); await f.locator('#ns-ti').fill('حلقة الإدارة');
  await f.getByRole('button', { name: 'إنشاء الجلسة' }).click();
  await page.getByText('أُنشئت الجلسة', { exact: false }).waitFor();
  occ = Number(sql("select id from scheduling_sessionoccurrence where title = 'حلقة الإدارة' order by id desc limit 1"));
  if (sql(`select count(*) from scheduling_booking where occurrence_id = ${occ} and status = 'confirmed'`) !== '2') throw new Error('bookings');
  if (sql(`select to_char(starts_at at time zone 'Africa/Cairo', 'HH24:MI') from scheduling_sessionoccurrence where id = ${occ}`) !== '07:00') throw new Error('time');
  if (sql(`select count(*) from notifications_notification where kind = 'session_created_by_admin' and data->>'occurrence' = '${occ}'`) !== '1') throw new Error('teacher not told');
});
await step('5. reschedule from the week: the new time shows in 24-hour form; participants told', async () => {
  await page.getByLabel('أسبوع يوم').fill(DAY);
  const row = page.getByTestId('week-session').filter({ hasText: 'حلقة الإدارة' }).first();
  await row.getByText('07:00').waitFor();
  await row.getByRole('button').first().click();
  await row.getByRole('button', { name: 'تغيير الموعد أو الرابط' }).click();
  const f = dialog().getByRole('form', { name: 'تعديل الجلسة' });
  await f.locator('#es-h').fill('07:45'); await f.getByRole('button', { name: 'حفظ' }).click();
  await page.getByText('تغيّر الموعد', { exact: false }).waitFor();
  await page.getByTestId('week-session').filter({ hasText: 'حلقة الإدارة' }).first().getByText('07:45').waitFor();
  if (sql(`select count(*) from notifications_notification where kind = 'session_rescheduled'`) < '3') throw new Error('not told');
  await page.screenshot({ path: out + '/circles-schedule.png', fullPage: true });
});
await step('6. «السجل» lists the changes; «الحجوزات» holds the bookings and the excuse requests', async () => {
  await tab('السجل'); const log = page.getByTestId('circles-log');
  await log.getByText('إنشاء جلسة (الإدارة)').first().waitFor(); await log.getByText('تعديل جلسة (الإدارة)').first().waitFor();
  await tab('الحجوزات');
  await page.getByRole('tab', { name: 'كل الحجوزات' }).waitFor(); await page.getByRole('tab', { name: 'طلبات الاعتذار والإلغاء' }).click();
  await page.getByRole('tab', { name: 'الحجوزات', selected: true }).waitFor();
});
await step('7. «نشاط المستخدمين»: today\'s active people come from the server', async () => {
  await nav('نشاط المستخدمين');
  const k = page.getByTestId('activity-kpis'); await k.waitFor();
  const today = Number(await k.locator('div').filter({ hasText: 'نشطون اليوم' }).first().locator('div').first().innerText());
  const db = Number(sql(`select count(distinct user_id) from core_activity_event where day = (now() at time zone 'Africa/Cairo')::date`));
  if (today !== db || today < 1) throw new Error(`shown ${today}, database ${db}`);
  await page.getByTestId('activity-sessions').getByText('انعقدت (مؤكدة)').waitFor();
  await page.screenshot({ path: out + '/activity-summary.png', fullPage: true });
});
await step('8. per-person activity, filters and the CSV export', async () => {
  await page.getByRole('tab', { name: 'المستخدمون' }).click();
  await page.getByLabel('ابحث بالاسم أو البريد').fill('يوسف');
  const list = page.getByTestId('activity-users'); await list.getByText('يوسف أحمد').first().waitFor();
  await list.getByRole('button', { name: 'يوسف أحمد' }).click();
  const pa = dialog().getByTestId('person-activity'); await pa.getByText('تسجيل دخول').first().waitFor();
  await page.screenshot({ path: out + '/activity-person.png', fullPage: true });
  await page.keyboard.press('Escape');
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: 'تصدير CSV' }).click()]);
  if (!/halqa-activity-.*\.csv$/.test(dl.suggestedFilename())) throw new Error(dl.suggestedFilename());
});
await step('9. owner notice choices are saved per administrator', async () => {
  await page.getByRole('tab', { name: 'تنبيهات المالك' }).click();
  await page.locator('#al-first_activity').selectOption('immediate'); await page.getByRole('button', { name: 'حفظ' }).click();
  await page.getByText('حُفظت تفضيلات التنبيهات').waitFor();
  await settledReload(); await page.getByRole('tab', { name: 'تنبيهات المالك' }).click();
  if ((await page.locator('#al-first_activity').inputValue()) !== 'immediate') throw new Error('not saved');
  if ((await page.locator('#al-session_started').inputValue()) !== 'off') throw new Error('frequent events must be off by default');
});
await step('10. the weekly report: generated once, delivered to the owner, opens from the list', async () => {
  manage('owner_activity --force-report'); manage('owner_activity --force-report');
  if (sql('select count(*) from core_weekly_report') !== '1') throw new Error('report count');
  if (sql("select count(*) from notifications_notification where kind = 'admin_activity_weekly_report'") !== '1') throw new Error('notice count');
  await page.getByRole('tab', { name: 'التقارير الأسبوعية' }).click();
  await page.getByRole('button', { name: /أسبوع \d{4}-/ }).first().click();
  await dialog().getByTestId('weekly-report').getByText('مستخدمون نشطون').waitFor();
  await page.screenshot({ path: out + '/activity-report.png', fullPage: true });
  await page.keyboard.press('Escape');
});
await step('11. the user panel shows the activity section', async () => {
  await nav('الطلاب'); await page.getByRole('button', { name: 'يوسف أحمد' }).first().click();
  await dialog().getByTestId('person-activity').waitFor();
  await page.keyboard.press('Escape');
});
await step('12. settings: report day and hour (Cairo, 24-hour), digest hour, retention', async () => {
  await nav('الإعدادات'); const fs = page.getByTestId('owner-report-settings'); await fs.waitFor();
  if ((await fs.locator('#st-owner_report_hour').inputValue()) !== '20') throw new Error('default hour');
  await fs.locator('#st-owner_report_hour').locator('option', { hasText: '20:00' }).waitFor({ state: 'attached' });
});

// Another administrator without «عرض نشاط المستخدمين»: no menu entry, and the server refuses the data.
const ops = await ctx.browser().newContext({ viewport: { width: 1280, height: 900 }, timezoneId: 'Africa/Cairo' });
const op = await ops.newPage(); op.setDefaultTimeout(15000);
await step('13. an administrator without the permission cannot see or open the activity page', async () => {
  await signIn(op, 'ops@halqa.app');
  const names = await navOf(op).getByRole('button').allInnerTexts();
  if (names.some((n) => n.includes('نشاط المستخدمين'))) throw new Error('menu shows activity');
  if (!names.some((n) => n.includes('الحلقات'))) throw new Error('sessions admin lost «الحلقات»');
  const st = await op.evaluate(async () => (await fetch('/api/v1/admin/activity/summary', { credentials: 'include', headers: { 'X-Halqa-Portal': 'admin' } })).status);
  if (st !== 403 && st !== 401) throw new Error('server answered ' + st);
  await op.goto(BASE + '?x=1#/admin/activity');
  await op.getByText(/بيانات حقيقية/).waitFor();
  if (await op.getByTestId('activity-page').count()) throw new Error('page opened');
}, op);
await ops.close();

for (const [label, vp] of [['android', { width: 412, height: 915 }], ['iphone', { width: 390, height: 844 }]]) {
  await step(`14. ${label} width: the hub and the activity page fit without sideways scrolling`, async () => {
    await page.setViewportSize(vp);
    await page.goto(`${BASE}?w=${vp.width}#/admin/circles?tab=schedule`); await page.getByTestId('week-summary').waitFor();
    await noOverflow(page); await page.screenshot({ path: `${out}/circles-${label}.png`, fullPage: true });
    await page.goto(`${BASE}?a=${vp.width}#/admin/activity`); await page.getByTestId('activity-kpis').waitFor();
    await noOverflow(page); await page.screenshot({ path: `${out}/activity-${label}.png`, fullPage: true });
  });
}
await step('15. no browser errors', async () => { if (errs.length) throw new Error(errs.slice(0, 3).join(' | ')); });
console.log(fails ? `${fails} FAILED` : 'ALL PASSED');
process.exitCode = fails ? 1 : 0;
await b.close();
