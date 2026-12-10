"use client";

import { useEffect, useRef, useState } from "react";
import { Check, Copy, Pencil } from "lucide-react";
import { Highlight, themes } from "prism-react-renderer";

interface CodeViewerProps {
  code: string;
  onFollowUpEdit?: () => void;
}

export function CodeViewer({ code, onFollowUpEdit }: CodeViewerProps) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    setCopied(false);
    if (timerRef.current) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    return () => {
      if (timerRef.current) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [code]);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => {
        setCopied(false);
        timerRef.current = null;
      }, 1800);
    } catch {
      // ignore clipboard errors
    }
  }

  return (
    <div className="overflow-hidden rounded-xl border border-[#1e2736] bg-[#090c12]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1e2736] bg-[#0d121c] px-4 py-2.5">
        <span className="font-mono text-xs text-[#93a2b8]">GeneratedScene.py · ManimCE v0.19</span>
        <div className="flex items-center gap-2">
          {onFollowUpEdit && (
            <button
              type="button"
              onClick={onFollowUpEdit}
              className="inline-flex items-center gap-1.5 rounded-md border border-[#2b4c9b] bg-[#1849d6]/20 px-2.5 py-1 text-xs font-medium text-[#b9d0ff] hover:bg-[#1849d6]/30"
            >
              <Pencil className="h-3.5 w-3.5" />
              Follow-up edit
            </button>
          )}
          <button
            type="button"
            onClick={handleCopy}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#243044] bg-[#121826] px-2.5 py-1 text-xs font-medium text-[#eef2f8] hover:border-[#394b69]"
          >
            {copied ? <Check className="h-3.5 w-3.5 text-[#4ade80]" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? "Copied" : "Copy"}
          </button>
        </div>
      </div>

      <Highlight theme={themes.nightOwl} code={code.trim()} language="python">
        {({ className, style, tokens, getLineProps, getTokenProps }) => (
          <pre
            className={`${className} cinema-scroll max-h-[420px] overflow-auto p-4 font-mono text-xs leading-relaxed`}
            style={{ ...style, backgroundColor: "#090c12" }}
          >
            {tokens.map((line, i) => (
              <div key={i} {...getLineProps({ line })}>
                <span className="tabular-nums mr-4 inline-block w-6 select-none text-right text-[#526078]">
                  {i + 1}
                </span>
                {line.map((token, key) => (
                  <span key={key} {...getTokenProps({ token })} />
                ))}
              </div>
            ))}
          </pre>
        )}
      </Highlight>
    </div>
  );
}
