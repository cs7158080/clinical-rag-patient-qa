export type Patient = { id: string; name: string }
export type FileList = { files: string[]; message: string }
export type LoadStatus = "ok" | "skipped" | "ignored" | "blocked" | "error"
export type LoadItem = {
  name: string
  status: LoadStatus
  message: string
  warnings: string[]
}
export type LoadReply = {
  ok: boolean
  summary: string
  items: LoadItem[]
  notice: string
}

const UNREACHABLE = "המערכת אינה מגיבה. סגרי אותה ופתחי מחדש."
const SERVER_ERROR =
  "אירעה שגיאה במערכת, והפרטים נרשמו ביומן. אם היא חוזרת, יש לפנות לתמיכה."

class ServerError extends Error {}

/** The server answering with an error is not the same as no server at all. */
export function failureMessage(error: unknown) {
  return error instanceof ServerError ? SERVER_ERROR : UNREACHABLE
}

async function call<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(
    `/api${path}`,
    body === undefined
      ? undefined
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
  )
  if (!response.ok) throw new ServerError(`HTTP ${response.status}`)
  return response.json()
}

const filesPath = (patientId: string) =>
  `/patients/${encodeURIComponent(patientId)}/files`

export const api = {
  patients: () => call<Patient[]>("/patients"),
  files: (patientId: string) => call<FileList>(filesPath(patientId)),
  openFile: (patientId: string, file: string) =>
    call<{ ok: boolean; message: string }>(`${filesPath(patientId)}/open`, {
      file,
    }),
  ask: (patientId: string, question: string) =>
    call<{ ok: boolean; answer: string }>("/questions", {
      patient_id: patientId,
      question,
    }),
  lastLoad: () => call<{ at: string | null }>("/load"),
  load: () => call<LoadReply>("/load", {}),
}
