/** CSV cells built in the browser (OWASP CSV injection), the same rule as backend apps/core/csvsafe.py: a value that
 *  starts with = + - @ (or a tab/CR) is kept as text with a leading apostrophe, so Excel never evaluates it. */
const FORMULA = /^[=+\-@\t\r]/;

export const safeText = (v: unknown): string => {
  const s = String(v ?? '');
  return FORMULA.test(s) ? `'${s}` : s;
};

/** One quoted, escaped CSV cell. */
export const csvCell = (v: unknown): string => `"${safeText(v).replace(/"/g, '""')}"`;
