import assert from 'node:assert/strict'
import test from 'node:test'

import { ApiRequestError } from '../src/lib/api'
import { catalogs } from '../src/lib/i18n'
import {
  FIXED_SETTINGS,
  RECORDS_PAGE,
  RPA_TEXTS,
  SYSTEMS_PROBLEMS,
  addressProblem,
  canPick,
  chosenSystems,
  countsOf,
  defaultOpen,
  keyProblem,
  missingParams,
  nothingChosen,
  FIREFOX_BUTTON,
  FIREFOX_ERRORS,
  firefoxBusy,
  nextRecords,
  PROGRESS,
  RESULTS,
  failureSaid,
  progressMoving,
  type SystemProgress,
  rowAction,
  type RpaConnection,
  type RpaSystem,
  type ScopeRow,
} from '../src/lib/rpa-onboarding'
import { CONNECTION_ERRORS, connectionErrorSaid } from '../src/lib/rpa-onboarding-api'

const connected: RpaConnection = { saved: true, refused: false }
const refused: RpaConnection = { saved: true, refused: true }
const unsaved: RpaConnection = { saved: false, refused: false }

const system = (code: string, values: Partial<RpaSystem> = {}): RpaSystem => ({ code, name: code.toUpperCase(), open: true, params: [], params_supported: true, ...values })
const gateway = system('gw')
const withParams = system('np', {
  params: [
    { key: 'node', label: 'Exit node', type: 'select', required: true, options: [{ value: 'a', label: 'a' }], hint: null },
    { key: 'note', label: 'Notes', type: 'text', required: false, options: null, hint: null },
  ],
})
const unshowable = system('un', { params_supported: false })
const closed = system('cl', { open: false })
const row = (onboarded: string[] = []): ScopeRow => ({ profile_id: 'p', email: 'p@example.test', exit_ip: null, proxy_ok: true, onboarded })

test('only a platform on this computer may be reached without TLS', () => {
  assert.equal(addressProblem('http://127.0.0.1:18000'), null)
  assert.equal(addressProblem(' http://localhost:18000/ '), null)
  assert.equal(addressProblem('https://rpa.example.test'), null)
  assert.equal(addressProblem('http://rpa.example.test:18000'), 'https')
  assert.equal(addressProblem('http://192.168.1.20:18000'), 'https')
})

test('an address that is not a bare origin is refused', () => {
  for (const value of ['', 'rpa.example.test', 'ftp://127.0.0.1', 'http://user:pass@127.0.0.1:18000', 'http://127.0.0.1:18000/console/', 'https://rpa.example.test/?a=1']) {
    assert.equal(addressProblem(value), 'format', value)
  }
})

test('only what no key can be is refused before anything is sent', () => {
  assert.equal(keyProblem('  '), 'empty')
  assert.equal(keyProblem('rpa_1a2b 3c4d'), 'malformed')
  assert.equal(keyProblem('rpa_1a2b\n3c4d'), 'malformed')
  assert.equal(keyProblem(' rpa_1a2b3c4d_x '), null)
  // The platform's initial key is whatever its administrator set: no prefix to hold it to.
  assert.equal(keyProblem('5f2c9a71d3e84b06a1c7f09e2b4d6835'), null)
})

test('a failed save or refresh is said in the catalog’s words when its code is known', () => {
  const refused = new ApiRequestError('The RPA platform refused the key: it is invalid or was disabled.', 409, 'rpa_key_refused')
  assert.deepEqual(connectionErrorSaid(refused), { text: CONNECTION_ERRORS.rpa_key_refused, known: true })
  assert.deepEqual(connectionErrorSaid(new ApiRequestError('boom', 500, 'something_else')), { text: 'boom', known: false })
  assert.deepEqual(connectionErrorSaid(new ApiRequestError('no code', 500)), { text: 'no code', known: false })
  assert.deepEqual(connectionErrorSaid(new TypeError('Failed to fetch')), { text: 'Failed to fetch', known: false })
})

test('a system can be ticked only while the platform has it open and its state can be read', () => {
  assert.equal(canPick(connected, gateway), true)
  assert.equal(canPick(connected, closed), false)
  assert.equal(canPick(refused, gateway), false)
  assert.equal(canPick(unsaved, gateway), false)
})

test('a system that asks for a parameter the page cannot show is not onboarded to', () => {
  assert.equal(canPick(connected, unshowable), false)
  assert.deepEqual(chosenSystems(connected, [gateway, unshowable], new Set(['gw', 'un'])).map(item => item.code), ['gw'])
})

