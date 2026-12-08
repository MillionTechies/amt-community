import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { clearDrafts, useDraft } from './drafts'
import { signIn } from './test/auth'

const blank = { title: '', body: '' }

describe('useDraft', () => {
  it('keeps edits for the signed-in member until they are saved', () => {
    signIn({ sub: 'judge-1' })
    const first = renderHook(() => useDraft('note', blank))
    act(() => first.result.current[1]({ title: 'Half done', body: '' }))
    act(() => first.result.current[2].load({ title: 'From the server', body: '' }))
    expect(first.result.current[0].title).toBe('Half done')
    first.unmount()

    const again = renderHook(() => useDraft('note', blank))
    expect(again.result.current[0].title).toBe('Half done')
    expect(again.result.current[2].restored).toBe(true)
    act(() => again.result.current[2].discard())
    expect(again.result.current[2].restored).toBe(false)
    act(() => again.result.current[2].load({ title: 'Saved', body: '' }))
    expect(again.result.current[0].title).toBe('Saved')
    expect(localStorage.getItem('amt.draft.judge-1:note')).toBeNull()
  })

  it('empties the form once posted, and keeps each draft apart', () => {
    const { result } = renderHook(() => useDraft('post', blank))
    act(() => result.current[1]((v) => ({ ...v, body: 'Hello' })))
    expect(JSON.parse(localStorage.getItem('amt.draft.visitor:post')!)).toEqual({ title: '', body: 'Hello' })
    act(() => result.current[2].reset(blank))
    expect(result.current[0]).toEqual(blank)
    expect(localStorage.getItem('amt.draft.visitor:post')).toBeNull()
  })

  it('still works when the browser will not store anything', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => { throw new Error('blocked') })
    const { result } = renderHook(() => useDraft('note', blank))
    act(() => result.current[1]({ title: 'Typed', body: '' }))
    act(() => result.current[2].discard())
    expect(result.current[0].title).toBe('Typed')
    vi.restoreAllMocks()

    vi.stubGlobal('localStorage', undefined)
    expect(() => clearDrafts()).not.toThrow()
    vi.unstubAllGlobals()
  })
})
