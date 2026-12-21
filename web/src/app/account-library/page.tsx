'use client'

import { useCallback, useEffect, useState } from 'react'

import { AccountList } from '@/components/account-library/account-list'
import { AddForm } from '@/components/account-library/add-form'
import { useI18n } from '@/components/i18n-provider'
import { groupNames, type Account } from '@/lib/account-library'
import { accountLibraryAPI } from '@/lib/account-library-api'

/**
 * The account library.
 *
 * Accounts are an email, the proxy it goes out through and a fingerprint, kept
 * in one table of their own. The page has two views: the list, folded by
 * group, where a row can only be deleted; and the form that adds accounts —
 * a group, the emails, the proxies — after checking the proxies. There is no
 * Run here: browsers are opened by RPA onboarding, which reads this table.
 *
 * The design is docs/superpowers/specs/2026-12-02-account-library-design.md.
 */
export default function AccountLibraryPage() {
  const { t } = useI18n()
  // Null until the server has answered once.
  const [accounts, setAccounts] = useState<Account[] | null>(null)
  const [problem, setProblem] = useState<'load' | 'delete' | null>(null)
  const [view, setView] = useState<'list' | 'add'>('list')
  const [filter, setFilter] = useState('')
  const [freshAfter, setFreshAfter] = useState<number | null>(null)

  const load = useCallback(async () => {
    try {
      const listed = await accountLibraryAPI.list()
      setAccounts(listed)
      setProblem(null)
      // A group whose last account went is no longer there to be filtered to.
      setFilter(current => (current && !groupNames(listed).includes(current) ? '' : current))
    } catch {
      setProblem('load')
    }
  }, [])

  useEffect(() => {
    // Nothing is set before the server has answered; the rule cannot see that
    // through the call. The same note is on the RPA onboarding page.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load()
  }, [load])

  async function remove(ids: string[]) {
    try {
      await accountLibraryAPI.remove(ids)
      await load()
    } catch {
      setProblem('delete')
    }
  }

  /** Back to the list, read again: a check may have changed what the rows say of their proxies. */
  function backToList(group: string | null, after: number | null) {
    if (group !== null) setFilter(group)
    setFreshAfter(after)
    setView('list')
    void load()
  }

  if (accounts === null) {
    return (
      <div className="px-5 py-6 text-[13px] text-ink-dim" data-testid="accounts-loading">
        {problem === 'load' ? (
          <span role="alert" className="flex items-center gap-3">
            {t('Could not load accounts')}
            <button type="button" className="btn btn-default" onClick={() => void load()}>{t('Retry')}</button>
          </span>
        ) : t('Loading…')}
      </div>
    )
  }

  if (view === 'add') {
    return <AddForm accounts={accounts} initialGroup={filter} onCancel={() => backToList(null, null)} onDone={backToList} />
  }

  return (
    <>
      {problem && (
        <p className="border-b border-danger/30 bg-danger/10 px-5 py-2 text-[12px] text-danger" role="alert" data-testid="accounts-problem">
          {problem === 'load' ? t('Could not load accounts') : t('Could not delete. Try again.')}
        </p>
      )}
      <AccountList
        accounts={accounts}
        filter={filter}
        freshAfter={freshAfter}
        onFilter={group => {
          setFreshAfter(null)
          setFilter(group)
        }}
        onAdd={() => {
          setFreshAfter(null)
          setProblem(null)
          setView('add')
        }}
        onDelete={ids => void remove(ids)}
      />
    </>
  )
}
