/** Unified «الحلقات» (owner request 3 Dec 2026): the administration creates a session for a teacher, or changes a
 *  session's time, length, title or link. Times are typed and shown in this device's time zone, 24-hour. The server
 *  checks every rule (clashes, past times, permissions) and notifies the teacher and students. */
import { useEffect, useState, type FormEvent } from 'react';
import { color } from '@/theme/tokens';
import { FieldError, inputStyle, labelStyle, primaryBtn } from '@/components/ui';
import type { ApiError } from '@/api/client';
import { deviceZone, wallClock } from '@/lib/time';
import { toast } from '../adminStore';
import * as A from './api';
import { errMsg, Modal, smallBtn } from './ui';
import { studentOptions, teacherOptions } from './list';

const pad = (n: number) => String(n).padStart(2, '0');
/** Date + "HH:MM" typed in the device's zone → an ISO instant with that zone's offset at that moment. */
export function localToIso(date: string, hhmm: string, tz = deviceZone()): string {
  const [y, mo, d] = date.split('-').map(Number); const [h, mi] = hhmm.split(':').map(Number);
  let guess = Date.UTC(y, mo - 1, d, h, mi);
  for (let i = 0; i < 2; i++) {   // correct by the zone's offset (twice covers a DST change)
    const w = wallClock(guess, tz);
    guess -= Date.UTC(w.year, w.month - 1, w.day, w.hour, w.minute) - Date.UTC(y, mo - 1, d, h, mi);
  }
  return new Date(guess).toISOString();
}
function localParts(iso: string, tz = deviceZone()) {
  const w = wallClock(iso, tz);
  return { date: `${w.year}-${pad(w.month)}-${pad(w.day)}`, time: `${pad(w.hour)}:${pad(w.minute)}` };
}
const fieldsOf = (e: unknown) => ((e as ApiError)?.fields ?? {}) as Record<string, string[]>;

