export function BrandMark({ className = "h-6 w-6" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 28 28"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
    >
      {/* Coordinate axes */}
      <path d="M5 23V5" stroke="currentColor" strokeWidth="1.75" strokeLinecap="square" opacity="0.35" />
      <path d="M5 23H23" stroke="currentColor" strokeWidth="1.75" strokeLinecap="square" opacity="0.35" />
      {/* Parametric curve */}
      <path
        d="M5 21C9.5 21 10.5 7 15.5 7C19 7 20 15.5 23 11.5"
        stroke="#1849D6"
        strokeWidth="2.25"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {/* Evaluated focal point */}
      <circle cx="15.5" cy="7" r="2.6" fill="#1849D6" />
    </svg>
  );
}
