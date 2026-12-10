"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  Clock,
  Download,
  ExternalLink,
  KeyRound,
  Pencil,
  Play,
  RotateCcw,
  X,
} from "lucide-react";
import { TERMINAL_STATES, type PresetView, type PublicJobView } from "@/lib/contracts";
import { BrandMark } from "./BrandMark";
import { ByokDrawer } from "./ByokDrawer";
import { CodeViewer } from "./CodeViewer";
import { StateTimeline } from "./StateTimeline";

const BYOK_STORAGE_KEY = "manimator_byok_gemini_key";
const LAST_JOB_STORAGE_KEY = "manimator_last_job_id";
const LAST_PROMPT_STORAGE_KEY = "manimator_last_prompt";
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_CONSECUTIVE_POLL_ERRORS = 5;

const STARTER_PROMPTS = [
  {
    title: "Circle to square morph",
    prompt: "Animate a blue circle smoothly transforming into a red square with a clean title at the top.",
  },
  {
    title: "Euler's identity derivation",
    prompt:
      "Show a step-by-step derivation of Euler's identity e^(i*pi) + 1 = 0 starting from e^(i*theta) = cos(theta) + i*sin(theta).",
  },
  {
    title: "Sine and cosine waves",
    prompt: "Plot y = sin(x) and y = cos(x) on labeled axes from -pi to pi with distinct colors and a clear legend.",
  },
  {
    title: "Gradient descent steps",
    prompt:
      "Visualize gradient descent on f(x) = x^2 + 0.5*sin(3x) with a rolling dot taking 5 labeled steps toward the minimum.",
  },
  {
    title: "3D Lorenz strange attractor",
    prompt:
      "Render a 3D Lorenz strange attractor (sigma=10, rho=28, beta=8/3) with two trajectories starting 0.001 apart to show chaotic divergence on the butterfly wings.",
  },
];

interface RenderApiResponse {
  cached?: boolean;
  job_id?: string | null;
  prompt_hash?: string;
  job?: PublicJobView;
  error_code?: string;
  error_message?: string;
  byok_available?: boolean;
}

function isSafeHttpsUrl(raw: string | null | undefined): raw is string {
  if (!raw) return false;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === "https:";
  } catch {
    return false;
  }
}

async function parseJsonSafely<T>(res: Response): Promise<T | null> {
  const ct = res.headers.get("content-type") ?? "";
  if (!ct.toLowerCase().includes("application/json")) return null;
  try {
    return (await res.json()) as T;
  } catch {
    return null;
  }
}

function scrollToElementIfNeeded(el: HTMLElement | null) {
  if (!el || typeof window === "undefined") return;
  const rect = el.getBoundingClientRect();
  const visible = rect.top >= 56 && rect.bottom <= window.innerHeight;
  if (visible) return;
  const prefersReduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  el.scrollIntoView({ behavior: prefersReduced ? "auto" : "smooth", block: "start" });
}

