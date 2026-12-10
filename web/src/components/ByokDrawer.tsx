"use client";

import { useEffect, useState } from "react";
import { ExternalLink, KeyRound, ShieldCheck, Trash2, X } from "lucide-react";

const BYOK_KEY_RE = /^AIza[0-9A-Za-z_-]{35}$/;

interface ByokDrawerProps {
  open: boolean;
  currentKey: string;
  onClose: () => void;
  onSave: (key: string) => void;
  onClear: () => void;
}

export function ByokDrawer({ open, currentKey, onClose, onSave, onClear }: ByokDrawerProps) {
  const [draft, setDraft] = useState(currentKey);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setDraft(currentKey);
      setError(null);
    }
  }, [open, currentKey]);

  useEffect(() => {
    if (!open) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  function handleSave(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = draft.trim();
    if (!trimmed) {
      onClear();
      setError(null);
      onClose();
      return;
    }
    if (!BYOK_KEY_RE.test(trimmed)) {
      setError("Expected a valid Google AI Studio key starting with AIza (39 characters).");
      return;
    }
    setError(null);
    onSave(trimmed);
    onClose();
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[#090c12]/60 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="byok-dialog-title"
    >
      <div className="w-full max-w-md rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-elevated)] p-6 shadow-[0_24px_60px_-15px_rgba(9,12,18,0.35)]">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <KeyRound className="h-4 w-4 text-[var(--accent)]" />
            <h2 id="byok-dialog-title" className="text-base font-semibold text-[var(--ink-primary)]">
              Bring your own Gemini key
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close BYOK settings"
            className="rounded-md p-1.5 text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <p className="mt-2.5 text-sm leading-relaxed text-[var(--ink-secondary)]">
          Hosted renders include instant cached presets plus 5 free custom renders per hour. Add your own Google AI
          Studio key to unlock overflow renders (30/hr) when the hosted cap is reached.
        </p>

        <form onSubmit={handleSave}>
          <div className="mt-4">
            <div className="flex items-center justify-between gap-2">
              <label htmlFor="byok-input" className="block text-sm font-medium text-[var(--ink-primary)]">
                Gemini API key
              </label>
              <a
                href="https://aistudio.google.com/apikey"
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent)] hover:text-[var(--accent-hover)]"
              >
                Get a free key in AI Studio
                <ExternalLink className="h-3 w-3" />
              </a>
            </div>
            <input
              id="byok-input"
              type="password"
              autoComplete="off"
              spellCheck={false}
              autoFocus
              placeholder="AIza..."
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              className="mt-1.5 w-full rounded-lg border border-[var(--border-strong)] bg-[var(--surface-page)] px-3 py-2.5 font-mono text-sm text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] focus:border-[var(--accent)] focus:outline-none"
            />
            {error && (
              <p role="alert" className="mt-1.5 text-sm text-[var(--signal-crimson)]">
                {error}
              </p>
            )}
          </div>

          <div className="mt-4 flex items-start gap-2.5 rounded-lg border border-[#0f7b55]/25 bg-[#0f7b55]/8 p-3 text-sm text-[#0c6646]">
            <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-[var(--signal-emerald)]" />
            <span>
              Stored in this browser tab only (<code>sessionStorage</code>), cleared when closed, TLS-encrypted to our
              API, and RSA-OAEP sealed before worker dispatch. Never saved in our database or logs.
            </span>
          </div>

          <div className="mt-5 flex items-center justify-between gap-2">
            {currentKey ? (
              <button
                type="button"
                onClick={() => {
                  setDraft("");
                  onClear();
                  onClose();
                }}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[#b91c1c]/30 px-3 py-2 text-sm font-medium text-[var(--signal-crimson)] hover:bg-[#b91c1c]/8"
              >
                <Trash2 className="h-4 w-4" />
                Clear key
              </button>
            ) : (
              <span />
            )}
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-[var(--border-strong)] px-3.5 py-2 text-sm font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]"
              >
                Cancel
              </button>
              <button
                type="submit"
                className="rounded-lg bg-[var(--accent)] px-4 py-2 text-sm font-semibold text-white hover:bg-[var(--accent-hover)]"
              >
                Save for this tab
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
