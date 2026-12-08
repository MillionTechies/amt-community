import type { User } from 'oidc-client-ts'
import { describe, expect, it, vi } from 'vitest'
import { JUST_SIGNED_IN, oidcConfig, oidcSettings, renewSignIn, resumeSignIn, signInArgs, userManager } from './auth'

describe('oidcConfig', () => {
  it('signs in with the realm and client from the environment', () => {
    const settings = oidcSettings
    expect(settings.authority).toBe('https://auth.test/realms/amilliontechies')
    expect(settings.client_id).toBe('community-frontend')
    expect(settings.redirect_uri).toBe(`${window.location.origin}/`)
    expect(settings.scope).toContain('organization')
  })

  it('drops the code from the address bar and remembers the sign-in, even when storage is blocked', () => {
    window.history.replaceState({}, '', '/events?code=abc&state=xyz')
    oidcConfig.onSigninCallback?.(undefined)
    expect(window.location.search).toBe('')
    expect(window.location.pathname).toBe('/events')
    expect(sessionStorage.getItem(JUST_SIGNED_IN)).toBe('1')

    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    window.history.replaceState({}, '', '/?code=abc')
    expect(() => oidcConfig.onSigninCallback?.(undefined)).not.toThrow()
    expect(window.location.search).toBe('')
    setItem.mockRestore()
  })
})

describe('signInArgs', () => {
  it('returns to the current page, or to the given path', () => {
    window.history.replaceState({}, '', '/hackathons/demo')
    expect(signInArgs()).toEqual({ redirect_uri: `${window.location.origin}/hackathons/demo` })
    expect(signInArgs('/console')).toEqual({ redirect_uri: `${window.location.origin}/console` })
  })
})

describe('staying signed in', () => {
  it('keeps the sign-in for every tab, and forgets unsaved work on sign-out', async () => {
    expect(oidcSettings.userStore).toBeDefined()
    localStorage.setItem('amt.draft.user-1:profile', '{}')
    localStorage.setItem('amt.other', '1')
    await userManager.events.unload()
    expect(localStorage.getItem('amt.draft.user-1:profile')).toBeNull()
    expect(localStorage.getItem('amt.other')).toBe('1')
  })

  it('renews the token quietly, or signs in again and comes back to the page', async () => {
    const silent = vi.spyOn(userManager, 'signinSilent').mockResolvedValueOnce({ access_token: 'fresh' } as User)
    const redirect = vi.spyOn(userManager, 'signinRedirect').mockResolvedValue()
    expect(await renewSignIn()).toBe('fresh')
    expect(redirect).not.toHaveBeenCalled()

    window.history.replaceState({}, '', '/hackathons/demo/judge')
    silent.mockRejectedValueOnce(new Error('Session not active'))
    expect(await renewSignIn()).toBeUndefined()
    expect(redirect).toHaveBeenCalledWith({ redirect_uri: `${window.location.origin}/hackathons/demo/judge` })
    vi.restoreAllMocks()
  })

  it('renews a kept sign-in that ran out while the tab was closed', async () => {
    const silent = vi.spyOn(userManager, 'signinSilent').mockRejectedValue(new Error('Session not active'))
    const getUser = vi.spyOn(userManager, 'getUser').mockResolvedValueOnce({ expired: false, refresh_token: 'r' } as User)
    await resumeSignIn()
    expect(silent).not.toHaveBeenCalled()

    getUser.mockResolvedValueOnce({ expired: true, refresh_token: 'r' } as User)
    await expect(resumeSignIn()).resolves.toBeUndefined()
    expect(silent).toHaveBeenCalledOnce()
    vi.restoreAllMocks()
  })
})