test('the systems to onboard to are the ticked ones the platform has open', () => {
  const systems = [gateway, withParams, closed]
  assert.deepEqual(chosenSystems(connected, systems, new Set(['gw', 'cl'])).map(item => item.code), ['gw'])
  assert.deepEqual(chosenSystems(connected, systems, new Set(['np', 'gw'])).map(item => item.code), ['gw', 'np'])
  assert.deepEqual(chosenSystems(connected, systems, new Set()), [])
  assert.deepEqual(chosenSystems(refused, systems, new Set(['gw'])), [])
})

test('a tick is kept while the platform has the system closed', () => {
  const picked = new Set(['cl'])
  assert.deepEqual(chosenSystems(connected, [closed], picked), [])
  assert.deepEqual(chosenSystems(connected, [{ ...closed, open: true }], picked).map(item => item.code), ['cl'])
})

test('only required parameters left empty are missing', () => {
  assert.equal(missingParams(gateway, {}), 0)
  assert.equal(missingParams(withParams, {}), 1)
  assert.equal(missingParams(withParams, { np: { node: '  ' } }), 1)
  assert.equal(missingParams(withParams, { np: { note: 'x' } }), 1)
  assert.equal(missingParams(withParams, { np: { node: 'a' } }), 0)
  assert.equal(missingParams(withParams, { gw: { node: 'a' } }), 1)
})

test('each system has its own counts over the scope', () => {
  const rows = [row(['gw']), row(['np']), row(['gw', 'np']), row()]
  assert.deepEqual(countsOf(rows, 'gw'), { pending: 2, done: 2 })
  assert.deepEqual(countsOf(rows, 'cl'), { pending: 4, done: 0 })
  assert.deepEqual(countsOf([], 'gw'), { pending: 0, done: 0 })
})

test('the panel open at first is the first system the platform has open', () => {
  assert.equal(defaultOpen([closed, gateway, withParams]), 'gw')
  assert.equal(defaultOpen([closed]), 'cl')
  assert.equal(defaultOpen([]), null)
})

test('a row is onboarded to every chosen system it is not on yet', () => {
  const action = rowAction(row(['gw']), connected, [gateway, system('b'), system('c')], {})
  assert.equal(action.enabled, true)
  assert.deepEqual(action.enabled && action.systems.map(item => item.code), ['b', 'c'])
})

test('a row cannot be onboarded without a connection, a usable key or a chosen system', () => {
  assert.deepEqual(rowAction(row(), unsaved, [gateway], {}), { enabled: false, reason: 'not_connected' })
  assert.deepEqual(rowAction(row(), refused, [gateway], {}), { enabled: false, reason: 'key_refused' })
  assert.deepEqual(rowAction(row(), connected, [], {}), { enabled: false, reason: 'none_chosen' })
})

test('a row on every chosen system already has nothing to onboard', () => {
  assert.deepEqual(rowAction(row(['gw', 'np']), connected, [gateway, withParams], {}), { enabled: false, reason: 'onboarded' })
})

test('a missing required parameter holds up only the rows that go to that system', () => {
  const waiting = rowAction(row(), connected, [gateway, withParams], {})
  assert.equal(waiting.enabled, false)
  assert.equal(!waiting.enabled && waiting.reason, 'params_missing')
  assert.equal(!waiting.enabled && waiting.reason === 'params_missing' && waiting.system.code, 'np')
  // Already on the system that lacks its parameter: only the other one is left, and it has none.
  assert.equal(rowAction(row(['np']), connected, [gateway, withParams], {}).enabled, true)
  assert.equal(rowAction(row(), connected, [gateway, withParams], { np: { node: 'a' } }).enabled, true)
})

test('what a row says when no system is listed follows the connection', () => {
  assert.equal(nothingChosen(unsaved), 'Shown once the RPA platform is connected')
  assert.equal(nothingChosen(refused), 'Key invalid, systems unknown')
  assert.equal(nothingChosen(connected), 'No system chosen yet')
})

test('systems that could not be read are not taken for none being chosen', () => {
  assert.equal(nothingChosen(connected, true), 'The systems could not be read')
  assert.deepEqual(rowAction(row(), connected, [], {}, true), { enabled: false, reason: 'systems_unread' })
  // What is wrong with the connection is said first.
  assert.equal(nothingChosen(refused, true), 'Key invalid, systems unknown')
  assert.equal(nothingChosen(unsaved, true), 'Shown once the RPA platform is connected')
})

test('what the platform fixes is written by hand for ClaudeGateway and for no other system', () => {
  assert.deepEqual(Object.keys(FIXED_SETTINGS), ['iwz'])
  assert.deepEqual(FIXED_SETTINGS.iwz.map(item => item.label), ['Authentication', 'Outbound proxy', 'Template', 'Group', 'Account name'])
  assert.equal(FIXED_SETTINGS.iwz[0].value, 'OAuth + Anthropic')
  assert.equal(FIXED_SETTINGS.oneday, undefined)
})

