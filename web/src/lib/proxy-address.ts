export type ProxyProtocol = 'http' | 'https' | 'socks4' | 'socks5'

export interface ParsedProxyAddress {
  type: ProxyProtocol
  server: string
  username: string
  password: string
}

const SCHEMES: Record<string, ProxyProtocol> = {
  http: 'http',
  https: 'https',
  socks4: 'socks4',
  socks4a: 'socks4',
  socks5: 'socks5',
  socks5h: 'socks5',
}

function credential(value: string): string {
  if (/%(?![0-9a-fA-F]{2})/.test(value)) throw new Error('Invalid credential encoding')
  const decoded = decodeURIComponent(value)
  if ([...decoded].some(char => {
    const code = char.codePointAt(0) ?? 0
    return code < 32 || code === 127
  })) throw new Error('Invalid credential character')
  return decoded
}

function server(value: string): string {
  const match = value.match(/^(\[[0-9a-fA-F:.]+\]|[^:[\]]+):([0-9]+)$/)
  if (!match) throw new Error('Server must use host:port')
  const port = Number(match[2])
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid port')
  const parsed = new URL(`http://${value}`)
  if (parsed.username || parsed.password || !parsed.hostname) throw new Error('Invalid server')
  let host = parsed.hostname.toLowerCase()
  if (host.startsWith('[')) {
    if (!/^\[[0-9a-f:.]+\]$/.test(host)) throw new Error('Invalid IPv6 server')
  } else {
    host = host.replace(/\.$/, '')
    if (host.length > 253 || !host.split('.').every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))) {
      throw new Error('Invalid server hostname')
    }
  }
  return `${host}:${port}`
}

function parsed(type: ProxyProtocol, address: string, username = '', password = ''): ParsedProxyAddress {
  return { type, server: server(address), username: credential(username), password: credential(password) }
}

export function parseProxyAddress(value: string): ParsedProxyAddress | null {
  const text = value.trim()
  if (!text || text.length > 2048 || /[\s\x00-\x1f\x7f]/.test(text)) return null

  let type: ProxyProtocol = 'http'
  let rest = text
  const scheme = text.match(/^([a-z][a-z0-9+.-]*):\/\/(.*)$/i)
  if (scheme) {
    const mapped = SCHEMES[scheme[1].toLowerCase()]
    if (!mapped || !scheme[2]) return null
    type = mapped
    rest = scheme[2]
  } else if (text.includes('://')) {
    return null
  }
  if (/[/?#]/.test(rest)) return null

  try {
    if (rest.includes('@')) {
      if ((rest.match(/@/g) ?? []).length !== 1) return null
      const split = rest.lastIndexOf('@')
      const userinfo = rest.slice(0, split)
      const address = rest.slice(split + 1)
      new URL(`http://${rest}`)
      const colon = userinfo.indexOf(':')
      return parsed(
        type,
        address,
        colon < 0 ? userinfo : userinfo.slice(0, colon),
        colon < 0 ? '' : userinfo.slice(colon + 1),
      )
    }

    const bracketHostFirst = rest.match(/^(\[[0-9a-fA-F:.]+\]):([0-9]+):([^:]+):(.*)$/)
    if (bracketHostFirst) {
      return parsed(type, `${bracketHostFirst[1]}:${bracketHostFirst[2]}`, bracketHostFirst[3], bracketHostFirst[4])
    }
    const bracketUserFirst = rest.match(/^([^:]+):(.*):(\[[0-9a-fA-F:.]+\]):([0-9]+)$/)
    if (bracketUserFirst) {
      return parsed(type, `${bracketUserFirst[3]}:${bracketUserFirst[4]}`, bracketUserFirst[1], bracketUserFirst[2])
    }

    if (rest.startsWith('[')) return parsed(type, rest)

    const parts = rest.split(':')
    if (parts.length === 4) {
      const hostFirst = /^[0-9]+$/.test(parts[1])
      const userFirst = /^[0-9]+$/.test(parts[3])
      if (hostFirst === userFirst) return null
      if (hostFirst) return parsed(type, `${parts[0]}:${parts[1]}`, parts[2], parts[3])
      return parsed(type, `${parts[2]}:${parts[3]}`, parts[0], parts[1])
    }
    if (parts.length !== 2) return null
    return parsed(type, rest)
  } catch {
    return null
  }
}
