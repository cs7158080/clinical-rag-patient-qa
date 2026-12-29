import { cn } from "cn"

const HEIGHTS = [
  30, 55, 40, 80, 60, 100, 70, 45, 85, 35, 60, 95, 50, 75, 40, 65, 30, 50,
]

/** Speech waveform; it moves only while the system is working. */
export function VoiceWave({
  active,
  bars = HEIGHTS.length,
  className,
}: {
  active: boolean
  bars?: number
  className?: string
}) {
  return (
    <div
      aria-hidden="true"
      className={cn("flex items-center gap-1 text-voice", className)}
    >
      {HEIGHTS.slice(0, bars).map((height, i) => (
        <span
          key={i}
          className={cn(
            "w-1 rounded-full bg-current",
            active && "animate-voice"
          )}
          style={{ height: `${height}%`, animationDelay: `${i * -0.13}s` }}
        />
      ))}
    </div>
  )
}
