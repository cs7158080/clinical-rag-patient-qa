import { ChevronDown, RefreshCw } from "lucide-react"
import { useState } from "react"

import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover"
import type { Patient } from "@/lib/api"
import { cn } from "@/lib/utils"

export function PatientPicker({
  patients,
  selected,
  refreshing,
  onSelect,
  onRefresh,
}: {
  patients: Patient[] | null
  selected: Patient | undefined
  refreshing: boolean
  onSelect: (id: string) => void
  onRefresh: () => void
}) {
  const [open, setOpen] = useState(false)
  const label =
    selected?.name ?? (patients === null ? "טוען מטופלים…" : "אין מטופלים")

  return (
    <div className="flex min-w-0 items-center gap-2">
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          disabled={!patients?.length}
          aria-label={`מטופל/ת: ${label}. לחצי להחלפה`}
          className="group flex min-w-0 items-center gap-3 rounded-lg px-3 py-1.5 text-start transition-colors outline-none hover:bg-binder-soft focus-visible:ring-3 focus-visible:ring-voice disabled:pointer-events-none"
        >
          <span className="min-w-0">
            <span className="block text-sm text-white/80">מטופל/ת</span>
            <span className="block truncate font-heading text-3xl font-semibold">
              {label}
            </span>
          </span>
          <ChevronDown
            aria-hidden="true"
            className="size-6 shrink-0 text-voice transition-transform group-data-[state=open]:rotate-180"
          />
        </PopoverTrigger>
        <PopoverContent align="start" className="w-80 p-0" dir="rtl">
          <Command
            filter={(_id, search, keywords) =>
              keywords?.[0]?.includes(search.trim()) ? 1 : 0
            }
          >
            <CommandInput
              placeholder="חיפוש לפי שם…"
              aria-label="חיפוש מטופל/ת"
            />
            <CommandList label="מטופלים" className="max-h-80">
              <CommandEmpty>לא נמצא מטופל/ת בשם הזה</CommandEmpty>
              <CommandGroup>
                {patients?.map((patient) => (
                  <CommandItem
                    key={patient.id}
                    value={patient.id}
                    keywords={[patient.name]}
                    data-checked={patient.id === selected?.id}
                    className="py-2 text-base"
                    onSelect={() => {
                      onSelect(patient.id)
                      setOpen(false)
                    }}
                  >
                    <span className="truncate">{patient.name}</span>
                  </CommandItem>
                ))}
              </CommandGroup>
            </CommandList>
          </Command>
        </PopoverContent>
      </Popover>
      <button
        type="button"
        onClick={onRefresh}
        disabled={refreshing}
        aria-label="רענון רשימת המטופלים"
        title="רענון רשימת המטופלים"
        className="shrink-0 rounded-lg p-2.5 text-white/85 transition-colors outline-none hover:bg-binder-soft hover:text-white focus-visible:ring-3 focus-visible:ring-voice"
      >
        <RefreshCw
          aria-hidden="true"
          className={cn("size-5", refreshing && "animate-spin")}
        />
      </button>
    </div>
  )
}
