export async function mapConcurrent(items, limit, task, { signal } = {}) {
  const output = new Array(items.length)
  let next = 0, failed = false
  async function worker() {
    while (!failed) {
      signal?.throwIfAborted()
      const index = next++
      if (index >= items.length) return
      try { output[index] = await task(items[index], index) }
      catch (error) { failed = true; throw error }
    }
  }
  await Promise.all(Array.from({ length: Math.min(Math.max(1, limit), items.length) }, worker))
  return output
}
