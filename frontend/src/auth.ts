import { UserManager, WebStorageStateStore } from 'oidc-client-ts'
import type { UserManagerSettings } from 'oidc-client-ts'
import type { AuthProviderProps } from 'react-oidc-context'

import { clearDrafts } from './drafts'

const keycloak = import.meta.env.VITE_KEYCLOAK_URL
const realm = import.meta.env.VITE_KEYCLOAK_REALM

export const JUST_SIGNED_IN = 'amt.justSignedIn'

/** Sign-in is Keycloak's job: authorization code flow with PKCE. */
export const oidcSettings: UserManagerSettings = {
  authority: `${keycloak}/realms/${realm}`,
  client_id: import.meta.env.VITE_KEYCLOAK_CLIENT_ID,
  redirect_uri: window.location.origin + '/',
  post_logout_redirect_uri: window.location.origin + '/',
  // `organization` puts the member's organizations and groups in the token,
  // which is what the API (amt-auth) reads roles from.
  scope: 'openid profile email organization',
  // Swap the access token for a fresh one with the refresh token before it runs out.
  automaticSilentRenew: true,
  // Keep the sign-in in localStorage rather than per tab, so opening a project in a new
  // tab or coming back later does not ask for a password again. Keycloak's session
  // still decides how long a sign-in lasts.
  userStore: new WebStorageStateStore({ store: window.localStorage }),
}

export const userManager = new UserManager(oidcSettings)

// Signing out leaves none of the member's unsaved work behind for the next person.
userManager.events.addUserUnloaded(clearDrafts)

export const oidcConfig: AuthProviderProps = {
  userManager,
  // Keycloak redirects back with ?code=...; drop it from the address bar.
  onSigninCallback: () => {
    window.history.replaceState({}, document.title, window.location.pathname)
    // Let the app send organisers to their console once it knows their roles.
    try {
      sessionStorage.setItem(JUST_SIGNED_IN, '1')
    } catch {
      // Without storage, everyone simply stays where they signed in.
    }
  },
}

/** Where to return after signing in: the page the member was on, or `path`. */
export function signInArgs(path = window.location.pathname) {
  return { redirect_uri: window.location.origin + path }
}

/**
 * A fresh access token, for a request the API turned away because the token ran out.
 * Goes straight to the UserManager: react-oidc-context's own signinSilent shows the
 * loading screen, which would throw away whatever is on the page. When Keycloak's
 * session has ended too, sign in again and come back to this page, where drafts wait.
 */
export async function renewSignIn(): Promise<string | undefined> {
  try {
    const user = await userManager.signinSilent()
    return user?.access_token
  } catch {
    await userManager.signinRedirect(signInArgs())
    return undefined
  }
}

/** A sign-in kept from an earlier visit may have run out while the tab was closed: renew it. */
export async function resumeSignIn() {
  const user = await userManager.getUser()
  if (user?.expired && user.refresh_token) await userManager.signinSilent().catch(() => null)
}
