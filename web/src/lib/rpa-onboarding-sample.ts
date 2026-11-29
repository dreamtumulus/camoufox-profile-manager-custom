/**
 * Sample data for the RPA onboarding page, for the parts that are not connected yet.
 *
 * The connection to the platform and its systems are real. The profiles and
 * the records are not: nothing here comes from this installation's profiles,
 * and no account in it exists. `iwz` is ClaudeGateway's code on the platform,
 * so the sample rows say something about the one system there is today.
 * Addresses are documentation addresses and every email is under example.test.
 * When the server routes exist, the page reads them instead and this file goes.
 *
 */
import type { OnboardingRecord, ScopeGroup, ScopeRow } from './rpa-onboarding'

const ROWS: Omit<ScopeRow, 'group'>[][] = [
  [
    { profile_id: 'sample-019', name: '德国住宅9-019', email: 'mia.keller@example.test', exit_ip: '203.0.113.19', onboarded: ['iwz'] },
    { profile_id: 'sample-018', name: '德国住宅9-018', email: 'jonas.weber@example.test', exit_ip: '203.0.113.18', onboarded: [] },
    { profile_id: 'sample-017', name: '德国住宅9-017', email: 'lena.fischer@example.test', exit_ip: '203.0.113.17', onboarded: [] },
    { profile_id: 'sample-016', name: '德国住宅9-016', email: 'paul.schmidt@example.test', exit_ip: null, onboarded: [] },
  ],
  [
    { profile_id: 'sample-032', name: '英国住宅3-032', email: 'amy.turner@example.test', exit_ip: '198.51.100.32', onboarded: ['iwz'] },
    { profile_id: 'sample-031', name: '英国住宅3-031', email: 'tom.hughes@example.test', exit_ip: '198.51.100.31', onboarded: [] },
  ],
]

export const SAMPLE_GROUPS: ScopeGroup[] = [
  { id: 'de9', name: '德国住宅9', size: ROWS[0].length },
  { id: 'uk3', name: '英国住宅3', size: ROWS[1].length },
]

export const SAMPLE_ROWS: ScopeRow[] = ROWS.flatMap((rows, index) => rows.map(row => ({ ...row, group: SAMPLE_GROUPS[index].id })))

const LATEST: OnboardingRecord[] = [
  { at: '2026-11-29T20:12:00', profile: '德国住宅9-018', email: 'jonas.weber@example.test', system: 'iwz', order: 'IWZ-ACC-20261129-000123', result: 'done' },
  { at: '2026-11-29T19:48:00', profile: '德国住宅9-017', email: 'lena.fischer@example.test', system: 'iwz', order: 'IWZ-ACC-20261129-000122', result: 'unknown' },
  { at: '2026-11-29T19:31:00', profile: '德国住宅9-016', email: 'paul.schmidt@example.test', system: 'iwz', order: 'IWZ-ACC-20261129-000121', result: 'failed' },
  { at: '2026-11-29T18:05:00', profile: '德国住宅9-019', email: 'mia.keller@example.test', system: 'iwz', order: 'IWZ-ACC-20261129-000118', result: 'done' },
  { at: '2026-11-28T16:40:00', profile: '英国住宅3-032', email: 'amy.turner@example.test', system: 'iwz', order: 'IWZ-ACC-20261128-000064', result: 'done' },
]

/** Earlier records, one every seven minutes going back, so the drawer has more than one page to show. */
const EARLIER: OnboardingRecord[] = Array.from({ length: 250 }, (_, index) => {
  const at = new Date(Date.UTC(2026, 10, 28, 16, 30) - index * 7 * 60_000)
  const row = SAMPLE_ROWS[index % SAMPLE_ROWS.length]
  const day = at.toISOString().slice(0, 10).replaceAll('-', '')
  return {
    at: at.toISOString().slice(0, 19),
    profile: row.name,
    email: row.email,
    system: 'iwz',
    order: `IWZ-ACC-${day}-${String(400 - index).padStart(6, '0')}`,
    result: index % 11 === 5 ? 'failed' : 'done',
  }
})

/** Every onboarding so far, newest first, whatever the system and the scope. */
export const SAMPLE_RECORDS: OnboardingRecord[] = [...LATEST, ...EARLIER]
