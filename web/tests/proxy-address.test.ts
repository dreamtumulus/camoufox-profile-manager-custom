import assert from 'node:assert/strict'
import test from 'node:test'

import { parseProxyAddress } from '../src/lib/proxy-address'

test('parses standard HTTP and SOCKS URLs with credentials', () => {
  assert.deepEqual(parseProxyAddress('http://alpha:secret@192.0.2.10:32005'), {
    type: 'http', server: '192.0.2.10:32005', username: 'alpha', password: 'secret',
  })
  assert.deepEqual(parseProxyAddress('socks5://alpha:secret@proxy.example:1080'), {
    type: 'socks5', server: 'proxy.example:1080', username: 'alpha', password: 'secret',
  })
})

test('parses host-first and user-first credential orders', () => {
  const expected = {
    type: 'socks5', server: 'proxy.example:1080', username: 'alpha', password: 'secret',
  }
  assert.deepEqual(parseProxyAddress('socks5://proxy.example:1080:alpha:secret'), expected)
  assert.deepEqual(parseProxyAddress('proxy.example:1080:alpha:secret'), { ...expected, type: 'http' })
  assert.deepEqual(parseProxyAddress('http://alpha:secret:proxy.example:1080'), { ...expected, type: 'http' })
  assert.deepEqual(parseProxyAddress('alpha:secret:proxy.example:1080'), { ...expected, type: 'http' })
})

test('defaults bare addresses to HTTP and accepts protocol aliases', () => {
  assert.deepEqual(parseProxyAddress('EXAMPLE.org:8080'), {
    type: 'http', server: 'example.org:8080', username: '', password: '',
  })
  assert.deepEqual(parseProxyAddress('alpha:secret@proxy.example:1080'), {
    type: 'http', server: 'proxy.example:1080', username: 'alpha', password: 'secret',
  })
  assert.equal(parseProxyAddress('socks5h://proxy.example:1080')?.type, 'socks5')
  assert.equal(parseProxyAddress('socks4a://proxy.example:1080')?.type, 'socks4')
  assert.equal(parseProxyAddress('https://proxy.example:443')?.type, 'https')
})

test('decodes percent-encoded UTF-8 credentials without changing the server', () => {
  assert.deepEqual(parseProxyAddress('socks5://user:p%40ss%3Aword@[2001:db8::1]:1080'), {
    type: 'socks5', server: '[2001:db8::1]:1080', username: 'user', password: 'p@ss:word',
  })
  assert.deepEqual(parseProxyAddress('[2001:db8::1]:1080:user:p%40ss'), {
    type: 'http', server: '[2001:db8::1]:1080', username: 'user', password: 'p@ss',
  })
  assert.deepEqual(parseProxyAddress('user:p%40ss:[2001:db8::1]:1080'), {
    type: 'http', server: '[2001:db8::1]:1080', username: 'user', password: 'p@ss',
  })
})

test('normalizes IDN hostnames, IPv6 and port spelling', () => {
  assert.equal(parseProxyAddress('BÜCHER.example:00443')?.server, 'xn--bcher-kva.example:443')
  assert.equal(parseProxyAddress('http://[2001:0db8:0:0:0:0:0:1]:1080')?.server, '[2001:db8::1]:1080')
})

test('rejects malformed or ambiguous input without returning partial credentials', () => {
  const invalid = [
    '',
    'host',
    'host:0',
    'host:65536',
    'host:+80',
    'host:８０',
    '999.2.3.4:80',
    '-host:80',
    'host:80/path',
    'host:80?query',
    'host:80#fragment',
    'ftp://host:21',
    'http://user:bad%GG@host:80',
    'http://user:pass@@host:80',
    'http://host:80:user',
    'user:1234:host:80',
    'http://host:80:user:pass:extra',
    'http://host:8 0',
    '[fe80::1%en0]:80',
  ]
  for (const value of invalid) assert.equal(parseProxyAddress(value), null, value)
})
