import { diag } from '@/services/diag';
import { create } from 'zustand';
import {
  ACCOUNTS, QUIZ, SUR, STUDENTS, TEACHERS, generateAvailability, initialFeedback, initialOthers, initialRecordings, initialSessions, initialTasks,
  type Screen,
} from '@/data/demo';
import type {
  Availability, Decision, Feedback, OtherSubmission, Recording, Role, Scores, Session, SurahData, SurahListItem, Student, Task, TaskStatus, TaskType, Teacher, TimedNote,
} from '@/data/types';
import { rangeL, typeL } from '@/lib/format';
import { deviceZone } from '@/lib/time';
import { nextAfterEnded } from '@/lib/recitation';
import { ayahCount, surahLabel } from '@/lib/quranIndex';
import { ayahAudioUrl, currentReciter, fetchSurah, fetchSurahList, hasSurahAudio, loadSurahAudio, saveReciter } from '@/services/quran';
import { ApiError } from '@/api/client';
import * as media from '@/services/media';
import type { IconName } from '@/components/Icon';
import { BRAND } from '@/theme/brand';
import { LIVE } from '@/api/client';
import type { ApiBooking, ApiGradingItem, ApiLesson, ApiQuestion, ApiResult, ApiSubmission, ApiTeacherOcc, ApiTest, Me } from '@/api/endpoints';
import * as live from './live';
import { discardVoiceNote } from '@/services/voiceNote';

/* ------------------------------------------------------------------ */
/* State shape                                                          */
/* ------------------------------------------------------------------ */
export interface Params { id?: string; task?: string; s?: number; from?: number; to?: number; rid?: string }
export type DataState = 'normal' | 'loading' | 'empty' | 'error' | 'offline';
export type DeviceKey = '390' | '360' | 'tablet';
export type Sheet =
  | { kind: 'confirm'; title: string; body: string; ok: string; danger?: boolean; onOk: () => void }
  | { kind: 'info'; title: string; body: string }
  | { kind: 'ayah'; n: number }
  | { kind: 'surahs' }
  | { kind: 'bookmarks' }
  | { kind: 'tz' };

export type RecPhase = 'idle' | 'requesting' | 'denied' | 'recording' | 'paused' | 'review' | 'empty' | 'uploading' | 'failed' | 'success';
export type LivePhase = 'waiting' | 'connecting' | 'live' | 'reconnecting' | 'failed' | 'ended';

export interface ReviewDraft {
  rid: string; notes: TimedNote[]; ratings: Scores; decision: Decision; needs: string; general: string;
  voice: number | null; voiceRec: boolean; voiceSecs: number; draft: string | null; draftAt?: number; errors: Record<string, string | null>;
}
export interface AssignForm {
  sid: string; type: TaskType; s: string; from: string; to: string; due: 'today' | 'tomorrow' | 'in3' | 'week';
  time: string; instr: string; needRec: boolean; errors: Record<string, string | null>;
  /** Opened from the student's file: the student is fixed (not chosen again). */ fixed?: boolean;
  /** «إرسال مهمة لكل الحلقة»: one task per active linked member of this circle. */ circle?: { id: number; name: string; reachable: number };
  title?: string; busy?: boolean;
}
export interface MushafState {
  surah: number; data: SurahData | null; loading: boolean; error: boolean; errMsg?: string | null; from: number; to: number; font: number;
  /** repeat: times each AYAH is played (0 = ∞); rep: which play of `cur` is running (0-based); loop: restart the range
   *  at its end; adv: carry on past the range end; paused: playback paused (resumes where it was, same count). */
  bookmark: number | null; playing: boolean; cur: number | null; repeat: number; rep: number; jump: string; rate: number; adv: boolean;
  loop?: boolean; paused?: boolean;
  list: SurahListItem[] | null; listQ: string; listErr: boolean; flash: number | null;
  /** bumped when the reciter changes (the choice itself lives in localStorage) */
  reciterV?: number;
  /** Live mode: the reader's saved bookmarks (all surahs) and the verified source's details. */
  marks: Mark[] | null; src: SourceInfo | null;
}
export interface Mark { id: number; surah: number; ayah: number; label: string }
export interface SourceInfo { name: string; edition: string; narration: string; version: string; license: string; attribution: string; url: string }

/** Live recorder state: the retry-safe submission key and the already-uploaded file. */
/** Live recorder state: submission key, uploaded media id, upload id (X-Upload-ID), the honest upload stage, whether the
 *  recording came back from this device's storage, and whether the connection returned after a failure. */
export type RecStage = 'preparing' | 'uploading' | 'processing' | null;
export type Who = 'student' | 'teacher' | 'parent';
const REC_LIVE = { live: LIVE, key: null as string | null, mediaId: null as string | null, err: null as string | null,
  uploadId: null as string | null, stage: null as RecStage, restored: false, backOnline: false, saved: false };

