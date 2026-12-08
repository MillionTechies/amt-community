/**
 * Unsaved work kept in the browser, so a sign-in that runs out, a reload or a closed tab
 * does not lose what someone was typing. Each draft belongs to the signed-in member and
 * goes once it is saved, or when they sign out.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { SetStateAction } from 'react'
import { useAuth } from 'react-oidc-context'

const PREFIX = 'amt.draft.'

function read<T>(key: string): T | undefined {
  try {
    const raw = localStorage.getItem(key)
    return raw === null ? undefined : (JSON.parse(raw) as T)
  } catch {
    return undefined
  }
}

function write(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // Storage full or blocked: the form still works, it just is not kept.
  }
}

function forget(key: string) {
  try {
    localStorage.removeItem(key)
  } catch {
    // Nothing was kept if storage is blocked.
  }
}

/** Forget every draft in this browser: on sign-out, so the next person never sees them. */
export function clearDrafts() {
  try {
    Object.keys(localStorage).filter((key) => key.startsWith(PREFIX)).forEach(forget)
  } catch {
    // Nothing was kept if storage is blocked.
  }
}

export interface Draft<T> {
  /** A draft from an earlier visit was put back into the form, and is not saved yet. */
  restored: boolean
  /** Fill the form from the server, unless the member has changed it since. */
  load: (value: T) => void
  /** The work is saved: stop keeping a copy. */
  discard: () => void
  /** The work is saved: stop keeping a copy and empty the form for the next one. */
  reset: (value: T) => void
}

/**
 * useState that also keeps the value in the browser while the member edits it.
 *
 *   const [form, setForm, draft] = useDraft(`submission:${slug}`, blank)
 *   useEffect(() => { if (data) draft.load(fromServer(data)) }, [data])
 *   save.mutate(undefined, { onSuccess: draft.discard })
 */
export function useDraft<T>(name: string, initial: T): [T, (next: SetStateAction<T>) => void, Draft<T>] {
  const sub = useAuth().user?.profile.sub ?? 'visitor'
  const key = `${PREFIX}${sub}:${name}`
  const [saved] = useState(() => read<T>(key))
  const [value, setValue] = useState<T>(saved ?? initial)
  const [edited, setEdited] = useState(saved !== undefined)
  const [restored, setRestored] = useState(saved !== undefined)
  // Read by load(), which must not change identity as the member types.
  const editedNow = useRef(edited)

  useEffect(() => {
    if (edited) write(key, value)
  }, [edited, key, value])

  const set = useCallback((next: SetStateAction<T>) => {
    editedNow.current = true
    setEdited(true)
    setValue(next)
  }, [])
  const load = useCallback((next: T) => {
    if (editedNow.current === false) setValue(next)
  }, [])
  const discard = useCallback(() => {
    editedNow.current = false
    setEdited(false)
    setRestored(false)
    forget(key)
  }, [key])
  const reset = useCallback((next: T) => {
    discard()
    setValue(next)
  }, [discard])
  const draft = useMemo(() => ({ restored, load, discard, reset }), [restored, load, discard, reset])
  return [value, set, draft]
}
