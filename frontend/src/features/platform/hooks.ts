import { useCallback, useEffect, useState } from 'react'
import { api, errorMessage, type Paper } from '../../api/client'

/** Runs an async loader on mount and whenever `deps` change; exposes reload and error. */
export function useLoad<T>(loader: () => Promise<T>, deps: unknown[]): {
  data: T | null
  error: string | null
  loading: boolean
  reload: () => void
  setData: (value: T | null) => void
} {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    let live = true
    setLoading(true)
    loader()
      .then((value) => {
        if (!live) return
        setData(value)
        setError(null)
      })
      .catch((err: unknown) => live && setError(errorMessage(err)))
      .finally(() => live && setLoading(false))
    return () => {
      live = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick])
  const reload = useCallback(() => setTick((t) => t + 1), [])
  return { data, error, loading, reload, setData }
}

/** Wraps an action with a busy flag and an error message. */
export function useAction(): [boolean, string | null, (fn: () => Promise<unknown>) => Promise<void>, (e: string | null) => void] {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const run = useCallback(async (fn: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      await fn()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }, [])
  return [busy, error, run, setError]
}

/** Every paper the user can read (library + shared workspaces), loaded page by page. */
export function useLibrary(): { papers: Paper[]; error: string | null } {
  const [papers, setPapers] = useState<Paper[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    const load = async () => {
      const all: Paper[] = []
      for (let offset = 0; offset < 2000; offset += 100) {
        const page = await api.papers(100, offset)
        all.push(...page.items)
        if (all.length >= page.total || page.items.length === 0) break
      }
      if (live) setPapers(all)
    }
    load().catch((err: unknown) => live && setError(errorMessage(err)))
    return () => {
      live = false
    }
  }, [])
  return { papers, error }
}

export function when(iso: string | null | undefined): string {
  if (!iso) return ''
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString()
}
