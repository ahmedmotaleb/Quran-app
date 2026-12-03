/** Live Circles and Bookings sections (pack prompt 06). Every action is a server call; lists re-read after writes. */
import { nameOf } from '@/lib/names';
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { color, font } from '@/theme/tokens';
import { FieldError, inputStyle, labelStyle, primaryBtn } from '@/components/ui';
import { Icon } from '@/components/Icon';
import type { ApiError } from '@/api/client';
import { can, toast } from '../adminStore';
import * as A from './api';
import * as E from '@/api/endpoints';
import { WeekSessions } from './WeekSessions';
import { chip, dateTime, errMsg, Modal, ReasonDialog, smallBtn } from './ui';
import {
  BulkBar, type BulkDef, circleOptions, type Col, DataView, type FilterField, FilterControls, filterOf, items, listParams, Pager,
  SelectionSummary, studentOptions, teacherOptions, useListUrl, useSelection, useServerList, useUrlSearch, InlineSelectHeader, Checkbox,
  ExportButton, SavedViews, thisWeek,
} from './list';

const CIRCLE_ST: Record<A.CircleState, { l: string; bg: string; fg: string }> = {
  draft: { l: 'مسودة', bg: '#ECE7DB', fg: '#45534E' }, published: { l: 'منشورة', bg: '#D8E5D7', fg: '#124C46' }, off: { l: 'موقوفة', bg: '#F5E1DC', fg: '#8E2F20' },
};
const BOOK_ST: Record<string, { l: string; bg: string; fg: string }> = {
  confirmed: { l: 'مؤكدة', bg: '#D8E5D7', fg: '#124C46' }, cancelled: { l: 'ملغاة', bg: '#F5E1DC', fg: '#8E2F20' },
};
const ATT: Record<string, string> = { present: 'حضر', late: 'متأخر', absent: 'غاب', excused: 'غاب بعذر' };
const DAYS = ['الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد']; // Python weekday order (0 = Monday)
const pill = (t: { l: string; bg: string; fg: string }) => <span style={{ display: 'inline-block', padding: '4px 10px', borderRadius: 999, fontSize: 12, fontWeight: 700, background: t.bg, color: t.fg, whiteSpace: 'nowrap' }}>{t.l}</span>;

/* =============================== Circles =============================== */
const CIRCLE_FIELDS: FilterField[] = [
  { key: 'state', label: 'الحالة', type: 'select', options: [['draft', 'مسودة'], ['published', 'منشورة'], ['off', 'موقوفة']] },
  { key: 'teacher', label: 'المعلم', type: 'remote', load: teacherOptions },
  { key: 'has_upcoming', label: 'الجلسات', type: 'bool', yes: 'لها جلسات قادمة', no: 'دون جلسات قادمة' },
  { key: 'created', label: 'تاريخ الإنشاء', type: 'dates', from: 'created_from', to: 'created_to' },
];
const CIRCLE_ACTIONS: BulkDef[] = [
  { key: 'publish', label: 'نشر', tone: 'primary', body: (n) => `ستظهر ${items(n)} للطلاب ويمكن حجز جلساتها. تُترك الحلقات التي معلمها غير معتمد.`, ok: (n) => `نشر ${items(n)}` },
  { key: 'disable', label: 'تعطيل', reason: true, body: (n) => `ستختفي ${items(n)} عن الطلاب ولن تُقبل حجوزات جديدة. الحجوزات الحالية تبقى.`, ok: (n) => `تعطيل ${items(n)}` },
  { key: 'delete', label: 'حذف المحدد', tone: 'danger', destructive: true,
    body: (n) => `أنت على وشك حذف ${items(n)}. لا يمكن التراجع عن هذا الإجراء. تُحذف المسودات التي لم تُجدول لها جلسات فقط؛ أما الحلقات ذات السجل فتبقى كما هي.`, ok: (n) => `حذف ${items(n)}` },
];

export function CirclesLive() {
  const { q, update } = useListUrl('circles');
  const [text, setText] = useUrlSearch(q, update);
  const sort = q.sort ?? '-updated'; const page = Number(q.page ?? 1) || 1;
  const params = { ...listParams(q), sort, page: String(page) };
  const L = useServerList((p) => A.listCircles(p), params);
  const filter = filterOf(params); const sel = useSelection(JSON.stringify(filter));
  const [open, setOpen] = useState<number | null>(null); const [adding, setAdding] = useState(false);
  const cur = q.state ?? 'all';
  const cols: Col<A.Circle>[] = [
    { key: 'name', label: 'الحلقة', sort: 'name', primary: true, cell: (c) => <button onClick={() => setOpen(c.id)} style={{ border: 'none', background: 'transparent', padding: 0, font: 'inherit', fontWeight: 700, color: color.primary, cursor: 'pointer', textDecoration: 'underline', minHeight: 32 }}>{c.name}</button> },
    { key: 't', label: 'المعلم', cell: (c) => c.teacher.name },
    { key: 'l', label: 'المستوى', cell: (c) => c.level || '—' },
    { key: 'cap', label: 'السعة', sort: 'capacity', latin: true, cell: (c) => c.capacity },
    { key: 'mem', label: 'الأعضاء', latin: true, cell: (c) => c.members ?? 0 },
    { key: 'up', label: 'الجلسات القادمة', latin: true, cell: (c) => c.upcoming_sessions },
    { key: 'bk', label: 'المقاعد المحجوزة', latin: true, cell: (c) => c.upcoming_booked_seats },
    { key: 'st', label: 'الحالة', sort: 'state', cell: (c) => pill(CIRCLE_ST[c.state]) },
  ];
  return (
    <>
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
        <input type="search" aria-label="ابحث باسم الحلقة أو المعلم" placeholder="ابحث باسم الحلقة أو المعلم" value={text} onChange={(e) => setText(e.target.value)}
          style={{ flex: '1 1 240px', minHeight: 48, padding: '0 14px', borderRadius: 12, border: `1.5px solid ${color.borderInput}`, background: color.card, fontSize: 15 }} />
        <FilterControls fields={CIRCLE_FIELDS} q={q} update={update} />
        <ExportButton resource="circles" sel={sel} total={L.data?.count ?? 0} filter={filter} sort={sort} />
        {can('circles.manage') && <button onClick={() => setAdding(true)} style={primaryBtn(48, 15, { padding: '0 16px', borderRadius: 12, gap: 6, marginInlineStart: 'auto' })}><Icon name="plus" size={18} /> حلقة جديدة</button>}
      </div>
      <div role="group" aria-label="تصفية حسب الحالة" style={{ display: 'flex', gap: 8, overflowX: 'auto' }}>
        {[['all', 'الكل'], ['draft', 'مسودة'], ['published', 'منشورة'], ['off', 'موقوفة']].map(([k, l]) => <button key={k} aria-pressed={cur === k} onClick={() => update({ state: k === 'all' ? '' : k })} style={chip(cur === k)}>{l}</button>)}
      </div>
      <SavedViews section="circles" q={q} update={update} presets={[['المنشورة', { state: 'published' }], ['المسودات', { state: 'draft' }]]} />
      <SelectionSummary sel={sel} pageIds={L.data?.results.map((r) => r.id) ?? []} total={L.data?.count ?? 0} />
      <DataView rows={L.data?.results} cols={cols} sel={sel} total={L.data?.count ?? 0} rowLabel={(c) => c.name} sort={sort} setSort={(x) => update({ sort: x })}
        loading={L.loading} err={L.err} retry={() => void L.reload()} />
      <Pager page={page} total={L.data?.count ?? 0} setPage={(p) => update({ page: String(p) })} />
      <BulkBar resource="circles" sel={sel} total={L.data?.count ?? 0} actions={CIRCLE_ACTIONS} filter={filter} onDone={() => void L.reload()} exportable />
      {adding && <CircleForm onClose={() => setAdding(false)} onSaved={(c) => { setAdding(false); void L.reload(); setOpen(c.id); }} />}
      {open !== null && <CirclePanel id={open} onClose={() => setOpen(null)} onChanged={() => void L.reload()} />}
    </>
  );
}