const initial = () => ({
  /** True when a backend is configured (VITE_API_BASE_URL); demo data otherwise. */
  liveMode: LIVE,
  /** Public platform settings from the server (live mode); safe defaults until loaded. */
  /** Back from Google's consent page (`#/google?result=…`): shown once on the Google Calendar card. */
  googleResult: '' as string,
  pub: { cancel_hours: 12, open_signup: true, max_recording_seconds: 900, join_minutes: 10, ayah_audio: null as import('@/api/endpoints').AyahAudioCfg | null, org_name: '', support_email: '', support_whatsapp: '', show_support_button: false, phone_verification: false,
    makeup: null as null | { enabled: boolean; teachers_grant: boolean; expiry_days: number } },
  me: null as Me | null,
  /** Unsent recordings kept on this device for the signed-in student (task id, length, when). */
  pendingRecs: [] as { taskId: string; secs: number; createdAt: number }[],
  net: { loading: false, error: null as string | null },
  // Live mode starts empty: demo records must never appear (even briefly) before the server's data arrives.
  teachers: (LIVE ? [] : [...TEACHERS]) as Teacher[],
  students: (LIVE ? [] : [...STUDENTS]) as Student[],
  /** Live mode: the teacher's review queue from the API (demo derives it from tasks). */
  reviews: null as ReviewItem[] | null,
  /** Live mode, teacher: own sessions (with bookings) for the coming week. */
  tsched: null as ApiTeacherOcc[] | null,
  /** Live mode: all of the student's submissions (progress), the library, tests, and the teacher's grading queue. */
  subs: [] as ApiSubmission[],
  lessons: null as ApiLesson[] | null,
  lessonCur: null as ApiLesson | null,
  tests: null as ApiTest[] | null,
  /** Live quiz: the open test, its attempt, local answers (by question id) and the server result. */
  lq: null as null | { test: ApiTest; questions: ApiQuestion[]; attempt: number; answers: Record<number, unknown>; result: ApiResult | null; busy: boolean },
  grading: null as ApiGradingItem[] | null,
  /** Live mode, parent: linked children and their records (the API scopes all of it). */
  parent: null as null | { kids: { id: string; name: string; level: string }[]; tasks: Task[]; bookings: ApiBooking[]; subs: ApiSubmission[] },
  role: null as Role | null,
  screen: 'splash' as Screen,
  params: {} as Params,
  stack: [] as { screen: Screen; params: Params }[],
  ds: 'normal' as DataState,
  toast: null as { text: string; icon: IconName } | null,
  sheet: null as Sheet | null,
  device: '390' as DeviceKey,
  user: { name: 'يوسف أحمد', first: 'يوسف', email: 'yousef@halqa.app', level: 'متوسط', goal: '5 أسطر يوميًا' },
  tz: deviceZone() as string, // IANA zone of this device (or a demo id such as 'cairo')
  uiScale: 'm' as 's' | 'm' | 'l',
  notif: { tasks: true, sessions: true, feedback: true, news: false, reminders: true } as Record<string, boolean>,
  intro: 0,
  /** `who`: the sign-in's «طالب / معلم / ولي أمر» choice (default طالب); `parent` mirrors who === 'parent'. For طالب and
   *  معلم the server refuses an account of another role (no session); it never grants a role. */
  login: { email: '', pw: '', show: false, errors: {} as Record<string, string | null>, loading: false, parent: false, who: 'student' as Who },
  signup: { name: '', email: '', pw: '', gender: '' as '' | 'male' | 'female', errors: {} as Record<string, string | null> },
  forgot: { email: '', sent: false, errors: {} as Record<string, string | null> },
  ob: { step: 0, level: null as string | null, goal: null as string | null, days: ['الأحد', 'الثلاثاء', 'الخميس'], period: 'مساءً', error: null as string | null },
  planTab: 'hifz' as TaskType,
  circTab: 'teachers' as 'teachers' | 'bookings' | 'lessons' | 'quizzes',
  q: '', filt: 'all', lessonTopic: 'all', progRange: 'month' as 'week' | 'month' | 'q',
  tasks: LIVE ? [] : initialTasks(),
  fb: initialFeedback() as Record<string, Feedback>,
  recs: initialRecordings() as Record<string, Recording>,
  sessions: (LIVE ? [] : initialSessions()) as Session[],
  avail: generateAvailability() as Availability,
  others: initialOthers() as OtherSubmission[],
  bk: {
    t: 't1', type: 'فردية', day: 0, h: null as number | null, note: '', task: 'k1' as string | null, error: null as string | null, resched: null as string | null,
    /** Live mode: request state and the Idempotency-Key for the chosen slot. */
    loading: false, busy: false, key: null as null | { occ: number | string; key: string },
    /** «جلسة تعويضية»: the credit this booking uses (same teacher). */ makeup: null as number | null,
  },
  rec: { phase: 'idle' as RecPhase, secs: 0, task: (LIVE ? '' : 'k1') as string, demo: false, prog: 0, ...REC_LIVE },
  player: { key: null as string | null, pos: 0, dur: 0, playing: false },
  m: { surah: 67, data: null, loading: false, error: false, from: 1, to: 10, font: 26, bookmark: null, playing: false, cur: null, repeat: 1, rep: 0, rate: 1, adv: false, loop: false, paused: false, jump: '', list: null, listQ: '', listErr: false, flash: null, marks: null, src: null } as MushafState,
  live: { phase: 'waiting' as LivePhase, mic: true, cam: true, secs: 0, count: 272, attempt: 0, taskOpen: true, c: 0 },
  sim: { uploadFail: false, slotTaken: false },
  rv: null as ReviewDraft | null,
  rvTab: 'pending' as 'pending' | 'done',
  af: null as AssignForm | null,
  stuQ: '', stuF: 'all',
  sched: { tab: 'sessions' as 'sessions' | 'avail', day: 0 },
  tc: { kind: 'lecture' as 'lecture' | 'quiz', title: '', topic: 'التجويد', level: 'مبتدئ', file: null as string | null, qs: [] as { text: string; rec: boolean }[], errors: {} as Record<string, string | null> },
  child: 'u1',
  quiz: null as null | { id: string; phase: 'intro' | 'q' | 'result'; idx: number; ans: Record<number, number>; rec: boolean; submitted: boolean },
  lessonDone: {} as Record<string, boolean>,
  notifyMe: {} as Record<string, boolean>,
});

export type AppState = ReturnType<typeof initial>;
export const useApp = create<AppState>(() => initial());

const get = useApp.getState;
const set = useApp.setState;
export const setState = set;
type Obj = Record<string, unknown>;
/** Shallow-merge into a nested state object. */
export function up<K extends keyof AppState>(k: K, o: Partial<NonNullable<AppState[K]>>) {
  set((s) => ({ [k]: { ...(s[k] as Obj), ...(o as Obj) } }) as Partial<AppState>);
}
const setM = (o: Partial<MushafState>) => up('m', o);

/* ------------------------------------------------------------------ */
/* Navigation                                                           */
/* ------------------------------------------------------------------ */
let toastTimer: ReturnType<typeof setTimeout> | undefined;
let splashTimer: ReturnType<typeof setTimeout> | undefined;

function leave(): Partial<AppState> {
  media.stopMushafAudio();
  media.stopPlayback();
  const s = get();
  return { player: { ...s.player, playing: false }, m: { ...s.m, playing: false, paused: false, cur: null, rep: 0 }, sheet: null };
}
function scrollTop() {
  requestAnimationFrame(() => { const e = document.getElementById('scr'); if (e) e.scrollTop = 0; });
}

/*
 * Phone back button / gesture (installed PWA): each in-app step pushes a browser history entry, so
 * "back" walks the app's stack instead of closing it. The URL is unchanged (admin keeps its #/admin).
 */
