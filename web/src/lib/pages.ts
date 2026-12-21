/**
 * Who may enter which page, and where the app opens.
 *
 * Presentation only, as the login gate is: the API guard is what protects
 * every request.
 */

export type Role = 'administrator' | 'operator' | 'viewer' | null

/** The page the app opens on, and the one a sign-in leads to. */
export const FIRST_PAGE = '/account-library/'

// Besides Profiles, which anyone signed in may open: it lists only the
// profiles granted to them.
const OPERATOR_PAGES = ['/account-library', '/rpa-onboarding', '/schedules', '/onboarding', '/auto-onboarding']

/** A path as it is compared: trailingSlash is on for the static export. */
export function barePath(path: string): string {
  return path.replace(/\/+$/, '') || '/'
}

export function mayEnter(path: string, role: Role, canManageAccess: boolean): boolean {
  const page = barePath(path)
  return canManageAccess || page === '/' || (role === 'operator' && OPERATOR_PAGES.includes(page))
}

/**
 * Where a sign-in on `path` leads, or null to stay.
 *
 * The bare address is where the app was opened, not a page that was asked
 * for, and a page this account may not enter is no place to leave it: both
 * lead to the first page it may enter. Any other page was asked for, and stays.
 */
export function afterSignIn(path: string, role: Role, canManageAccess: boolean): string | null {
  const first = mayEnter(FIRST_PAGE, role, canManageAccess) ? FIRST_PAGE : '/'
  if (barePath(path) === barePath(first)) return null
  return barePath(path) === '/' || !mayEnter(path, role, canManageAccess) ? first : null
}
