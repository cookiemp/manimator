"use client";

import { CheckCircle2, Circle, Loader2, XCircle } from "lucide-react";
import type { JobState } from "@/lib/contracts";

const TIMELINE_STEPS: ReadonlyArray<{ state: JobState; label: string }> = [
  { state: "PLAN", label: "Plan" },
  { state: "GENERATE_CODE", label: "Code" },
  { state: "AST_STATIC_VALIDATE", label: "AST check" },
  { state: "SANDBOX_RENDER_DRAFT", label: "Draft render" },
  { state: "VISUAL_QA_CRITIC", label: "Visual QA" },
  { state: "FINAL_RENDER_UPLOAD", label: "720p final" },
];

const ORDER: Record<JobState, number> = {
  QUEUED: 0,
  PLAN: 1,
  GENERATE_CODE: 2,
  AST_STATIC_VALIDATE: 3,
  SANDBOX_RENDER_DRAFT: 4,
  VISUAL_QA_CRITIC: 5,
  FIX_ERROR: 2,
  FINAL_RENDER_UPLOAD: 6,
  COMPLETE: 7,
  FAILED: -1,
};

interface StateTimelineProps {
  state: JobState;
  attemptCode: number;
  attemptVisual: number;
}

export function StateTimeline({ state, attemptCode, attemptVisual }: StateTimelineProps) {
  const isFailed = state === "FAILED";
  const isFixing = state === "FIX_ERROR";
  const fixTargetState: JobState = attemptVisual > 0 ? "VISUAL_QA_CRITIC" : "GENERATE_CODE";
  const currentIdx = isFixing ? ORDER[fixTargetState] : (ORDER[state] ?? 0);

  return (
    <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-elevated)] p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 text-sm">
        <span className="font-semibold text-[var(--ink-primary)]">
          Pipeline status:{" "}
          <span
            className={
              isFailed
                ? "text-[var(--signal-crimson)]"
                : state === "COMPLETE"
                  ? "text-[var(--signal-emerald)]"
                  : "text-[var(--accent)]"
            }
          >
            {isFixing
              ? attemptVisual > 0
                ? "Fixing visual defect"
                : "Fixing code error"
              : state === "COMPLETE"
                ? "Verified and complete"
                : state === "FAILED"
                  ? "Render failed"
                  : state.replaceAll("_", " ").toLowerCase()}
          </span>
        </span>
        <div className="tabular-nums flex items-center gap-4 text-sm text-[var(--ink-muted)]">
          <span>Code retries: {attemptCode}</span>
          <span>Visual retries: {attemptVisual}</span>
        </div>
      </div>

      <ol className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
        {TIMELINE_STEPS.map((step) => {
          const stepIdx = ORDER[step.state];
          const done = state === "COMPLETE" || (!isFailed && currentIdx > stepIdx);
          const active = !isFailed && (state === step.state || (isFixing && step.state === fixTargetState));

          return (
            <li
              key={step.state}
              className={`flex items-center gap-2 rounded-lg border px-2.5 py-2 text-sm ${
                done
                  ? "border-[#0f7b55]/25 bg-[#0f7b55]/8 text-[#0c6646]"
                  : active
                    ? "border-[var(--accent)]/40 bg-[var(--accent-soft)] text-[var(--accent)]"
                    : isFailed
                      ? "border-[#b91c1c]/20 bg-[var(--surface-page)] text-[var(--ink-muted)]"
                      : "border-[var(--border-hairline)] bg-[var(--surface-page)] text-[var(--ink-muted)]"
              }`}
            >
              {done ? (
                <CheckCircle2 className="h-4 w-4 shrink-0 text-[var(--signal-emerald)]" />
              ) : active ? (
                <Loader2 className="h-4 w-4 shrink-0 animate-spin text-[var(--accent)]" />
              ) : isFailed ? (
                <XCircle className="h-4 w-4 shrink-0 text-[var(--signal-crimson)]/75" />
              ) : (
                <Circle className="h-4 w-4 shrink-0 text-[var(--border-strong)]" />
              )}
              <span className="truncate font-medium">{step.label}</span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
