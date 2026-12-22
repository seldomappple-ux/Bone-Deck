export type Mode = 'B' | 'C'
export type Zone = 'merge' | 'join' | 'child'
export type Hit = { key: string; left: number; top: number; width: number; height: number; group: boolean }
export function contains(hit: Omit<Hit, 'key' | 'group'>, x: number, y: number, pad = 0) {
  return (
    x >= hit.left - pad &&
    x <= hit.left + hit.width + pad &&
    y >= hit.top - pad &&
    y <= hit.top + hit.height + pad
  )
}
// Coordinates belong to the resting board. Transformed neighbours never become accidental targets.
export class Dwell {
  private start = 0
  private px = 0
  private py = 0
  private key = ''
  armed?: Hit
  reset() {
    this.armed = undefined
    this.key = ''
  }
  sample(mode: Mode, hit: Hit | undefined, x: number, y: number, now: number) {
    if (this.armed && !contains(this.armed, x, y, 12)) this.reset()
    if (!this.armed) {
      if (!hit) {
        this.reset()
        return
      }
      const cx = (x - hit.left) / hit.width,
        cy = (y - hit.top) / hit.height
      if (mode === 'B' && (Math.abs(cx - 0.5) > 0.29 || Math.abs(cy - 0.5) > 0.29)) {
        this.reset()
        return
      }
      if (this.key !== hit.key || Math.hypot(x - this.px, y - this.py) > 9) {
        this.key = hit.key
        this.px = x
        this.py = y
        this.start = now
      }
      if (now - this.start < (mode === 'B' ? 230 : 380)) return mode === 'B' ? 'steady' : undefined
      this.armed = hit
    }
    const a = this.armed
    if (a.group) return 'join'
    return x < a.left + a.width * 0.45 && y < a.top + a.height * 0.45 ? 'child' : 'merge'
  }
}