function CircleForm({ circle, onClose, onSaved }: { circle?: A.Circle; onClose: () => void; onSaved: (c: A.Circle) => void }) {
  const [f, setF] = useState({ name: circle?.name ?? '', teacher: circle?.teacher.id ?? 0, capacity: String(circle?.capacity ?? 8), level: circle?.level ?? '', note: circle?.schedule_note ?? '' });
  const [teachers, setTeachers] = useState<A.Person[]>([]); const [err, setErr] = useState<Record<string, string | null>>({}); const [busy, setBusy] = useState(false);
  useEffect(() => { if (!circle) A.listPeople({ role: 'teacher', status: 'active', page_size: 100 }).then((p) => setTeachers(p.results.filter((t) => t.approved))).catch(() => setTeachers([])); }, [circle]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const cap = Number(f.capacity); const x: Record<string, string> = {};
    if (f.name.trim().length < 2) x.name = 'اكتب اسم الحلقة.';
    if (!circle && !f.teacher) x.teacher = 'اختر المعلم.';
    if (!Number.isInteger(cap) || cap < 2 || cap > 40) x.capacity = 'السعة من 2 إلى 40.';
    if (Object.keys(x).length) return setErr(x);
    setBusy(true); setErr({});
    try {
      const d = { name: f.name.trim(), capacity: cap, level: f.level.trim(), schedule_note: f.note.trim() };
      onSaved(circle ? await A.updateCircle(circle.id, d) : await A.createCircle({ ...d, teacher: f.teacher }));
      toast('حُفظت الحلقة');
    } catch (y) { const a = y as ApiError; setErr({ name: a.field?.('name') ?? null, capacity: a.field?.('capacity') ?? null, teacher: a.field?.('teacher') ?? null, form: a.message }); }
    finally { setBusy(false); }
  };
  const field = (id: string, label: string, el: ReactNode, e?: string | null) => (<><label htmlFor={id} style={labelStyle}>{label}</label>{el}<FieldError msg={e} /></>);
  return (
    <Modal title={circle ? 'تعديل الحلقة' : 'حلقة جديدة'} onClose={onClose}>
      <form noValidate onSubmit={submit} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        {field('ci-n', 'اسم الحلقة', <input id="ci-n" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} style={inputStyle(err.name)} />, err.name)}
        {!circle && field('ci-t', 'المعلم (المعتمدون فقط)', (
          <select id="ci-t" value={f.teacher} onChange={(e) => setF({ ...f, teacher: Number(e.target.value) })} style={inputStyle(err.teacher)}>
            <option value={0}>— اختر —</option>{teachers.map((t) => <option key={t.id} value={t.id}>{nameOf(t)}</option>)}
          </select>), err.teacher)}
        {field('ci-c', 'السعة (عدد الطلاب)', <input id="ci-c" inputMode="numeric" dir="ltr" value={f.capacity} onChange={(e) => setF({ ...f, capacity: e.target.value.replace(/\D/g, '') })} style={inputStyle(err.capacity, true)} />, err.capacity)}
        {field('ci-l', 'المستوى', <input id="ci-l" value={f.level} placeholder="مبتدئ / متوسط / متقدم" onChange={(e) => setF({ ...f, level: e.target.value })} style={inputStyle(null)} />)}
        {field('ci-s', 'وصف الموعد (يظهر للإدارة)', <input id="ci-s" value={f.note} placeholder="مثال: الأحد والثلاثاء بعد العصر" onChange={(e) => setF({ ...f, note: e.target.value })} style={inputStyle(null)} />)}
        {err.form && !err.name && !err.capacity && !err.teacher && <FieldError msg={err.form} />}
        <button type="submit" disabled={busy} style={{ ...primaryBtn(48, 15), marginTop: 6 }}>{busy ? 'جارٍ الحفظ…' : 'حفظ'}</button>
      </form>
    </Modal>
  );
}

