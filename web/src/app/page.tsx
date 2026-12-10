import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { BrandMark } from "@/components/BrandMark";
import { LandingCinemaStage } from "@/components/LandingCinemaStage";
import { LandingHeroPrompt } from "@/components/LandingHeroPrompt";
import { PipelineExplorer } from "@/components/PipelineExplorer";
import { RotatingHeroPhrase } from "@/components/RotatingHeroPhrase";

const BENCHMARKS = [
  {
    variant: "V1 Legacy",
    detail: "Original single-shot prompt, 0 retries",
    compileRate: "80.0%",
    visualPass: 20,
    delta: "Baseline",
    vqaFix: "0.0%",
    p50: "17.2s",
    cost: "0.04¢",
    highlight: false,
  },
  {
    variant: "V1 Clean",
    detail: "ManimCE v0.19 cheat sheet, 0 retries",
    compileRate: "100.0%",
    visualPass: 60,
    delta: "+40.0%",
    vqaFix: "0.0%",
    p50: "70.3s",
    cost: "0.09¢",
    highlight: false,
  },
  {
    variant: "V2 Agentic",
    detail: "AST gate, two-pass sandbox, and Visual QA loop",
    compileRate: "80.0%",
    visualPass: 80,
    delta: "+60.0%",
    vqaFix: "20.0%",
    p50: "170.6s",
    cost: "0.34¢",
    highlight: true,
  },
] as const;

const SECURITY_ROWS = [
  {
    title: "Network-blocked Modal sandboxes",
    body: "Modal runs every render in an ephemeral container with block_network=True, zero secrets, unprivileged manimuser permissions, and a hardened texmf.cnf that blocks TeX shell escapes and file reads.",
  },
  {
    title: "Sub-10ms AST static gate",
    body: "The validator parses generated Python before any container starts. It blocks unsafe imports, dunder access, file I/O, infinite loops, and deprecated ManimGL calls.",
  },
  {
    title: "Tab-only BYOK encryption",
    body: "Your browser keeps optional Gemini keys in sessionStorage and clears them when the tab closes. The API seals keys in job-bound RSA-OAEP-SHA256 envelopes and scrubs them from logs and Langfuse traces.",
  },
  {
    title: "Atomic quotas and $0.00 caching",
    body: "Postgres 17 enforces per-IP and daily limits with FORCE ROW LEVEL SECURITY and advisory locks. Canonical prompt hashes return verified repeats immediately at zero compute cost.",
  },
] as const;

const MCP_SAMPLE = `{
  "tool": "render_manim_animation",
  "state": "COMPLETE",
  "video_url": "https://<project>.supabase.co/storage/v1/object/public/manimator-videos/.../final.mp4",
  "visual_qa_warning": false,
  "langfuse_trace_id": "lf_8f2a9c41d0e3",
  "generated_code": "<untrusted_generated_code>\\nfrom manim import *\\n...\\n</untrusted_generated_code>"
}`;

