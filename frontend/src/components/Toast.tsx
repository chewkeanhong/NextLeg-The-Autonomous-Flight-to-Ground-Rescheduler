import { useEffect } from "react";

interface ToastProps {
  /** Toast copy; null hides the component. */
  message: string | null;
  /** Auto-hide callback so the parent can reset its toast state. */
  onDone: () => void;
  /** Milliseconds before the toast dismisses itself. */
  durationMs?: number;
}

/**
 * Minimal success toast matching the dark-mode aesthetic. Rendered fixed in
 * the bottom-right corner with a glowing emerald accent; no external toast
 * library needed for a single transient confirmation.
 */
export function Toast({ message, onDone, durationMs = 3200 }: ToastProps) {
  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(onDone, durationMs);
    return () => window.clearTimeout(timer);
  }, [message, durationMs, onDone]);

  if (!message) return null;

  return (
    <div
      role="status"
      className="fixed bottom-6 right-6 z-[60] flex items-center gap-3 rounded-xl border border-emerald-500/40 bg-slate-900/95 px-4 py-3 shadow-2xl shadow-emerald-500/10 backdrop-blur"
    >
      <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-500/15 text-sm text-emerald-300">
        ✓
      </span>
      <p className="text-sm font-medium text-slate-100">{message}</p>
    </div>
  );
}
