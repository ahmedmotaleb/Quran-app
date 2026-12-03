/** «نشاط المستخدمين» (owner request 3 Dec 2026): real use of HALQA, measured on the server — who signed in and used the
 *  app, sessions and attendance, trends, per-person detail with a CSV export, the owner's notice choices and the weekly
 *  reports. Owners and admins with «عرض نشاط المستخدمين» only (the server enforces it). Every number comes from the
 *  server; nothing is estimated here. Times are shown in this device's zone, 24-hour. */
import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { color, font } from '@/theme/tokens';
import { Icon } from '@/components/Icon';
import { inputStyle, labelStyle } from '@/components/ui';
import { dateTime24, deviceZone } from '@/lib/time';
import { card } from '../AdminTables';
import { can, toast } from '../adminStore';
import * as A from './api';
import { chip, errMsg, Modal, smallBtn } from './ui';

type Tab = 'summary' | 'users' | 'alerts' | 'reports';
const ROLE: Record<string, string> = { student: 'طالب', teacher: 'معلم', parent: 'ولي أمر' };
const ATT: Record<string, string> = { present: 'حاضر', late: 'متأخر', absent: 'غائب', excused: 'غائب بعذر', unmarked: 'لم يُسجَّل' };
const WEEKDAYS = ['الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد'];   // Python order (0 = Monday)
const pct = (r: number | null | undefined) => (r == null ? '—' : `${Math.round(r * 100)}٪`);
const hours = (m: number) => Math.round((m / 60) * 10) / 10;
const when = (iso: string | null) => (iso ? dateTime24(iso) : '—');
/** «2026-11-28» → «28/11» (the week's Saturday). */
const dm = (d: string) => `${Number(d.slice(8, 10))}/${Number(d.slice(5, 7))}`;
const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
function saturday(d = new Date()) { const x = new Date(d); x.setDate(x.getDate() - ((x.getDay() + 1) % 7)); return x; }
function periodOf(k: string): { from: string; to: string } {
  const sat = saturday();
  if (k === 'last') { const a = new Date(sat); a.setDate(a.getDate() - 7); const b = new Date(sat); b.setDate(b.getDate() - 1); return { from: iso(a), to: iso(b) }; }
  if (k === 'month') { const n = new Date(); return { from: iso(new Date(n.getFullYear(), n.getMonth(), 1)), to: iso(new Date(n.getFullYear(), n.getMonth() + 1, 0)) }; }
  const b = new Date(sat); b.setDate(b.getDate() + 6); return { from: iso(sat), to: iso(b) };
}

