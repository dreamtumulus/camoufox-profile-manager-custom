'use client'

import { useEffect, useState, useSyncExternalStore } from 'react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { BookUser, CalendarClock, ChevronDown, ChevronRight, Copy, Layers, LayoutDashboard, LogOut, Mail, Network, Puzzle, RefreshCw, Settings, Shield, SlidersHorizontal, Trash2, Users, UsersRound, Workflow } from 'lucide-react'

import { useI18n } from '@/components/i18n-provider'
import { LanguageSelector } from '@/components/language-selector'
import { useAuth } from '@/components/login-gate'
import { systemAPI } from '@/lib/api'
import { barePath, mayEnter } from '@/lib/pages'

// The rail is grouped by what the pages are for. The first group is the team flow in the order it is done;
// the numbers are part of the labels on purpose.
const NAV_GROUPS = [
  {
    key: 'team',
    title: '团队运营',
    items: [
      { href: '/overview/', label: '总览', icon: LayoutDashboard },
      { href: '/team/', label: '① 开队', icon: UsersRound },
      { href: '/rotate/', label: '② 上号与监控', icon: RefreshCw },
    ],
  },
  {
    key: 'config',
    title: '运营配置',
    items: [
      { href: '/suite-settings/', label: '流程配置', icon: SlidersHorizontal },
      { href: '/mail/', label: 'Mailbox', icon: Mail },
    ],
  },
  {
    key: 'onboarding',
    title: '1day 上号',
    items: [
      // The account library and RPA onboarding of 0.8.6. The two older pages (auto onboarding, Claude Team
      // onboarding) are still served at their own addresses, but the menu no longer leads to them.
      { href: '/account-library/', label: 'Account library', icon: BookUser },
      { href: '/rpa-onboarding/', label: 'RPA onboarding', icon: Workflow },
    ],
  },
  {
    key: 'profiles',
    title: '浏览器配置',
    items: [
      { href: '/', label: 'Profiles', icon: Users },
      { href: '/groups/', label: 'Groups', icon: Layers },
      { href: '/proxies/', label: 'Proxy library', icon: Network },
      { href: '/templates/', label: 'Templates', icon: Copy },
      { href: '/extensions/', label: 'Extensions', icon: Puzzle },
      { href: '/schedules/', label: 'Schedules', icon: CalendarClock },
      { href: '/trash/', label: 'Trash', icon: Trash2 },
    ],
  },
  {
    key: 'system',
    title: '系统',
    items: [
      { href: '/access/', label: 'Access and activity', icon: Shield },
      { href: '/settings/', label: 'Settings', icon: Settings },
    ],
  },
]
const NAV_STATE_KEY = 'zls.nav.closed'
const NAV_STATE_EVENT = 'zls.nav.changed'

// Folded groups live in localStorage; the rail reads them as an external store so the static export hydrates
// with everything open and then applies the saved choice.
function subscribeNav(onChange: () => void) {
  window.addEventListener(NAV_STATE_EVENT, onChange)
  window.addEventListener('storage', onChange)
  return () => {
    window.removeEventListener(NAV_STATE_EVENT, onChange)
    window.removeEventListener('storage', onChange)
  }
}

function readNav(): string {
  try { return window.localStorage.getItem(NAV_STATE_KEY) || '[]' } catch { return '[]' }
}

function parseNav(raw: string): string[] {
  try {
    const saved = JSON.parse(raw)
    return Array.isArray(saved) ? saved.filter(item => typeof item === 'string') : []
  } catch { return [] }
}

