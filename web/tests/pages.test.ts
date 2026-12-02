import assert from 'node:assert/strict'
import test from 'node:test'

import { FIRST_PAGE, afterSignIn, barePath, mayEnter } from '../src/lib/pages'

test('a path is compared without its trailing slash', () => {
  assert.equal(barePath('/account-library/'), '/account-library')
  assert.equal(barePath('/account-library'), '/account-library')
  assert.equal(barePath('/'), '/')
})

test('an administrator enters every page', () => {
  for (const path of ['/', '/account-library/', '/rpa-onboarding/', '/settings/', '/proxies/', '/access/']) {
    assert.equal(mayEnter(path, 'administrator', true), true, path)
  }
})

test('an operator enters the account library and onboarding, and not the rest', () => {
  for (const path of ['/', '/account-library/', '/rpa-onboarding/', '/auto-onboarding/', '/onboarding/', '/schedules/']) {
    assert.equal(mayEnter(path, 'operator', false), true, path)
  }
  for (const path of ['/settings/', '/proxies/', '/templates/', '/groups/', '/access/', '/trash/']) {
    assert.equal(mayEnter(path, 'operator', false), false, path)
  }
})

test('a viewer enters Profiles alone', () => {
  assert.equal(mayEnter('/', 'viewer', false), true)
  for (const path of ['/account-library/', '/rpa-onboarding/', '/settings/']) {
    assert.equal(mayEnter(path, 'viewer', false), false, path)
  }
})

test('the app opens on the account library', () => {
  assert.equal(FIRST_PAGE, '/account-library/')
})

test('a sign-in on the bare address leads to the account library', () => {
  assert.equal(afterSignIn('/', 'administrator', true), '/account-library/')
  assert.equal(afterSignIn('/', 'operator', false), '/account-library/')
})

test('a sign-in on a page that was asked for stays there', () => {
  assert.equal(afterSignIn('/account-library/', 'operator', false), null)
  assert.equal(afterSignIn('/rpa-onboarding/', 'operator', false), null)
  assert.equal(afterSignIn('/settings/', 'administrator', true), null)
  assert.equal(afterSignIn('/proxies/', 'administrator', true), null)
})

test('a sign-in on a page the account may not enter leads to the first one it may', () => {
  assert.equal(afterSignIn('/settings/', 'operator', false), '/account-library/')
  // A viewer has Profiles alone, and stays on it.
  assert.equal(afterSignIn('/account-library/', 'viewer', false), '/')
  assert.equal(afterSignIn('/', 'viewer', false), null)
})