const Loading = () => <p role="status" style={{ margin: 0, color: color.muted }}>جارٍ التحميل…</p>;
function Failed({ msg, retry }: { msg: string; retry: () => void }) {
  return <p role="alert" style={{ margin: 0, color: color.dangerInk, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>{msg} <button onClick={retry} style={smallBtn()}>إعادة المحاولة</button></p>;
}
function Tile({ label, value, sub, tone = color.ink }: { label: string; value: ReactNode; sub?: string; tone?: string }) {
  return (
    <div style={{ ...card, padding: '10px 12px' }}>
      <div style={{ fontFamily: font.latin, fontSize: 24, fontWeight: 800, color: tone }}>{value}</div>
      <div style={{ fontSize: 13, color: color.body, fontWeight: 700 }}>{label}</div>
      {sub && <div style={{ fontSize: 12, color: color.muted }}>{sub}</div>}
    </div>
  );
}
const grid = { display: 'grid', gridTemplateColumns: 'repeat(auto-fill,minmax(150px,1fr))', gap: 8 } as const;
const roles = (r: A.RoleCount) => `طلاب ${r.student} · معلمون ${r.teacher} · أولياء أمور ${r.parent}`;

function Table({ caption, head, rows }: { caption: string; head: string[]; rows: ReactNode[][] }) {
  return (
    <div style={{ ...card, padding: 0, overflowX: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 14 }}>
        <caption style={{ textAlign: 'right', padding: '10px 12px', fontWeight: 800 }}>{caption}</caption>
        <thead><tr>{head.map((h) => <th key={h} scope="col" style={{ textAlign: 'right', padding: '8px 12px', borderTop: `1px solid ${color.divider}`, color: color.muted, fontWeight: 700, whiteSpace: 'nowrap' }}>{h}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i}>{r.map((v, j) => <td key={j} style={{ padding: '8px 12px', borderTop: `1px solid ${color.divider}`, whiteSpace: 'nowrap', fontFamily: j && typeof v === 'number' ? font.latin : undefined, fontWeight: j ? 700 : 500 }}>{v}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

/** One series of weekly numbers: thin bars from the baseline, values on hover/focus, the table below for screen readers. */
function Bars({ title, points }: { title: string; points: { label: string; value: number }[] }) {
  const max = Math.max(1, ...points.map((p) => p.value));
  const [hover, setHover] = useState<number | null>(null);
  return (
    <figure style={{ ...card, margin: 0, padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 6 }}>
      <figcaption style={{ fontWeight: 800, fontSize: 15 }}>{title}</figcaption>
      <div role="img" aria-label={`${title}: ${points.map((p) => `${p.label} ${p.value}`).join('، ')}`} style={{ position: 'relative', height: 120, display: 'flex', alignItems: 'flex-end', gap: 2, borderBottom: `1px solid ${color.divider}` }}>
        {points.map((p, i) => (
          <div key={p.label} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} tabIndex={0} onFocus={() => setHover(i)} onBlur={() => setHover(null)}
            title={`${p.label}: ${p.value}`} style={{ flex: 1, height: '100%', display: 'flex', alignItems: 'flex-end', cursor: 'default' }}>
            <div style={{ width: '100%', height: `${(p.value / max) * 100}%`, minHeight: p.value ? 2 : 0, background: hover === i ? color.gold : color.primary, borderRadius: '4px 4px 0 0' }} />
          </div>
        ))}
        {hover !== null && <div role="status" style={{ position: 'absolute', top: 0, insetInlineStart: 0, background: color.ink, color: color.ivory, borderRadius: 8, padding: '2px 8px', fontSize: 12 }}>{points[hover].label}: <b style={{ fontFamily: font.latin }}>{points[hover].value}</b></div>}
      </div>
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, color: color.muted }}><span>{points[0]?.label}</span><span>{points.at(-1)?.label}</span></div>
    </figure>
  );
}

export default function ActivityLive() {
  const [tab, setTab] = useState<Tab>(() => (new URLSearchParams(window.location.hash.split('?')[1] ?? '').get('report') ? 'reports' : 'summary'));
  const tabs: [Tab, string][] = [['summary', 'الملخص'], ['users', 'المستخدمون'], ['alerts', 'تنبيهات المالك'], ['reports', 'التقارير الأسبوعية']];
  return (
    <div data-testid="activity-page" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div role="tablist" aria-label="نشاط المستخدمين" style={{ display: 'flex', gap: 4, overflowX: 'auto', borderBottom: `1px solid ${color.divider}` }}>
        {tabs.map(([k, l]) => <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
          style={{ minHeight: 44, padding: '0 10px', border: 'none', borderBottom: `3px solid ${tab === k ? color.gold : 'transparent'}`, background: 'transparent', color: tab === k ? color.primary : color.body, fontWeight: tab === k ? 800 : 600, fontSize: 15, cursor: 'pointer', whiteSpace: 'nowrap' }}>{l}</button>)}
      </div>
      {tab === 'summary' && <Summary />}
      {tab === 'users' && <Users />}
      {tab === 'alerts' && <Alerts />}
      {tab === 'reports' && <Reports />}
    </div>
  );
}

/* ---------------- الملخص ---------------- */
function Summary() {
  const [p, setP] = useState('week'); const [range, setRange] = useState(periodOf('week'));
  const [d, setD] = useState<A.ActivitySummary | null>(null); const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => { setErr(null); setD(null); A.activitySummary({ ...range, trends: '1' }).then(setD).catch((e) => setErr(errMsg(e))); }, [range]);
  useEffect(load, [load]);
  const pick = (k: string) => { setP(k); if (k !== 'custom') setRange(periodOf(k)); };
  const s = d?.sessions;
  return (
    <section aria-label="ملخص النشاط" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div role="group" aria-label="الفترة" style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        {[['week', 'هذا الأسبوع'], ['last', 'الأسبوع الماضي'], ['month', 'هذا الشهر'], ['custom', 'فترة مخصصة']].map(([k, l]) => <button key={k} aria-pressed={p === k} onClick={() => pick(k)} style={chip(p === k)}>{l}</button>)}
        {p === 'custom' && <>
          <label htmlFor="ac-f" style={{ fontSize: 14, fontWeight: 700 }}>من</label>
          <input id="ac-f" type="date" dir="ltr" value={range.from} onChange={(e) => setRange((r) => ({ ...r, from: e.target.value }))} style={{ ...inputStyle(null, true), width: 'auto' }} />
          <label htmlFor="ac-t" style={{ fontSize: 14, fontWeight: 700 }}>إلى</label>
          <input id="ac-t" type="date" dir="ltr" value={range.to} onChange={(e) => setRange((r) => ({ ...r, to: e.target.value }))} style={{ ...inputStyle(null, true), width: 'auto' }} />
        </>}
      </div>
      {err && <Failed msg={err} retry={load} />}
      {!d && !err && <Loading />}
      {d && s && <>
        <h2 style={{ margin: 0, fontSize: 17 }}>المستخدمون النشطون</h2>
        <div data-testid="activity-kpis" style={grid}>
          <Tile label="نشطون اليوم" value={d.dau.total} sub={roles(d.dau)} tone={color.primary} />
          <Tile label="نشطون آخر 7 أيام" value={d.wau.total} sub={roles(d.wau)} />
          <Tile label="نشطون آخر 30 يومًا" value={d.mau.total} sub={roles(d.mau)} />
          <Tile label="نشطون في الفترة" value={d.period_active.total} sub={roles(d.period_active)} />
          <Tile label="تسجيلات جديدة في الفترة" value={d.new_registrations.student + d.new_registrations.teacher + d.new_registrations.parent}
            sub={`طلاب ${d.new_registrations.student} · معلمون ${d.new_registrations.teacher} · أولياء ${d.new_registrations.parent}`} />
          <Tile label={`غير نشطين (${d.inactive_days} يومًا)`} value={d.inactive} tone={color.warnInk} sub="حسابات فعّالة بلا أي نشاط" />
        </div>
        <h2 style={{ margin: 0, fontSize: 17 }}>الجلسات في الفترة</h2>
        <div data-testid="activity-sessions" style={grid}>
          <Tile label="مجدولة" value={s.scheduled} />
          <Tile label="بدأت" value={s.started} sub="دخل أحد المشاركين من الحلقة أو سُجّل حضور" />
          <Tile label="انعقدت (مؤكدة)" value={s.completed} tone={color.primary} sub="حضور طالب واحد على الأقل" />
          <Tile label="غياب الجميع" value={s.missed} tone={color.dangerInk} />
          <Tile label="بلا تأكيد" value={s.unconfirmed} tone={color.warnInk} sub="انتهت دون تسجيل حضور" />
          <Tile label="ملغاة" value={s.cancelled} tone={color.dangerInk} />
          <Tile label="نسبة الحضور" value={pct(s.attendance_rate)} sub="من الحضور المسجَّل فقط" />
          <Tile label="ساعات تدريس (تقديرية)" value={hours(s.teaching_minutes_estimated)} sub="حسب موعد الجلسات المنعقدة" />
        </div>
        <p style={{ margin: 0, fontSize: 12, color: color.muted }}>{d.notes.completed} {d.notes.teaching_minutes}</p>
        {d.trends && <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(260px,1fr))', gap: 8 }}>
          <Bars title="المستخدمون النشطون أسبوعيًا" points={d.trends.weeks.map((w) => ({ label: dm(w.week_start), value: w.active }))} />
          <Bars title="الجلسات المنعقدة أسبوعيًا" points={d.trends.weeks.map((w) => ({ label: dm(w.week_start), value: w.completed }))} />
        </div>}
        {d.trends && <Table caption="شهريًا" head={['الشهر', 'نشطون', 'جلسات مجدولة', 'منعقدة']} rows={d.trends.months.map((m) => [m.month, m.active, m.scheduled, m.completed])} />}
        {s.teachers.length > 0 && <Table caption="حسب المعلم" head={['المعلم', 'الجلسات', 'انعقدت', 'ساعات (تقديرية)', 'غياب الجميع', 'بلا تأكيد', 'ملغاة']}
          rows={s.teachers.map((t) => [t.name, t.sessions, t.completed, hours(t.minutes), t.missed, t.unconfirmed, t.cancelled])} />}
        {s.students.length > 0 && <Table caption="حسب الطالب (أكثر 50)" head={['الطالب', 'الجلسات', 'حضر', 'غاب']}
          rows={s.students.map((t) => [t.name, t.sessions, t.attended, t.absent])} />}
        {!s.scheduled && !s.cancelled && <p style={{ margin: 0, color: color.muted }}>لا توجد جلسات في هذه الفترة.</p>}
      </>}
    </section>
  );
}

/* ---------------- المستخدمون ---------------- */
function Users() {
  const [f, setF] = useState({ q: '', role: '', status: '', ...periodOf('week') });
  const [page, setPage] = useState(1); const [d, setD] = useState<import('@/api/client').Page<A.ActivityRow> | null>(null);
  const [err, setErr] = useState<string | null>(null); const [open, setOpen] = useState<number | null>(null); const [busy, setBusy] = useState(false);
  const params = { q: f.q.trim(), role: f.role, status: f.status, from: f.from, to: f.to };
  const load = useCallback(() => { setErr(null); A.activityUsers({ ...params, page }).then(setD).catch((e) => setErr(errMsg(e))); }, [JSON.stringify(params), page]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { const t = setTimeout(load, 250); return () => clearTimeout(t); }, [load]);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => { setF((x) => ({ ...x, [k]: e.target.value })); setPage(1); };
  const csv = async () => {
    setBusy(true);
    try { const { blob, name } = await A.activityUsersCsv(params); const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); }
    catch (e) { toast(errMsg(e)); } finally { setBusy(false); }
  };
  return (
    <section aria-label="نشاط كل مستخدم" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'flex-end' }}>
        <input type="search" aria-label="ابحث بالاسم أو البريد" placeholder="ابحث بالاسم أو البريد" value={f.q} onChange={set('q')} style={{ ...inputStyle(null), flex: '1 1 200px' }} />
        <select aria-label="الدور" value={f.role} onChange={set('role')} style={{ ...inputStyle(null), width: 'auto' }}>
          <option value="">كل الأدوار</option><option value="student">الطلاب</option><option value="teacher">المعلمون</option><option value="parent">أولياء الأمور</option>
        </select>
        <select aria-label="الحالة" value={f.status} onChange={set('status')} style={{ ...inputStyle(null), width: 'auto' }}>
          <option value="">نشط وغير نشط</option><option value="active">نشط (30 يومًا)</option><option value="inactive">غير نشط</option>
        </select>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 13 }}>من<input type="date" dir="ltr" value={f.from} onChange={set('from')} style={{ ...inputStyle(null, true), width: 'auto' }} /></label>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 13 }}>إلى<input type="date" dir="ltr" value={f.to} onChange={set('to')} style={{ ...inputStyle(null, true), width: 'auto' }} /></label>
        {can('exports.create') && <button disabled={busy} onClick={() => void csv()} style={smallBtn()}><Icon name="download" size={16} /> تصدير CSV</button>}
      </div>
      {err && <Failed msg={err} retry={load} />}
      {!d && !err && <Loading />}
      {d && d.results.length === 0 && <p style={{ margin: 0, padding: 20, textAlign: 'center', color: color.muted }}>لا يوجد مستخدمون بهذه الشروط.</p>}
      {d && d.results.length > 0 && (
        <ul data-testid="activity-users" style={{ margin: 0, padding: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', gap: 6 }}>
          {d.results.map((r) => (
            <li key={r.id} style={{ ...card, padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 4 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <button onClick={() => setOpen(r.id)} style={{ border: 'none', background: 'transparent', padding: 0, font: 'inherit', fontWeight: 800, color: color.primary, textDecoration: 'underline', cursor: 'pointer', minHeight: 32 }}>{r.name}</button>
                <span style={{ fontSize: 12, color: color.muted }}>{ROLE[r.role]}</span>
                <span style={{ marginInlineStart: 'auto', fontSize: 13, color: color.body }}>آخر نشاط: {when(r.last_active)}</span>
              </div>
              <div style={{ fontSize: 13, color: color.muted, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                <span>آخر دخول: {when(r.last_login)}</span><span>أيام النشاط: <b style={{ fontFamily: font.latin }}>{r.active_days}</b></span>
                <span>الجلسات: <b style={{ fontFamily: font.latin }}>{r.sessions}</b></span><span>انعقدت: <b style={{ fontFamily: font.latin }}>{r.completed}</b></span>
                <span>غياب: <b style={{ fontFamily: font.latin }}>{r.missed}</b></span><span>بلا تأكيد: <b style={{ fontFamily: font.latin }}>{r.unconfirmed}</b></span>
              </div>
            </li>
          ))}
        </ul>
      )}
      {d && (d.previous || d.next) && <div style={{ display: 'flex', gap: 8, justifyContent: 'center' }}>
        <button disabled={!d.previous} onClick={() => setPage((p) => p - 1)} style={smallBtn()}>السابق</button>
        <span style={{ alignSelf: 'center', fontFamily: font.latin }}>{page}</span>
        <button disabled={!d.next} onClick={() => setPage((p) => p + 1)} style={smallBtn()}>التالي</button>
      </div>}
      {open !== null && <Modal title="نشاط المستخدم" onClose={() => setOpen(null)} wide><PersonActivity id={open} /></Modal>}
    </section>
  );
}

/** One person's activity (also shown in the user's panel under «الطلاب» / «المعلمون» / «أولياء الأمور»). */
export function PersonActivity({ id }: { id: number }) {
  const [d, setD] = useState<A.PersonActivity | null>(null); const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => { setErr(null); A.personActivity(id).then(setD).catch((e) => setErr(errMsg(e))); }, [id]);
  useEffect(load, [load]);
  if (err) return <Failed msg={err} retry={load} />;
  if (!d) return <Loading />;
  const per = (x: A.PersonActivity['week']) => `${x.sessions} جلسة · انعقدت ${x.completed} · غياب ${x.missed} · بلا تأكيد ${x.unconfirmed}${x.upcoming ? ` · قادمة ${x.upcoming}` : ''}`;
  return (
    <section data-testid="person-activity" aria-label={`نشاط ${d.user.name}`} style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={grid}>
        <Tile label="آخر دخول" value={<span style={{ fontSize: 14 }}>{when(d.last_login)}</span>} />
        <Tile label="آخر نشاط" value={<span style={{ fontSize: 14 }}>{when(d.last_active)}</span>} />
        <Tile label="أيام النشاط (30 يومًا)" value={d.active_days_30} />
      </div>
      <p style={{ margin: 0, fontSize: 14 }}><b>هذا الأسبوع:</b> {per(d.week)}</p>
      <p style={{ margin: 0, fontSize: 14 }}><b>هذا الشهر:</b> {per(d.month)}</p>
      {d.attendance_history.length > 0 && <Table caption="سجل الحضور" head={['الموعد', 'المعلم', 'الحضور']} rows={d.attendance_history.map((h) => [dateTime24(h.starts_at), h.teacher, ATT[h.attendance] ?? h.attendance])} />}
      <div style={{ ...card, padding: '10px 12px' }}>
        <h3 style={{ margin: '0 0 4px', fontSize: 15 }}>آخر النشاط</h3>
        {d.recent.length ? <ul style={{ margin: 0, padding: 0, listStyle: 'none' }}>{d.recent.map((r, i) => <li key={i} style={{ display: 'flex', gap: 10, minHeight: 32, alignItems: 'center', borderTop: `1px solid ${color.divider}`, flexWrap: 'wrap' }}>
          <span style={{ fontSize: 13, color: color.muted, minWidth: 170 }}>{dateTime24(r.at)}</span><span>{r.label}</span></li>)}</ul>
          : <p style={{ margin: 0, color: color.muted }}>لا يوجد نشاط مسجَّل بعد.</p>}
      </div>
      <p style={{ margin: 0, fontSize: 12, color: color.muted }}>الأوقات بتوقيت هذا الجهاز ({deviceZone()}).</p>
    </section>
  );
}

/* ---------------- تنبيهات المالك ---------------- */
function Alerts() {
  const [d, setD] = useState<A.AlertPrefs | null>(null); const [err, setErr] = useState<string | null>(null);
  const [draft, setDraft] = useState<Record<string, A.AlertMode>>({}); const [busy, setBusy] = useState(false);
  // A choice already made is kept when the preferences load again.
  const load = useCallback(() => { setErr(null); A.alertPrefs().then((x) => { setD(x); setDraft((p) => ({ ...Object.fromEntries(x.events.map((e) => [e.event, e.mode])), ...p })); }).catch((e) => setErr(errMsg(e))); }, []);
  useEffect(load, [load]);
  if (err) return <Failed msg={err} retry={load} />;
  if (!d) return <Loading />;
  const changed = d.events.filter((e) => draft[e.event] !== e.mode);
  const save = async () => {
    setBusy(true);
    try { const x = await A.saveAlertPrefs(Object.fromEntries(changed.map((e) => [e.event, draft[e.event]]))); setD(x); toast('حُفظت تفضيلات التنبيهات'); }
    catch (e) { toast(errMsg(e)); } finally { setBusy(false); }
  };
  const sc = d.schedule;
  return (
    <section aria-label="تنبيهات المالك" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <p style={{ margin: 0, fontSize: 14, color: color.body }}>تصلك التنبيهات في صندوق الإشعارات وعلى الأجهزة المفعَّل عليها الإشعار، وكل تنبيه يفتح الصفحة المعنية. الأحداث الكثيرة متوقفة افتراضيًا.</p>
      <div style={{ ...card, padding: 0 }}>
        {d.events.map((e) => (
          <div key={e.event} style={{ display: 'flex', gap: 10, alignItems: 'center', padding: '8px 12px', borderTop: `1px solid ${color.divider}`, flexWrap: 'wrap' }}>
            <label htmlFor={`al-${e.event}`} style={{ ...labelStyle, flex: '1 1 200px', margin: 0 }}>{e.label}</label>
            <select id={`al-${e.event}`} value={draft[e.event]} onChange={(x) => setDraft((p) => ({ ...p, [e.event]: x.target.value as A.AlertMode }))} style={{ ...inputStyle(null), width: 'auto', minWidth: 150 }}>
              {d.modes.filter((m) => e.event !== 'weekly_report' || m.value === 'immediate' || m.value === 'off').map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            </select>
          </div>
        ))}
      </div>
      <button disabled={busy || !changed.length} onClick={() => void save()} style={{ ...smallBtn('primary'), minHeight: 48, alignSelf: 'flex-start' }}>{busy ? 'جارٍ الحفظ…' : 'حفظ'}</button>
      <p style={{ margin: 0, fontSize: 13, color: color.muted }}>
        الملخص اليومي بعد الساعة {String(sc.digest_hour).padStart(2, '0')}:00، والتقرير الأسبوعي يوم {WEEKDAYS[sc.weekday]} الساعة {String(sc.hour).padStart(2, '0')}:00 بتوقيت القاهرة (يتبع التوقيت الصيفي). يُحتفظ بسجل النشاط {sc.retention_days} يومًا. تُعدَّل المواعيد ومدة الاحتفاظ من «الإعدادات».
      </p>
    </section>
  );
}

/* ---------------- التقارير الأسبوعية ---------------- */
function Reports() {
  const [d, setD] = useState<Awaited<ReturnType<typeof A.weeklyReports>> | null>(null); const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(() => new URLSearchParams(window.location.hash.split('?')[1] ?? '').get('report'));
  const load = useCallback(() => { setErr(null); A.weeklyReports().then(setD).catch((e) => setErr(errMsg(e))); }, []);
  useEffect(load, [load]);
  if (err) return <Failed msg={err} retry={load} />;
  if (!d) return <Loading />;
  return (
    <section aria-label="التقارير الأسبوعية" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <p style={{ margin: 0, fontSize: 13, color: color.muted }}>التقرير القادم: {dateTime24(d.next_at)}</p>
      {d.results.length === 0 && <p style={{ margin: 0, padding: 20, textAlign: 'center', color: color.muted }}>لم يُرسل أي تقرير أسبوعي بعد.</p>}
      {d.results.map((r) => (
        <button key={r.week_start} onClick={() => setOpen(r.week_start)} style={{ ...card, padding: '10px 12px', textAlign: 'right', cursor: 'pointer', border: `1px solid ${color.divider}`, display: 'flex', flexDirection: 'column', gap: 2 }}>
          <b>أسبوع {r.week_start}</b>
          <span style={{ fontSize: 13, color: color.muted }}>{r.totals.active} نشط · {r.totals.new_users} تسجيل جديد · {r.totals.completed} جلسة منعقدة من {r.totals.scheduled} · الحضور {pct(r.totals.attendance_rate)}</span>
        </button>
      ))}
      {open && <Modal title={`تقرير أسبوع ${open}`} onClose={() => setOpen(null)} wide><ReportView week={open} /></Modal>}
    </section>
  );
}

function ReportView({ week }: { week: string }) {
  const [d, setD] = useState<A.WeeklyReportFull | null>(null); const [err, setErr] = useState<string | null>(null);
  useEffect(() => { A.weeklyReport(week).then(setD).catch((e) => setErr(errMsg(e))); }, [week]);
  if (err) return <p role="alert" style={{ margin: 0, color: color.dangerInk }}>{err}</p>;
  if (!d) return <Loading />;
  const t = d.totals; const p = d.previous;
  const delta = (k: keyof A.ReportTotals) => { const c = d.change[k]; return c == null ? '' : c > 0 ? `+${c} عن الأسبوع السابق` : c < 0 ? `${c} عن الأسبوع السابق` : 'كالأسبوع السابق'; };
  return (
    <section data-testid="weekly-report" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <p style={{ margin: 0, color: color.muted, fontSize: 13 }}>من {d.from} إلى {d.to} (القاهرة) · أُنشئ {dateTime24(d.generated_at)}</p>
      <div style={grid}>
        <Tile label="مستخدمون نشطون" value={t.active} sub={delta('active')} />
        <Tile label="معلمون نشطون" value={t.active_teachers} sub={delta('active_teachers')} />
        <Tile label="طلاب نشطون" value={t.active_students} sub={delta('active_students')} />
        <Tile label="تسجيلات جديدة" value={t.new_users} sub={delta('new_users')} />
        <Tile label="جلسات مجدولة" value={t.scheduled} sub={delta('scheduled')} />
        <Tile label="انعقدت (مؤكدة)" value={t.completed} tone={color.primary} sub={delta('completed')} />
        <Tile label="ملغاة" value={t.cancelled} sub={delta('cancelled')} />
        <Tile label="غياب الجميع" value={t.missed} sub={delta('missed')} />
        <Tile label="ساعات (تقديرية)" value={hours(t.teaching_minutes_estimated)} sub={`السابق ${hours(p.teaching_minutes_estimated)}`} />
        <Tile label="نسبة الحضور" value={pct(t.attendance_rate)} sub={`السابق ${pct(p.attendance_rate)}`} />
      </div>
      {d.teachers.length > 0 && <Table caption="حسب المعلم" head={['المعلم', 'الجلسات', 'انعقدت', 'ساعات', 'غياب', 'بلا تأكيد', 'ملغاة']}
        rows={d.teachers.map((x) => [x.name, x.sessions, x.completed, hours(x.minutes), x.missed, x.unconfirmed, x.cancelled])} />}
      <p style={{ margin: 0, fontSize: 12, color: color.muted }}>{d.notes.completed} {d.notes.teaching_minutes}</p>
    </section>
  );
}