/** Fixed rail + scrollable work area. The rail never scrolls. */
export function AppShell({ children }: { children: React.ReactNode }) {
  const { t } = useI18n()
  const pathname = usePathname()
  // trailingSlash is on for the static export, so normalise before comparing.
  const current = barePath(pathname)
  const [address, setAddress] = useState<string | null>(null)
  const { username, logout, canManageAccess, role } = useAuth()
  // Which groups the user folded. The group holding the current page is always shown open.
  const closed = parseNav(useSyncExternalStore(subscribeNav, readNav, () => '[]'))

  function toggleGroup(key: string) {
    const next = closed.includes(key) ? closed.filter(item => item !== key) : [...closed, key]
    try { window.localStorage.setItem(NAV_STATE_KEY, JSON.stringify(next)) } catch { /* Embedded storage may be disabled. */ }
    window.dispatchEvent(new Event(NAV_STATE_EVENT))
  }

  useEffect(() => {
    // Report where the server actually is rather than assuming loopback.
    if (!canManageAccess) return
    systemAPI
      .config()
      .then((config) => setAddress(`${config.host}:${config.port}`))
      .catch(() => setAddress(null))
  }, [canManageAccess])

  return (
    <div className="flex h-screen">
      <aside className="flex w-[196px] shrink-0 flex-col border-r border-line bg-surface">
        <div className="flex h-[52px] items-center gap-2.5 border-b border-line px-4">
          <Wordmark />
        </div>

        <nav className="flex min-h-0 flex-1 flex-col gap-px overflow-y-auto p-2">
          {NAV_GROUPS.map(group => {
            const items = group.items.filter(item => mayEnter(item.href, role, canManageAccess))
            if (!items.length) return null
            const holdsCurrent = items.some(item => (item.href.replace(/\/+$/, '') || '/') === current)
            const open = holdsCurrent || !closed.includes(group.key)
            return (
              <div key={group.key} className="mb-1">
                <button
                  type="button"
                  onClick={() => toggleGroup(group.key)}
                  aria-expanded={open}
                  className="flex w-full items-center justify-between rounded px-2.5 pb-1 pt-2 text-[11px] font-medium tracking-wide text-ink-faint transition-colors hover:text-ink-dim"
                >
                  <span>{group.title}</span>
                  {open ? <ChevronDown size={12} strokeWidth={1.75} /> : <ChevronRight size={12} strokeWidth={1.75} />}
                </button>
                {open && items.map(({ href, label, icon: Icon }) => {
                  const target = href.replace(/\/+$/, '') || '/'
                  const active = current === target
                  return (
                    <Link
                      key={href}
                      href={href}
                      aria-current={active ? 'page' : undefined}
                      className={`flex items-center gap-2.5 rounded-md px-2.5 py-1.5 transition-colors ${
                        active
                          ? 'bg-raised text-ink'
                          : 'text-ink-dim hover:bg-raised/60 hover:text-ink'
                      }`}
                    >
                      <Icon size={15} strokeWidth={1.75} className={active ? 'text-signal' : ''} />
                      {t(label)}
                    </Link>
                  )
                })}
              </div>
            )
          })}
        </nav>

        <div className="shrink-0 border-t border-line">
          <div className="px-4 py-3"><LanguageSelector /></div>
          {username && (
            <div className="flex items-center justify-between gap-2 border-t border-line px-4 py-2">
              <span className="truncate text-ink-dim" title={username}>
                {username}
              </span>
              <button
                type="button"
                onClick={logout}
                aria-label={t('Log out')}
                title={t('Log out')}
                className="rounded p-1 text-ink-faint transition-colors hover:bg-raised hover:text-ink"
              >
                <LogOut size={14} strokeWidth={1.75} />
              </button>
            </div>
          )}
          <div className="px-4 py-3 font-mono text-[11px] text-ink-faint">{address ?? '—'}</div>
        </div>
      </aside>

      <main className="min-w-0 flex-1 overflow-y-auto">{mayEnter(current, role, canManageAccess) ? children : <div className="p-6" role="alert">{t('Access denied')}</div>}</main>
    </div>
  )
}

/**
 * The mark: a stack of three bars narrowing to a point — many identities
 * funnelled through one control surface. Drawn inline, no image request.
 */
function Wordmark() {
  return (
    <>
      <svg width="17" height="17" viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <rect x="1" y="2.5" width="14" height="2.4" rx="1.2" fill="var(--color-signal)" />
        <rect x="3" y="6.8" width="10" height="2.4" rx="1.2" fill="var(--color-signal)" opacity="0.62" />
        <rect x="5.5" y="11.1" width="5" height="2.4" rx="1.2" fill="var(--color-signal)" opacity="0.32" />
      </svg>
      <span className="text-[13px] font-semibold tracking-tight">赵露思 上号系统</span>
    </>
  )
}
