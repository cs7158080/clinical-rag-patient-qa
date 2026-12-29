export type Entry = {
  id: number
  question: string
  askedAt: Date
  /** null while the answer is being prepared */
  answer: string | null
  ok: boolean
}
export type History = Record<string, Entry[]>

export const HISTORY_LIMIT = 20

/** Newest first; the oldest entry drops out past the limit. */
export function addEntry(history: History, patientId: string, entry: Entry) {
  const entries = [entry, ...(history[patientId] ?? [])]
  return { ...history, [patientId]: entries.slice(0, HISTORY_LIMIT) }
}

export function answerEntry(
  history: History,
  patientId: string,
  entryId: number,
  reply: { ok: boolean; answer: string }
) {
  const entries = (history[patientId] ?? []).map((entry) =>
    entry.id === entryId ? { ...entry, ...reply } : entry
  )
  return { ...history, [patientId]: entries }
}
