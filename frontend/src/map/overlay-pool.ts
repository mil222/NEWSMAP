// Keep SDK overlays and their DOM nodes alive; attach/detach only changed entries.
export class OverlayPool<T, D> {
  private entries = new Map<string, T>()
  private attached = new Set<string>()
  constructor(private create: (data: D) => T, private update: (entry: T, data: D) => void,
    private show: (entry: T, visible: boolean) => void) {}

  reconcile(items: { key: string; data: D }[]): T[] {
    const next = new Set(items.map((item) => item.key))
    for (const key of this.attached) {
      if (!next.has(key)) this.show(this.entries.get(key)!, false)
    }
    const result = items.map(({ key, data }) => {
      let entry = this.entries.get(key)
      if (!entry) {
        entry = this.create(data)
        this.entries.set(key, entry)
      } else this.update(entry, data)
      if (!this.attached.has(key)) this.show(entry, true)
      return entry
    })
    this.attached = next
    return result
  }

  clear() {
    for (const key of this.attached) this.show(this.entries.get(key)!, false)
    this.attached.clear()
    this.entries.clear()
  }
}
