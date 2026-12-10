"use client";

import { useEffect, useState } from "react";

const PHRASES = [
  "verified animations.",
  "living proofs.",
  "720p scenes.",
  "clean Manim.",
] as const;

const TRACK = [...PHRASES, PHRASES[0]] as const;
const INTERVAL_MS = 2600;
const TRANSITION_MS = 520;

export function RotatingHeroPhrase() {
  const [index, setIndex] = useState(0);
  const [animate, setAnimate] = useState(true);

  useEffect(() => {
    const prefersReduced =
      typeof window !== "undefined" &&
      window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced) return;

    const timer = setInterval(() => {
      setAnimate(true);
      setIndex((prev) => prev + 1);
    }, INTERVAL_MS);

    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    if (index !== PHRASES.length) return;
    const resetTimer = setTimeout(() => {
      setAnimate(false);
      setIndex(0);
    }, TRANSITION_MS + 40);
    return () => clearTimeout(resetTimer);
  }, [index]);

  return (
    <>
      <span className="sr-only">verified animations.</span>
      <span
        aria-hidden="true"
        className="mt-1 block h-[1.14em] overflow-hidden text-[var(--accent)]"
      >
        <span
          className="flex flex-col"
          style={{
            transform: `translate3d(0, -${index * 1.14}em, 0)`,
            transition: animate
              ? `transform ${TRANSITION_MS}ms cubic-bezier(0.22, 1, 0.36, 1)`
              : "none",
          }}
        >
          {TRACK.map((phrase, idx) => (
            <span key={`${phrase}-${idx}`} className="block h-[1.14em] leading-[1.14] whitespace-nowrap">
              {phrase}
            </span>
          ))}
        </span>
      </span>
    </>
  );
}
