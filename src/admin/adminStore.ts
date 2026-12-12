import { create } from 'zustand';
import {
  ADMIN_EMAIL, initialBookings, initialCircles, initialContent, initialSettings, initialSubs, initialTeachers, initialUsers,
  type AdminCircle, type AdminContent, type AdminSettings, type AdminUser, type Status, type UserRole,
} from './adminData';
import { DEMO_PASSWORD } from '@/data/demo';
import { LIVE, ApiError, resetCsrf, setSignedOutGate } from '@/api/client';
import { canAutoEnter, restoreOutcome, retryDelay, signedOutGate } from '@/lib/authSession';
import * as E from '@/api/endpoints';
import { identifierError } from '@/store/store';

/** Sidebar sections, in the order the brief lists them. */
export type Section = 'overview' | 'students' | 'teachers' | 'parents' | 'circles' | 'bookings' | 'lectures' | 'quizzes' | 'subs' | 'settings' | 'admins' | 'excuses' | 'teacherRequests' | 'reports' | 'support' | 'adhkar' | 'activity';
export type Dialog =
  | { kind: 'link'; id: number; approve: boolean }
  | { kind: 'user'; id: number | null; role: UserRole }
  | { kind: 'circle'; id: number | null }
  | { kind: 'content'; id: number | null; ckind: 'lecture' | 'quiz' }
  | { kind: 'student'; id: number }
  | { kind: 'teacher'; id: number }
  | { kind: 'confirm'; title: string; body: string; ok: string; onOk: () => void }
  | null;

const SECTIONS: Section[] = ['overview', 'students', 'teachers', 'parents', 'circles', 'bookings', 'lectures', 'quizzes', 'subs', 'settings', 'admins', 'excuses', 'teacherRequests', 'reports', 'support', 'adhkar', 'activity'];

/** What each section needs (the server checks every request; this only hides what would be refused). */
export const SECTION_PERM: Partial<Record<Section, string[]>> = {
  students: ['users.view'], teachers: ['teachers.view'], parents: ['parents.view'], bookings: ['bookings.view'],
  // «الحلقات» gathers circles, lectures, the schedule, bookings and excuses (owner request 3 Dec 2026): any of them opens it.
  circles: LIVE ? ['circles.view', 'sessions.view', 'bookings.view', 'courses.view', 'excuses.review'] : ['circles.view'], activity: ['activity.view'],
  lectures: ['courses.view'], quizzes: ['courses.view'], settings: ['settings.view', 'audit.view'], admins: ['admins.manage'], excuses: ['excuses.review'], teacherRequests: ['teachers.view'], reports: ['analytics.view'], support: ['support.view'], adhkar: ['adhkar.view'],
};
/** The signed-in admin's permissions (owners hold every permission). Demo mode: everything. */
export function can(perm: string): boolean {
  const a = get().me?.admin_access;
  return !a ? !get().me : a.permissions.includes(perm);
}
/** Mirrors the server's bulk-action map (admin_access.py); hides buttons the server would refuse. */
const USER_ACTIONS: Record<string, string> = { activate: 'users.suspend', suspend: 'users.suspend', archive: 'users.archive', delete: 'users.delete_permanent',
  approve: 'teachers.approve', unapprove: 'teachers.approve', assign_teacher: 'teachers.assign', enroll: 'courses.manage', notify: 'notifications.send',
  move_to_circle: 'circles.manage', resend_setup: 'invitations.send' };
const BULK_WRITE: Record<string, string> = { tests: 'quizzes.manage', questions: 'quizzes.manage', courses: 'courses.manage', lessons: 'lessons.manage',
  enrollments: 'courses.manage', circles: 'circles.manage', bookings: 'bookings.manage', sessions: 'sessions.manage' };
