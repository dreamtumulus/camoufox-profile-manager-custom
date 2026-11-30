'use client'

import { useI18n } from '@/components/i18n-provider'
import { FIREFOX_BUTTON, firefoxBusy, type FirefoxState } from '@/lib/rpa-onboarding'

/**
 * Opens the built-in browser for casual use, and closes it once it is open.
 *
 * One button that changes its words with the browser's state. Nothing is
 * written beside or under it: what a press would do is its tooltip. A green
 * dot says the browser is open.
 */
export function FirefoxButton({ state, onPress }: { state: FirefoxState; onPress: () => void }) {
  const { t } = useI18n()
  const now = FIREFOX_BUTTON[state]
  return (
    <button
      type="button"
      className="btn btn-default ml-auto whitespace-nowrap"
      data-testid="rpa-firefox"
      data-state={state}
      aria-pressed={state === 'open'}
      title={t(now.title)}
      disabled={firefoxBusy(state)}
      onClick={onPress}
    >
      {state === 'open' && <span className="h-[7px] w-[7px] shrink-0 rounded-full bg-ok" data-testid="rpa-firefox-dot" aria-hidden />}
      {t(now.label)}
    </button>
  )
}