let skipPop = false;
const inApp = () => !location.hash.startsWith('#/');
function pushNav() { if (inApp()) history.pushState({ halqa: true }, ''); }
if (typeof window !== 'undefined') {
  window.addEventListener('popstate', () => {
    if (!inApp()) return;
    if (skipPop) { skipPop = false; return; }
    const s = get();
    if (s.sheet) { set({ sheet: null }); pushNav(); return; }   // back closes an open sheet first
    if (s.stack.length) popScreen();
  });
}

export function go(screen: Screen, params: Params = {}) {
  const x = leave();
  set((s) => ({ ...x, stack: [...s.stack, { screen: s.screen, params: s.params }], screen, params }));
  scrollTop();
  onEnter(screen, params);
  pushNav();
}
/** On-screen back arrow: pop the app stack and keep browser history in step. */
export function back() {
  const had = get().stack.length > 0;
  popScreen();
  if (had && inApp() && history.state?.halqa) { skipPop = true; history.back(); }
}
function popScreen() {
  const x = leave();
  set((s) => {
    const st = [...s.stack]; const p = st.pop();
    return p ? { ...x, stack: st, screen: p.screen, params: p.params } : x;
  });
  scrollTop();
}
/** Bottom-nav switch: clears history. */
export function tab(screen: Screen) {
  set({ ...leave(), screen, params: {}, stack: [] });
  scrollTop();
}
export function reset(screen: Screen, role: Role | null, extra: Partial<AppState> = {}) {
  set({ ...leave(), screen, role, params: {}, stack: [], ...extra });
  scrollTop();
  onEnter(screen, {});
}
/** Replace current screen without pushing history. */
export function replace(screen: Screen, params: Params) {
  set({ ...leave(), screen, params });
  scrollTop();
}
export function toast(text: string, icon: IconName = 'check') {
  clearTimeout(toastTimer);
  set({ toast: { text, icon } });
  toastTimer = setTimeout(() => set({ toast: null }), 3000);
}
export const openSheet = (sheet: Sheet) => set({ sheet });
export const closeSheet = () => set({ sheet: null });

function onEnter(screen: Screen, p: Params) {
  if (screen === 'mushaf') {
    if (p.from) setM({ from: p.from, to: p.to });
    if (LIVE) live.enterMushaf(p.s ?? null);  // reopens at the reader's saved position when no range was asked for
    else loadSurah(p.s || get().m.surah);
  }
  if (screen === 'record') {
    media.discardRecorder();
    // Live: only a real open task (the demo id 'k1' once reached the server as `assignments/NaN/submissions`).
    const task = LIVE ? recordableTask(get(), p.task) : p.task || get().rec.task || 'k1';
    set({ rec: { phase: 'idle', secs: 0, task, demo: false, prog: 0, ...REC_LIVE } });
    if (LIVE && task) void live.restorePendingRecording(task);
  }
  if (screen === 'live') set({ live: { phase: 'waiting', mic: true, cam: true, secs: 0, count: 272, attempt: 0, taskOpen: true, c: 0 } });
}

export function startSplash() {
  clearTimeout(splashTimer);
  const leave = () => { if (get().screen === 'splash') set({ screen: openedForSignIn ? 'login' : 'intro' }); };
  if (!LIVE) { splashTimer = setTimeout(leave, 2000); return; }
  // Live: a still-valid session goes straight to the app. The splash waits for the server's answer (a server waking
  // from zero instances can take several seconds) instead of showing the sign-in screen to a signed-in person after a
  // fixed 2 s. It never waits more than 10 s: an answer after that still opens the app if nothing was typed (live.ts).
  const started = Date.now();
  splashTimer = setTimeout(leave, 10_000);
  void live.bootstrap().then((r) => {
    clearTimeout(splashTimer);
    if (get().screen !== 'splash') return;
    splashTimer = setTimeout(leave, Math.max(0, 2000 - (Date.now() - started)));
    if (r === 'offline') toast('تعذّر الاتصال بالخادم. تحقق من الإنترنت؛ سنعيد المحاولة تلقائيًا.', 'alert');
  });
}
export function skipSplash() { clearTimeout(splashTimer); set({ screen: 'intro' }); }
export function restartSplash() { reset('splash', null); startSplash(); }

/* ------------------------------------------------------------------ */
/* Clock: drives players, recorder timer, fake upload, live session.    */
/* ------------------------------------------------------------------ */
export function tick() {
  const s = get(); const o: Partial<AppState> = {};
  const p = s.player;
  if (p.playing) {
    const el = media.playback.el;
    const pos = el && !el.paused ? el.currentTime : p.pos + 0.25;
    o.player = pos >= p.dur ? { ...p, pos: p.dur, playing: false } : { ...p, pos };
  }
  const r = s.rec;
  if (r.phase === 'recording') {
    o.rec = { ...r, secs: r.secs + 0.25 };
    // The admin's maximum recording length (live mode): stop cleanly instead of failing on upload.
    if (s.liveMode && r.secs + 0.25 >= s.pub.max_recording_seconds) { setTimeout(() => { stopRec(); toast(`وصلت إلى أقصى مدة للتسجيل (${Math.round(s.pub.max_recording_seconds / 60)} دقيقة).`); }, 0); }
  }
  if (r.phase === 'uploading' && s.liveMode) {
    // Real upload: creep towards 90% until the server answers (fetch has no upload progress).
    if (r.prog < 90) o.rec = { ...r, prog: r.prog + (90 - r.prog) * 0.04 };
  } else if (r.phase === 'uploading') {
    const prog = Math.min(100, r.prog + 7);
    if (prog >= 100) {
      if (s.sim.uploadFail) o.rec = { ...r, prog: 100, phase: 'failed' };
      else {
        o.rec = { ...r, prog: 100, phase: 'success' };
        o.tasks = s.tasks.map((t) => (t.id === r.task ? { ...t, status: 'submitted' as TaskStatus, at: 'اليوم الآن' } : t));
        o.recs = { ...s.recs, [r.task]: { dur: r.secs, url: media.recording.url } };
      }
    } else o.rec = { ...r, prog };
  }
  if (s.rv?.voiceRec) o.rv = { ...s.rv, voiceSecs: s.rv.voiceSecs + 0.25 };
  const L = s.live;
  if (s.screen === 'live') {
    if (L.phase === 'waiting' && L.count > 0) o.live = { ...L, count: L.count - 0.25 };
    if (L.phase === 'connecting') { const c = L.c + 1; o.live = c >= 6 ? { ...L, phase: 'live', c: 0 } : { ...L, c }; }
    if (L.phase === 'live') o.live = { ...L, secs: L.secs + 0.25 };
    if (L.phase === 'reconnecting') {
      const c = L.c + 1;
      if (c >= 8) {
        const a = L.attempt + 1;
        if (a >= 3) { o.live = { ...L, phase: 'live', c: 0, attempt: 0, secs: L.secs + 2 }; setTimeout(() => toast('عاد الاتصال، تابع الجلسة'), 0); }
        else o.live = { ...L, attempt: a, c: 0 };
      } else o.live = { ...L, c };
    }
  }
  if (Object.keys(o).length) set(o);
}

