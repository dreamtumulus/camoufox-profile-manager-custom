import assert from 'node:assert/strict'
import test from 'node:test'

import {
  DEFAULT_OPTIONS,
  MAX_LINES,
  SOURCE_LABELS,
  WEBRTC_LABELS,
  canCheck,
  groupNames,
  groupProxyOrders,
  lastAdded,
  nonEmptyLines,
  optionsForGroup,
  sectionsOf,
  selectRows,
  selectionOf,
  type Account,
  type AddOptions,
  type ProxyCheck,
} from '../src/lib/account-library'
import { accountLibraryAPI } from '../src/lib/account-library-api'
import { catalogs } from '../src/lib/i18n'

// Which emails are refused, which proxies a submission uses and who gets which
// are the server's rules: tests/unit/test_account_library.py and
// tests/integration/test_api_account_library.py.

const A = 'http://192.0.2.1:8000'
const B = 'http://192.0.2.2:8000'
const PASSED: ProxyCheck = { ok: true, ip: '192.0.2.1', country: 'US', latencyMs: 100, error: null }
const FAILED: ProxyCheck = { ok: false, ip: '192.0.2.2', country: 'US', latencyMs: 100, error: 'The proxy did not answer in time.' }

function account(seq: number, group: string, email: string, proxy: string, proxyOrder: number, extra: Partial<Account> = {}): Account {
  return {
    id: `a${seq}`, group, email, proxy, proxyOrder, seq, check: PASSED, options: DEFAULT_OPTIONS, presetId: null,
    device: { cores: 8, memoryGb: 16, browserMajor: 158 }, addedAt: '2026-12-01T00:00:00Z', busy: false, ...extra,
  }
}

/** Answer the requests of one test from a list, and note what was asked. */
async function served<T>(answers: unknown[], work: (asked: { method: string; path: string; body: unknown }[]) => Promise<T>): Promise<T> {
  const original = globalThis.fetch
  const asked: { method: string; path: string; body: unknown }[] = []
  globalThis.fetch = async (input, init) => {
    asked.push({ method: init?.method ?? 'GET', path: String(input), body: init?.body ? JSON.parse(String(init.body)) : null })
    const answer = answers.shift()
    return answer === undefined ? new Response(null, { status: 204 }) : Response.json(answer)
  }
  try {
    return await work(asked)
  } finally {
    globalThis.fetch = original
  }
}

test('a group\'s proxies are the places its accounts use: one nobody uses any more is gone', () => {
  const accounts = [account(1, 'us', 'e1@x.test', A, 1), account(2, 'us', 'e2@x.test', B, 3), account(3, 'us', 'e3@x.test', A, 1), account(4, 'jp', 'e4@x.test', B, 1)]
  assert.deepEqual(groupProxyOrders(accounts, 'us'), [1, 3])
  assert.deepEqual(groupProxyOrders(accounts.filter(item => item.id !== 'a2'), 'us'), [1])
  assert.deepEqual(groupProxyOrders(accounts, 'none'), [])
  assert.equal(lastAdded(accounts, 'us')?.id, 'a3')
  assert.equal(lastAdded(accounts, 'none'), undefined)
  // The group added to last comes first.
  assert.deepEqual(groupNames(accounts), ['jp', 'us'])
})

test('the proxies can be checked once there is a group, emails, and proxies of its own or pasted', () => {
  const accounts = [account(1, 'us', 'e1@x.test', A, 1)]
  assert.equal(canCheck(accounts, 'new', 'e@x.test', ''), false)
  assert.equal(canCheck(accounts, 'new', 'e@x.test', A), true)
  assert.equal(canCheck(accounts, ' us ', 'e@x.test', ''), true)
  assert.equal(canCheck(accounts, 'us', '', A), false)
  assert.equal(canCheck(accounts, '  ', 'e@x.test', A), false)
  const many = Array.from({ length: MAX_LINES + 1 }, (_, index) => `e${index}@x.test`).join('\n')
  assert.equal(canCheck(accounts, 'us', many, A), false)
  assert.equal(canCheck(accounts, 'us', many.split('\n').slice(1).join('\n'), A), true)
  assert.equal(canCheck(accounts, 'us', 'e@x.test', many), false)
  assert.deepEqual(nonEmptyLines(' a \r\n\n  \nb\n'), ['a', 'b'])
})