function CirclePanel({ id, onClose, onChanged }: { id: number; onClose: () => void; onChanged: () => void }) {
  const [c, setC] = useState<(A.Circle & { sessions: A.SessionRow[] }) | null>(null); const [err, setErr] = useState<string | null>(null);
  const [sub, setSub] = useState<'edit' | 'schedule' | { reason: 'off' } | { cancel: A.SessionRow } | null>(null); const [busy, setBusy] = useState(false);
  const reload = useCallback(async () => { try { setC(await A.getCircle(id)); setErr(null); } catch (e) { setErr(errMsg(e)); } }, [id]);
  useEffect(() => { void reload(); }, [reload]);
  const act = async (fn: () => Promise<unknown>, ok: string) => { setBusy(true); try { await fn(); toast(ok); await reload(); onChanged(); } catch (e) { toast(errMsg(e)); } finally { setBusy(false); } };
  const sel = useSelection(String(id));
  const cancellable = (c?.sessions ?? []).filter((s) => s.status === 'scheduled' && new Date(s.starts_at) > new Date()).map((s) => s.id);
  return (
    <Modal title={c?.name ?? 'الحلقة'} onClose={onClose} wide>
      {err && <p role="alert" style={{ margin: 0, color: color.danger }}>{err}</p>}
      {!c && !err && <p role="status" style={{ margin: 0, color: color.muted }}>جارٍ التحميل…</p>}
      {c && <>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
          {pill(CIRCLE_ST[c.state])}<span>{c.teacher.name}</span><span style={{ color: color.muted }}>· السعة {c.capacity}{c.level ? ` · ${c.level}` : ''}</span>
        </div>
        {c.schedule_note && <p style={{ margin: 0, color: color.muted, fontSize: 14 }}>{c.schedule_note}</p>}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {can('circles.manage') && <button onClick={() => setSub('edit')} style={smallBtn()}>تعديل</button>}
          {can('sessions.manage') && <button onClick={() => setSub('schedule')} style={smallBtn()}>جدولة جلسات</button>}
          {can('circles.manage') && c.state !== 'published' && <button disabled={busy} onClick={() => act(() => A.setCircleState(c.id, 'published'), 'نُشرت الحلقة')} style={smallBtn('primary')}>نشر</button>}
          {can('circles.manage') && c.state === 'published' && <button disabled={busy} onClick={() => setSub({ reason: 'off' })} style={smallBtn('danger')}>إيقاف</button>}
          {can('circles.manage') && c.state === 'off' && <button disabled={busy} onClick={() => act(() => A.setCircleState(c.id, 'draft'), 'أُعيدت إلى مسودة')} style={smallBtn()}>إعادة إلى مسودة</button>}
        </div>
        {c.state !== 'published' && <p style={{ margin: 0, fontSize: 13, color: color.muted }}>جلسات الحلقة لا تظهر للطلاب ولا تُحجز إلا بعد النشر.</p>}
        <Members circle={c} onChanged={() => { void reload(); onChanged(); }} />
        <section style={{ borderTop: `1px solid ${color.divider}`, paddingTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
          <h3 style={{ margin: 0, fontSize: 16 }}>الجلسات (بتوقيت القاهرة)</h3>
          {c.sessions.length === 0 && <p style={{ margin: 0, color: color.muted }}>لا توجد جلسات بعد. اختر «جدولة جلسات».</p>}
          {cancellable.length > 1 && <InlineSelectHeader sel={sel} ids={cancellable} what="الجلسات القادمة" />}
          {c.sessions.map((s) => (
            <div key={s.id} style={{ display: 'flex', gap: 10, alignItems: 'center', minHeight: 44, borderTop: `1px solid ${color.divider}` }}>
              {cancellable.length > 1 && (cancellable.includes(s.id) ? <Checkbox checked={sel.has(s.id)} onChange={() => sel.toggle(s.id)} label={`تحديد جلسة ${dateTime(s.starts_at)}`} /> : <span style={{ width: 22 }} />)}
              <span style={{ flex: 1 }}>{dateTime(s.starts_at)}</span>
              <span style={{ fontFamily: font.latin, color: color.muted }}>{s.booked}/{s.capacity}</span>
              {s.status === 'scheduled' && can('sessions.manage') ? <button disabled={busy || new Date(s.starts_at) <= new Date()} onClick={() => setSub({ cancel: s })} style={smallBtn('danger')}>إلغاء الجلسة</button>
                : pill(s.status === 'cancelled' ? BOOK_ST.cancelled : { l: 'مكتملة', bg: '#ECE7DB', fg: '#45534E' })}
            </div>
          ))}
        </section>
      </>}
      <BulkBar resource="sessions" sel={sel} total={cancellable.length} filter={{}} onDone={() => { void reload(); onChanged(); }} actions={[
        { key: 'cancel', label: 'إلغاء الجلسات', tone: 'danger', reason: true, title: 'إلغاء الجلسات',
          body: (n) => `ستُلغى ${items(n)} وكل حجوزاتها، ويُبلَّغ الطلاب. يبقى السجل محفوظًا.`, ok: (n) => `إلغاء ${items(n)}` }]} />
      {sub === 'edit' && c && <CircleForm circle={c} onClose={() => setSub(null)} onSaved={() => { setSub(null); void reload(); onChanged(); }} />}
      {sub === 'schedule' && c && <ScheduleDialog circle={c} onClose={() => setSub(null)} onDone={() => { void reload(); onChanged(); }} />}
      {sub && typeof sub === 'object' && 'reason' in sub && c && (
        <ReasonDialog title="إيقاف الحلقة" body="ستختفي جلسات الحلقة عن الطلاب ولن تُقبل حجوزات جديدة. الحجوزات الحالية تبقى حتى تلغيها." ok="إيقاف"
          onClose={() => setSub(null)} run={async (r) => { await A.setCircleState(c.id, 'off', r); toast('أُوقفت الحلقة'); await reload(); onChanged(); }} />
      )}
      {sub && typeof sub === 'object' && 'cancel' in sub && (
        <ReasonDialog title="إلغاء الجلسة" body={`سيُلغى ${sub.cancel.booked} حجز${sub.cancel.booked ? ' ويُبلَّغ أصحابها' : ''}. يبقى السجل محفوظًا.`} ok="إلغاء الجلسة"
          onClose={() => setSub(null)} run={async (r) => { const x = await A.cancelSession(sub.cancel.id, r); toast(`أُلغيت الجلسة (${x.bookings_cancelled} حجز)`); await reload(); onChanged(); }} />
      )}
    </Modal>
  );
}

/** Members are booked into every upcoming session of the circle; removing one cancels only their future bookings. */
function Members({ circle, onChanged }: { circle: A.Circle; onChanged: () => void }) {
  const [d, setD] = useState<{ capacity: number; active: number; results: A.CircleMember[] } | null>(null);
  const [opts, setOpts] = useState<[string, string][]>([]); const [pick, setPick] = useState(''); const [busy, setBusy] = useState(false);
  const [end, setEnd] = useState<A.CircleMember | null>(null); const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => { A.circleMembers(circle.id).then(setD).catch((e) => setErr(errMsg(e))); }, [circle.id]);
  useEffect(() => { load(); studentOptions().then(setOpts).catch(() => setOpts([])); }, [load]);
  const add = async () => {
    if (!pick) return setErr('اختر طالبًا.');
    setBusy(true); setErr(null);
    try {
      const r = await A.addCircleMember(circle.id, Number(pick));
      toast(`أُضيف إلى الحلقة وحُجزت ${r.booked} جلسة${r.conflict ? ` (${r.conflict} تتعارض مع مواعيد أخرى)` : ''}${r.full ? ` (${r.full} مكتملة)` : ''}`);
      setPick(''); load(); onChanged();
    } catch (e) { setErr(errMsg(e)); } finally { setBusy(false); }
  };
  const members = d?.results ?? [];
  const ids = new Set(members.map((m) => String(m.student.id)));
  return (
    <section aria-labelledby={`mem-${circle.id}`} style={{ borderTop: `1px solid ${color.divider}`, paddingTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <h3 id={`mem-${circle.id}`} style={{ margin: 0, fontSize: 16 }}>الأعضاء {d && <span style={{ fontFamily: font.latin, color: color.muted, fontSize: 14 }}>({d.active}/{d.capacity})</span>}</h3>
      <p style={{ margin: 0, fontSize: 13, color: color.muted }}>يُحجز للأعضاء تلقائيًا في كل جلسات الحلقة القادمة، وتُلغى حجوزاتهم القادمة فقط عند إزالتهم.</p>
      {circle.state === 'published' && (
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <label htmlFor={`mem-add-${circle.id}`} style={{ ...labelStyle, fontSize: 14 }}>إضافة طالب</label>
          <select id={`mem-add-${circle.id}`} value={pick} onChange={(e) => setPick(e.target.value)} style={{ ...inputStyle(null), width: 'auto', minWidth: 200 }}>
            <option value="">اختر…</option>{opts.filter(([k]) => !ids.has(k)).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          {can('circles.manage') && <button disabled={busy || !!(d && d.active >= d.capacity)} onClick={add} style={smallBtn('primary')}>{d && d.active >= d.capacity ? 'الحلقة مكتملة' : 'إضافة'}</button>}
        </div>
      )}
      <FieldError msg={err} />
      {d && members.length === 0 && <p style={{ margin: 0, color: color.muted }}>لا يوجد أعضاء بعد.</p>}
      {members.map((m) => (
        <div key={m.id} style={{ display: 'flex', gap: 10, alignItems: 'center', minHeight: 44, borderTop: `1px solid ${color.divider}` }}>
          <span style={{ flex: 1 }}>{m.student.name}</span>
          <span style={{ fontSize: 13, color: color.muted }}>منذ {m.joined_at.slice(0, 10)}</span>
          {can('circles.manage') && <button onClick={() => setEnd(m)} style={smallBtn('danger')}>إزالة</button>}
        </div>
      ))}
      {end && <ReasonDialog title="إزالة من الحلقة" body={`ستنتهي عضوية ${end.student.name} وتُلغى حجوزاته القادمة في هذه الحلقة، ويُبلَّغ بذلك. الجلسات السابقة والحضور تبقى.`}
        ok="إزالة" required={false} onClose={() => setEnd(null)}
        run={async (r) => { const x = await A.endCircleMember(end.id, r); toast(`أُزيل من الحلقة (${x.bookings_cancelled} حجز أُلغي)`); setEnd(null); load(); onChanged(); }} />}
    </section>
  );
}

function ScheduleDialog({ circle, onClose, onDone }: { circle: A.Circle; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ weekday: 6, time: '17:00', minutes: '60', weeks: '4' });
  const [plan, setPlan] = useState<A.PlanItem[] | null>(null); const [err, setErr] = useState<string | null>(null); const [busy, setBusy] = useState(false);
  const body = (dry: boolean) => ({ weekday: f.weekday, time: f.time, minutes: Number(f.minutes), weeks: Number(f.weeks), timezone: 'Africa/Cairo', dry_run: dry });
  const valid = () => /^\d{2}:\d{2}$/.test(f.time) && Number(f.minutes) >= 15 && Number(f.minutes) <= 240 && Number(f.weeks) >= 1 && Number(f.weeks) <= 26;
  const preview = async (e?: FormEvent) => {
    e?.preventDefault(); if (!valid()) return setErr('تحقق من الوقت (15–240 دقيقة) وعدد الأسابيع (1–26).');
    setBusy(true); setErr(null);
    try { setPlan((await A.scheduleCircle(circle.id, body(true))).plan); } catch (x) { setErr(errMsg(x)); } finally { setBusy(false); }
  };
  const save = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await A.scheduleCircle(circle.id, body(false));
      toast(`أُضيفت ${r.created} جلسة${r.replaced_open_slots ? ` واستُبدل ${r.replaced_open_slots} موعد فردي غير محجوز` : ''}${r.members_booked ? ` وحُجز للأعضاء ${r.members_booked} مقعد` : ''}`); onDone(); onClose();
    } catch (x) { setErr(errMsg(x)); setBusy(false); }
  };
  const ok = plan?.filter((p) => p.ok).length ?? 0;
  return (
    <Modal title="جدولة جلسات أسبوعية" onClose={onClose}>
      <form noValidate onSubmit={preview} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <label htmlFor="sc-d" style={labelStyle}>اليوم</label>
        <select id="sc-d" value={f.weekday} onChange={(e) => { setF({ ...f, weekday: Number(e.target.value) }); setPlan(null); }} style={inputStyle(null)}>
          {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
        </select>
        <label htmlFor="sc-t" style={labelStyle}>الوقت (بتوقيت القاهرة)</label>
        <input id="sc-t" type="time" dir="ltr" value={f.time} onChange={(e) => { setF({ ...f, time: e.target.value }); setPlan(null); }} style={inputStyle(null, true)} />
        <div style={{ display: 'flex', gap: 10 }}>
          <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 6 }}><label htmlFor="sc-m" style={labelStyle}>المدة (دقيقة)</label>
            <input id="sc-m" inputMode="numeric" dir="ltr" value={f.minutes} onChange={(e) => { setF({ ...f, minutes: e.target.value.replace(/\D/g, '') }); setPlan(null); }} style={inputStyle(null, true)} /></div>
          <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 6 }}><label htmlFor="sc-w" style={labelStyle}>عدد الأسابيع</label>
            <input id="sc-w" inputMode="numeric" dir="ltr" value={f.weeks} onChange={(e) => { setF({ ...f, weeks: e.target.value.replace(/\D/g, '') }); setPlan(null); }} style={inputStyle(null, true)} /></div>
        </div>
        <FieldError msg={err} />
        {!plan && <button type="submit" disabled={busy} style={primaryBtn(48, 15)}>{busy ? 'جارٍ التحقق…' : 'معاينة'}</button>}
      </form>
      {plan && <>
        <ul style={{ margin: 0, padding: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', gap: 4 }} aria-label="المعاينة">
          {plan.map((p) => (
            <li key={p.starts_at} style={{ display: 'flex', gap: 8, fontSize: 14, color: p.ok ? color.ink : color.danger }}>
              <Icon name={p.ok ? 'check' : 'alert'} size={16} /> {dateTime(p.starts_at)}{p.problem ? ` — ${p.problem}` : ''}
            </li>
          ))}
        </ul>
        <button onClick={save} disabled={busy || ok === 0} style={primaryBtn(48, 15)}>{busy ? 'جارٍ الحفظ…' : `إضافة ${ok} جلسة`}</button>
      </>}
    </Modal>
  );
}

