export type Patient = { id: string; name: string }
export type FileList = { files: string[]; message: string }
export type LoadStatus = "ok" | "skipped" | "ignored" | "blocked" | "error"
export type LoadItem = {
  name: string
  status: LoadStatus
  message: string
  warnings: string[]
  can_retry: boolean
}
export type LoadProgress = { current: number; total: number; name: string }
export type LoadReply = {
  ok: boolean
  summary: string
  items: LoadItem[]
  notice: string
}

const UNREACHABLE = "המערכת אינה מגיבה. סגרי אותה ופתחי מחדש."
const NO_TOKEN = "החלון נפתח בלי הרשאת גישה. סגרי את המערכת ופתחי אותה מחדש."
const SERVER_ERROR =
  "אירעה שגיאה במערכת, והפרטים נרשמו ביומן. אם היא חוזרת, יש לפנות לתמיכה."

class ServerError extends Error {}
class TokenError extends Error {}

// The launcher puts the token after "#". Kept in memory only, and removed from the address.
const token = location.hash.slice(1)
if (token) history.replaceState(null, "", location.pathname)

/** The server answering with an error is not the same as no server at all. */
export function failureMessage(error: unknown) {
  if (error instanceof TokenError) return NO_TOKEN
  return error instanceof ServerError ? SERVER_ERROR : UNREACHABLE
}

async function call<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(
    `/api${path}`,
    body === undefined
      ? { headers: { "X-App-Token": token } }
      : {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Token": token,
          },
          body: JSON.stringify(body),
        }
  )
  if (response.status === 403) throw new TokenError()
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
  loadState: () =>
    call<{ at: string | null; progress: LoadProgress | null }>("/load"),
  load: (retryBlocked: boolean) =>
    call<LoadReply>("/load", { retry_blocked: retryBlocked }),
}