export function ManimatorStudio() {
  const [prompt, setPrompt] = useState("");
  const [presets, setPresets] = useState<PresetView[]>([]);
  const [activeJob, setActiveJob] = useState<PublicJobView | null>(null);
  const [activePromptHash, setActivePromptHash] = useState<string | null>(null);
  const [inspectorTab, setInspectorTab] = useState<"code" | "keyframes">("code");
  const [submitting, setSubmitting] = useState(false);
  const [errorBanner, setErrorBanner] = useState<{ message: string; suggestByok: boolean } | null>(null);
  const [followUpParent, setFollowUpParent] = useState<{
    jobId: string | null;
    promptHash: string | null;
    label: string;
  } | null>(null);

  const [byokKey, setByokKey] = useState("");
  const [byokOpen, setByokOpen] = useState(false);

  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pollAbortRef = useRef<AbortController | null>(null);
  const submitAbortRef = useRef<AbortController | null>(null);
  const promptInputRef = useRef<HTMLTextAreaElement | null>(null);
  const composerRef = useRef<HTMLFormElement | null>(null);
  const stageRef = useRef<HTMLElement | null>(null);
  const requestTokenRef = useRef(0);

  function cancelInFlightWork() {
    requestTokenRef.current += 1;
    if (pollTimerRef.current) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (pollAbortRef.current) {
      pollAbortRef.current.abort();
      pollAbortRef.current = null;
    }
    if (submitAbortRef.current) {
      submitAbortRef.current.abort();
      submitAbortRef.current = null;
    }
  }

  useEffect(() => {
    try {
      const saved = window.sessionStorage.getItem(BYOK_STORAGE_KEY);
      if (saved) setByokKey(saved);
    } catch {
      // ignore sessionStorage errors
    }

    // Hydrate prompt if deep-linked from the landing page (/studio?prompt=...),
    // otherwise restore the last active job + prompt from this tab's sessionStorage.
    let hasDeepLinkPrompt = false;
    try {
      const urlPrompt = new URLSearchParams(window.location.search).get("prompt");
      if (urlPrompt && urlPrompt.trim()) {
        hasDeepLinkPrompt = true;
        setPrompt(urlPrompt.trim().slice(0, 1500));
      } else {
        const savedPrompt = window.sessionStorage.getItem(LAST_PROMPT_STORAGE_KEY);
        if (savedPrompt) setPrompt(savedPrompt.slice(0, 1500));
      }
    } catch {
      // ignore URL / sessionStorage errors
    }

    const restoreController = new AbortController();
    if (!hasDeepLinkPrompt) {
      try {
        const savedJobId = window.sessionStorage.getItem(LAST_JOB_STORAGE_KEY);
        if (savedJobId && UUID_RE.test(savedJobId)) {
          const token = requestTokenRef.current;
          fetch(`/api/jobs/${encodeURIComponent(savedJobId)}`, {
            cache: "no-store",
            signal: restoreController.signal,
          })
            .then((r) => (r.ok ? parseJsonSafely<{ job?: PublicJobView }>(r) : null))
            .then((data) => {
              if (requestTokenRef.current !== token || !data?.job) return;
              setActiveJob(data.job);
              if (!TERMINAL_STATES.has(data.job.state)) {
                startPolling(data.job.id, token);
              }
            })
            .catch(() => {});
        }
      } catch {
        // ignore sessionStorage errors
      }
    }

    const presetsController = new AbortController();
    fetch("/api/presets", { signal: presetsController.signal })
      .then((r) => (r.ok ? parseJsonSafely<{ presets?: PresetView[] }>(r) : null))
      .then((data) => {
        if (data && Array.isArray(data.presets)) setPresets(data.presets);
      })
      .catch(() => {});

    return () => {
      restoreController.abort();
      presetsController.abort();
      cancelInFlightWork();
    };
  }, []);

  useEffect(() => {
    try {
      if (prompt) window.sessionStorage.setItem(LAST_PROMPT_STORAGE_KEY, prompt);
      else window.sessionStorage.removeItem(LAST_PROMPT_STORAGE_KEY);
    } catch {
      // ignore
    }
  }, [prompt]);

  useEffect(() => {
    try {
      if (activeJob && UUID_RE.test(activeJob.id)) {
        window.sessionStorage.setItem(LAST_JOB_STORAGE_KEY, activeJob.id);
      }
    } catch {
      // ignore
    }
  }, [activeJob]);

  function startPolling(jobId: string, token: number) {
    let consecutiveErrors = 0;

    const scheduleNext = () => {
      if (requestTokenRef.current !== token) return;
      pollTimerRef.current = setTimeout(() => void poll(), 2000);
    };

    const failPolling = (message: string) => {
      if (requestTokenRef.current !== token) return;
      cancelInFlightWork();
      setActiveJob((prev) => (prev && prev.id === jobId ? { ...prev, state: "FAILED" } : prev));
      setErrorBanner({ message, suggestByok: false });
    };

    const poll = async () => {
      if (requestTokenRef.current !== token) return;
      const controller = new AbortController();
      pollAbortRef.current = controller;

      try {
        const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, {
          cache: "no-store",
          signal: controller.signal,
        });
        if (requestTokenRef.current !== token) return;

        if (res.status === 400 || res.status === 404 || res.status === 410) {
          failPolling("Render job could not be found. Please submit again.");
          return;
        }
        if (!res.ok) {
          consecutiveErrors += 1;
          if (consecutiveErrors >= MAX_CONSECUTIVE_POLL_ERRORS) {
            failPolling(`Lost connection to render status (HTTP ${res.status}). Please try again.`);
            return;
          }
          scheduleNext();
          return;
        }

        const data = await parseJsonSafely<{ job?: PublicJobView }>(res);
        if (requestTokenRef.current !== token) return;
        if (!data?.job) {
          consecutiveErrors += 1;
          if (consecutiveErrors >= MAX_CONSECUTIVE_POLL_ERRORS) {
            failPolling("Received an invalid status response from the server.");
            return;
          }
          scheduleNext();
          return;
        }

        consecutiveErrors = 0;
        setActiveJob(data.job);
        if (TERMINAL_STATES.has(data.job.state)) {
          if (data.job.state === "FAILED" && data.job.error_message) {
            setErrorBanner({
              message: data.job.error_message,
              suggestByok: data.job.error_code === "INVALID_BYOK_KEY",
            });
          }
          return;
        }
        scheduleNext();
      } catch (err) {
        if (requestTokenRef.current !== token) return;
        if (err instanceof DOMException && err.name === "AbortError") return;
        consecutiveErrors += 1;
        if (consecutiveErrors >= MAX_CONSECUTIVE_POLL_ERRORS) {
          failPolling("Network error while polling render status. Please try again.");
          return;
        }
        scheduleNext();
      }
    };

    void poll();
  }

  function handleSelectPreset(preset: PresetView) {
    cancelInFlightWork();
    setSubmitting(false);
    setErrorBanner(null);
    setFollowUpParent(null);
    setPrompt(preset.canonical_prompt);
    setActivePromptHash(preset.prompt_hash);
    setInspectorTab("code");
    setActiveJob({
      id: preset.source_job_id ?? `preset-${preset.prompt_hash.slice(0, 8)}`,
      prompt: preset.canonical_prompt,
      state: "COMPLETE",
      attempt_code: 0,
      attempt_visual: 0,
      is_byok: false,
      is_preset: true,
      visual_qa_warning: false,
      generated_code: preset.generated_code,
      video_url: preset.video_url || null,
      keyframe_urls: preset.keyframe_urls,
      visual_qa_result: preset.visual_qa_result,
      error_code: null,
      error_message: null,
      langfuse_trace_id: preset.langfuse_trace_id,
      latency_ms: 0,
      estimated_cost_usd: 0,
      created_at: null,
      updated_at: null,
    });
    requestAnimationFrame(() => scrollToElementIfNeeded(stageRef.current));
  }

  function handleSelectStarter(starterPrompt: string) {
    setPrompt(starterPrompt);
    requestAnimationFrame(() => {
      scrollToElementIfNeeded(composerRef.current);
      promptInputRef.current?.focus({ preventScroll: true });
    });
  }

  async function dispatchRender() {
    const trimmed = prompt.trim();
    if (!trimmed || submitting) return;

    cancelInFlightWork();
    const token = requestTokenRef.current;
    const controller = new AbortController();
    submitAbortRef.current = controller;

    setSubmitting(true);
    setErrorBanner(null);

    try {
      const headers: Record<string, string> = { "content-type": "application/json" };
      if (byokKey) headers["x-gemini-api-key"] = byokKey;

      const bodyPayload: Record<string, unknown> = { prompt: trimmed };
      if (followUpParent?.jobId) {
        bodyPayload.parent_job_id = followUpParent.jobId;
      } else if (followUpParent?.promptHash) {
        bodyPayload.parent_prompt_hash = followUpParent.promptHash;
      }

      const res = await fetch("/api/render", {
        method: "POST",
        headers,
        body: JSON.stringify(bodyPayload),
        signal: controller.signal,
      });
      if (requestTokenRef.current !== token) return;

      const data = await parseJsonSafely<RenderApiResponse>(res);
      if (requestTokenRef.current !== token) return;

      if (!res.ok) {
        setErrorBanner({
          message:
            data?.error_message ??
            (res.status >= 500
              ? `Render service temporarily unavailable (HTTP ${res.status}). Please try again.`
              : `Render request failed (HTTP ${res.status}).`),
          suggestByok: Boolean(data?.byok_available),
        });
        return;
      }

      if (data?.cached && data.job) {
        setActiveJob(data.job);
        setActivePromptHash(data.prompt_hash ?? null);
        setFollowUpParent(null);
        setInspectorTab("code");
        requestAnimationFrame(() => scrollToElementIfNeeded(stageRef.current));
        return;
      }

      if (data?.job_id) {
        setActivePromptHash(null);
        setFollowUpParent(null);
        setInspectorTab("code");
        setActiveJob({
          id: data.job_id,
          prompt: trimmed,
          state: "QUEUED",
          attempt_code: 0,
          attempt_visual: 0,
          is_byok: Boolean(byokKey),
          is_preset: false,
          visual_qa_warning: false,
          generated_code: null,
          video_url: null,
          keyframe_urls: [],
          visual_qa_result: null,
          error_code: null,
          error_message: null,
          langfuse_trace_id: null,
          latency_ms: null,
          estimated_cost_usd: null,
          created_at: null,
          updated_at: null,
        });
        requestAnimationFrame(() => scrollToElementIfNeeded(stageRef.current));
        startPolling(data.job_id, token);
        return;
      }

      setErrorBanner({
        message: "Unexpected response from render API. Please try again.",
        suggestByok: false,
      });
    } catch (err) {
      if (requestTokenRef.current !== token) return;
      if (err instanceof DOMException && err.name === "AbortError") return;
      setErrorBanner({ message: "Network error dispatching render.", suggestByok: false });
    } finally {
      if (requestTokenRef.current === token) {
        setSubmitting(false);
      }
    }
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    void dispatchRender();
  }

  function handleSaveByok(key: string) {
    setByokKey(key);
    try {
      window.sessionStorage.setItem(BYOK_STORAGE_KEY, key);
    } catch {
      // ignore
    }
  }

  function handleClearByok() {
    setByokKey("");
    try {
      window.sessionStorage.removeItem(BYOK_STORAGE_KEY);
    } catch {
      // ignore
    }
  }

  function startFollowUpEdit() {
    if (!activeJob) return;
    const isRealUuid = UUID_RE.test(activeJob.id);
    setFollowUpParent({
      jobId: isRealUuid ? activeJob.id : null,
      promptHash: !isRealUuid ? activePromptHash : null,
      label: activeJob.prompt.slice(0, 56),
    });
    setPrompt("");
    requestAnimationFrame(() => {
      scrollToElementIfNeeded(composerRef.current);
      promptInputRef.current?.focus({ preventScroll: true });
    });
  }

  const isRunning = activeJob !== null && !TERMINAL_STATES.has(activeJob.state);
  const safeVideoUrl = activeJob && isSafeHttpsUrl(activeJob.video_url) ? activeJob.video_url : null;
  const safeKeyframes = activeJob ? activeJob.keyframe_urls.filter(isSafeHttpsUrl) : [];

  return (
    <div className="flex min-h-screen flex-col bg-[var(--surface-page)] text-[var(--ink-primary)]">
      {/* Compact Operate-Mode Top Utility Bar */}
      <header className="sticky top-0 z-30 border-b border-[var(--border-hairline)] bg-[var(--surface-elevated)]">
        <div className="mx-auto flex h-14 max-w-7xl items-center justify-between gap-4 px-4 sm:px-6">
          <div className="flex items-center gap-3">
            <Link
              href="/"
              className="inline-flex items-center gap-2 text-sm font-semibold text-[var(--ink-primary)] hover:text-[var(--accent)]"
            >
              <BrandMark className="h-6 w-6" />
              <span>Manimator</span>
            </Link>
            <span className="text-[var(--border-strong)]" aria-hidden="true">
              /
            </span>
            <h1 className="text-sm font-semibold text-[var(--ink-secondary)]">Studio</h1>
          </div>

          <div className="flex items-center gap-3">
            <Link
              href="/"
              className="hidden items-center gap-1.5 text-sm font-medium text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] sm:inline-flex"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Overview
            </Link>
            <button
              type="button"
              onClick={() => setByokOpen(true)}
              className={`inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-sm font-medium ${
                byokKey
                  ? "border-[#0f7b55]/35 bg-[#0f7b55]/10 text-[#0c6646] hover:bg-[#0f7b55]/15"
                  : "border-[var(--border-strong)] bg-[var(--surface-page)] text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)]"
              }`}
            >
              <KeyRound className="h-3.5 w-3.5" />
              {byokKey ? "BYOK key active" : "Gemini key"}
            </button>
          </div>
        </div>
      </header>

      {/* Main Two-Column Studio Workspace */}
      <main className="mx-auto grid w-full max-w-7xl flex-1 grid-cols-1 gap-6 px-4 py-6 sm:px-6 lg:grid-cols-12">
        {/* Left Control Rail: Prompt Composer + Presets */}
        <aside className="space-y-6 lg:col-span-4">
          <form ref={composerRef} onSubmit={handleSubmit} className="scroll-mt-20 space-y-3">
            <div className="flex items-center justify-between">
              <label htmlFor="studio-prompt" className="text-sm font-semibold text-[var(--ink-primary)]">
                Animation prompt
              </label>
              <span className="tabular-nums text-xs text-[var(--ink-muted)]">{prompt.length} / 1500</span>
            </div>

            {followUpParent && (
              <div className="flex items-center justify-between gap-2 rounded-lg border border-[var(--accent)]/30 bg-[var(--accent-soft)] px-3 py-2 text-sm text-[var(--accent)]">
                <span className="truncate">
                  Editing: <strong className="font-semibold">{followUpParent.label}</strong>
                </span>
                <button
                  type="button"
                  onClick={() => setFollowUpParent(null)}
                  className="rounded p-0.5 hover:bg-[var(--accent)]/15"
                  aria-label="Cancel follow-up edit"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            )}

            <div className="overflow-hidden rounded-xl border border-[var(--border-strong)] bg-[var(--surface-elevated)] focus-within:border-[var(--accent)]">
              <textarea
                ref={promptInputRef}
                id="studio-prompt"
                rows={5}
                maxLength={1500}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                onKeyDown={(e) => {
                  if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !submitting && !isRunning && prompt.trim()) {
                    e.preventDefault();
                    void dispatchRender();
                  }
                }}
                placeholder={
                  followUpParent
                    ? "Describe your change (for example, make the curve gold and slow down the zoom)..."
                    : "Describe a mathematical animation (for example, visualize Riemann sum rectangles under y = 0.5x^2)..."
                }
                className="w-full resize-none bg-transparent px-3.5 pt-3 text-base leading-relaxed text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] focus:outline-none"
              />
              <div className="flex items-center justify-between border-t border-[var(--border-hairline)] bg-[var(--surface-page)]/70 px-3.5 py-2.5">
                <span className="text-xs text-[var(--ink-muted)]">Ctrl+Enter to run</span>
                <button
                  type="submit"
                  disabled={submitting || isRunning || !prompt.trim()}
                  className="inline-flex items-center gap-2 rounded-lg bg-[var(--accent)] px-4 py-2 text-sm font-semibold text-white hover:bg-[var(--accent-hover)] disabled:cursor-not-allowed disabled:opacity-45"
                >
                  {submitting ? "Dispatching..." : isRunning ? "Rendering..." : "Generate animation"}
                </button>
              </div>
            </div>
          </form>

          {errorBanner && (
            <div
              role="alert"
              className="space-y-2.5 rounded-xl border border-[#b91c1c]/30 bg-[#b91c1c]/8 p-3.5 text-sm text-[#991b1b]"
            >
              <div className="flex items-start gap-2">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--signal-crimson)]" />
                <span>{errorBanner.message}</span>
              </div>
              {errorBanner.suggestByok && (
                <button
                  type="button"
                  onClick={() => setByokOpen(true)}
                  className="rounded-md border border-[var(--accent)]/40 bg-[var(--surface-elevated)] px-3 py-1.5 text-sm font-medium text-[var(--accent)] hover:bg-[var(--accent-soft)]"
                >
                  Use your own Gemini key
                </button>
              )}
            </div>
          )}

          {/* Presets / Starters List */}
          <div>
            <h2 className="text-sm font-semibold text-[var(--ink-primary)]">
              {presets.length > 0 ? "Instant cached presets ($0.00)" : "Starter prompts"}
            </h2>
            <div className="mt-2.5 divide-y divide-[var(--border-hairline)] border-y border-[var(--border-hairline)]">
              {presets.length > 0
                ? presets.map((preset) => (
                    <button
                      key={preset.prompt_hash}
                      type="button"
                      disabled={submitting}
                      onClick={() => handleSelectPreset(preset)}
                      className="flex w-full items-center justify-between gap-3 px-2 py-3 text-left text-sm text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)] disabled:opacity-50"
                    >
                      <span className="font-medium">{preset.preset_title}</span>
                      <Play className="h-3.5 w-3.5 shrink-0 text-[var(--accent)]" />
                    </button>
                  ))
                : STARTER_PROMPTS.map((starter) => (
                    <button
                      key={starter.title}
                      type="button"
                      onClick={() => handleSelectStarter(starter.prompt)}
                      className="block w-full px-2 py-3 text-left hover:bg-[var(--surface-subtle)]"
                    >
                      <div className="text-sm font-medium text-[var(--ink-primary)]">{starter.title}</div>
                      <div className="mt-0.5 line-clamp-2 text-sm text-[var(--ink-muted)]">{starter.prompt}</div>
                    </button>
                  ))}
            </div>
          </div>
        </aside>

        {/* Right Cinema Viewport & Inspector */}
        <section ref={stageRef} className="scroll-mt-20 space-y-5 lg:col-span-8">
          {activeJob && (
            <StateTimeline
              state={activeJob.state}
              attemptCode={activeJob.attempt_code}
              attemptVisual={activeJob.attempt_visual}
            />
          )}

          {/* Primary Cinema Viewport */}
          <div className="overflow-hidden rounded-2xl border border-[#1e2736] bg-[#090c12]">
            {activeJob?.state === "COMPLETE" && safeVideoUrl ? (
              <>
                <video
                  key={safeVideoUrl}
                  src={safeVideoUrl}
                  controls
                  autoPlay
                  muted
                  loop
                  playsInline
                  className="aspect-video w-full bg-black"
                />
                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[#1e2736] bg-[#0d121c] px-4 py-3 text-sm text-[#93a2b8]">
                  <div className="flex flex-wrap items-center gap-4">
                    <span className="inline-flex items-center gap-1.5">
                      {activeJob.visual_qa_warning ? (
                        <>
                          <AlertTriangle className="h-4 w-4 text-[#f59e0b]" />
                          <span className="text-[#fcd34d]">Best working render fallback</span>
                        </>
                      ) : (
                        <>
                          <CheckCircle2 className="h-4 w-4 text-[#4ade80]" />
                          <span className="text-[#86efac]">Visual QA verified</span>
                        </>
                      )}
                    </span>
                    {activeJob.latency_ms !== null && (
                      <span className="tabular-nums inline-flex items-center gap-1.5">
                        <Clock className="h-3.5 w-3.5" />
                        {activeJob.latency_ms === 0 ? "Instant (cached)" : `${(activeJob.latency_ms / 1000).toFixed(1)}s`}
                      </span>
                    )}
                    {activeJob.estimated_cost_usd !== null && (
                      <span className="tabular-nums">
                        {activeJob.estimated_cost_usd === 0
                          ? "$0.00"
                          : activeJob.estimated_cost_usd < 0.01
                            ? `$${activeJob.estimated_cost_usd.toFixed(4)}`
                            : `$${activeJob.estimated_cost_usd.toFixed(2)}`}
                      </span>
                    )}
                    {activeJob.langfuse_trace_id && (
                      <span className="inline-flex items-center gap-1 font-mono text-xs text-[#93a2b8]">
                        <ExternalLink className="h-3 w-3" />
                        {activeJob.langfuse_trace_id.slice(0, 14)}
                      </span>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={startFollowUpEdit}
                      className="inline-flex items-center gap-1.5 rounded-md border border-[#2b4c9b] bg-[#1849d6]/25 px-3 py-1.5 text-sm font-medium text-[#c8dbff] hover:bg-[#1849d6]/35"
                    >
                      <Pencil className="h-3.5 w-3.5" />
                      Refine animation
                    </button>
                    <a
                      href={safeVideoUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1.5 rounded-md border border-[#243044] bg-[#121826] px-3 py-1.5 text-sm font-medium text-[#eef2f8] hover:border-[#394b69]"
                    >
                      <Download className="h-3.5 w-3.5" />
                      Open MP4
                    </a>
                  </div>
                </div>
              </>
            ) : isRunning ? (
              <div className="cinema-grid flex aspect-video flex-col items-center justify-center p-8 text-center">
                <div className="h-10 w-10 animate-spin rounded-full border-2 border-[#2b4c9b] border-t-[#6395ff]" />
                <p className="mt-4 text-base font-semibold text-[#eef2f8]">
                  Rendering in isolated Modal sandbox
                </p>
                <p className="mt-1.5 max-w-md text-sm text-[#93a2b8]">
                  Manimator compiles a 480p draft first, inspects three keyframes with Visual QA, and promotes the
                  verified scene to 720p30.
                </p>
              </div>
            ) : activeJob?.state === "FAILED" ? (
              <div className="cinema-grid flex aspect-video flex-col items-center justify-center p-8 text-center">
                <AlertTriangle className="h-9 w-9 text-[#f59e0b]" />
                <h2 className="mt-4 text-lg font-semibold text-[#eef2f8]">Render did not complete</h2>
                <p className="mt-2 max-w-md text-sm leading-relaxed text-[#93a2b8]">
                  {activeJob.error_message ??
                    errorBanner?.message ??
                    "The scene hit a compilation or timeout error. Adjust your prompt or retry the render."}
                </p>
                <button
                  type="button"
                  disabled={submitting || !prompt.trim()}
                  onClick={() => void dispatchRender()}
                  className="mt-5 inline-flex items-center gap-2 rounded-lg bg-[#1849d6] px-4 py-2 text-sm font-semibold text-white hover:bg-[#133bb0] disabled:opacity-45"
                >
                  <RotateCcw className="h-4 w-4" />
                  Retry render
                </button>
              </div>
            ) : (
              <div className="cinema-grid flex aspect-video flex-col items-center justify-center p-8 text-center">
                <BrandMark className="h-10 w-10 text-[#eef2f8]" />
                <h2 className="mt-4 text-lg font-semibold text-[#eef2f8]">Ready for your prompt</h2>
                <p className="mt-2 max-w-md text-sm leading-relaxed text-[#93a2b8]">
                  Enter a math prompt or pick a starter to begin. Completed renders appear here with ManimCE v0.19 code
                  and inspected Visual QA keyframes.
                </p>
                <button
                  type="button"
                  onClick={() => handleSelectStarter(STARTER_PROMPTS[1].prompt)}
                  className="mt-5 rounded-lg border border-[#2b4c9b] bg-[#1849d6]/20 px-4 py-2 text-sm font-medium text-[#c8dbff] hover:bg-[#1849d6]/30"
                >
                  Load Euler&apos;s identity prompt
                </button>
              </div>
            )}
          </div>

          {/* Tabbed Inspector for Generated Code & Visual QA Keyframes */}
          {activeJob?.state === "COMPLETE" && (activeJob.generated_code || safeKeyframes.length > 0) && (
            <div className="space-y-3">
              <div
                role="tablist"
                aria-label="Render artifacts"
                className="inline-flex rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-elevated)] p-0.5"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={inspectorTab === "code"}
                  onClick={() => setInspectorTab("code")}
                  className={`rounded-md px-3.5 py-1.5 text-sm font-medium ${
                    inspectorTab === "code"
                      ? "bg-[var(--ink-primary)] text-white"
                      : "text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]"
                  }`}
                >
                  Generated code
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={inspectorTab === "keyframes"}
                  disabled={safeKeyframes.length === 0}
                  onClick={() => setInspectorTab("keyframes")}
                  className={`rounded-md px-3.5 py-1.5 text-sm font-medium disabled:opacity-40 ${
                    inspectorTab === "keyframes"
                      ? "bg-[var(--ink-primary)] text-white"
                      : "text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]"
                  }`}
                >
                  Visual QA keyframes ({safeKeyframes.length})
                </button>
              </div>

              {inspectorTab === "code" && activeJob.generated_code && (
                <CodeViewer code={activeJob.generated_code} onFollowUpEdit={startFollowUpEdit} />
              )}

              {inspectorTab === "keyframes" && safeKeyframes.length > 0 && (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  {safeKeyframes.map((url, idx) => (
                    <figure key={url} className="overflow-hidden rounded-xl border border-[#1e2736] bg-[#090c12]">
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img
                        src={url}
                        alt={`Inspected keyframe ${idx + 1}`}
                        className="aspect-video w-full object-contain"
                      />
                      <figcaption className="border-t border-[#1e2736] px-3 py-2 font-mono text-xs text-[#93a2b8]">
                        {idx === 0 ? "25% progress" : idx === 1 ? "60% progress" : "95% progress"}
                      </figcaption>
                    </figure>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>
      </main>

      <ByokDrawer
        open={byokOpen}
        currentKey={byokKey}
        onClose={() => setByokOpen(false)}
        onSave={handleSaveByok}
        onClear={handleClearByok}
      />
    </div>
  );
}