/* ------------------------------------------------------------------ */
/* Shared player                                                        */
/* ------------------------------------------------------------------ */
export function playerToggle(key: string, dur: number, url?: string | null) {
  const p = get().player;
  if (p.key === key) {
    if (p.playing) { media.stopPlayback(); up('player', { playing: false }); }
    else {
      const pos = p.pos >= p.dur ? 0 : p.pos;
      const el = media.playback.el;
      if (el) { el.currentTime = pos; el.play().catch(() => {}); }
      up('player', { playing: true, pos });
    }
  } else {
    media.stopMushafAudio();
    media.replacePlayback(url);
    set({ player: { key, dur, pos: 0, playing: true } });
  }
}
export function playerSeek(key: string, dur: number, t: number) {
  const p = get().player;
  if (media.playback.el && p.key === key) media.playback.el.currentTime = t;
  set({ player: { key, dur, pos: Math.min(t, dur), playing: p.key === key ? p.playing : false } });
}

/* ------------------------------------------------------------------ */
/* Recorder                                                             */
/* ------------------------------------------------------------------ */
function markInProgress() {
  const s0 = get(); const t0 = s0.tasks.find((t) => t.id === s0.rec.task);
  if (s0.liveMode) { if (t0 && (t0.status === 'not_started' || t0.status === 'needs_repeat')) live.startTask(t0.id); return; }
  set((s) => ({ tasks: s.tasks.map((t) => (t.id === s.rec.task && t.status === 'not_started' ? { ...t, status: 'in_progress' } : t)) }));
}
/** Tasks a recitation can be sent for: open, needing a repeat, or started. */
export const recordable = (t: Task) => t.status === 'not_started' || t.status === 'in_progress' || t.status === 'needs_repeat';
/** The requested task if it can take a recording, else the first one that can, else '' (nothing to record for). */
export function recordableTask(s: AppState, wanted?: string): string {
  const ok = s.tasks.filter(recordable);
  return ok.find((t) => t.id === wanted)?.id ?? ok.find((t) => t.type === 'hifz')?.id ?? ok[0]?.id ?? '';
}
export async function startRec() {
  if (get().liveMode) {
    const t = recordableTask(get(), get().rec.task);
    if (!t) return; // the screen explains there is no open task
    if (t !== get().rec.task) up('rec', { task: t });
  }
  media.discardRecorder();
  up('rec', { phase: 'requesting', secs: 0, demo: false });
  markInProgress();
  try {
    await media.startRecorder(finishRec);
    up('rec', { phase: 'recording', secs: 0 });
  } catch (e) {
    const name = (e as { name?: string })?.name ?? '';
    diag((e as Error)?.message === 'unsupported' ? 'recorder_unsupported' : ['NotAllowedError', 'SecurityError'].includes(name) ? 'mic_denied' : 'recorder_error',
      { step: 'start', error: e });
    up('rec', { phase: 'denied' });
  }
}
export function demoRec() { media.discardRecorder(); up('rec', { phase: 'recording', secs: 0, demo: true }); markInProgress(); }
export function pauseRec() { media.pauseRecorder(); up('rec', { phase: 'paused' }); }
export function resumeRec() { media.resumeRecorder(); up('rec', { phase: 'recording' }); }
export function stopRec() { if (!media.stopRecorder()) finishRec(); }
function finishRec() {
  const secs = get().rec.secs;
  const b = media.recording.blob;
  diag(secs < 3 || !b ? 'recording_empty' : 'recording_ok', { step: 'stop', secs, size: b?.size ?? 0, mime: media.recording.mime });
  if (secs < 3) up('rec', { phase: 'empty' });
  else {
    up('rec', { phase: 'review' }); set({ player: { key: 'rec', dur: secs, pos: 0, playing: false } });
    if (get().liveMode) void live.keepRecording(); // saved on the device before any upload is tried
  }
}
export function resetRec() {
  if (get().liveMode) void live.forgetRecording();
  media.discardRecorder(); up('rec', { phase: 'idle', secs: 0, restored: false, saved: false, mediaId: null, key: null, uploadId: null });
}
/** Simulated upload — progress is driven by tick(); nothing leaves the device. */
export function submitRec() {
  media.stopPlayback(); up('player', { playing: false });
  if (get().ds === 'offline') { up('rec', { phase: 'failed' }); return; }
  if (get().liveMode) { live.submitRecording(); return; }
  up('rec', { phase: 'uploading', prog: 0 });
}

/* ------------------------------------------------------------------ */
/* Mushaf                                                               */
/* ------------------------------------------------------------------ */
export async function loadSurah(n: number) {
  setM({ loading: true, error: false, errMsg: null, surah: n });
  try {
    const d = await fetchSurah(n);
    const m = get().m;
    if (m.surah === n) setM({ loading: false, data: d, from: Math.min(m.from, d.numberOfAyahs), to: Math.min(m.to, d.numberOfAyahs) });
  } catch (e) {
    // The server's message for `quran_unavailable` says the verified source isn't available.
    const code = (e as { code?: string }).code;
    setM({ loading: false, error: true, data: null, errMsg: code === 'quran_unavailable' ? (e as Error).message : null });
  }
}
export async function loadSurahList() {
  if (get().m.list) return;
  setM({ listErr: false });
  try { setM({ list: await fetchSurahList() }); }
  catch { setM({ listErr: true, list: Object.keys(SUR).map((k) => ({ n: +k, name: 'سورة ' + SUR[+k][0], c: SUR[+k][1] })) }); }
}
export function stopMushaf() { playToken++; media.stopMushafAudio(); setM({ playing: false, paused: false, cur: null, rep: 0 }); }

