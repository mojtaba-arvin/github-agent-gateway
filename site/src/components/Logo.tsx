/** Gateway mark: an arch (the gate) with a request passing through. Matches the canvas logo. */
export function Logo({
  size = 28,
  className,
}: {
  size?: number
  className?: string
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      className={className}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id="gw-logo" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#a371f7" />
          <stop offset="1" stopColor="#58a6ff" />
        </linearGradient>
      </defs>
      <rect width="32" height="32" rx="8.3" fill="url(#gw-logo)" />
      <path
        d="M9.5 24V15a6.5 6.5 0 0 1 13 0v9"
        fill="none"
        stroke="#fff"
        strokeWidth="3"
        strokeLinecap="round"
      />
      <circle cx="16" cy="19.5" r="2.6" fill="#fff" />
    </svg>
  )
}
