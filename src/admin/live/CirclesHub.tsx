/** «الحلقات» (owner request 3 Dec 2026): one place for circles, lectures, the weekly schedule, bookings, excuse
 *  requests and the change log — replacing «الحلقات», «المحاضرات» and «الجلسات والحجوزات». Nothing moved on the
 *  server: every tab is the same screen and API as before, each shown only with its own permission. The old
 *  addresses (#/admin/lectures, #/admin/bookings) open the matching tab. The tab is kept in `#/admin/circles?tab=`. */
import { lazy, Suspense, useEffect, useState, type ReactNode } from 'react';
import { color, font } from '@/theme/tokens';
import { Icon } from '@/components/Icon';
import { dateTime24, time24 } from '@/lib/time';
import { card } from '../AdminTables';
import { can } from '../adminStore';
import * as A from './api';
import { chip, errMsg, smallBtn } from './ui';
import { BookingsList, CirclesLive, SeriesAdmin } from './Scheduling';
import { WeekSessions } from './WeekSessions';

const CoursesLive = lazy(() => import('./Content').then((m) => ({ default: m.CoursesLive })));
const ExcusesLive = lazy(() => import('./People').then((m) => ({ default: m.ExcusesLive })));

export type HubTab = 'overview' | 'circles' | 'schedule' | 'bookings' | 'log';
const TABS: [HubTab, string, string[]][] = [
  ['overview', 'نظرة عامة', ['sessions.view']],
  ['circles', 'الحلقات', ['circles.view', 'courses.view', 'sessions.view']],
  ['schedule', 'الجدول', ['sessions.view']],
  ['bookings', 'الحجوزات', ['bookings.view', 'excuses.review']],
  ['log', 'السجل', ['sessions.view']],
];
const visible = () => TABS.filter(([, , need]) => need.some(can));
function readTab(): { tab: HubTab | null; sub: string } {
  const q = new URLSearchParams(window.location.hash.split('?')[1] ?? '');
  const t = q.get('tab') as HubTab | null;
  return { tab: t && TABS.some(([k]) => k === t) ? t : null, sub: q.get('sub') ?? '' };
}
/** Go to a tab (and optional sub-view); the tab's own filters start fresh. */
export function goTab(tab: HubTab, sub = '') {
  const url = `#/admin/circles?tab=${tab}${sub ? `&sub=${sub}` : ''}`;
  if (url !== window.location.hash) window.history.pushState(null, '', url);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

function SubTabs({ items, cur }: { items: [string, string][]; cur: string }) {
  if (items.length < 2) return null;
  return (
    <div role="tablist" aria-label="العرض" style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
      {items.map(([k, l]) => <button key={k} role="tab" aria-selected={cur === k} onClick={() => goTab(readTab().tab ?? 'circles', k)} style={chip(cur === k)}>{l}</button>)}
    </div>
  );
}
const Loading = () => <p role="status" style={{ margin: 0, color: color.muted }}>جارٍ التحميل…</p>;

export default function CirclesHub() {
  const [{ tab, sub }, setT] = useState(readTab);
  useEffect(() => {
    const on = () => setT(readTab());
    window.addEventListener('popstate', on); window.addEventListener('hashchange', on);
    return () => { window.removeEventListener('popstate', on); window.removeEventListener('hashchange', on); };
  }, []);
  const tabs = visible();
  const cur: HubTab = tab && tabs.some(([k]) => k === tab) ? tab : (tabs[0]?.[0] ?? 'circles');
  let body: ReactNode = null;
  if (cur === 'overview') body = <Overview />;
  if (cur === 'circles') {
    const items = ([['groups', 'الحلقات الجماعية', 'circles.view'], ['weekly', 'الجلسات الأسبوعية', 'sessions.view'], ['lectures', 'المحاضرات', 'courses.view']] as const)
      .filter(([, , p]) => can(p)).map(([k, l]) => [k, l] as [string, string]);
    const s = items.some(([k]) => k === sub) ? sub : items[0]?.[0];
    body = <><SubTabs items={items} cur={s ?? ''} />
      {s === 'groups' && <CirclesLive />}
      {s === 'weekly' && <SeriesAdmin />}
      {s === 'lectures' && <Suspense fallback={<Loading />}><CoursesLive section="circles" /></Suspense>}</>;
  }
  if (cur === 'schedule') body = <WeekSessions />;
  if (cur === 'bookings') {
    const items = ([['all', 'كل الحجوزات', 'bookings.view'], ['excuses', 'طلبات الاعتذار والإلغاء', 'excuses.review']] as const)
      .filter(([, , p]) => can(p)).map(([k, l]) => [k, l] as [string, string]);
    const s = items.some(([k]) => k === sub) ? sub : items[0]?.[0];
    body = <><SubTabs items={items} cur={s ?? ''} />
      {s === 'all' && <BookingsList section="circles" />}
      {s === 'excuses' && <Suspense fallback={<Loading />}><ExcusesLive /></Suspense>}</>;
  }
  if (cur === 'log') body = <CirclesLog />;
  return (
    <div data-testid="circles-hub" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div role="tablist" aria-label="أقسام الحلقات" style={{ display: 'flex', gap: 4, overflowX: 'auto', borderBottom: `1px solid ${color.divider}`, paddingBottom: 2 }}>
        {tabs.map(([k, l]) => (
          <button key={k} role="tab" aria-selected={cur === k} onClick={() => goTab(k)}
            style={{ minHeight: 44, padding: '0 10px', border: 'none', borderBottom: `3px solid ${cur === k ? color.gold : 'transparent'}`, background: 'transparent',
              color: cur === k ? color.primary : color.body, fontWeight: cur === k ? 800 : 600, fontSize: 15, cursor: 'pointer', whiteSpace: 'nowrap' }}>{l}</button>
        ))}
      </div>
      {body}
    </div>
  );
}

/* ---------------- نظرة عامة ---------------- */
function Overview() {
  const [d, setD] = useState<A.WeekReport | null>(null); const [err, setErr] = useState<string | null>(null);
  useEffect(() => { A.weekSessions({}).then(setD).catch((e) => setErr(errMsg(e))); }, []);
  if (err) return <p role="alert" style={{ margin: 0, color: color.dangerInk }}>{err} <button onClick={() => { setErr(null); A.weekSessions({}).then(setD).catch((e) => setErr(errMsg(e))); }} style={smallBtn()}>إعادة المحاولة</button></p>;
  if (!d) return <Loading />;
  const s = d.summary; const now = Date.now();
  const today = d.results.filter((x) => new Date(x.starts_at).toDateString() === new Date().toDateString());
  const live = d.results.filter((x) => x.result === 'in_progress');
  const next = d.results.filter((x) => x.result === 'upcoming' && new Date(x.starts_at).getTime() > now).slice(0, 5);
  const tiles: [string, number | string, string, HubTab][] = [
    ['جلسات هذا الأسبوع', s.sessions - s.cancelled, color.ink, 'schedule'], ['انعقدت (حضور مسجَّل)', s.held, color.primary, 'schedule'],
    ['بلا تسجيل حضور', s.unmarked, color.warnInk, 'schedule'], ['ملغاة', s.cancelled, color.dangerInk, 'schedule'],
    ['قادمة', s.upcoming, color.body, 'schedule'], ['ساعات منعقدة (تقديرية)', Math.round((s.held_minutes / 60) * 10) / 10, color.ink, 'schedule'],
  ];
  const row = (x: A.WeekSession) => (
    <li key={x.id} style={{ display: 'flex', gap: 10, alignItems: 'center', minHeight: 44, borderTop: `1px solid ${color.divider}`, flexWrap: 'wrap' }}>
      <span dir="ltr" style={{ fontFamily: font.latin, fontWeight: 800, minWidth: 52 }}>{time24(x.starts_at)}</span>
      <span style={{ flex: '1 1 180px' }}>{x.teacher.name}{x.title ? ` · ${x.title}` : ''} <span style={{ color: color.muted, fontSize: 13 }}>· {x.kind_label} · {x.students.length} {x.students.length === 1 ? 'طالب' : 'طلاب'}</span></span>
      <span style={{ fontSize: 13, fontWeight: 700, color: x.result === 'held' ? color.primary : x.result === 'unmarked' ? color.warnInk : color.body }}>{x.result_label}</span>
    </li>
  );
  return (
    <section aria-label="نظرة عامة على الحلقات" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill,minmax(150px,1fr))', gap: 8 }}>
        {tiles.map(([l, v, c, t]) => (
          <button key={l} onClick={() => goTab(t)} style={{ ...card, padding: '10px 12px', textAlign: 'right', cursor: 'pointer', border: `1px solid ${color.divider}` }}>
            <div style={{ fontFamily: font.latin, fontSize: 24, fontWeight: 800, color: c }}>{v}</div>
            <div style={{ fontSize: 13, color: color.muted }}>{l}</div>
          </button>
        ))}
      </div>
      {live.length > 0 && <div style={{ ...card, padding: '10px 14px' }}><h3 style={{ margin: '0 0 4px', fontSize: 16 }}>جارية الآن</h3><ul style={{ margin: 0, padding: 0, listStyle: 'none' }}>{live.map(row)}</ul></div>}
      <div style={{ ...card, padding: '10px 14px' }}>
        <h3 style={{ margin: '0 0 4px', fontSize: 16 }}>جلسات اليوم ({today.length})</h3>
        {today.length ? <ul style={{ margin: 0, padding: 0, listStyle: 'none' }}>{today.map(row)}</ul> : <p style={{ margin: 0, color: color.muted }}>لا توجد جلسات اليوم.</p>}
      </div>
      <div style={{ ...card, padding: '10px 14px' }}>
        <h3 style={{ margin: '0 0 4px', fontSize: 16 }}>القادمة</h3>
        {next.length ? <ul style={{ margin: 0, padding: 0, listStyle: 'none' }}>{next.map((x) => <li key={x.id} style={{ minHeight: 40, display: 'flex', alignItems: 'center', gap: 8, borderTop: `1px solid ${color.divider}`, flexWrap: 'wrap' }}>
          <span>{dateTime24(x.starts_at)}</span><span style={{ color: color.muted }}>· {x.teacher.name}</span></li>)}</ul>
          : <p style={{ margin: 0, color: color.muted }}>لا توجد جلسات قادمة هذا الأسبوع.</p>}
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <button onClick={() => goTab('schedule')} style={smallBtn('primary')}><Icon name="cal" size={16} /> جدول الأسبوع</button>
        {can('bookings.view') && <button onClick={() => goTab('bookings')} style={smallBtn()}>الحجوزات</button>}
        {can('excuses.review') && <button onClick={() => goTab('bookings', 'excuses')} style={smallBtn()}>طلبات الاعتذار</button>}
      </div>
      <p style={{ margin: 0, fontSize: 12, color: color.muted }}>«انعقدت» تعني تسجيل حضور طالب واحد على الأقل؛ انتهاء الوقت وحده لا يكفي. الساعات تقديرية حسب موعد الجلسة.</p>
    </section>
  );
}