export default function LandingPage() {
  return (
    <div className="min-h-screen bg-[var(--surface-page)] text-[var(--ink-primary)]">
      {/* Sticky Single-Line Top Navigation */}
      <header className="sticky top-0 z-40 border-b border-[var(--border-hairline)] bg-[var(--surface-page)]/92 backdrop-blur-md">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-4 sm:px-6 lg:px-8">
          <Link href="/" className="flex items-center gap-2.5 text-[var(--ink-primary)]">
            <BrandMark className="h-7 w-7" />
            <span className="text-lg font-bold tracking-tight">Manimator</span>
          </Link>

          <nav
            aria-label="Primary"
            className="hidden items-center gap-8 text-sm font-medium text-[var(--ink-secondary)] md:flex"
          >
            <a href="#pipeline" className="hover:text-[var(--ink-primary)]">
              Pipeline
            </a>
            <a href="#benchmarks" className="hover:text-[var(--ink-primary)]">
              Benchmarks
            </a>
            <a href="#security" className="hover:text-[var(--ink-primary)]">
              Security
            </a>
            <a href="#mcp" className="hover:text-[var(--ink-primary)]">
              MCP
            </a>
          </nav>

          <Link
            href="/studio"
            className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--ink-primary)] px-4 py-2 text-sm font-semibold text-white hover:bg-[#1c2538]"
          >
            Launch Studio
            <ArrowRight className="h-4 w-4" />
          </Link>
        </div>
      </header>

      <main>
        {/* Opening Hero: Centered Headline + Kinetic Phrase + Working Prompt + Wide Live Cinema Stage */}
        <section className="mx-auto max-w-6xl px-4 pt-14 pb-20 sm:px-6 sm:pt-20 lg:px-8">
          <div className="mx-auto max-w-4xl text-center">
            <h1 className="text-[clamp(1.95rem,5.6vw,4.75rem)] leading-[1.04] font-bold tracking-[-0.035em] text-[var(--ink-primary)]">
              Turn mathematical ideas into
              <RotatingHeroPhrase />
            </h1>
            <p className="mx-auto mt-5 max-w-[52ch] text-base leading-relaxed text-[var(--ink-secondary)] sm:text-lg">
              Describe a proof, plot, or geometric transform. Manimator writes the Manim code, checks the frames, and
              renders 720p video.
            </p>
            <LandingHeroPrompt />
          </div>

          <div className="mt-12">
            <LandingCinemaStage />
          </div>
        </section>

        {/* Section 2: Interactive Two-Pass Pipeline */}
        <section
          id="pipeline"
          className="border-t border-[var(--border-hairline)] bg-[var(--surface-subtle)]/55 py-20 sm:py-24"
        >
          <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
            <div className="max-w-2xl">
              <h2 className="text-3xl font-bold tracking-[-0.025em] text-[var(--ink-primary)] sm:text-4xl">
                Visual quality checked before you ever see a frame
              </h2>
              <p className="mt-4 max-w-[58ch] text-base leading-relaxed text-[var(--ink-secondary)]">
                Single-shot code compiled 80% of the time in our tests, yet only 20% looked right. Manimator renders a
                480p draft first, inspects three keyframes, and fixes visual bugs before the 720p pass.
              </p>
            </div>

            <div className="mt-10">
              <PipelineExplorer />
            </div>
          </div>
        </section>

        {/* Section 3: Verified Live Benchmarks */}
        <section id="benchmarks" className="border-t border-[var(--border-hairline)] py-20 sm:py-24">
          <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
            <div className="max-w-2xl">
              <h2 className="text-3xl font-bold tracking-[-0.025em] text-[var(--ink-primary)] sm:text-4xl">
                Measured on live Modal sandboxes
              </h2>
              <p className="mt-4 max-w-[58ch] text-base leading-relaxed text-[var(--ink-secondary)]">
                We scored all three variants on the same five prompts using one judge: clean exit code, blank and frozen
                pixel checks, and Gemini Vision grading.
              </p>
            </div>

            {/* Mobile stacked benchmark rows (zero horizontal scroll) */}
            <div className="mt-8 space-y-3 md:hidden">
              {BENCHMARKS.map((row) => (
                <div
                  key={row.variant}
                  className={`rounded-2xl border p-4 ${
                    row.highlight
                      ? "border-[var(--accent)]/40 bg-[var(--accent-soft)]/55"
                      : "border-[var(--border-hairline)] bg-[var(--surface-elevated)]"
                  }`}
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <div className="text-base font-semibold text-[var(--ink-primary)]">{row.variant}</div>
                    <span
                      className={`tabular-nums text-sm font-semibold ${
                        row.highlight ? "text-[var(--signal-emerald)]" : "text-[var(--ink-secondary)]"
                      }`}
                    >
                      {row.delta}
                    </span>
                  </div>
                  <p className="mt-0.5 text-sm text-[var(--ink-muted)]">{row.detail}</p>

                  <div className="mt-3 flex items-center gap-3">
                    <div className="h-2 flex-1 overflow-hidden rounded-full bg-[var(--surface-subtle)]">
                      <div
                        className={`h-full rounded-full ${row.highlight ? "bg-[var(--accent)]" : "bg-[#7a8ca6]"}`}
                        style={{ width: `${row.visualPass}%` }}
                      />
                    </div>
                    <span className="tabular-nums text-sm font-semibold text-[var(--ink-primary)]">
                      {row.visualPass}.0% Visual QA
                    </span>
                  </div>

                  <dl className="tabular-nums mt-4 grid grid-cols-2 gap-x-4 gap-y-2 border-t border-[var(--border-hairline)] pt-3 text-sm">
                    <div className="flex justify-between gap-2">
                      <dt className="text-[var(--ink-muted)]">Compile</dt>
                      <dd className="font-medium text-[var(--ink-primary)]">{row.compileRate}</dd>
                    </div>
                    <div className="flex justify-between gap-2">
                      <dt className="text-[var(--ink-muted)]">VQA fix</dt>
                      <dd className="font-medium text-[var(--ink-primary)]">{row.vqaFix}</dd>
                    </div>
                    <div className="flex justify-between gap-2">
                      <dt className="text-[var(--ink-muted)]">p50</dt>
                      <dd className="font-medium text-[var(--ink-primary)]">{row.p50}</dd>
                    </div>
                    <div className="flex justify-between gap-2">
                      <dt className="text-[var(--ink-muted)]">Cost/pass</dt>
                      <dd className="font-medium text-[var(--ink-primary)]">{row.cost}</dd>
                    </div>
                  </dl>
                </div>
              ))}
            </div>

            {/* Desktop Swiss data table */}
            <div className="mt-10 hidden overflow-x-auto rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-elevated)] md:block">
              <table className="w-full min-w-[680px] border-collapse text-left">
                <thead>
                  <tr className="border-b border-[var(--border-hairline)] text-sm font-semibold text-[var(--ink-secondary)]">
                    <th className="px-5 py-4">Pipeline variant</th>
                    <th className="px-5 py-4">Compile pass</th>
                    <th className="px-5 py-4">Visual QA pass</th>
                    <th className="px-5 py-4">Delta vs V1</th>
                    <th className="px-5 py-4">VQA catch and fix</th>
                    <th className="px-5 py-4">p50 latency</th>
                    <th className="px-5 py-4">Cost per pass</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-hairline)] text-sm">
                  {BENCHMARKS.map((row) => (
                    <tr
                      key={row.variant}
                      className={row.highlight ? "bg-[var(--accent-soft)]/55" : "bg-transparent"}
                    >
                      <td className="px-5 py-4">
                        <div className="font-semibold text-[var(--ink-primary)]">{row.variant}</div>
                        <div className="mt-0.5 text-sm text-[var(--ink-muted)]">{row.detail}</div>
                      </td>
                      <td className="tabular-nums px-5 py-4 font-medium text-[var(--ink-primary)]">
                        {row.compileRate}
                      </td>
                      <td className="px-5 py-4">
                        <div className="flex items-center gap-3">
                          <div className="h-2 w-24 overflow-hidden rounded-full bg-[var(--surface-subtle)]">
                            <div
                              className={`h-full rounded-full ${
                                row.highlight ? "bg-[var(--accent)]" : "bg-[#7a8ca6]"
                              }`}
                              style={{ width: `${row.visualPass}%` }}
                            />
                          </div>
                          <span className="tabular-nums font-semibold text-[var(--ink-primary)]">
                            {row.visualPass}.0%
                          </span>
                        </div>
                      </td>
                      <td
                        className={`tabular-nums px-5 py-4 font-semibold ${
                          row.highlight ? "text-[var(--signal-emerald)]" : "text-[var(--ink-secondary)]"
                        }`}
                      >
                        {row.delta}
                      </td>
                      <td className="tabular-nums px-5 py-4 text-[var(--ink-secondary)]">{row.vqaFix}</td>
                      <td className="tabular-nums px-5 py-4 text-[var(--ink-secondary)]">{row.p50}</td>
                      <td className="tabular-nums px-5 py-4 font-medium text-[var(--ink-primary)]">{row.cost}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>

        {/* Section 4: Security & Isolation Architecture */}
        <section
          id="security"
          className="border-t border-[var(--border-hairline)] bg-[var(--surface-subtle)]/55 py-20 sm:py-24"
        >
          <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
            <div className="max-w-2xl">
              <h2 className="text-3xl font-bold tracking-[-0.025em] text-[var(--ink-primary)] sm:text-4xl">
                Built to run untrusted code safely
              </h2>
              <p className="mt-4 max-w-[58ch] text-base leading-relaxed text-[var(--ink-secondary)]">
                Every generated script passes static AST checks, executes in a network-blocked sandbox without secrets,
                and never writes user API keys to disk or logs.
              </p>
            </div>

            <div className="mt-10 grid grid-cols-1 gap-x-12 gap-y-8 border-t border-[var(--border-hairline)] pt-8 md:grid-cols-2">
              {SECURITY_ROWS.map((item) => (
                <div key={item.title} className="border-b border-[var(--border-hairline)] pb-7">
                  <h3 className="text-base font-semibold text-[var(--ink-primary)]">{item.title}</h3>
                  <p className="mt-2 max-w-[54ch] text-base leading-relaxed text-[var(--ink-secondary)]">
                    {item.body}
                  </p>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* Section 5: MCP Server & Final CTA */}
        <section id="mcp" className="border-t border-[var(--border-hairline)] py-20 sm:py-24">
          <div className="mx-auto grid max-w-6xl grid-cols-1 gap-10 px-4 sm:px-6 lg:grid-cols-12 lg:items-center lg:px-8">
            <div className="lg:col-span-5">
              <h2 className="text-3xl font-bold tracking-[-0.025em] text-[var(--ink-primary)] sm:text-4xl">
                Call Manimator from your AI agent
              </h2>
              <p className="mt-4 max-w-[50ch] text-base leading-relaxed text-[var(--ink-secondary)]">
                Install the MCP server to call render_manim_animation from Claude Desktop, Cursor, or any MCP client. It
                polls up to 50 seconds, verifies the Supabase video URL, and wraps generated Python in untrusted
                delimiters.
              </p>
              <div className="mt-7">
                <Link
                  href="/studio"
                  className="inline-flex items-center gap-2 rounded-lg bg-[var(--accent)] px-5 py-3 text-sm font-semibold text-white hover:bg-[var(--accent-hover)]"
                >
                  Open Manimator Studio
                  <ArrowRight className="h-4 w-4" />
                </Link>
              </div>
            </div>

            <div className="lg:col-span-7">
              <div className="overflow-hidden rounded-2xl border border-[#1e2736] bg-[#090c12]">
                <div className="flex items-center justify-between border-b border-[#1e2736] bg-[#0d121c] px-4 py-2.5 font-mono text-xs text-[#93a2b8]">
                  <span>mcp/server.py · render_manim_animation</span>
                  <span className="text-[#6395ff]">JSON response</span>
                </div>
                <pre className="cinema-scroll overflow-x-auto p-5 font-mono text-xs leading-relaxed text-[#d7e0ee]">
                  <code>{MCP_SAMPLE}</code>
                </pre>
              </div>
            </div>
          </div>
        </section>
      </main>

      {/* Grounded Footer */}
      <footer className="border-t border-[var(--border-hairline)] bg-[var(--surface-elevated)] py-10">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-4 text-sm text-[var(--ink-muted)] sm:px-6 lg:px-8">
          <div className="flex items-center gap-2.5 text-[var(--ink-primary)]">
            <BrandMark className="h-5 w-5" />
            <span className="font-semibold">Manimator V2</span>
          </div>
          <div className="flex flex-wrap items-center gap-6">
            <Link href="/studio" className="hover:text-[var(--ink-primary)]">
              Studio
            </Link>
            <a href="#pipeline" className="hover:text-[var(--ink-primary)]">
              Pipeline
            </a>
            <a href="#benchmarks" className="hover:text-[var(--ink-primary)]">
              Benchmarks
            </a>
            <a href="#security" className="hover:text-[var(--ink-primary)]">
              Security
            </a>
          </div>
        </div>
      </footer>
    </div>
  );
}
