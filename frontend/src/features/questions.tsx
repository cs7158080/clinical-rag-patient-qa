import {
  Check,
  ChevronDown,
  Copy,
  CornerDownLeft,
  RotateCcw,
} from "lucide-react"
import { useEffect, useRef, useState } from "react"

import { VoiceWave } from "@/components/voice-wave"
import { Button } from "@/components/ui/button"
import { Answer } from "@/features/answer"
import type { Entry } from "@/lib/history"
import { cn } from "@/lib/utils"

const EXAMPLES = [
  "על מה עבדנו בשלושת החודשים האחרונים?",
  "מה מצב ההתקדמות מול היעדים?",
  "מה ההבדל בין האבחון לסיכום הטיפול?",
  "מה הגיל?",
]

const timeFormat = new Intl.DateTimeFormat("he-IL", {
  hour: "2-digit",
  minute: "2-digit",
})

export function Questions({
  entries,
  busy,
  hasPatient,
  onAsk,
}: {
  entries: Entry[]
  busy: boolean
  hasPatient: boolean
  onAsk: (question: string) => void
}) {
  const [draft, setDraft] = useState("")
  const [hint, setHint] = useState("")
  const input = useRef<HTMLTextAreaElement>(null)

  function submit() {
    if (busy) return
    const question = draft.trim()
    if (!question || !hasPatient) {
      setHint(question ? "אנא בחרי מטופל/ת תחילה" : "אנא הקלידי שאלה")
      input.current?.focus()
      return
    }
    setHint("")
    setDraft("")
    onAsk(question)
  }

  return (
    <div className="space-y-6">
      <form
        onSubmit={(event) => {
          event.preventDefault()
          submit()
        }}
      >
        <label
          htmlFor="question"
          className="mb-2 block font-heading text-lg font-medium"
        >
          מה תרצי לדעת?
        </label>
        <div className="flex items-end gap-2 rounded-2xl border border-input bg-card p-2 transition-[border-color,box-shadow] focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/30">
          <textarea
            id="question"
            name="question"
            ref={input}
            rows={1}
            value={draft}
            autoComplete="off"
            aria-describedby="question-help"
            placeholder="לדוגמה: על מה עבדנו בשלושת החודשים האחרונים?"
            className="field-sizing-content max-h-40 min-h-11 min-w-0 flex-1 resize-none bg-transparent px-3 py-2 text-lg outline-none placeholder:text-muted-foreground"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (
                event.key === "Enter" &&
                !event.shiftKey &&
                !event.nativeEvent.isComposing
              ) {
                event.preventDefault()
                submit()
              }
            }}
          />
          <Button
            type="submit"
            disabled={busy}
            className="h-11 gap-2 rounded-xl px-5 text-base"
          >
            שלח
            <CornerDownLeft aria-hidden="true" />
          </Button>
        </div>
        <p id="question-help" className="mt-2 text-sm text-muted-foreground">
          בינתיים המערכת מתייחסת לכל שאלה בפני עצמה ולא זוכרת שאלות קודמות.
        </p>
        <p className="mt-1 text-sm text-muted-foreground">
          התשובות נכתבות על ידי בינה מלאכותית (AI), שעלולה לטעות. כדאי לבדוק
          פרטים חשובים מול המסמכים.
        </p>
        <p role="alert" className="text-sm font-semibold text-destructive">
          {hint}
        </p>
      </form>

      {entries.length === 0 ? (
        <section aria-labelledby="examples">
          <h2 id="examples" className="mb-3 text-muted-foreground">
            אפשר להתחיל מאחת השאלות האלה:
          </h2>
          <ul className="grid gap-2 sm:grid-cols-2">
            {EXAMPLES.map((example) => (
              <li key={example}>
                <button
                  type="button"
                  className="w-full rounded-xl border bg-card px-4 py-3 text-start transition-colors outline-none hover:border-primary hover:bg-accent focus-visible:ring-3 focus-visible:ring-ring"
                  onClick={() => {
                    setDraft(example)
                    input.current?.focus()
                  }}
                >
                  {example}
                </button>
              </li>
            ))}
          </ul>
        </section>
      ) : (
        <ol className="space-y-3" aria-label="שאלות ותשובות, מהחדשה לישנה">
          {entries.map((entry, index) => (
            <li key={entry.id}>
              <EntryCard
                entry={entry}
                latest={index === 0}
                busy={busy}
                onRetry={() => onAsk(entry.question)}
              />
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

function EntryCard({
  entry,
  latest,
  busy,
  onRetry,
}: {
  entry: Entry
  latest: boolean
  busy: boolean
  onRetry: () => void
}) {
  const [toggled, setToggled] = useState<boolean | null>(null)
  const open = toggled ?? latest
  const bodyId = `answer-${entry.id}`

  return (
    <article className="overflow-hidden rounded-2xl border bg-card">
      <h2>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={bodyId}
          onClick={() => setToggled(!open)}
          className="flex w-full items-center gap-3 px-5 py-4 text-start transition-colors outline-none hover:bg-muted/60 focus-visible:ring-3 focus-visible:ring-ring focus-visible:ring-inset"
        >
          <span
            className={cn(
              "min-w-0 flex-1 font-heading font-medium wrap-anywhere",
              latest ? "text-xl" : "text-base",
              !open && "truncate"
            )}
          >
            {entry.question}
          </span>
          <time
            dateTime={entry.askedAt.toISOString()}
            className="shrink-0 text-sm text-muted-foreground tabular-nums"
          >
            {timeFormat.format(entry.askedAt)}
          </time>
          <ChevronDown
            aria-hidden="true"
            className={cn(
              "size-5 shrink-0 text-muted-foreground transition-transform",
              open && "rotate-180"
            )}
          />
        </button>
      </h2>
      <div id={bodyId} hidden={!open} className="px-5 pb-5" aria-live="polite">
        {entry.answer === null ? (
          <div className="flex items-center gap-4 py-3 text-lg text-muted-foreground">
            <VoiceWave active bars={9} className="h-8 text-primary" />
            מחפשת תשובה…
          </div>
        ) : entry.ok ? (
          <>
            <Answer text={entry.answer} />
            <CopyButton text={entry.answer} />
          </>
        ) : (
          <>
            <p className="font-semibold whitespace-pre-line text-destructive">
              {entry.answer}
            </p>
            <Button
              variant="outline"
              className="mt-4"
              disabled={busy}
              onClick={onRetry}
            >
              <RotateCcw aria-hidden="true" />
              שאלי שוב
            </Button>
          </>
        )}
      </div>
    </article>
  )
}

function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle")

  useEffect(() => {
    if (state === "idle") return
    const timer = setTimeout(() => setState("idle"), 2000)
    return () => clearTimeout(timer)
  }, [state])

  const label = {
    idle: "העתקת התשובה",
    copied: "התשובה הועתקה",
    failed: "ההעתקה נכשלה",
  }[state]

  return (
    <Button
      variant="ghost"
      className="-ms-2.5 mt-4 text-muted-foreground"
      onClick={() =>
        navigator.clipboard.writeText(text).then(
          () => setState("copied"),
          () => setState("failed")
        )
      }
    >
      {state === "copied" ? (
        <Check aria-hidden="true" />
      ) : (
        <Copy aria-hidden="true" />
      )}
      {label}
    </Button>
  )
}
