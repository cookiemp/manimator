"use client";

import { useState } from "react";

interface PipelineStage {
  id: string;
  step: string;
  title: string;
  summary: string;
  catches: string;
  budget: string;
}

const STAGES: ReadonlyArray<PipelineStage> = [
  {
    id: "plan",
    step: "1",
    title: "Plan scene choreography",
    summary:
      "Breaks the prompt into ordered mathematical objects, camera framing, and transitions before a single line of Python is written.",
    catches: "Prevents crowded single-frame layouts and missing axis bounds.",
    budget: "Fast tier model · ~1.5s",
  },
  {
    id: "code",
    step: "2",
    title: "Generate ManimCE v0.19 code",
    summary:
      "Writes a self-contained GeneratedScene using a compact ManimCE v0.19 cheat sheet, raw LaTeX strings, and strict duration limits.",
    catches: "Eliminates deprecated ManimGL APIs like ShowCreation and TextMobject.",
    budget: "Code tier with automatic fallback",
  },
  {
    id: "ast",
    step: "3",
    title: "Static AST security gate",
    summary:
      "Parses the generated AST in under 10 milliseconds before any container spins up, rejecting unsafe imports, dunder traversal, file reads, and infinite loops.",
    catches: "Blocks os/subprocess, open(), eval(), TeX file escapes, and oversized loops.",
    budget: "< 10ms · $0 compute",
  },
  {
    id: "draft",
    step: "4",
    title: "480p sandbox draft render",
    summary:
      "Executes inside a network-blocked Modal Sandbox as unprivileged manimuser with hardened texmf.cnf and zero environment secrets, then extracts 25%, 60%, and 95% keyframes.",
    catches: "Catches runtime Manim and LaTeX compilation failures cheaply before 720p.",
    budget: "block_network=True · 480p15",
  },
  {
    id: "vqa",
    step: "5",
    title: "Multimodal Visual QA",
    summary:
      "Runs a zero-cost pixel check for blank or frozen frames, then inspects the three keyframes with Gemini Vision for overlapping text, clipped math, or off-screen plots.",
    catches: "Loops back to fix visual defects while keeping the best working render as fallback.",
    budget: "+60% visual pass rate over V1",
  },
  {
    id: "final",
    step: "6",
    title: "720p final render and cache",
    summary:
      "Promotes the verified script to 720p30 MP4, verifies media streams via ffprobe, uploads immutably to Supabase Storage, and caches the prompt hash for instant $0.00 replays.",
    catches: "Enforces 12 MB cap and atomic compare-and-swap ownership checks.",
    budget: "720p30 · Immutable storage",
  },
];

export function PipelineExplorer() {
  const [activeId, setActiveId] = useState<string>("plan");
  const active = STAGES.find((s) => s.id === activeId) ?? STAGES[0];

  return (
    <div className="grid grid-cols-1 gap-8 lg:grid-cols-12 lg:items-start">
      {/* Interactive Stage List */}
      <div className="lg:col-span-5" role="tablist" aria-label="Agent pipeline stages">
        <div className="divide-y divide-[var(--border-hairline)] border-y border-[var(--border-hairline)]">
          {STAGES.map((stage) => {
            const isSelected = stage.id === activeId;
            return (
              <button
                key={stage.id}
                type="button"
                role="tab"
                aria-selected={isSelected}
                onClick={() => setActiveId(stage.id)}
                className={`flex w-full items-baseline justify-between gap-4 px-3 py-3.5 text-left ${
                  isSelected
                    ? "bg-[var(--accent-soft)] text-[var(--ink-primary)]"
                    : "bg-transparent text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]"
                }`}
              >
                <span className="flex items-baseline gap-3">
                  <span
                    className={`tabular-nums text-sm font-semibold ${
                      isSelected ? "text-[var(--accent)]" : "text-[var(--ink-muted)]"
                    }`}
                  >
                    {stage.step}.
                  </span>
                  <span className="text-base font-semibold">{stage.title}</span>
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Stage Detail Plate */}
      <div
        role="tabpanel"
        className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-elevated)] p-6 sm:p-8 lg:col-span-7"
      >
        <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-[var(--border-hairline)] pb-4">
          <h3 className="text-xl font-semibold text-[var(--ink-primary)]">{active.title}</h3>
          <span className="font-mono text-sm text-[var(--accent)]">{active.budget}</span>
        </div>

        <p className="mt-5 max-w-[62ch] text-base leading-relaxed text-[var(--ink-secondary)]">{active.summary}</p>

        <div className="mt-6 border-t border-[var(--border-hairline)] pt-5">
          <div className="text-sm font-semibold text-[var(--ink-primary)]">What this gate catches</div>
          <p className="mt-1.5 text-base leading-relaxed text-[var(--ink-secondary)]">{active.catches}</p>
        </div>
      </div>
    </div>
  );
}