/** Each start of an ayah gets a token; events from an older element or an older start (a late `ended`, the rejected
 *  play() of a replaced source) are ignored, so a stale handler can never advance or stop the current recitation. */
let playToken = 0;

/** Play ayah `a` as its `rep`-th play (0 = first). The order after it comes from lib/recitation.ts, read from the
 *  store when the ayah ENDS (never from a stale closure), so changing ×3/×5/∞, the range or the loop applies at once.
 *  One <audio> element is reused for the whole chain (Android keeps one media session, also with the screen off). */
export function playAyah(a: number, rep: number, retried = false) {
  const m = get().m; media.stopPlayback();
  const token = ++playToken;
  const cfg = get().pub.ayah_audio; const rid = currentReciter(cfg)?.id ?? null;
  if (cfg?.provider === 'qf' && !hasSurahAudio(m.surah, rid)) {
    media.mushafAudio.el?.pause();
    if (retried) { stopMushaf(); toast('تعذّر تحميل التلاوة. تحقق من الاتصال.', 'alert'); return; }   // no retry loop
    // Normally fetched when the surah opens; if not yet, fetch now and start once the list is here.
    setM({ playing: true, paused: false, cur: a, rep });
    loadSurahAudio(m.surah, rid).then(() => { if (token === playToken && get().m.playing) playAyah(a, rep, true); })
      .catch((e) => { if (token !== playToken) return; stopMushaf(); toast(e instanceof ApiError ? e.message : 'تعذّر تحميل التلاوة. تحقق من الاتصال.', 'alert'); });
    return;
  }
  const src = ayahAudioUrl(m.surah, a, cfg, rid);
  if (!src) {
    stopMushaf();
    toast(cfg ? 'لا تتوفر تلاوة لهذه الآية.' : 'التلاوة الصوتية متوقفة حتى اعتماد مصدر مرخّص.', 'alert'); return;
  }
  let au = media.mushafAudio.el;
  if (!au) { au = new Audio(); media.mushafAudio.el = au; }
  const el = au;
  const live = () => token === playToken && media.mushafAudio.el === el;
  // An error stops the recitation (and says so) — it is never retried in a loop.
  const fail = () => { if (!live()) return; stopMushaf(); toast('تعذّر تشغيل الصوت. تحقق من الاتصال.', 'alert'); };
  el.onended = () => {
    if (!live()) return;
    const mm = get().m;
    const next = nextAfterEnded({ from: mm.from, to: mm.to, last: mm.data?.numberOfAyahs ?? mm.to, cur: mm.cur ?? a, rep: mm.rep,
      repeat: mm.repeat, loop: !!mm.loop, adv: mm.adv });
    if (next) playAyah(next.ayah, next.rep); else stopMushaf();
  };
  el.onerror = fail;
  // Paused by the phone (a call, the lock-screen control, headphones out): keep the place and the count.
  el.onpause = () => { if (live() && !el.ended && !get().m.paused) setM({ paused: true }); };
  el.onplay = () => { if (live() && get().m.paused) setM({ paused: false }); };
  if (el.src !== new URL(src, location.href).href) el.src = src; else el.currentTime = 0;   // same ayah again: from the start
  el.defaultPlaybackRate = m.rate; el.playbackRate = m.rate;   // a new source resets the rate to the default
  el.play().catch((e: unknown) => { if ((e as { name?: string })?.name !== 'AbortError') fail(); });
  setM({ playing: true, paused: false, cur: a, rep });
  mediaSession(a);
  if (rep === 0) document.getElementById('ayah-' + a)?.scrollIntoView({ block: 'center', behavior: 'smooth' });  // follow the reciter
}
/** Pause keeps the ayah, the position in it and the repetition count; resume carries on from there. */
export function pauseMushaf() {
  const el = media.mushafAudio.el; if (!get().m.playing) return;
  setM({ paused: true }); el?.pause();
}
export function resumeMushaf() {
  const m = get().m; const el = media.mushafAudio.el;
  if (!m.playing || m.cur == null) return;
  if (!el) { playAyah(m.cur, m.rep); return; }
  setM({ paused: false });
  el.play().catch(() => { if (get().m.paused === false) stopMushaf(); });
}
/** Lock-screen / notification controls on phones that support them (Android Chrome): play, pause, stop. */
function mediaSession(a: number) {
  const ms = typeof navigator !== 'undefined' ? navigator.mediaSession : undefined;
  if (!ms) return;
  try {
    const m = get().m;
    ms.metadata = new MediaMetadata({ title: `${m.data?.name ?? 'المصحف'} · الآية ${a}`, artist: currentReciter(get().pub.ayah_audio)?.name ?? 'الحلقة', album: 'الحلقة' });
    ms.setActionHandler('play', () => resumeMushaf());
    ms.setActionHandler('pause', () => pauseMushaf());
    ms.setActionHandler('stop', () => stopMushaf());
  } catch { /* not supported */ }
}
/** Switch reciter: remembered on this device; if a recitation is playing it carries on with the new reciter from the
 *  start of the same ayah, keeping the repetition count. */