test('an existing group brings its last options; a new name goes back to the defaults unless they were changed by hand', () => {
  const japan: AddOptions = { os: 'macos', source: 'preset', languages: 'ja-JP, ja', timezone: '', webrtc: 'none' }
  const accounts = [account(1, 'jp', 'e1@x.test', A, 1, { options: DEFAULT_OPTIONS }), account(2, 'jp', 'e2@x.test', A, 1, { options: japan })]
  assert.deepEqual(optionsForGroup(accounts, 'jp', DEFAULT_OPTIONS, null), { options: japan, from: 'jp' })
  assert.deepEqual(optionsForGroup(accounts, 'jp2', japan, 'jp'), { options: DEFAULT_OPTIONS, from: null })
  const edited = { ...japan, os: 'linux' as const }
  assert.deepEqual(optionsForGroup(accounts, 'jp2', edited, null), { options: edited, from: null })
})

test('the list folds by group, newest first, and counts what failed', () => {
  const accounts = [
    account(1, 'us', 'e1@x.test', A, 1),
    account(2, 'us', 'e2@x.test', B, 2, { check: FAILED }),
    account(3, 'jp', 'e3@x.test', A, 1, { busy: true }),
  ]
  const sections = sectionsOf(accounts, '')
  assert.deepEqual(sections.map(section => [section.group, section.rows.map(row => row.id), section.failing, section.free.length]), [
    ['jp', ['a3'], 0, 0],
    ['us', ['a2', 'a1'], 1, 2],
  ])
  assert.deepEqual(sectionsOf(accounts, 'us').map(section => section.group), ['us'])
  assert.deepEqual(sectionsOf(accounts, 'gone'), [])
})

test('a row in use is neither selected nor counted', () => {
  const accounts = [account(1, 'jp', 'e1@x.test', A, 1, { busy: true }), account(2, 'jp', 'e2@x.test', A, 1), account(3, 'us', 'e3@x.test', B, 1)]
  const japan = accounts.slice(0, 2)
  assert.equal(selectionOf(japan, new Set()), 'none')
  const picked = selectRows(new Set(), accounts, true)
  assert.deepEqual([...picked].sort(), ['a2', 'a3'])
  assert.equal(selectionOf(japan, picked), 'all')
  assert.equal(selectionOf(accounts, new Set(['a2'])), 'some')
  assert.deepEqual([...selectRows(picked, japan, false)], ['a3'])
  assert.equal(selectionOf([accounts[0]], picked), 'none')
})

test('the accounts are read as the server lists them', async () => {
  const listed = {
    accounts: [{
      id: 'k7', seq: 4, group: '美国01', email: 'mia@example.test', proxy: 'socks5://192.0.2.8:1080', proxy_order: 2,
      check: { ok: false, ip: '192.0.2.8', country: 'US', latency_ms: 162, error: 'The proxy did not answer in time.', checked_at: '2026-12-02T03:00:00+00:00' },
      options: { os: 'macos', source: 'preset', languages: 'ja-JP, ja', timezone: '', webrtc: 'none' },
      preset_id: 'macos:7', cores: 8, memory_gb: null, browser_major: 158, added_at: '2026-12-02T02:00:00+00:00', busy: true,
    }],
  }
  await served([listed], async asked => {
    assert.deepEqual(await accountLibraryAPI.list(), [{
      id: 'k7', group: '美国01', email: 'mia@example.test', proxy: 'socks5://192.0.2.8:1080', proxyOrder: 2, seq: 4,
      check: { ok: false, ip: '192.0.2.8', country: 'US', latencyMs: 162, error: 'The proxy did not answer in time.' },
      options: { os: 'macos', source: 'preset', languages: 'ja-JP, ja', timezone: '', webrtc: 'none' },
      presetId: 'macos:7', device: { cores: 8, memoryGb: null, browserMajor: 158 }, addedAt: '2026-12-02T02:00:00+00:00', busy: true,
    }])
    assert.deepEqual(asked, [{ method: 'GET', path: '/api/v1/account-library', body: null }])
  })
})

