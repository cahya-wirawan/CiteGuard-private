import { Monitor, Moon, Sun } from "lucide-react";

import { THEME_CHOICES, type ThemeChoice, useTheme } from "@/lib/theme";
import { cn } from "@/lib/utils";

const LABEL: Record<ThemeChoice, string> = { system: "System", light: "Light", dark: "Dark" };
const ICON = { system: Monitor, light: Sun, dark: Moon } as const;

/** The colour theme menu: a native select, so it works with every keyboard and
 * screen reader without a custom widget. */
export function ThemeToggle({ className }: { className?: string }) {
  const [choice, setChoice] = useTheme();
  const Icon = ICON[choice];
  return (
    <label
      className={cn(
        "relative inline-flex h-8 items-center gap-1.5 rounded-md text-xs text-muted-foreground",
        className,
      )}
    >
      <Icon className="pointer-events-none absolute left-2 size-3.5" aria-hidden />
      <span className="sr-only">Colour theme</span>
      <select
        value={choice}
        onChange={(event) => setChoice(event.target.value as ThemeChoice)}
        className="h-8 rounded-md border border-input bg-card pr-2 pl-7 text-xs text-foreground outline-none focus-visible:ring-[3px] focus-visible:ring-ring"
      >
        {THEME_CHOICES.map((value) => (
          <option key={value} value={value}>
            {LABEL[value]}
          </option>
        ))}
      </select>
    </label>
  );
}