/* =============================== Bookings =============================== */
const BOOKING_FIELDS: FilterField[] = [
  { key: 'when', label: 'الوقت', type: 'select', options: [['upcoming', 'القادمة'], ['past', 'السابقة'], ['all', 'الكل']] },
  { key: 'status', label: 'الحالة', type: 'select', options: [['confirmed', 'مؤكدة'], ['cancelled', 'ملغاة']] },
  { key: 'attendance', label: 'الحضور', type: 'select', options: [['present', 'حضر'], ['late', 'متأخر'], ['absent', 'غاب'], ['excused', 'غاب بعذر'], ['unmarked', 'لم يُسجَّل']] },
  { key: 'teacher', label: 'المعلم', type: 'remote', load: teacherOptions },
  { key: 'student', label: 'الطالب', type: 'remote', load: studentOptions },
  { key: 'circle', label: 'الحلقة', type: 'remote', load: circleOptions },
  { key: 'dates', label: 'تاريخ الجلسة', type: 'dates', from: 'from', to: 'to' },
];
const BOOKING_ACTIONS: BulkDef[] = [
  { key: 'cancel', label: 'إلغاء الحجوزات', tone: 'danger', reason: true, title: 'إلغاء الحجوزات',
    body: (n) => `سيُلغى ${items(n)} ويُبلَّغ كل طالب. تبقى السجلات والحضور محفوظة. الجلسات التي بدأت لا تُلغى.`, ok: (n) => `إلغاء ${items(n)}` },
];