export function setReciter(id: number) {
  const m = get().m; const was = m.playing && m.cur != null ? { a: m.cur, rep: m.rep, paused: !!m.paused } : null;
  saveReciter(id); setM({ reciterV: (get().m.reciterV ?? 0) + 1 });
  if (!was) { stopMushaf(); return; }
  playAyah(was.a, was.rep);
  if (was.paused) pauseMushaf();
}
/** Speed applies at once to the ayah playing now and to the next ones. */
export function setMushafRate(rate: number) { setM({ rate }); const el = media.mushafAudio.el; if (el) { el.defaultPlaybackRate = rate; el.playbackRate = rate; } }
export function jumpTo(raw: string | number) {
  const m = get().m; if (!m.data) return;
  const n = parseInt(String(raw), 10);
  if (!n || n < 1 || n > m.data.numberOfAyahs) { toast(`أدخل رقم آية بين 1 و ${m.data.numberOfAyahs}`, 'alert'); return; }
  setM({ flash: n });
  setTimeout(() => {
    const sc = document.getElementById('scr'), el = document.getElementById('ayah-' + n);
    if (sc && el) sc.scrollTop += el.getBoundingClientRect().top - sc.getBoundingClientRect().top - 140;
  }, 30);
  setTimeout(() => setM({ flash: null }), 2200);
}
/** Open a surah at an ayah (e.g. a bookmark in another surah) and bring that ayah into view. */
export async function openAt(surah: number, ayah: number) {
  set({ sheet: null }); stopMushaf();
  setM({ from: ayah, to: ayah });
  if (get().m.surah !== surah || !get().m.data) await loadSurah(surah);
  jumpTo(ayah);
}
export function pickSurah(x: SurahListItem) {
  set({ sheet: null }); stopMushaf();   // another surah: a fresh start, repetition count reset
  setM({ from: 1, to: Math.min(10, x.c), bookmark: null });
  loadSurah(x.n);
}

/* ------------------------------------------------------------------ */
/* Auth & onboarding (simulated)                                        */
/* ------------------------------------------------------------------ */
const EMAIL_RE = /^\S+@\S+\.\S+$/;
/** Sign-in identifier: an email, or a phone number (digits, spaces, +, dashes; Arabic digits too). */
export const PHONE_RE = /^[+\d٠-٩۰-۹][\d٠-٩۰-۹ ()-]{6,19}$/;
export function identifierError(v: string): string | null {
  if (!v) return 'أدخل البريد الإلكتروني أو رقم الهاتف';
  if (v.includes('@')) return EMAIL_RE.test(v) ? null : 'صيغة البريد الإلكتروني غير صحيحة';
  return PHONE_RE.test(v) ? null : 'اكتب بريدًا إلكترونيًا أو رقم هاتف صحيحًا';
}
/** The server enforces 10 (Django MinimumLengthValidator); the demo keeps the design's 8. */
export const PW_MIN = LIVE ? 10 : 8;
const DEMO_WRONG_ROLE = (want: Who, role: string) => want === 'teacher'
  ? `هذا الحساب لا يملك صلاحية المعلم؛ إنه حساب ${role === 'parent' ? 'ولي أمر' : 'طالب'}. اختر «${role === 'parent' ? 'ولي أمر' : 'طالب'}» ثم سجّل الدخول.`
  : role === 'teacher' ? 'هذا حساب معلم. اختر «معلم» ثم سجّل الدخول.' : 'هذا حساب ولي أمر. اختر «ولي أمر» ثم سجّل الدخول.';
export function doLogin() {
  const L = get().login; const e: Record<string, string> = {}; const raw = L.email.trim();
  const em = raw.includes('@') ? raw.toLowerCase() : raw;
  const bad = identifierError(em); if (bad) e.email = bad;
  else if (!LIVE && !em.includes('@')) e.email = 'الدخول برقم الهاتف متاح في التطبيق الحقيقي بعد تأكيد الرقم.';
  if (!L.pw) e.pw = 'أدخل كلمة المرور'; else if (!LIVE && L.pw.length < 6) e.pw = 'كلمة المرور 6 أحرف على الأقل';
  if (LIVE) { if (Object.keys(e).length) up('login', { errors: e }); else live.login(em, L.pw); return; }
  if (!e.email && ACCOUNTS[em] === 'admin') e.email = 'حساب الإدارة يدخل من بوابة الإدارة المنفصلة.';
  else if (!e.email && ACCOUNTS[em] && L.who !== 'parent' && ACCOUNTS[em] !== L.who) e.role = DEMO_WRONG_ROLE(L.who, ACCOUNTS[em]);
  else if (!e.email && !ACCOUNTS[em]) e.email = 'لا يوجد حساب بهذا البريد. جرّب أحد الحسابات التجريبية أدناه.';
  if (Object.keys(e).length) { up('login', { errors: e }); return; }
  up('login', { loading: true, errors: {} });
  setTimeout(() => {
    const role = ACCOUNTS[em]; up('login', { loading: false });
    reset(role === 'student' ? 'home' : role === 'teacher' ? 'tdash' : 'phome', role);
  }, 700);
}
export function doSignup() {
  const S = get().signup; const e: Record<string, string> = {}; const em = S.email.trim().toLowerCase();
  if (S.name.trim().length < 2) e.name = 'أدخل اسمك الكامل';
  if (!em) e.email = 'أدخل بريدك الإلكتروني'; else if (!EMAIL_RE.test(em)) e.email = 'صيغة البريد الإلكتروني غير صحيحة';
  else if (!LIVE && ACCOUNTS[em]) e.email = 'هذا البريد مسجّل بالفعل. سجّل الدخول بدلًا من ذلك.';
  if (S.pw.length < PW_MIN) e.pw = `استخدم ${PW_MIN} أحرف على الأقل`;
  if (!S.gender) e.gender = 'اختر: ذكر أو أنثى.';
  if (Object.keys(e).length) { up('signup', { errors: e }); return; }
  if (LIVE) { live.register(S.name.trim(), em, S.pw, S.gender as 'male' | 'female'); return; }
  const name = S.name.trim();
  set((s) => ({ user: { ...s.user, name, first: name.split(' ')[0], email: em }, signup: { ...s.signup, errors: {} }, ob: { ...s.ob, step: 0 } }));
  // Public sign-up only ever grants the student role.
  reset('onboard', 'student');
}
export function doForgot() {
  const em = get().forgot.email.trim();
  if (!EMAIL_RE.test(em)) { up('forgot', { errors: { email: em ? 'صيغة البريد الإلكتروني غير صحيحة' : 'أدخل بريدك الإلكتروني' } }); return; }
  if (LIVE) { live.forgot(em); return; }
  up('forgot', { sent: true, errors: {} });
}
export function obNext() {
  const o = get().ob;
  if (o.step === 0 && !o.level) { up('ob', { error: 'اختر مستواك للمتابعة' }); return; }
  if (o.step === 1 && !o.goal) { up('ob', { error: 'اختر هدفك اليومي للمتابعة' }); return; }
  if (o.step === 2 && !o.days.length) { up('ob', { error: 'اختر يومًا واحدًا على الأقل' }); return; }
  if (o.step < 2) { up('ob', { step: o.step + 1, error: null }); return; }
  if (LIVE) { live.finishOnboarding(o.level!, o.goal!, o.days, o.period); return; }
  set((s) => ({ user: { ...s.user, level: o.level!, goal: o.goal! } }));
  reset('home', 'student');
  toast(`تم إعداد خطتك. مرحبًا بك في ${BRAND.ar}`);
}
export async function logout() {
  const r = get().role; const who: Who = r === 'teacher' || r === 'parent' ? r : 'student'; // back to this account's sign-in
  set({ sheet: null });
  // Live mode: the sign-in screen appears only after the server has ended the session, so reopening or
  // refreshing right away cannot restore the old account.
  if (LIVE) await live.logout();
  reset('login', null, { login: { email: '', pw: '', show: false, errors: {}, loading: false, parent: who === 'parent', who } });
}
/** The sign-in's role choice. */
export function chooseWho(who: Who) {
  up('login', { who, parent: who === 'parent', errors: {} });
}
/** `#/parent`, `#/teacher`, `#/student` links (setup emails, bookmarks): open that sign-in. A signed-in session is unaffected. */
let openedForSignIn = false; // opened from a sign-in link: after the splash, straight to that sign-in (no intro)
export function parentLoginEntry(who: Who = 'parent') {
  chooseWho(who); openedForSignIn = true;
  const sc = get().screen;
  if (sc === 'intro' || sc === 'login' || sc === 'signup' || sc === 'forgot') set({ screen: 'login', stack: [], params: {} });
}
const CHILD_KEY = 'halqa.parent.child';
/** The parent's selected child is remembered on this device (an id only; every request is still checked server-side). */
export function pickChild(id: string) {
  set({ child: id });
  try { localStorage.setItem(CHILD_KEY, id); } catch { /* storage unavailable */ }
}
export function rememberedChild(): string | null {
  try { return localStorage.getItem(CHILD_KEY); } catch { return null; }
}

