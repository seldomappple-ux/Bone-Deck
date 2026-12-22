export function scrollCache(space: string, key: string, n: number) {
  const id = JSON.stringify([space, key, n])
  return {
    read() {
      try {
        return Number(sessionStorage.getItem(id)) || 0
      } catch {
        return 0
      }
    },
    write(value: number) {
      try {
        sessionStorage.setItem(id, String(value))
      } catch {
        /* private mode */
      }
    },
  }
}
export class CommitQueue {
  state: 'idle' | 'saving' | 'failed' = 'idle'
  recovering = false
  private tail: Promise<unknown> = Promise.resolve()
  private generation = 0
  private latest = 0
  private holds = 0
  private pending?: () => void

  private setState(next: 'idle' | 'saving' | 'failed') {
    this.state = next
    if (typeof document !== 'undefined') {
      document.documentElement.dataset.saveState = next
    }
  }

  // Never replace the grabbed tile or the sizing matrix between pointerdown and pointerup.
  hold() {
    this.holds++
    return () =>
      queueMicrotask(() => {
        this.holds--
        this.flush()
      })
  }
  snapshot(draw: () => void) {
    this.pending = draw
    this.flush()
  }
  private flush() {
    if (this.holds || this.state === 'saving') return
    const draw = this.pending
    this.pending = undefined
    draw?.()
  }
  push(
    run: () => Promise<unknown>,
    refresh: () => Promise<unknown>,
    recover: (error: unknown, reloadFailed: boolean) => void,
    refreshOnError = true,
  ): Promise<boolean> {
    if (this.recovering) return Promise.resolve(false)
    const generation = this.generation
    const seq = ++this.latest
    this.pending = undefined
    this.setState('saving')
    const job = this.tail.then(async () => {
      if (generation !== this.generation) return false
      try {
        await run()
        if (this.latest !== seq) return true
        await refresh()
        if (this.latest === seq) {
          this.setState('idle')
          this.flush()
        }
        return true
      } catch (error) {
        // Subsequent optimistic operations depend on this one. Re-read before accepting another.
        this.generation++
        this.recovering = true
        this.pending = undefined
        if (refreshOnError) {
          try {
            await refresh()
          } catch {
            /* fall back to the last confirmed snapshot */
          }
        }
        this.setState('failed')
        this.recovering = false
        recover(error, refreshOnError && !this.pending)
        this.flush()
        return false
      }
    })
    this.tail = job
    return job
  }
}