/** «الجلسات والحجوزات»: the week's sessions (one row per session) or the bookings list (one row per student). */
export function BookingsLive() {
  const [view, setView] = useState<'week' | 'bookings'>(() => { try { return (sessionStorage.getItem('halqa.admin.bkview') as 'week' | 'bookings') || 'week'; } catch { return 'week'; } });
  const pick = (v: 'week' | 'bookings') => { setView(v); try { sessionStorage.setItem('halqa.admin.bkview', v); } catch { /* private mode */ } };
  return (
    <>
      <div role="tablist" aria-label="العرض" style={{ display: 'flex', gap: 8 }}>
        {([['week', 'جلسات الأسبوع'], ['bookings', 'كل الحجوزات']] as const).map(([k, l]) =>
          <button key={k} role="tab" aria-selected={view === k} onClick={() => pick(k)} style={chip(view === k)}>{l}</button>)}
      </div>
      {view === 'week' ? <WeekSessions /> : <BookingsList />}
    </>
  );
}

export function BookingsList({ section = 'bookings' }: { section?: string } = {}) {
  const { q, update } = useListUrl(section);
  const [text, setText] = useUrlSearch(q, update);
  const when = (q.when ?? 'upcoming') as 'upcoming' | 'past' | 'all';
  const sort = q.sort ?? (when === 'past' ? '-starts' : 'starts'); const page = Number(q.page ?? 1) || 1;
  const params = { ...listParams(q), when, sort, page: String(page) };
  const L = useServerList((p) => A.listBookings(p), params);
  const filter = filterOf(params); const sel = useSelection(JSON.stringify(filter));
  const [cancel, setCancel] = useState<A.Booking | null>(null); const [google, setGoogle] = useState<A.Booking | null>(null);
  const [people, setPeople] = useState<number | null>(null);
  // Bookings change while the page is open (students book and cancel): refresh every minute.
  useEffect(() => { const t = setInterval(() => void L.reload(), 60000); return () => clearInterval(t); }, [L.reload]); // eslint-disable-line react-hooks/exhaustive-deps
  const st = q.status ?? 'all';
  const cols: Col<A.Booking>[] = [
    { key: 'at', label: 'الموعد (القاهرة)', sort: 'starts', primary: true, cell: (b) => dateTime(b.starts_at) },
    { key: 's', label: 'الطالب', sort: 'student', cell: (b) => b.student.name },
    { key: 't', label: 'المعلم', sort: 'teacher', cell: (b) => b.teacher.name },
    { key: 'k', label: 'النوع', cell: (b) => (b.circle ? `حلقة: ${b.circle}` : b.kind === 'group' ? 'جماعية' : 'فردية') },
    { key: 'a', label: 'الحضور', cell: (b) => ATT[b.attendance] ?? '—' },
    { key: 'g', label: 'Google', cell: (b) => (b.google
      ? <button onClick={() => setGoogle(b)} aria-label={`Google: ${b.student.name}`} style={{ ...smallBtn(), color: b.google.meet_ready ? color.primary : color.dangerInk }}>{b.google.meet_ready ? 'Meet ✓' : GSTATUS[b.google.sync_status] ?? b.google.sync_status}</button>
      : <span style={{ color: color.faint }}>—</span>) },
    { key: 'st', label: 'الحالة', sort: 'status', cell: (b) => <>{pill(BOOK_ST[b.status])}{b.status === 'cancelled' && b.cancel_reason && <span style={{ display: 'block', fontSize: 12, color: color.muted, marginTop: 4 }}>{b.cancelled_by ? `${b.cancelled_by}: ` : ''}{b.cancel_reason}</span>}</> },
    { key: 'x', label: 'إجراء', cell: (b) => (<span style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap' }}>
      {b.kind === 'group' && !b.circle && can('sessions.view') && <button onClick={() => setPeople(b.occurrence)} aria-label={`المشاركون في جلسة ${b.student.name}`} style={smallBtn()}>المشاركون</button>}
      {b.status === 'confirmed' && new Date(b.starts_at) > new Date() && can('bookings.manage')
        ? <button onClick={() => setCancel(b)} aria-label={`إلغاء حجز ${b.student.name}`} style={smallBtn('danger')}>إلغاء</button>
        : b.kind !== 'group' && <span style={{ color: color.faint }}>—</span>}
    </span>) },
  ];
  return (
    <>
      {section === 'bookings' && <SeriesAdmin />}{/* in «الحلقات» it has its own view */}
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
        <input type="search" aria-label="ابحث باسم الطالب أو المعلم أو الحلقة" placeholder="ابحث باسم الطالب أو المعلم أو الحلقة" value={text} onChange={(e) => setText(e.target.value)}
          style={{ flex: '1 1 240px', minHeight: 48, padding: '0 14px', borderRadius: 12, border: `1.5px solid ${color.borderInput}`, background: color.card, fontSize: 15 }} />
        <FilterControls fields={BOOKING_FIELDS} q={q} update={update} />
        <ExportButton resource="bookings" sel={sel} total={L.data?.count ?? 0} filter={filter} sort={sort} />
        <SavedViews section="bookings" q={q} update={update} presets={[['جلسات هذا الأسبوع', { when: 'all', status: 'confirmed', ...thisWeek() }], ['الغياب', { when: 'past', attendance: 'absent' }]]} />
      </div>
      <div role="group" aria-label="تصفية" style={{ display: 'flex', gap: 8, overflowX: 'auto', flexWrap: 'wrap' }}>
        {([['upcoming', 'القادمة'], ['past', 'السابقة']] as const).map(([k, l]) => <button key={k} aria-pressed={when === k} onClick={() => update({ when: k === 'upcoming' ? '' : k, sort: '' })} style={chip(when === k)}>{l}</button>)}
        <span style={{ width: 1, background: color.divider }} />
        {[['all', 'كل الحالات'], ['confirmed', 'مؤكدة'], ['cancelled', 'ملغاة']].map(([k, l]) => <button key={k} aria-pressed={st === k} onClick={() => update({ status: k === 'all' ? '' : k })} style={chip(st === k)}>{l}</button>)}
      </div>
      <SelectionSummary sel={sel} pageIds={L.data?.results.map((r) => r.id) ?? []} total={L.data?.count ?? 0} />
      <DataView rows={L.data?.results} cols={cols} sel={sel} total={L.data?.count ?? 0} rowLabel={(b) => `${b.student.name} ${dateTime(b.starts_at)}`} sort={sort}
        setSort={(x) => update({ sort: x })} loading={L.loading} err={L.err} retry={() => void L.reload()} />
      <Pager page={page} total={L.data?.count ?? 0} setPage={(p) => update({ page: String(p) })} />
      <BulkBar resource="bookings" sel={sel} total={L.data?.count ?? 0} actions={BOOKING_ACTIONS} filter={filter} onDone={() => void L.reload()} exportable />
      {google && <GooglePanel b={google} onClose={() => setGoogle(null)} onChanged={() => void L.reload()} />}
      {people !== null && <SessionParticipantsDialog occurrence={people} onClose={() => setPeople(null)} onChanged={() => void L.reload()} />}
      {cancel && (
        <ReasonDialog title="إلغاء الحجز" body={`سيُلغى حجز ${cancel.student.name} مع ${cancel.teacher.name} (${dateTime(cancel.starts_at)}) ويُبلَّغ الطالب. يبقى السجل محفوظًا.`} ok="إلغاء الحجز"
          onClose={() => setCancel(null)} run={async (r) => { await A.cancelBooking(cancel.id, r); toast('أُلغي الحجز وأُبلغ الطالب'); await L.reload(); }} />
      )}
    </>
  );
}