/* ------------------------------------------------------------------ */
/* Booking (simulated persistence)                                      */
/* ------------------------------------------------------------------ */
const markSlot = (avail: Availability, t: string, day: number, h: number, taken: boolean): Availability =>
  ({ ...avail, [t]: avail[t].map((d, i) => (i === day ? d.map((x) => (x.h === h ? { ...x, taken } : x)) : d)) });

const firstOpenTask = () => get().tasks.find((t) => t.status !== 'reviewed' && t.status !== 'submitted')?.id ?? null;
export function openTeacher(teacherId: string, types: string[], firstDay: number, makeup: number | null = null) {
  set({ bk: { t: teacherId, type: types[0], day: firstDay, h: null, note: '', task: LIVE ? firstOpenTask() : 'k1', error: null, resched: null, loading: false, busy: false, key: null, makeup } });
  go('teacher', { id: teacherId });
  if (LIVE) live.loadSlots(teacherId);
}
function bookingDone(id: string) {
  // Drop teacher + review screens from history so "back" from confirmation lands where booking started.
  set((st) => ({ ...leave(), screen: 'bkdone', params: { id }, stack: st.stack.slice(0, Math.max(0, st.stack.length - 2)) }));
  scrollTop();
}
export function confirmBooking() {
  const s = get(); const b = s.bk;
  if (b.h === null || b.busy) return;
  if (LIVE) { live.confirm().then((id) => { if (id) bookingDone(id); }); return; }
  if (s.sim.slotTaken) {
    set({ bk: { ...b, error: 'لم يعد هذا الموعد متاحًا؛ حجزه طالب آخر قبل قليل. اختر موعدًا آخر.' }, avail: markSlot(s.avail, b.t, b.day, b.h, true), sim: { ...s.sim, slotTaken: false } });
    return;
  }
  let id: string;
  let sessions = [...s.sessions];
  if (b.resched) {
    id = b.resched;
    sessions = sessions.map((x) => (x.id === id ? { ...x, day: b.day, h: b.h!, type: b.type } : x));
  } else {
    id = 's' + Date.now();
    sessions.push({ id, t: b.t, day: b.day, h: b.h, type: b.type, dur: b.type === 'جماعية' ? 60 : 45, status: 'confirmed', task: b.task, note: b.note });
  }
  set({ sessions, avail: markSlot(s.avail, b.t, b.day, b.h, true) });
  bookingDone(id);
}
/** Students never cancel a session; they ask to be excused and the teacher decides (owner decision 23 Oct 2026). */
export async function requestExcuse(x: Session, reason: string): Promise<string | null> {
  if (LIVE) return live.requestExcuse(x.id, reason);
  set((st) => ({ sessions: st.sessions.map((y) => (y.id === x.id ? { ...y, excuse: { status: 'pending', reason }, canExcuse: false } : y)) }));
  toast('أُرسل الاعتذار إلى معلمك');
  return null;
}
export function rescheduleSession(x: Session) {
  set({ bk: { t: x.t, type: x.type, day: x.day || 0, h: null, note: '', task: x.task, error: null, resched: x.id, loading: false, busy: false, key: null, makeup: null } });
  go('teacher', { id: x.t });
  if (LIVE) live.loadSlots(x.t);
}

