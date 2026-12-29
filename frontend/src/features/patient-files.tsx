import {
  ExternalLink,
  File,
  FileImage,
  FileSpreadsheet,
  FileText,
  Folder,
} from "lucide-react"
import { useEffect, useState } from "react"

import { api, failureMessage, type FileList } from "@/lib/api"
import { cn } from "@/lib/utils"

function iconFor(name: string) {
  const extension = name.split(".").pop()?.toLowerCase() ?? ""
  if (["doc", "docx", "pdf", "txt", "rtf"].includes(extension)) return FileText
  if (["xls", "xlsx", "csv"].includes(extension)) return FileSpreadsheet
  if (["jpg", "jpeg", "png", "gif", "bmp"].includes(extension)) return FileImage
  return File
}

/** The server lists files folder by folder, so the order inside each group is kept. */
function groupByFolder(files: string[]) {
  const groups = new Map<string, string[]>()
  for (const file of files) {
    const folder = file.slice(0, Math.max(file.lastIndexOf("/"), 0))
    groups.set(folder, [...(groups.get(folder) ?? []), file])
  }
  return [...groups]
}

/** Mounted with key={patientId}: each patient starts from a clean state. */
export function PatientFiles({ patientId }: { patientId: string }) {
  const [list, setList] = useState<FileList | null>(null)
  const [status, setStatus] = useState({ ok: true, message: "" })

  useEffect(() => {
    let current = true
    api
      .files(patientId)
      .catch((error) => ({ files: [], message: failureMessage(error) }))
      .then((reply) => current && setList(reply))
    return () => {
      current = false
    }
  }, [patientId])

  async function open(file: string) {
    setStatus({ ok: true, message: "פותחת את הקובץ…" })
    setStatus(
      await api
        .openFile(patientId, file)
        .catch((error) => ({ ok: false, message: failureMessage(error) }))
    )
  }

  if (!list)
    return <p className="text-muted-foreground">טוענת את רשימת הקבצים…</p>
  if (!list.files.length)
    return (
      <p className="rounded-2xl border border-dashed border-input px-5 py-8 text-center text-lg text-muted-foreground">
        {list.message}
      </p>
    )

  return (
    <div className="space-y-5">
      <div className="flex min-h-7 flex-wrap items-baseline justify-between gap-x-6">
        <h2 className="font-heading text-lg font-medium">
          לחיצה על קובץ פותחת אותו
        </h2>
        <p
          role="status"
          className={cn(
            "min-w-0 font-semibold wrap-anywhere",
            status.ok ? "text-success" : "text-destructive"
          )}
        >
          {status.message}
        </p>
      </div>
      {groupByFolder(list.files).map(([folder, files]) => (
        <section key={folder} aria-label={folder || "תיקייה ראשית"}>
          {folder && (
            <h3 className="mb-2 flex items-center gap-2 font-semibold text-muted-foreground">
              <Folder aria-hidden="true" className="size-4" />
              <bdi>{folder}</bdi>
            </h3>
          )}
          <ul className="divide-y overflow-hidden rounded-2xl border bg-card">
            {files.map((file) => {
              const name = file.slice(file.lastIndexOf("/") + 1)
              const Icon = iconFor(name)
              return (
                <li key={file}>
                  <button
                    type="button"
                    onClick={() => open(file)}
                    className="group flex w-full items-center gap-3 px-5 py-3.5 text-start transition-colors outline-none hover:bg-accent focus-visible:ring-3 focus-visible:ring-ring focus-visible:ring-inset"
                  >
                    <Icon
                      aria-hidden="true"
                      className="size-5 shrink-0 text-primary"
                    />
                    <bdi className="min-w-0 flex-1 truncate">{name}</bdi>
                    <ExternalLink
                      aria-hidden="true"
                      className="size-4 shrink-0 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100"
                    />
                  </button>
                </li>
              )
            })}
          </ul>
        </section>
      ))}
    </div>
  )
}