const GSTATUS: Record<string, string> = { pending: 'قيد الإنشاء', ready: 'جاهز', failed: 'تعذّر الإنشاء', reconnect_required: 'يحتاج إعادة ربط', cancelled: 'ملغى' };

/** Google Calendar + Meet of a teacher-created session: status, shortened event id, last sync; «إعادة المزامنة»
 *  finishes creation or refreshes the event (a new Meet only if the event has none). No tokens or full ids. */
function GooglePanel({ b, onClose, onChanged }: { b: A.Booking; onClose: () => void; onChanged: () => void }) {
  const [g, setG] = useState<A.SessionGoogle | null>(null); const [err, setErr] = useState<string | null>(null); const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  useEffect(() => { A.sessionGoogle(b.occurrence).then(setG).catch((e) => setErr(errMsg(e))); }, [b.occurrence]);
  const resync = async () => {
    setBusy(true); setErr(null);
    try { setG(await A.resyncSessionGoogle(b.occurrence)); toast('تمت المزامنة مع Google'); onChanged(); } catch (e) { setErr(errMsg(e)); } finally { setBusy(false); }
  };
  const row = (k: string, v: ReactNode) => <div style={{ display: 'flex', gap: 10 }}><span style={{ minWidth: 110, color: color.muted, fontSize: 14 }}>{k}</span><span style={{ fontSize: 15 }}>{v}</span></div>;
  return (
    <Modal title={`Google — ${b.student.name} · ${dateTime(b.starts_at)}`} onClose={onClose}>
      {err && <p role="alert" style={{ margin: 0, color: color.danger }}>{err}</p>}
      {!g && !err && <p role="status" style={{ margin: 0, color: color.muted }}>جارٍ التحميل…</p>}
      {g && <>
        {row('حالة التقويم', GSTATUS[g.sync_status] ?? g.sync_status)}
        {row('Google Meet', g.meet_ready ? 'أُنشئ ✓' : '—')}
        {row('معرّف الحدث', <bdi dir="ltr" style={{ fontFamily: font.latin }}>{g.event_id}</bdi>)}
        {row('آخر مزامنة', g.last_synced_at ? dateTime(g.last_synced_at) : '—')}
        {g.error_message && row('الملاحظة', g.error_message)}
        {g.cancel_pending && row('الإلغاء', 'بانتظار تأكيد Google (يُعاد تلقائيًا)')}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {can('sessions.manage') && <button disabled={busy} aria-busy={busy} onClick={resync} style={smallBtn('primary')}>إعادة المزامنة</button>}
          {g.calendar_url && <a href={g.calendar_url} target="_blank" rel="noopener noreferrer" style={{ ...smallBtn(), display: 'inline-flex', alignItems: 'center', textDecoration: 'none' }}>فتح التقويم</a>}
          {can('sessions.manage') && b.session_status === 'scheduled' && new Date(b.starts_at) > new Date() && <button disabled={busy} onClick={() => setCancelling(true)} style={smallBtn('danger')}>إلغاء الجلسة</button>}
        </div>
        <p style={{ margin: 0, fontSize: 12, color: color.muted }}>«إعادة المزامنة» تُكمل إنشاء الحدث أو تحدّثه، ولا تُنشئ رابط Meet جديدًا إلا إذا لم يكن للحدث رابط.</p>
      </>}
      {cancelling && <ReasonDialog title="إلغاء الجلسة" body="تُلغى الجلسة وكل حجوزاتها ويُبلَّغ الطلاب، ويُحذف حدث Google Calendar مع إبلاغ المدعوين. يبقى السجل محفوظًا." ok="إلغاء الجلسة"
        onClose={() => setCancelling(false)} run={async (r) => { const x = await A.cancelSession(b.occurrence, r); toast(`أُلغيت الجلسة (${x.bookings_cancelled} حجز)`); onChanged(); onClose(); }} />}
    </Modal>
  );
}