test('the button under the records adds a hundred, or what is left of one', () => {
  assert.equal(RECORDS_PAGE, 100)
  assert.equal(nextRecords(154), 100)
  assert.equal(nextRecords(100), 100)
  assert.equal(nextRecords(54), 54)
  assert.equal(nextRecords(0), 0)
  assert.equal(nextRecords(-1), 0)
})

test('the Firefox button says what a press would do, and waits while the browser is on its way', () => {
  assert.deepEqual(Object.keys(FIREFOX_BUTTON), ['closed', 'opening', 'open', 'closing'])
  assert.equal(FIREFOX_BUTTON.closed.label, 'Firefox')
  assert.equal(FIREFOX_BUTTON.open.label, 'Close Firefox')
  assert.deepEqual((['closed', 'opening', 'open', 'closing'] as const).map(firefoxBusy), [false, true, false, true])
  // No two states read the same, on the button or on hover.
  assert.equal(new Set(Object.values(FIREFOX_BUTTON).map(item => item.label)).size, 4)
  assert.equal(new Set(Object.values(FIREFOX_BUTTON).map(item => item.title)).size, 4)
  for (const code of ['rpa_firefox_not_installed', 'rpa_firefox_failed', 'rpa_firefox_not_closed']) assert.ok(FIREFOX_ERRORS[code], code)
})

test('a row says how far it has come with a system, and why it stopped', () => {
  assert.deepEqual(Object.keys(PROGRESS), ['waiting', 'waiting_page', 'waiting_login', 'applying', 'fetching', 'queued', 'opened', 'awaiting_copy', 'submitting', 'onboarded', 'unknown'])
  // An account created reads as one that was onboarded all along; one to be verified is a warning, not an error.
  assert.equal(PROGRESS.onboarded.text, 'Already onboarded')
  assert.deepEqual(PROGRESS.unknown, { text: RESULTS.unknown.text, tone: 'warn' })
  // The system's own reason for not creating the account is shown as it gave it.
  assert.deepEqual(failureSaid({ reason: 'rpa_create_failed', message: '该账号已存在' }), { text: '该账号已存在', own: false })
  assert.deepEqual(failureSaid({ reason: 'rpa_create_failed', message: null }), { text: 'The account was not created.', own: true })
  // Taking the order and asking for the link read the same: both are getting the link.
  assert.equal(PROGRESS.applying.text, PROGRESS.fetching.text)
  assert.equal(PROGRESS.opened.tone, 'ok')
  // The platform's own words are shown as given; this app's are translated.
  assert.deepEqual(failureSaid({ reason: 'rpa_platform_refused', message: 'SESSION_NOT_READY: 会话未启动' }), { text: 'SESSION_NOT_READY: 会话未启动', own: false })
  assert.deepEqual(failureSaid({ reason: 'rpa_queue_timeout', message: null }), { text: 'Still queued after 10 minutes.', own: true })
  assert.deepEqual(failureSaid({ reason: 'rpa_page_not_ready', message: null }), { text: 'The page did not load claude.ai/new.', own: true })
  assert.deepEqual(failureSaid({ reason: 'rpa_login_timeout', message: null }), { text: 'Sign-in did not finish in 10 minutes.', own: true })
  assert.deepEqual(failureSaid({ reason: 'rpa_platform_refused', message: null }), { text: 'The authorize link was not opened.', own: true })
  assert.deepEqual(failureSaid({ reason: 'something_new', message: null }), { text: 'The authorize link was not opened.', own: true })
})

test('progress is asked for only while something is on its way', () => {
  const at = (state: SystemProgress['state']): SystemProgress => ({ state, reason: null, message: null, order_no: null })
  assert.equal(progressMoving({}), false)
  for (const state of ['onboarded', 'unknown', 'failed'] as const) assert.equal(progressMoving({ p1: { iwz: at(state) }, p2: { iwz: at('failed') } }), false, state)
  // A link that is open is on its way too: its code is still to be handed over.
  for (const state of ['waiting', 'waiting_page', 'waiting_login', 'applying', 'fetching', 'queued', 'opened', 'awaiting_copy', 'submitting'] as const) assert.equal(progressMoving({ p1: { iwz: at('onboarded'), crm: at(state) } }), true, state)
})

test('every message this page takes from its rules is in every catalog', () => {
  for (const [locale, catalog] of Object.entries(catalogs)) {
    for (const message of [...RPA_TEXTS, ...Object.values(CONNECTION_ERRORS), ...Object.values(SYSTEMS_PROBLEMS)]) assert.ok(Object.hasOwn(catalog, message), `${locale}: ${message}`)
  }
})
