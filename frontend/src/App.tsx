import { FileUp, FolderOpen, MessageCircleQuestion } from "lucide-react"
import { Tabs } from "radix-ui"
import { useCallback, useEffect, useRef, useState } from "react"

import { VoiceWave } from "@/components/voice-wave"
import { LoadFiles } from "@/features/load-files"
import { PatientFiles } from "@/features/patient-files"
import { PatientPicker } from "@/features/patient-picker"
import { Questions } from "@/features/questions"
import {
  api,
  failureMessage,
  type LoadProgress,
  type LoadReply,
  type Patient,
} from "@/lib/api"
import { addEntry, answerEntry, type History } from "@/lib/history"

const TABS = [
  { id: "questions", label: "שאלות ותשובות", icon: MessageCircleQuestion },
  { id: "load", label: "טעינת קבצים", icon: FileUp },
  { id: "files", label: "קבצי מטופל", icon: FolderOpen },
]

const PROGRESS_INTERVAL_MS = 1000

export default function App() {
  const [tab, setTab] = useState("questions")
  const [patients, setPatients] = useState<Patient[] | null>(null)
  const [patientId, setPatientId] = useState("")
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState("")
  const [history, setHistory] = useState<History>({})
  const [asking, setAsking] = useState(false)
  const [loading, setLoading] = useState(false)
  const [loadReply, setLoadReply] = useState<LoadReply | null>(null)
  const [progress, setProgress] = useState<LoadProgress | null>(null)
  const [lastLoad, setLastLoad] = useState<string | null>(null)
  const nextEntryId = useRef(1)

  const fetchPatients = useCallback(async () => {
    try {
      const list = await api.patients()
      setPatients(list)
      setPatientId((id) =>
        list.some((p) => p.id === id) ? id : (list[0]?.id ?? "")
      )
      setError("")
    } catch (error) {
      setPatients((list) => list ?? [])
      setError(failureMessage(error))
    }
  }, [])

  const fetchLastLoad = useCallback(async () => {
    const reply = await api.loadState().catch(() => null)
    if (reply) setLastLoad(reply.at)
  }, [])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- state is set after the fetch
    void fetchPatients()
    void fetchLastLoad()
  }, [fetchPatients, fetchLastLoad])

  async function refresh() {
    setRefreshing(true)
    await fetchPatients()
    setRefreshing(false)
  }

  async function ask(question: string) {
    // The answer belongs to this patient even if another one is selected meanwhile.
    const askedPatient = patientId
    const id = nextEntryId.current++
    setAsking(true)
    setHistory((h) =>
      addEntry(h, askedPatient, {
        id,
        question,
        askedAt: new Date(),
        answer: null,
        ok: true,
      })
    )
    const reply = await api
      .ask(askedPatient, question)
      .catch((error) => ({ ok: false, answer: failureMessage(error) }))
    setHistory((h) => answerEntry(h, askedPatient, id, reply))
    setAsking(false)
  }

  async function load(retryBlocked: boolean) {
    setLoading(true)
    setLoadReply(null)
    setProgress(null)
    const poll = setInterval(async () => {
      const state = await api.loadState().catch(() => null)
      if (state?.progress) setProgress(state.progress)
    }, PROGRESS_INTERVAL_MS)
    const reply = await api.load(retryBlocked).catch((error) => ({
      ok: false,
      summary: failureMessage(error),
      items: [],
      notice: "",
    }))
    clearInterval(poll)
    setLoadReply(reply)
    setLoading(false)
    await Promise.all([fetchLastLoad(), fetchPatients()])
  }

  const selected = patients?.find((p) => p.id === patientId)

  return (
    <Tabs.Root value={tab} onValueChange={setTab}>
      <header className="bg-binder text-white">
        <div className="mx-auto max-w-5xl px-6 pt-5">
          <div className="flex items-center justify-between gap-6">
            <h1 className="text-white/80">
              מערכת שאלות ותשובות — תיקי מטופלים
            </h1>
          </div>
          <div className="mt-3 flex items-center justify-between gap-8">
            <div className="-ms-3 min-w-0">
              <PatientPicker
                patients={patients}
                selected={selected}
                refreshing={refreshing}
                onSelect={setPatientId}
                onRefresh={refresh}
              />
            </div>
            <VoiceWave
              active={asking || loading}
              className="h-14 shrink-0 max-md:hidden"
            />
          </div>
          <Tabs.List aria-label="מסכי המערכת" className="mt-5 flex gap-1">
            {TABS.map(({ id, label, icon: Icon }) => (
              <Tabs.Trigger
                key={id}
                value={id}
                className="flex items-center gap-2 rounded-t-xl px-5 py-3 font-heading text-white/85 transition-colors outline-none hover:bg-binder-soft hover:text-white focus-visible:ring-3 focus-visible:ring-voice focus-visible:ring-inset data-[state=active]:bg-background data-[state=active]:font-medium data-[state=active]:text-foreground max-sm:px-3"
              >
                <Icon aria-hidden="true" className="size-5 max-sm:hidden" />
                {label}
              </Tabs.Trigger>
            ))}
          </Tabs.List>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-6 py-8">
        <p role="alert" className="font-semibold text-destructive">
          {error}
        </p>
        <Tabs.Content
          value="questions"
          forceMount
          hidden={tab !== "questions"}
          className="outline-none"
        >
          <Questions
            entries={history[patientId] ?? []}
            busy={asking}
            hasPatient={!!patientId}
            onAsk={ask}
          />
        </Tabs.Content>
        <Tabs.Content value="load" className="outline-none">
          <LoadFiles
            loading={loading}
            progress={progress}
            reply={loadReply}
            lastLoad={lastLoad}
            onLoad={load}
          />
        </Tabs.Content>
        <Tabs.Content value="files" className="outline-none">
          {patientId ? (
            <PatientFiles key={patientId} patientId={patientId} />
          ) : (
            <p className="text-muted-foreground">אנא בחרי מטופל/ת תחילה</p>
          )}
        </Tabs.Content>
      </main>
    </Tabs.Root>
  )
}
