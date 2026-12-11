/** Whether the minute inbox poll (unread count + assignment changes) should run now (M7): only for a signed-in learner
 *  whose app is on screen. A hidden tab or a backgrounded installed app makes no requests; when it becomes visible
 *  again the `visibilitychange` handler polls at once, so nothing is missed. */
export const shouldPoll = (role: string | null | undefined, visibility: string | undefined): boolean =>
  !!role && role !== 'admin' && (visibility === undefined || visibility === 'visible');