export function canBulk(resource: string, action: string): boolean {
  const p = resource === 'users' ? USER_ACTIONS[action] : BULK_WRITE[resource];
  return !!p && can(p);
}
/** Sidebar badges re-read their counts when this event fires (after a delete, without reloading the page). */
export const COUNTS_EVENT = 'halqa:admin-counts';
export const refreshCounts = () => { try { window.dispatchEvent(new Event(COUNTS_EVENT)); } catch { /* not in a browser */ } };
/** Irreversible actions and admin changes ask for a current authenticator code (when two-step verification is on). */
export const needsFreshOtp = () => !!get().me?.mfa_enabled;
export function canSection(sec: Section): boolean {
  const need = SECTION_PERM[sec];
  return !need || need.some(can);
}
// A tapped admin notice while this portal is already open: the service worker asks this window to go to the section.
if (typeof navigator !== 'undefined' && navigator.serviceWorker) {
  navigator.serviceWorker.addEventListener('message', (e: MessageEvent) => {
    const d = e.data as { type?: string; url?: string } | null;
    if (d?.type === 'halqa:navigate' && typeof d.url === 'string' && /^\/admin\/#\/admin\/[A-Za-z]+$/.test(d.url)) window.location.hash = d.url.slice('/admin/'.length);
  });
}

/** `#/admin/<section>?…` → the section (list filters after `?` belong to that section's screen). */
export function sectionFromHash(): Section | null {
  const m = window.location.hash.match(/^#\/admin\/([A-Za-z]+)/);
  // The old «المحاضرات» and «الجلسات والحجوزات» addresses (bookmarks, notices) open their tab in «الحلقات».
  const moved = LIVE ? OLD_TO_HUB[m?.[1] ?? ''] : undefined;
  if (moved) {
    window.history.replaceState(null, '', `#/admin/circles?${moved}`);
    return 'circles';
  }
  return m && SECTIONS.includes(m[1] as Section) ? (m[1] as Section) : null;
}
export const OLD_TO_HUB: Record<string, string> = { lectures: 'tab=circles&sub=lectures', bookings: 'tab=bookings' };

const initial = () => ({
  authed: false,
  /** Live mode: the signed-in admin as the server reports it; `restoring` while the session is checked. */
  me: null as E.Me | null,
  restoring: LIVE,
  login: { email: '', pw: '', otp: '', needOtp: false, trust: true, errors: {} as Record<string, string | null>, loading: false },
  sec: (sectionFromHash() ?? 'overview') as Section,
  q: '', f: 'all' as 'all' | Status, extra: 'all', page: 1,
  toast: null as string | null,
  dialog: null as Dialog,
  users: initialUsers(),
  teachers: initialTeachers(),
  content: initialContent(),
  subs: initialSubs(),
  circles: initialCircles(),
  bookings: initialBookings(),
  settings: initialSettings(),
});
export type AdminState = ReturnType<typeof initial>;
export const useAdmin = create<AdminState>(() => initial());
const set = useAdmin.setState; const get = useAdmin.getState;
export const setAdmin = set;
export const closeDialog = () => set({ dialog: null });

export const PAGE_SIZE = 10;

let toastTimer: ReturnType<typeof setTimeout> | undefined;
export function toast(m: string) {
  clearTimeout(toastTimer); set({ toast: m });
  toastTimer = setTimeout(() => set({ toast: null }), 2600);
}

export function goSection(sec: Section, fromHistory = false) {
  if (LIVE && OLD_TO_HUB[sec]) {   // merged into «الحلقات»
    window.history.pushState(null, '', `#/admin/circles?${OLD_TO_HUB[sec]}`);
    set({ sec: 'circles', q: '', f: 'all', extra: 'all', page: 1, dialog: null });
    return;
  }
  const same = get().sec === sec;
  set({ sec, q: '', f: 'all', extra: 'all', page: 1, dialog: null });
  // The section lives in the URL so refresh and back/forward return to it (filters follow after `?`).
  if (!fromHistory && window.location.hash !== `#/admin/${sec}`) {
    window.history.pushState(null, '', `#/admin/${sec}`);
    // Tapping the section you are in returns it to its start (tab and filters live in the address).
    if (same) window.dispatchEvent(new PopStateEvent('popstate'));
  }
  window.scrollTo({ top: 0 });
}

export type ListKey = 'users' | 'teachers' | 'content' | 'subs' | 'circles' | 'bookings';
export function setStatus(list: ListKey, id: number, st: Status, msg: string) {
  set((s) => ({ [list]: (s[list] as { id: number; st: Status }[]).map((x) => (x.id === id ? { ...x, st } : x)), dialog: null }) as Partial<AdminState>);
  toast(msg);
}
export const confirmAction = (title: string, body: string, ok: string, onOk: () => void) => set({ dialog: { kind: 'confirm', title, body, ok, onOk } });

const NET = 'تعذّر الاتصال بالخادم. تحقق من الإنترنت وحاول مرة أخرى.';

/** The portal session ended while the portal was open (7 days unused, signed out elsewhere, access removed): one move
 *  to the sign-in form, however many requests answered 401 at once. */
const gate = signedOutGate(() => {
  resetCsrf();
  set({ ...initial(), restoring: false, login: { ...initial().login, errors: { form: 'انتهت جلستك. سجّل الدخول مرة أخرى.' } } });
});
setSignedOutGate(gate);

/** Live mode: restore an existing server session (admins only) after a refresh. Only the server saying "no session"
 *  shows the sign-in form as signed out; offline, the check is repeated (and the form is never cleared or replaced
 *  while the admin is typing). */
export async function adminRestore(attempt = 0): Promise<void> {
  if (!LIVE) return;
  try {
    const u = await E.me();
    if (get().authed) return;
    const L = get().login;
    if (attempt > 0 && !canAutoEnter('login', { email: L.email, pw: L.pw, loading: L.loading })) return; // C4
    // A teacher with admin access («معلم + إدارة») keeps role «teacher»; the portal session gives the admin access.
    if (u.role === 'admin' || (u.admin_access?.teacher_admin && u.admin_access.active)) { gate.arm(); set({ authed: true, me: u, restoring: false }); }
    else set({ restoring: false, login: { ...get().login, errors: { email: 'أنت مسجّل الدخول بحساب ليس للإدارة. سجّل الدخول بحساب الإدارة للمتابعة.' } } });
  } catch (e) {
    if (restoreOutcome(e instanceof ApiError ? e.status : 0) === 'out') { set({ restoring: false }); return; }
    if (attempt === 0) set({ restoring: false, login: { ...get().login, errors: { form: NET } } });
    if (attempt < 12) {
      const again = () => { clearTimeout(t); window.removeEventListener('online', again); void adminRestore(attempt + 1); };
      const t = setTimeout(again, retryDelay(attempt));
      window.addEventListener('online', again);
    }
  }
}

/** Live mode: real admin sign-in (POST admin/auth/login), with the two-step code when the account has it on. */
async function adminLoginLive() {
  const L = get().login; const e: Record<string, string> = {}; const raw = L.email.trim();
  const em = raw.includes('@') ? raw.toLowerCase() : raw; // an email or a verified phone number (two-step code still required)
  const bad = identifierError(em); if (bad) e.email = bad;
  if (!L.pw) e.pw = 'أدخل كلمة المرور';
  if (L.needOtp && !/^\d{6}$/.test(L.otp.trim())) e.otp = 'أدخل الرمز المكوّن من 6 أرقام';
  if (Object.keys(e).length) { set({ login: { ...L, errors: e } }); return; }
  set({ login: { ...L, errors: {}, loading: true } });
  try {
    const trust = L.needOtp && L.trust;
    const r = await E.adminLogin(em, L.pw, L.otp.trim(), trust);
    resetCsrf(); // Django rotates the CSRF token on sign-in
    gate.arm();
    set({ authed: true, me: r.user, login: initial().login });
    if (trust && r.trusted_device) toast('تم تذكّر هذا الجهاز لمدة 30 يومًا');
  } catch (err) {
    const x = err as ApiError; const cur = get().login;
    if (x.code === 'mfa_required') { set({ login: { ...cur, loading: false, needOtp: true, errors: {} } }); return; }
    const where = x.code === 'mfa_invalid' ? 'otp' : x.code === 'bad_credentials' ? 'pw'
      : ['not_admin', 'account_suspended', 'account_pending'].includes(x.code) ? 'email' : null;
    const m = x.status === 0 || x.code === 'network' ? NET : x.status === 429 ? 'محاولات كثيرة. انتظر دقيقة ثم حاول مرة أخرى.' : x.message;
    set({ login: { ...cur, loading: false, otp: where === 'otp' ? '' : cur.otp, errors: where ? { [where]: m } : { form: m } } });
  }
}

/** Separate admin sign-in: the real backend in live mode, a local simulation in demo mode. */
export function adminLogin() {
  if (LIVE) { void adminLoginLive(); return; }
  const L = get().login; const e: Record<string, string> = {}; const em = L.email.trim().toLowerCase();
  if (!em) e.email = 'أدخل البريد الإلكتروني'; else if (!/^\S+@\S+\.\S+$/.test(em)) e.email = 'صيغة البريد الإلكتروني غير صحيحة';
  else if (em !== ADMIN_EMAIL) e.email = 'هذا الحساب لا يملك صلاحية الدخول إلى لوحة الإدارة.';
  if (!L.pw) e.pw = 'أدخل كلمة المرور'; else if (!e.email && L.pw !== DEMO_PASSWORD) e.pw = 'كلمة المرور غير صحيحة';
  if (Object.keys(e).length) { set({ login: { ...L, errors: e } }); return; }
  set({ login: { ...L, errors: {}, loading: true } });
  setTimeout(() => set({ authed: true, login: initial().login }), 600);
}
export async function adminLogout() {
  gate.disarm(); // the 401s that follow a deliberate sign-out are expected
  if (LIVE) { try { await E.logout(); } catch { /* already signed out */ } resetCsrf(); }
  set({ ...initial(), restoring: false }); // clears every piece of admin data held in memory
}

/** Two-step verification setup for the signed-in admin (live mode). */
export const mfaStart = () => E.mfaSetup();
export async function mfaFinish(otp: string) {
  await E.mfaConfirm(otp);
  const me = get().me; if (me) set({ me: { ...me, mfa_enabled: true } });
}

export function saveLink(id: number, teacher: string | null, parent: string | null, children: string[], approve: boolean) {
  const u = get().users.find((x) => x.id === id)!;
  set((s) => ({
    users: s.users.map((x) => {
      if (x.id === id) return { ...x, teacher, parent, children, st: approve ? 'active' : x.st };
      // Keep both sides of a parent ↔ child link in sync.
      if (u.role === 'ولي أمر' && x.role !== 'ولي أمر') {
        if (children.includes(x.name)) return { ...x, parent: u.name };
        if (x.parent === u.name) return { ...x, parent: null };
      }
      if (u.role !== 'ولي أمر' && x.role === 'ولي أمر') {
        const has = x.children.includes(u.name);
        if (x.name === parent && !has) return { ...x, children: [...x.children, u.name] };
        if (x.name !== parent && has) return { ...x, children: x.children.filter((c) => c !== u.name) };
      }
      return x;
    }),
    dialog: null,
  }));
  toast(approve ? `تم اعتماد ${u.name} وربط الحساب` : `تم تحديث ربط ${u.name}`);
}

export function saveUser(id: number | null, data: Pick<AdminUser, 'name' | 'role' | 'email'> & { level?: string }) {
  if (id === null) {
    const nu: AdminUser = { id: Date.now(), ...data, teacher: null, parent: null, children: [], st: 'active', joined: 'أكتوبر 2026' };
    set((s) => ({ users: [nu, ...s.users], dialog: null, q: '', f: 'all', extra: 'all', page: 1 }));
    toast(`أُضيف ${data.name}. اربطه من «تعديل الربط».`);
  } else {
    set((s) => ({ users: s.users.map((x) => (x.id === id ? { ...x, ...data } : x)), dialog: null }));
    toast('حُفظت التعديلات');
  }
}

export function saveCircle(id: number | null, data: Omit<AdminCircle, 'id' | 'st'>) {
  const st: Status = data.members >= data.capacity ? 'full' : 'active';
  if (id === null) {
    set((s) => ({ circles: [{ id: Date.now(), ...data, st: 'draft' }, ...s.circles], dialog: null }));
    toast(`أُنشئت «${data.name}» كمسودة. انشرها لتظهر للطلاب.`);
  } else {
    set((s) => ({ circles: s.circles.map((x) => (x.id === id ? { ...x, ...data, st: x.st === 'draft' || x.st === 'off' ? x.st : st } : x)), dialog: null }));
    toast('حُفظت الحلقة');
  }
}

export function saveContent(id: number | null, data: Omit<AdminContent, 'id' | 'st'>) {
  if (id === null) {
    set((s) => ({ content: [{ id: Date.now(), ...data, st: 'draft' }, ...s.content], dialog: null }));
    toast('حُفظ كمسودة');
  } else {
    set((s) => ({ content: s.content.map((x) => (x.id === id ? { ...x, ...data } : x)), dialog: null }));
    toast('حُفظت التعديلات');
  }
}

export function saveSettings(v: AdminSettings) { set({ settings: v }); toast('حُفظت الإعدادات وطُبّقت على المنصة (تجريبي)'); }
