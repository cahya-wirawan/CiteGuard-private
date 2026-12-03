import {
  BookmarkCheck,
  CircleCheck,
  CircleDashed,
  CircleQuestionMark,
  CircleX,
  type LucideIcon,
  TriangleAlert,
  Zap,
} from "lucide-react";

import { VARIANT_LABEL, type Variant } from "@/audit/claims";
import { cn } from "@/lib/utils";

/* A status is always shown with an icon and a label, never by colour alone. */

export const VARIANT_CLASS: Record<Variant, string> = {
  supported: "bg-status-supported-soft text-status-supported",
  partial: "bg-status-partial-soft text-status-partial",
  contradicted: "bg-status-contradicted-soft text-status-contradicted",
  "not-found": "bg-status-not-found-soft text-status-not-found",
  ungrounded: "bg-status-partial-soft text-status-partial outline-1 outline-dashed outline-current",
  remembered: "bg-muted text-muted-foreground outline-1 outline-dotted outline-current",
};

const ICON: Record<Variant, LucideIcon> = {
  supported: CircleCheck,
  partial: CircleDashed,
  contradicted: CircleX,
  "not-found": CircleQuestionMark,
  ungrounded: TriangleAlert,
  remembered: BookmarkCheck,
};

export function StatusBadge({
  variant,
  label,
  className,
}: {
  variant: Variant;
  label?: string;
  className?: string;
}) {
  const Icon = ICON[variant];
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium",
        VARIANT_CLASS[variant],
        className,
      )}
    >
      <Icon className="size-3.5" aria-hidden />
      {label ?? VARIANT_LABEL[variant]}
    </span>
  );
}

export function CachedBadge() {
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-status-cached-soft px-2 py-0.5 text-xs font-medium text-status-cached">
      <Zap className="size-3.5" aria-hidden />
      Cached
    </span>
  );
}