export function CreateSessionDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [teachers, setTeachers] = useState<[string, string][]>([]); const [students, setStudents] = useState<[string, string][]>([]);
  const [teacher, setTeacher] = useState(''); const [picked, setPicked] = useState<string[]>([]); const [add, setAdd] = useState('');
  const now = localParts(new Date(Date.now() + 3600_000).toISOString());
  const [date, setDate] = useState(now.date); const [time, setTime] = useState(now.time.slice(0, 3) + '00');
  const [minutes, setMinutes] = useState('45'); const [title, setTitle] = useState(''); const [link, setLink] = useState('');
  const [busy, setBusy] = useState(false); const [err, setErr] = useState<string | null>(null); const [fe, setFe] = useState<Record<string, string[]>>({});
  const [rid] = useState(() => `adm-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`);
  useEffect(() => { teacherOptions().then(setTeachers).catch(() => setTeachers([])); studentOptions().then(setStudents).catch(() => setStudents([])); }, []);
  const name = (id: string) => students.find(([k]) => k === id)?.[1] ?? id;
  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    if (!teacher) return setFe({ teacher: ['اختر المعلم.'] });
    if (!picked.length) return setFe({ students: ['اختر طالبًا واحدًا على الأقل.'] });
    setBusy(true); setErr(null); setFe({});
    try {
      await A.createSession({ teacher: Number(teacher), students: picked.map(Number), starts_at: localToIso(date, time), minutes: Number(minutes), title, meeting_url: link, request_id: rid });
      toast('أُنشئت الجلسة وأُبلغ المعلم والطلاب'); onDone(); onClose();
    } catch (x) { setErr(errMsg(x)); setFe(fieldsOf(x)); setBusy(false); }
  };
  return (
    <Modal title="جلسة جديدة" onClose={onClose}>
      <form noValidate onSubmit={submit} aria-label="جلسة جديدة" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <label htmlFor="ns-t" style={labelStyle}>المعلم</label>
        <select id="ns-t" value={teacher} onChange={(e) => setTeacher(e.target.value)} style={inputStyle(fe.teacher?.[0] ?? null)}>
          <option value="">اختر المعلم…</option>{teachers.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select>
        <FieldError msg={fe.teacher?.[0] ?? null} />
        <label htmlFor="ns-s" style={labelStyle}>الطلاب ({picked.length === 1 ? 'جلسة فردية' : picked.length > 1 ? 'جلسة جماعية' : 'طالب أو أكثر'})</label>
        <div style={{ display: 'flex', gap: 8 }}>
          <select id="ns-s" value={add} onChange={(e) => setAdd(e.target.value)} style={{ ...inputStyle(fe.students?.[0] ?? null), flex: 1 }}>
            <option value="">اختر طالبًا…</option>{students.filter(([k]) => !picked.includes(k)).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          <button type="button" disabled={!add} onClick={() => { setPicked((p) => [...p, add]); setAdd(''); }} style={smallBtn('primary')}>إضافة</button>
        </div>
        {picked.length > 0 && <ul aria-label="الطلاب المختارون" style={{ margin: 0, padding: 0, listStyle: 'none', display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          {picked.map((id) => <li key={id}><button type="button" onClick={() => setPicked((p) => p.filter((x) => x !== id))} aria-label={`إزالة ${name(id)}`} style={smallBtn()}>{name(id)} ✕</button></li>)}
        </ul>}
        <FieldError msg={fe.students?.[0] ?? null} />
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <div style={{ flex: '1 1 140px', display: 'flex', flexDirection: 'column', gap: 4 }}>
            <label htmlFor="ns-d" style={labelStyle}>التاريخ</label>
            <input id="ns-d" type="date" dir="ltr" value={date} onChange={(e) => setDate(e.target.value)} style={inputStyle(null, true)} />
          </div>
          <div style={{ flex: '1 1 110px', display: 'flex', flexDirection: 'column', gap: 4 }}>
            <label htmlFor="ns-h" style={labelStyle}>الوقت (24 ساعة)</label>
            <input id="ns-h" type="time" dir="ltr" step={300} value={time} onChange={(e) => setTime(e.target.value)} style={inputStyle(fe.starts_at?.[0] ?? null, true)} />
          </div>
          <div style={{ flex: '1 1 110px', display: 'flex', flexDirection: 'column', gap: 4 }}>
            <label htmlFor="ns-m" style={labelStyle}>المدة (دقيقة)</label>
            <select id="ns-m" value={minutes} onChange={(e) => setMinutes(e.target.value)} style={inputStyle(null)}>
              {[15, 20, 30, 45, 60, 75, 90, 120].map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
          </div>
        </div>
        <span style={{ fontSize: 12, color: color.muted }}>بتوقيت هذا الجهاز ({deviceZone()}).</span>
        <FieldError msg={fe.starts_at?.[0] ?? null} />
        <label htmlFor="ns-ti" style={labelStyle}>العنوان (اختياري)</label>
        <input id="ns-ti" value={title} maxLength={120} onChange={(e) => setTitle(e.target.value)} style={inputStyle(null)} />
        <label htmlFor="ns-l" style={labelStyle}>رابط الجلسة (اختياري)</label>
        <input id="ns-l" dir="ltr" inputMode="url" placeholder="https://meet.google.com/…" value={link} onChange={(e) => setLink(e.target.value)} style={inputStyle(fe.meeting_url?.[0] ?? null, true)} />
        <FieldError msg={fe.meeting_url?.[0] ?? null} />
        <FieldError msg={err} />
        <button type="submit" disabled={busy} style={primaryBtn(48, 16)}>{busy ? 'جارٍ الإنشاء…' : 'إنشاء الجلسة'}</button>
      </form>
    </Modal>
  );
}

export function EditSessionDialog({ s, onClose, onDone }: { s: { id: number; starts_at: string; minutes: number; title: string; started: boolean }; onClose: () => void; onDone: () => void }) {
  const p = localParts(s.starts_at);
  const [date, setDate] = useState(p.date); const [time, setTime] = useState(p.time); const [minutes, setMinutes] = useState(String(s.minutes));
  const [title, setTitle] = useState(s.title); const [link, setLink] = useState(''); const [setL, setSetL] = useState(false);
  const [busy, setBusy] = useState(false); const [err, setErr] = useState<string | null>(null); const [fe, setFe] = useState<Record<string, string[]>>({});
  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    const b: Parameters<typeof A.editSession>[1] = {};
    if (!s.started) {
      const iso = localToIso(date, time);
      if (new Date(iso).getTime() !== new Date(s.starts_at).getTime()) b.starts_at = iso;
      if (Number(minutes) !== s.minutes) b.minutes = Number(minutes);
    }
    if (title !== s.title) b.title = title;
    if (setL) b.meeting_url = link;
    if (!Object.keys(b).length) return onClose();
    setBusy(true); setErr(null); setFe({});
    try { await A.editSession(s.id, b); toast(b.starts_at || b.minutes ? 'تغيّر الموعد وأُبلغ المعلم والطلاب' : 'حُفظت التغييرات'); onDone(); onClose(); }
    catch (x) { setErr(errMsg(x)); setFe(fieldsOf(x)); setBusy(false); }
  };
  return (
    <Modal title="تعديل الجلسة" onClose={onClose}>
      <form noValidate onSubmit={submit} aria-label="تعديل الجلسة" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {s.started
          ? <p style={{ margin: 0, color: color.muted, fontSize: 14 }}>بدأت الجلسة: لا يتغيّر موعدها، ويمكن تعديل الرابط والعنوان.</p>
          : <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <div style={{ flex: '1 1 140px', display: 'flex', flexDirection: 'column', gap: 4 }}>
              <label htmlFor="es-d" style={labelStyle}>التاريخ</label>
              <input id="es-d" type="date" dir="ltr" value={date} onChange={(e) => setDate(e.target.value)} style={inputStyle(null, true)} />
            </div>
            <div style={{ flex: '1 1 110px', display: 'flex', flexDirection: 'column', gap: 4 }}>
              <label htmlFor="es-h" style={labelStyle}>الوقت (24 ساعة)</label>
              <input id="es-h" type="time" dir="ltr" step={300} value={time} onChange={(e) => setTime(e.target.value)} style={inputStyle(fe.starts_at?.[0] ?? null, true)} />
            </div>
            <div style={{ flex: '1 1 110px', display: 'flex', flexDirection: 'column', gap: 4 }}>
              <label htmlFor="es-m" style={labelStyle}>المدة (دقيقة)</label>
              <select id="es-m" value={minutes} onChange={(e) => setMinutes(e.target.value)} style={inputStyle(null)}>
                {[...new Set([15, 20, 30, 45, 60, 75, 90, 120, s.minutes])].sort((a, b) => a - b).map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            </div>
          </div>}
        <FieldError msg={fe.starts_at?.[0] ?? null} />
        <label htmlFor="es-ti" style={labelStyle}>العنوان</label>
        <input id="es-ti" value={title} maxLength={120} onChange={(e) => setTitle(e.target.value)} style={inputStyle(null)} />
        <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 14 }}>
          <input type="checkbox" checked={setL} onChange={(e) => setSetL(e.target.checked)} style={{ width: 20, height: 20 }} /> تغيير رابط الجلسة
        </label>
        {setL && <>
          <label htmlFor="es-l" style={labelStyle}>الرابط الجديد (اتركه فارغًا لإزالته)</label>
          <input id="es-l" dir="ltr" inputMode="url" value={link} onChange={(e) => setLink(e.target.value)} style={inputStyle(fe.meeting_url?.[0] ?? null, true)} />
          <FieldError msg={fe.meeting_url?.[0] ?? null} />
        </>}
        <FieldError msg={err} />
        <button type="submit" disabled={busy} style={primaryBtn(48, 16)}>{busy ? 'جارٍ الحفظ…' : 'حفظ'}</button>
      </form>
    </Modal>
  );
}
