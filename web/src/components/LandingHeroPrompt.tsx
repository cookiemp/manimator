"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { ArrowRight } from "lucide-react";

export function LandingHeroPrompt() {
  const router = useRouter();
  const [prompt, setPrompt] = useState("");

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = prompt.trim();
    if (!trimmed) {
      router.push("/studio");
      return;
    }
    router.push(`/studio?prompt=${encodeURIComponent(trimmed)}`);
  }

  return (
    <form
      onSubmit={handleSubmit}
      className="mx-auto mt-8 flex w-full max-w-2xl flex-col gap-2 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-elevated)] p-1.5 shadow-[0_10px_30px_-14px_rgba(11,16,27,0.16)] sm:flex-row sm:items-center"
    >
      <input
        type="text"
        value={prompt}
        onChange={(e) => setPrompt(e.target.value)}
        maxLength={1500}
        aria-label="Describe a mathematical animation to generate"
        placeholder="Animate a Riemann sum converging to the integral of x^2 from 0 to 2..."
        className="w-full bg-transparent px-3.5 py-2.5 text-base text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] focus:outline-none"
      />
      <button
        type="submit"
        className="inline-flex shrink-0 items-center justify-center gap-2 rounded-lg bg-[var(--accent)] px-5 py-2.5 text-sm font-semibold text-white hover:bg-[var(--accent-hover)]"
      >
        <span>Open Studio</span>
        <ArrowRight className="h-4 w-4" />
      </button>
    </form>
  );
}