/* ===================== Weekly series and session participants (owner request 16 Nov 2026) =====================
   Admins can add ANY active student (the explicit grant: a teacher can only choose students assigned to them) and
   remove participants; pause, resume or cancel a teacher's weekly sessions. The server notifies everyone affected. */
const SERIES_ST: Record<E.ApiSeries['status'], { l: string; bg: string; fg: string }> = {
  active: { l: 'نشطة', bg: color.sageTint, fg: color.primary }, paused: { l: 'موقوفة مؤقتًا', bg: color.warnBg, fg: color.warnInk },
  cancelled: { l: 'ملغاة', bg: color.dangerBg, fg: color.dangerInk },
};

export function SeriesAdmin() {
  const [rows, setRows] = useState<E.ApiSeries[] | null>(null); const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const load = useCallback(() => { E.adminSeries().then((r) => setRows(r.results)).catch((e) => setErr(errMsg(e))); }, []);
  useEffect(() => { if (open && rows === null) load(); }, [open, rows, load]);
  return (
    <section aria-labelledby="adm-series" style={{ border: `1px solid ${color.border}`, borderRadius: 14, background: color.card, padding: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <button id="adm-series" aria-expanded={open} onClick={() => setOpen(!open)} style={{ ...smallBtn(), alignSelf: 'flex-start' }}>
        <Icon name="cal" size={16} /> الجلسات الأسبوعية للمعلمين {open ? '▲' : '▼'}
      </button>
      {open && <>
        <FieldError msg={err} />
        {rows && rows.length === 0 && <p style={{ margin: 0, color: color.muted }}>لا توجد جلسات أسبوعية.</p>}
        {rows?.map((r) => <SeriesAdminRow key={r.id} r={r} onChange={(x) => setRows((all) => (all ?? []).map((y) => (y.id === x.id ? x : y)))} />)}
      </>}
    </section>
  );
}

function SeriesAdminRow({ r, onChange }: { r: E.ApiSeries; onChange: (x: E.ApiSeries) => void }) {
  const [opts, setOpts] = useState<[string, string][]>([]); const [pick, setPick] = useState(''); const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null); const [act, setAct] = useState<'pause' | 'cancel' | null>(null);
  const manage = can('sessions.manage');
  useEffect(() => { if (manage) studentOptions().then(setOpts).catch(() => setOpts([])); }, [manage]);
  const active = r.participants.filter((p) => p.active);
  const ids = new Set(active.map((p) => String(p.student)));
  const run = async (fn: () => Promise<E.ApiSeries>, ok: string) => {
    setBusy(true); setErr(null);
    try { onChange(await fn()); toast(ok); setPick(''); } catch (e) { setErr(errMsg(e)); } finally { setBusy(false); }
  };
  return (
    <article aria-label={`جلسات ${r.teacher.name}`} style={{ borderTop: `1px solid ${color.divider}`, paddingTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <strong style={{ flex: 1 }}>{r.title || (r.kind === 'group' ? 'جلسات جماعية' : 'جلسات فردية')} · {r.teacher.name}</strong>
        {pill(SERIES_ST[r.status])}
      </div>
      <span style={{ fontSize: 13, color: color.muted }}>{r.kind === 'group' ? 'جماعية' : 'فردية'} · {r.schedule_text}{r.ends_on ? ` · حتى ${r.ends_on}` : ''}</span>
      {active.map((p) => (
        <div key={p.student} style={{ display: 'flex', alignItems: 'center', gap: 8, minHeight: 40 }}>
          <span style={{ flex: 1 }}>{p.name}</span>
          {manage && r.status !== 'cancelled' && active.length > 1 && <button disabled={busy} onClick={() => void run(() => E.adminRemoveSeriesParticipant(r.id, p.student), `أُزيل ${p.name}`)} style={smallBtn('danger')}>إزالة</button>}
        </div>
      ))}
      {manage && r.status !== 'cancelled' && (r.kind === 'group' || active.length === 0) && (
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <label htmlFor={`sa-${r.id}`} style={{ ...labelStyle, fontSize: 14 }}>إضافة طالب</label>
          <select id={`sa-${r.id}`} value={pick} onChange={(e) => setPick(e.target.value)} style={{ ...inputStyle(null), width: 'auto', minWidth: 200 }}>
            <option value="">اختر…</option>{opts.filter(([k]) => !ids.has(k)).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          <button disabled={busy || !pick} onClick={() => void run(() => E.adminAddSeriesParticipant(r.id, Number(pick)), 'أُضيف الطالب إلى الجلسات القادمة')} style={smallBtn('primary')}>إضافة</button>
        </div>
      )}
      {manage && r.status !== 'cancelled' && (
        <div style={{ display: 'flex', gap: 8 }}>
          {r.status === 'active' ? <button disabled={busy} onClick={() => setAct('pause')} style={smallBtn()}>إيقاف مؤقت</button>
            : <button disabled={busy} onClick={() => void run(() => E.adminSeriesAction(r.id, 'resume', ''), 'استؤنفت الجلسات')} style={smallBtn('primary')}>استئناف</button>}
          <button disabled={busy} onClick={() => setAct('cancel')} style={smallBtn('danger')}>إلغاء</button>
        </div>
      )}
      <FieldError msg={err} />
      {act && <ReasonDialog title={act === 'pause' ? 'إيقاف الجلسات مؤقتًا' : 'إلغاء الجلسات الأسبوعية'} ok={act === 'pause' ? 'إيقاف مؤقت' : 'إلغاء الجلسات'}
        body="تُلغى الجلسات القادمة ويُبلَّغ المعلم والطلاب. السجلات السابقة تبقى." onClose={() => setAct(null)}
        run={async (reason) => { onChange(await E.adminSeriesAction(r.id, act, reason)); toast(act === 'pause' ? 'أُوقفت الجلسات' : 'أُلغيت الجلسات'); setAct(null); }} />}
    </article>
  );
}

export function SessionParticipantsDialog({ occurrence, onClose, onChanged }: { occurrence: number; onClose: () => void; onChanged: () => void }) {
  const [d, setD] = useState<E.ApiSessionParticipants | null>(null); const [opts, setOpts] = useState<[string, string][]>([]);
  const [pick, setPick] = useState(''); const [busy, setBusy] = useState(false); const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => { E.adminSessionParticipants(occurrence).then(setD).catch((e) => setErr(errMsg(e))); }, [occurrence]);
  useEffect(() => { load(); studentOptions().then(setOpts).catch(() => setOpts([])); }, [load]);
  const run = async (fn: () => Promise<E.ApiSessionParticipants>, ok: string) => {
    setBusy(true); setErr(null);
    try { setD(await fn()); toast(ok); setPick(''); onChanged(); } catch (e) { setErr(errMsg(e)); } finally { setBusy(false); }
  };
  const on = (d?.participants ?? []).filter((p) => p.status === 'confirmed');
  const ids = new Set(on.map((p) => String(p.student)));
  return (
    <Modal title="المشاركون في الجلسة" onClose={onClose}>
      {!d && !err && <p style={{ margin: 0, color: color.muted }}>جارٍ التحميل…</p>}
      {on.map((p) => (
        <div key={p.booking} style={{ display: 'flex', alignItems: 'center', gap: 8, minHeight: 44, borderTop: `1px solid ${color.divider}` }}>
          <span style={{ flex: 1 }}>{p.name}</span>
          <span style={{ fontSize: 13, color: color.muted }}>{ATT[p.attendance] ?? ''}</span>
          {can('sessions.manage') && on.length > 1 && <button disabled={busy} onClick={() => void run(() => E.adminRemoveSessionParticipant(occurrence, p.student), `أُزيل ${p.name}`)} style={smallBtn('danger')}>إزالة</button>}
        </div>
      ))}
      {can('sessions.manage') && d && (d.kind === 'group' || on.length === 0) && (
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <label htmlFor={`sp-add-${occurrence}`} style={{ ...labelStyle, fontSize: 14 }}>إضافة طالب</label>
          <select id={`sp-add-${occurrence}`} value={pick} onChange={(e) => setPick(e.target.value)} style={{ ...inputStyle(null), width: 'auto', minWidth: 200 }}>
            <option value="">اختر…</option>{opts.filter(([k]) => !ids.has(k)).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          <button disabled={busy || !pick} onClick={() => void run(() => E.adminAddSessionParticipant(occurrence, Number(pick)), 'أُضيف الطالب إلى الجلسة')} style={smallBtn('primary')}>إضافة</button>
        </div>
      )}
      <FieldError msg={err} />
    </Modal>
  );
}
