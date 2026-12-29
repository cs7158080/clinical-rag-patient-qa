import {
  Ban,
  CircleCheck,
  CircleDashed,
  CircleX,
  FolderSync,
  RotateCw,
  SkipForward,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react"
import { useState } from "react"

import { VoiceWave } from "@/components/voice-wave"
import { Button } from "@/components/ui/button"
import type { LoadItem, LoadProgress, LoadReply, LoadStatus } from "@/lib/api"
import { cn } from "@/lib/utils"

type Filter = LoadStatus | "all" | "warnings"

// Order of the filters and of the list: what needs attention comes first.
const STATUSES: {
  id: LoadStatus
  label: string
  /** the status of one file */
  single: string
  icon: LucideIcon
  color: string
}[] = [
  {
    id: "error",
    label: "שגיאות",
    single: "שגיאה",
    icon: CircleX,
    color: "text-destructive",
  },
  {
    id: "blocked",
    label: "חסומים",
    single: "חסום",
    icon: Ban,
    color: "text-destructive",
  },
  {
    id: "ok",
    label: "נטענו",
    single: "נטען",
    icon: CircleCheck,
    color: "text-success",
  },
  {
    id: "ignored",
    label: "דולגו",
    single: "דולג",
    icon: SkipForward,
    color: "text-muted-foreground",
  },
  {
    id: "skipped",
    label: "ללא שינוי",
    single: "ללא שינוי",
    icon: CircleDashed,
    color: "text-muted-foreground",
  },
]

const dateFormat = new Intl.DateTimeFormat("he-IL", {
  dateStyle: "long",
  timeStyle: "short",
})

export function LoadFiles({
  loading,
  progress,
  reply,
  lastLoad,
  onLoad,
}: {
  loading: boolean
  progress: LoadProgress | null
  reply: LoadReply | null
  lastLoad: string | null
  onLoad: (retryBlocked: boolean) => void
}) {
  return (
    <div className="space-y-6">
      <section className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border bg-card p-5">
        <div className="min-w-0">
          <h2 className="font-heading text-xl font-medium">
            טעינת מסמכים חדשים
          </h2>
          <p className="mt-1 text-muted-foreground">
            מסמך חדש נכלל בתשובות רק אחרי טעינה.
          </p>
          <p className="mt-1 text-sm text-muted-foreground">
            {lastLoad
              ? `טעינה אחרונה: ${dateFormat.format(new Date(lastLoad))}`
              : "עדיין לא בוצעה טעינה"}
          </p>
        </div>
        <Button
          onClick={() => onLoad(false)}
          disabled={loading}
          className="h-11 gap-2 rounded-xl px-5 text-base"
        >
          <FolderSync aria-hidden="true" />
          הפעל טעינה
        </Button>
      </section>

      <div aria-live="polite">
        {loading ? (
          <div className="flex items-center gap-4 px-5 py-4 text-lg text-muted-foreground">
            <VoiceWave active bars={9} className="h-8 text-primary" />
            <div className="min-w-0">
              <p>טוענת קבצים… הפעולה עשויה להימשך כמה דקות.</p>
              {progress && (
                <p aria-live="off" className="text-base wrap-anywhere">
                  <span className="tabular-nums">
                    קובץ {progress.current} מתוך {progress.total}
                  </span>
                  : <bdi className="font-semibold">{progress.name}</bdi>
                </p>
              )}
            </div>
          </div>
        ) : (
          reply && <Report reply={reply} onRetry={() => onLoad(true)} />
        )}
      </div>
    </div>
  )
}

function Report({ reply, onRetry }: { reply: LoadReply; onRetry: () => void }) {
  const [filter, setFilter] = useState<Filter>("all")
  const withWarnings = reply.items.filter((item) => item.warnings.length)
  const filters: { id: Filter; label: string; count: number }[] = [
    { id: "all" as const, label: "כל הקבצים", count: reply.items.length },
    ...STATUSES.map(({ id, label }) => ({
      id,
      label,
      count: reply.items.filter((item) => item.status === id).length,
    })),
    { id: "warnings" as const, label: "עם אזהרות", count: withWarnings.length },
  ].filter(({ count }) => count > 0)

  const shown =
    filter === "warnings"
      ? withWarnings
      : STATUSES.flatMap(({ id }) =>
          reply.items.filter(
            (item) => item.status === id && (filter === "all" || filter === id)
          )
        )

  return (
    <section aria-label="תוצאות הטעינה" className="space-y-4">
      <p
        className={cn(
          "text-lg font-semibold whitespace-pre-line",
          !reply.ok && "text-destructive"
        )}
      >
        {reply.summary}
      </p>
      {reply.notice && (
        <p className="flex gap-2 font-semibold text-warning">
          <TriangleAlert aria-hidden="true" className="mt-1 size-4 shrink-0" />
          <span className="min-w-0 wrap-anywhere">{reply.notice}</span>
        </p>
      )}
      {reply.items.some((item) => item.can_retry) && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <Button
            variant="outline"
            onClick={onRetry}
            className="h-10 gap-2 rounded-xl px-4 text-base"
          >
            <RotateCw aria-hidden="true" />
            נסי שוב
          </Button>
          <p className="text-sm text-muted-foreground">
            טוען שוב גם קבצים ש-NetFree חסם. בטעינה רגילה מדלגים עליהם עד
            שישתנו.
          </p>
        </div>
      )}
      {reply.items.length > 0 && (
        <>
          <div
            role="group"
            aria-label="סינון לפי תוצאה"
            className="flex flex-wrap gap-2"
          >
            {filters.map(({ id, label, count }) => (
              <button
                key={id}
                type="button"
                aria-pressed={filter === id}
                onClick={() => setFilter(id)}
                className="rounded-full border bg-card px-4 py-1.5 transition-colors outline-none hover:border-primary focus-visible:ring-3 focus-visible:ring-ring aria-pressed:border-primary aria-pressed:bg-primary aria-pressed:text-primary-foreground"
              >
                {label} <strong className="tabular-nums">{count}</strong>
              </button>
            ))}
          </div>
          <ul className="divide-y overflow-hidden rounded-2xl border bg-card">
            {shown.map((item, index) => (
              <ReportRow key={`${index}-${item.name}`} item={item} />
            ))}
          </ul>
        </>
      )}
    </section>
  )
}

function ReportRow({ item }: { item: LoadItem }) {
  const {
    icon: Icon,
    single,
    color,
  } = STATUSES.find(({ id }) => id === item.status)!
  return (
    <li className="flex gap-3 px-5 py-3 [contain-intrinsic-size:auto_3.25rem] [content-visibility:auto]">
      <Icon aria-hidden="true" className={cn("mt-1 size-5 shrink-0", color)} />
      <div className="min-w-0 wrap-anywhere">
        <p>
          <bdi className="font-semibold">{item.name}</bdi>
          <span className={cn("ms-2 text-sm", color)}>{single}</span>
        </p>
        {item.message && <p className={cn("text-sm", color)}>{item.message}</p>}
        {item.warnings.map((warning, index) => (
          <p key={index} className="mt-0.5 flex gap-1.5 text-sm text-warning">
            <TriangleAlert
              aria-label="אזהרה"
              role="img"
              className="mt-0.5 size-4 shrink-0"
            />
            <span>{warning}</span>
          </p>
        ))}
      </div>
    </li>
  )
}