/* ------------------------------------------------------------------ */
/* Teacher review                                                       */
/* ------------------------------------------------------------------ */
export interface ReviewItem {
  id: string; taskId?: string; student: string; sid: string; title: string; range: string; dur: number; url?: string | null; at: string;
  status: 'submitted' | 'reviewed'; surah?: number; from?: number; to?: number;
}
/** All submissions visible to the teacher: Yousef's live tasks + other demo students. Pending first. */
export function selectReviews(s: AppState): ReviewItem[] {
  if (s.liveMode) return s.reviews ?? [];
  const mine: ReviewItem[] = s.tasks.filter((t) => t.status === 'submitted' || t.status === 'reviewed').map((t) => ({
    id: 'y-' + t.id, taskId: t.id, student: 'يوسف أحمد', sid: 'u1', title: t.title, range: rangeL(t),
    dur: s.recs[t.id]?.dur || 120, url: s.recs[t.id]?.url, at: t.at || 'أمس', status: t.status as 'submitted' | 'reviewed',
  }));
  const all = [...mine, ...s.others];
  return [...all.filter((r) => r.status === 'submitted'), ...all.filter((r) => r.status === 'reviewed')];
}
export function openReview(rid: string) {
  discardVoiceNote(); // a note recorded for another submission never carries over
  set({ rv: { rid, notes: [], ratings: { hifz: 0, tajweed: 0, fluency: 0 }, decision: 'approve', needs: '', general: '', voice: null, voiceRec: false, voiceSecs: 0, draft: null, errors: {} } });
  go('treview', { rid });
}
export function sendReview() {
  const s = get(); const v = s.rv!; const e: Record<string, string> = {};
  (['hifz', 'tajweed', 'fluency'] as const).forEach((k) => { if (!v.ratings[k]) e[k] = 'اختر درجة'; });
  if (v.decision === 'redo' && !v.needs.trim()) e.needs = 'حدّد ما يحتاج الطالب إلى إعادته';
  if (Object.keys(e).length) { up('rv', { errors: e }); toast('أكمل الحقول المطلوبة قبل الإرسال', 'alert'); return; }
  const r = selectReviews(s).find((x) => x.id === v.rid)!;
  if (LIVE) { live.sendFeedback(v, r); return; }
  if (r.taskId) {
    const taskId = r.taskId;
    set((st) => ({
      tasks: st.tasks.map((t) => (t.id === taskId ? { ...t, status: 'reviewed' } : t)),
      fb: { ...st.fb, [taskId]: {
        teacher: 't1', date: 'اليوم', dur: r.dur, scores: { ...v.ratings }, decision: v.decision,
        notes: [...v.notes].sort((a, b) => a.t - b.t), voice: v.voice, general: v.general.trim() || '—', needs: v.needs.trim() || 'لا يوجد',
        next: v.decision === 'approve' ? 'انتقل إلى النطاق التالي في خطتك.' : 'أعد تسجيل المواضع المحددة وأرسلها للمعلم.',
      } },
    }));
  } else set((st) => ({ others: st.others.map((o) => (o.id === r.id ? { ...o, status: 'reviewed' } : o)) }));
  back();
  toast(`أُرسل التقييم إلى ${r.student}`);
}
/** Demo panel: pretend the teacher reviewed the latest submission. */
export function simEval() {
  const s = get();
  const t = s.tasks.find((x) => x.status === 'submitted' && x.id === 'k1') || s.tasks.find((x) => x.status === 'submitted');
  if (!t) { toast('لا يوجد تسليم بانتظار التقييم', 'alert'); return; }
  const dur = s.recs[t.id]?.dur || 120;
  set((st) => ({
    tasks: st.tasks.map((x) => (x.id === t.id ? { ...x, status: 'reviewed' } : x)),
    fb: { ...st.fb, [t.id]: {
      teacher: 't1', date: 'اليوم', dur, scores: { hifz: 4, tajweed: 4, fluency: 3 }, decision: 'approve',
      notes: [{ t: Math.min(8, dur * 0.3), text: 'بداية موفقة، انتبه لإظهار الغنّة.' }, { t: Math.min(dur - 1, dur * 0.7), text: 'تردّد هنا، راجع هذا الموضع.' }],
      voice: 28, general: 'حفظ جيد ومستقر، والطلاقة تتحسن مع التكرار.', needs: 'الآيات 6–8', next: 'راجع الآيات 6–8 ثم انتقل للنطاق التالي.',
    } },
  }));
  toast(`وصل تقييم المعلم: ${t.title}`, 'bell');
}

/* ------------------------------------------------------------------ */
/* Assignment                                                           */
/* ------------------------------------------------------------------ */
export function openAssign(sid?: string, opts: { fixed?: boolean; circle?: AssignForm['circle'] } = {}) {
  set({ af: { sid: sid || (LIVE ? get().students[0]?.id ?? '' : 'u1'), type: 'hifz', s: '67', from: '', to: '', due: 'tomorrow', time: '21:00', instr: '', needRec: true, errors: {},
    fixed: !!opts.fixed, circle: opts.circle, title: '' } });
  go('tassign');
}
export function sendAssign() {
  const f = get().af!; const e: Record<string, string> = {}; const max = ayahCount(+f.s);
  const a = parseInt(f.from, 10), b = parseInt(f.to, 10);
  if (!max) e.from = 'اختر السورة';
  else if (!a || a < 1) e.from = 'أدخل رقم آية البداية'; else if (a > max) e.from = `السورة تحتوي ${max} آية فقط`;
  if (!max) { /* the surah error above is enough */ } else if (!b || b < 1) e.to = 'أدخل رقم آية النهاية'; else if (b > max) e.to = `السورة تحتوي ${max} آية فقط`; else if (a && b < a) e.to = 'يجب أن تكون النهاية بعد البداية';
  if (Object.keys(e).length) { up('af', { errors: e }); return; }
  if (LIVE) { if (f.circle || f.sid) void live.createAssignment(f); else toast('لا يوجد طلاب مرتبطون بك بعد', 'alert'); return; }
  const stu = STUDENTS.find((x) => x.id === f.sid)!;
  const due = { today: 'اليوم، 9:00 م', tomorrow: 'غدًا، 9:00 م', in3: 'الأربعاء 14 أكتوبر', week: 'الأحد 18 أكتوبر' }[f.due];
  const name = surahLabel(+f.s);
  // Only the demo student (u1) has a live plan; others are summary-only demo rows.
  if (f.sid === 'u1') {
    const task: Task = {
      id: 'k' + Date.now(), type: f.type, title: f.type === 'tajweed' ? 'تجويد: سورة ' + name : `${typeL(f.type)} سورة ${name}`,
      s: +f.s, from: a, to: b, due, status: 'not_started', instr: f.instr.trim() || 'لا توجد توجيهات إضافية.', isNew: true,
    };
    set((s) => ({ tasks: [task, ...s.tasks] }));
  }
  back();
  toast(`أُرسل الواجب إلى ${stu.name}`);
}

/* ------------------------------------------------------------------ */
/* Quiz                                                                 */
/* ------------------------------------------------------------------ */
export function startQuiz(id: string) {
  set({ quiz: { id, phase: 'intro', idx: 0, ans: {}, rec: false, submitted: false } });
  go('quiz');
}
export const quizUnanswered = (q: NonNullable<AppState['quiz']>) =>
  QUIZ.filter((x, i) => (x.rec ? !q.rec : q.ans[i] === undefined)).length;
