/* The empty, loading and error states every data view uses (W3-11), so they look
   and read the same everywhere: a loading state is a polite status, an error an
   alert with what went wrong and, where it helps, a way to try again. */

import { AlertCircle, Loader2, type LucideIcon, RotateCw } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { ApiError, describeError } from "@/lib/api";
import { cn } from "@/lib/utils";

export function LoadingState({
  label = "Loading…",
  className,
}: {
  label?: string;
  className?: string;
}) {
  return (
    <p
      role="status"
      className={cn("inline-flex items-center gap-2 text-sm text-muted-foreground", className)}
    >
      <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />
      {label}
    </p>
  );
}

export function EmptyState({
  icon: Icon,
  title,
  children,
  className,
}: {
  icon?: LucideIcon;
  title: string;
  children?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("rounded-xl border border-dashed px-6 py-12 text-center", className)}>
      {Icon && <Icon className="mx-auto size-6 text-muted-foreground" aria-hidden />}
      <p className="mt-3 font-medium">{title}</p>
      {children && <div className="mt-1 text-sm text-muted-foreground">{children}</div>}
    </div>
  );
}

/** The sentence for an error: the API's own explanation, or the view's sentence
 * for a 503 when the view can say what is unavailable. */
export function errorMessage(error: unknown, unavailable?: string): string {
  if (unavailable && error instanceof ApiError && error.status === 503) return unavailable;
  return describeError(error);
}

export function isNotFound(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404;
}

export function ErrorState({
  error,
  onRetry,
  unavailable,
  className,
}: {
  error: unknown;
  /** Shown as "Try again" (a query's refetch). */
  onRetry?: () => void;
  /** The sentence for a 503, when the view can say what is unavailable. */
  unavailable?: string;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-wrap items-start gap-x-3 gap-y-2 rounded-lg border border-status-contradicted/30 bg-status-contradicted-soft px-4 py-3 text-sm text-status-contradicted",
        className,
      )}
    >
      <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
      <p className="min-w-0 flex-1">{errorMessage(error, unavailable)}</p>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry} className="text-foreground">
          <RotateCw aria-hidden />
          Try again
        </Button>
      )}
    </div>
  );
}

/** A page-level "not found" (404), which also covers another user's resource. */
export function NotFoundState({ title }: { title: string }) {
  return (
    <div className="mt-6">
      <h1 className="font-serif text-3xl font-semibold tracking-tight">{title}</h1>
      <p className="mt-2 text-sm text-muted-foreground">
        It does not exist, or it belongs to another account.
      </p>
    </div>
  );
}
