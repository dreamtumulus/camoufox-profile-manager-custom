/**
 * Sample data for the RPA onboarding page, until the page is connected.
 *
 * The page is built ahead of its function: nothing here comes from the RPA
 * platform or from this installation's profiles, and no account in it exists.
 * Addresses are documentation addresses and every email is under example.test.
 * When the server routes exist, the page reads them instead and this file goes.
 *
 * Every label and value that is a sentence is an English source string for the catalogs.
 */
import type { OnboardingRecord, RpaConnection, RpaSystem, ScopeGroup, ScopeRow } from './rpa-onboarding'

export const SAMPLE_CONNECTION: RpaConnection = {
  saved: true,
  url: 'http://127.0.0.1:18000',
  preview: 'rpa_1a2b3c4d…Wx9z',
  refused: false,
}

export const SAMPLE_SYSTEMS: RpaSystem[] = [
  {
    code: 'iwz',
    name: 'ClaudeGateway',
    open: true,
    queued: 0,
    params: [],
    // What the platform's ClaudeGateway flow does with every account; none of it can be set by a caller.
    fixed: [
      { label: 'Authentication', value: 'OAuth + Anthropic', literal: true },
      { label: 'Outbound proxy', value: 'Automatic' },
      { label: 'Template', value: 'General slow template' },
      { label: 'Group', value: 'default', literal: true },
      { label: 'Account name', value: 'Left empty; ClaudeGateway detects it' },
    ],
  },
  {
    // A system with parameters, to show what one looks like. The platform has none yet.
    code: 'oneday',
    name: '1DayAPI',
    open: true,
    queued: 0,
    params: [
      { key: 'node', label: 'Exit node', type: 'select', required: true, options: ['worker-01', 'worker-02'] },
      { key: 'concurrency', label: 'Concurrency limit', type: 'number', hint: 'Leave empty for the platform default.' },
      { key: 'note', label: 'Notes', type: 'text' },
    ],
    fixed: [{ label: 'Credentials', value: 'Authorize link' }],
  },
]

/** The systems ticked when the page is opened. A system the platform adds later starts unticked. */
export const SAMPLE_PICKED = ['iwz']

const ROWS: Omit<ScopeRow, 'group'>[][] = [
  [
    { profile_id: 'sample-019', name: '德国住宅9-019', email: 'mia.keller@example.test', exit_ip: '203.0.113.19', onboarded: ['iwz'] },
    { profile_id: 'sample-018', name: '德国住宅9-018', email: 'jonas.weber@example.test', exit_ip: '203.0.113.18', onboarded: ['oneday'] },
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
  { at: '2026-11-29T20:12:00', profile: '德国住宅9-018', email: 'jonas.weber@example.test', system: 'oneday', order: 'ODA-ACC-20261129-000007', result: 'done' },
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