/* ---------------- السجل ---------------- */
const LOG_FILTERS: [string, string][] = [['', 'الكل'], ['session.', 'الجلسات'], ['booking.', 'الحجوزات والحضور'], ['excuse.', 'الاعتذارات'], ['series.', 'الجلسات الأسبوعية'], ['circle.', 'الحلقات']];
function CirclesLog() {
  const [page, setPage] = useState(1); const [action, setAction] = useState('');
  const [d, setD] = useState<import('@/api/client').Page<A.LogRow> | null>(null); const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setD(null); setErr(null); A.circlesLog({ page, action }).then(setD).catch((e) => setErr(errMsg(e))); }, [page, action]);
  return (
    <section aria-label="سجل الحلقات" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div role="group" aria-label="نوع التغيير" style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {LOG_FILTERS.map(([k, l]) => <button key={k} aria-pressed={action === k} onClick={() => { setAction(k); setPage(1); }} style={chip(action === k)}>{l}</button>)}
      </div>
      {err && <p role="alert" style={{ margin: 0, color: color.dangerInk }}>{err}</p>}
      {!d && !err && <Loading />}
      {d && d.results.length === 0 && <p style={{ margin: 0, padding: 20, textAlign: 'center', color: color.muted }}>لا توجد تغييرات مسجّلة.</p>}
      {d && d.results.length > 0 && (
        <ul data-testid="circles-log" style={{ margin: 0, padding: 0, listStyle: 'none', ...card }}>
          {d.results.map((r) => (
            <li key={r.id} style={{ display: 'flex', gap: 10, padding: '8px 12px', borderTop: `1px solid ${color.divider}`, flexWrap: 'wrap', alignItems: 'center' }}>
              <span style={{ fontSize: 13, color: color.muted, minWidth: 170 }}>{dateTime24(r.at)}</span>
              <span style={{ fontWeight: 700, flex: '1 1 160px' }}>{r.label}</span>
              <span style={{ fontSize: 14 }}>{r.actor ?? 'النظام'}</span>
              {typeof r.data.reason === 'string' && r.data.reason ? <span style={{ fontSize: 13, color: color.muted, flexBasis: '100%' }}>السبب: {r.data.reason}</span> : null}
            </li>
          ))}
        </ul>
      )}
      {d && (d.previous || d.next) && (
        <div style={{ display: 'flex', gap: 8, justifyContent: 'center' }}>
          <button disabled={!d.previous} onClick={() => setPage((p) => p - 1)} style={smallBtn()}>السابق</button>
          <span style={{ alignSelf: 'center', fontFamily: font.latin }}>{page}</span>
          <button disabled={!d.next} onClick={() => setPage((p) => p + 1)} style={smallBtn()}>التالي</button>
        </div>
      )}
    </section>
  );
}