test('a submission is sent as typed and read as the server reports it', async () => {
  const reported = {
    id: 'c/1', group: 'us', stage: 'checked', pasted: true, rounds: 3, fresh_after: null,
    proxies: [
      { n: 1, display: 'http://u:••••@192.0.2.1:8000', address: A, problem: null, state: 'ok', round: 2, check: { ok: true, ip: '192.0.2.1', country: 'US', latency_ms: 100, error: null }, given: 1 },
      { n: 2, display: 'ftp://x', address: null, problem: { kind: 'format', line: null }, state: 'bad', round: 1, check: null, given: 0 },
    ],
    emails: [{ n: 1, email: 'e@x.test', problem: null, proxy: 1, state: 'waiting' }],
  }
  await served([reported, { ...reported, stage: 'adding', fresh_after: 7 }, reported, undefined, { deleted: ['a'], skipped: [{ id: 'b', reason: 'busy' }] }], async asked => {
    const japan: AddOptions = { os: 'macos', source: 'preset', languages: 'ja-JP, ja', timezone: 'Asia/Tokyo', webrtc: 'none' }
    const checked = await accountLibraryAPI.check('us', 'e@x.test', 'http://u:p@192.0.2.1:8000\nftp://x', japan)
    assert.equal(checked.stage, 'checked')
    assert.equal(checked.rounds, 3)
    assert.deepEqual(checked.proxies[0].check, PASSED)
    assert.equal(checked.proxies[1].check, null)
    assert.equal(checked.freshAfter, null)
    assert.equal((await accountLibraryAPI.add('c/1')).freshAfter, 7)
    await accountLibraryAPI.get('c/1')
    await accountLibraryAPI.discard('c/1')
    assert.deepEqual(await accountLibraryAPI.remove(['a', 'b']), { deleted: ['a'], skipped: [{ id: 'b', reason: 'busy' }] })
    assert.deepEqual(asked, [
      { method: 'POST', path: '/api/v1/account-library/checks', body: { group: 'us', emails: 'e@x.test', proxies: 'http://u:p@192.0.2.1:8000\nftp://x', options: japan } },
      { method: 'POST', path: '/api/v1/account-library/checks/c%2F1/add', body: null },
      { method: 'GET', path: '/api/v1/account-library/checks/c%2F1', body: null },
      { method: 'DELETE', path: '/api/v1/account-library/checks/c%2F1', body: null },
      { method: 'POST', path: '/api/v1/account-library/delete', body: { ids: ['a', 'b'] } },
    ])
  })
})

test('every text of the page is in both catalogs', () => {
  const texts = [
    'Account library', 'Filter by group', 'All groups · {count}', 'Delete {count}', 'Add', 'No accounts yet', 'Accounts', 'Time added',
    'Select all accounts in {name}', '{count} accounts', 'Proxy down: {count}', 'Last added {when}', 'Onboarding now', 'Proxy {number}',
    'Proxy down', '{cores} cores', 'Delete {name}?', 'Delete {count} accounts?',
    'The browser data is deleted too and cannot be recovered.', 'Fingerprint source', 'Accept languages', 'Follows the proxy',
    'Leave empty to use the group’s {count} proxies', 'Checking', 'Proxies passed', 'Added', 'Will be added', 'Not added', 'Proxy check',
    'Emails given', 'Email assignment', 'Add {count}', 'Retry {round}/{rounds}', 'Wrong format', 'Same as proxy {line}',
    'Not an email address', 'Already in this group', 'Same as line {line}', 'No proxy passed', 'Generating fingerprint',
    'Could not generate a fingerprint', 'Could not be added', 'Could not load accounts', 'Could not delete. Try again.',
    'Check the languages and the timezone.', 'The browser is not installed yet: Settings → Browser setup.',
    'This check was not kept. Check the proxies again.', 'The request failed. Try again.',
    // What a failed check says, as the server words it.
    'The proxy did not answer in time.', 'The proxy refused the connection.', 'The proxy rejected the credentials.',
    'Could not reach the internet through the proxy.', 'The proxy did not answer.', 'Proxy health check failed.',
    ...Object.values(SOURCE_LABELS), ...Object.values(WEBRTC_LABELS),
  ]
  for (const catalog of Object.values(catalogs)) {
    for (const text of texts) assert.ok(Object.hasOwn(catalog, text), text)
  }
})
