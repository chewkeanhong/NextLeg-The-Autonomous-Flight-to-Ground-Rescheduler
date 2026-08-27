import { NavLink } from "react-router-dom";
import type { ConnectionStatus } from "../types";

interface HeaderProps {
  connection: ConnectionStatus;
}

const CONNECTION_META: Record<
  ConnectionStatus,
  { label: string; dot: string; text: string }
> = {
  idle: { label: "Idle", dot: "bg-slate-500", text: "text-slate-400" },
  connecting: {
    label: "Connecting",
    dot: "bg-amber-400 animate-pulse",
    text: "text-amber-300",
  },
  open: { label: "Live", dot: "bg-emerald-400", text: "text-emerald-300" },
  closed: { label: "Reconnecting", dot: "bg-amber-400", text: "text-amber-300" },
  error: { label: "Error", dot: "bg-rose-500", text: "text-rose-300" },
};

/** Inline navigation styling: pill-shaped segment with a glowing active tab. */
const navLinkClass = ({ isActive }: { isActive: boolean }): string =>
  `rounded-full px-3 py-1 text-xs font-medium transition ${
    isActive
      ? "bg-brand/15 text-brand shadow-inner shadow-brand/10"
      : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-200"
  }`;

/** Top branding bar with inline page navigation and a live connection badge. */
export function Header({ connection }: HeaderProps) {
  const meta = CONNECTION_META[connection];
  return (
    <header className="flex items-center justify-between border-b border-slate-800 bg-slate-900/60 px-6 py-4 backdrop-blur">
      <div className="flex items-center gap-3">
        <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand text-lg font-bold text-white shadow-lg shadow-brand/30">
          ✈
        </div>
        <div>
          <h1 className="text-lg font-semibold leading-tight tracking-tight">
            NextLeg
          </h1>
          <p className="text-xs text-slate-400">
            The Autonomous Flight-to-Ground Rescheduler
          </p>
        </div>
      </div>

      <div className="flex items-center gap-3">
        {/* Sleek inline navigation between the dashboard and settings. */}
        <nav
          aria-label="Primary"
          className="flex items-center gap-1 rounded-full border border-slate-700 bg-slate-800/60 p-1"
        >
          <NavLink to="/" end className={navLinkClass}>
            Dashboard
          </NavLink>
          <NavLink to="/settings" className={navLinkClass}>
            Settings
          </NavLink>
        </nav>

        <div className="flex items-center gap-2 rounded-full border border-slate-700 bg-slate-800/60 px-3 py-1.5">
          <span className={`h-2 w-2 rounded-full ${meta.dot}`} />
          <span className={`text-xs font-medium ${meta.text}`}>{meta.label}</span>
        </div>
      </div>
    </header>
  );
}
