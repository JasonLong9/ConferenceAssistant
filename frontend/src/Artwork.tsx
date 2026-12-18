// Local SVGs keep the interface usable without an external asset service.
export function Spark() {
  return (
    <svg width="1em" height="1em" viewBox="0 0 24 24" fill="currentColor" aria-hidden>
      <path d="M10 3q1.6 8 9 10-7.4 1.6-9 10-1.6-8.4-9-10 7.4-2 9-10M19 0q.7 4 5 5-4.3 1-5 5-1-4-5-5 4-1 5-5" />
    </svg>
  );
}

export function Microphone() {
  const bars = [
    7, 14, 10, 24, 42, 22, 33, 63, 40, 20, 30, 53, 88, 60, 31, 52, 102, 75, 46, 26, 55, 85, 63, 41, 21, 30,
    57, 90, 52, 30, 47, 76, 109, 67, 32, 51, 75, 38, 26, 40, 53, 25, 13, 22, 10, 6,
  ];
  return (
    <svg className="hero-art" aria-hidden viewBox="0 0 560 260" fill="none">
      <defs>
        <linearGradient id="body" x2=".91" y2=".26">
          <stop stopColor="#9578ff" />
          <stop offset=".15" stopColor="#d3c9ff" />
          <stop offset=".33" stopColor="#aa91ff" />
          <stop offset=".68" stopColor="#7151f9" />
          <stop offset=".94" stopColor="#5032d6" />
          <stop offset="1" stopColor="#795dff" />
        </linearGradient>
        <linearGradient id="chrome" x2="1" y2=".18">
          <stop stopColor="#aba0ef" />
          <stop offset=".18" stopColor="#fff" />
          <stop offset=".56" stopColor="#f5f2ff" />
          <stop offset=".8" stopColor="#cec6ff" />
          <stop offset="1" stopColor="#9282eb" />
        </linearGradient>
        <linearGradient id="mesh" x2=".8" y2=".45">
          <stop stopColor="white" />
          <stop offset=".35" stopColor="#bbaaff" />
          <stop offset="1" stopColor="#704bf3" />
        </linearGradient>
        <linearGradient id="waves">
          <stop stopColor="#c6b4ff" stopOpacity="0" />
          <stop offset=".3" stopColor="#a483ff" />
          <stop offset=".7" stopColor="#937bff" />
          <stop offset="1" stopColor="#8babff" stopOpacity="0" />
        </linearGradient>
        <pattern id="dots" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(30)">
          <circle cx="2" cy="2" r="1.3" fill="#4f30bb" />
          <path d="M1 3Q2 4 3 3" stroke="white" opacity=".6" />
        </pattern>
        <filter id="soft" x="-80%" y="-200%" width="260%" height="500%">
          <feGaussianBlur stdDeviation="8" />
        </filter>
        <path id="glint" d="M0 -14Q2 -2 12 0Q2 2 0 14Q-2 2 -12 0Q-2 -2 0 -14" />
        <path id="fork" d="M-56 15v12a56 56 0 0 0 112 0V15" />
      </defs>
      <g transform="rotate(-12 289 139)" stroke="#fff">
        <ellipse cx="285" cy="141" rx="221" ry="81" opacity=".8" />
        <ellipse cx="285" cy="141" rx="261" ry="99" opacity=".45" />
      </g>
      <g mask="url(#waveFade)" opacity=".62">
        <mask id="waveFade">
          <rect width="560" height="260" fill="url(#waves)" />
        </mask>
        {bars.map((h, i) => (
          <rect
            key={i}
            x={i * 12}
            y={131 - h / 2 + 10 * Math.sin(i * 0.16)}
            width="6"
            height={h}
            rx="3"
            fill={i > 25 ? "#8777ff" : "#9978ff"}
          />
        ))}
      </g>
      <ellipse cx="277" cy="232" rx="86" ry="8" fill="#8462ec" opacity=".43" filter="url(#soft)" />
      <g transform="translate(292 104) rotate(15)">
        <ellipse cy="120" rx="49" ry="13" fill="#6948dc" />
        <rect x="-49" y="115" width="98" height="6" fill="url(#body)" />
        <ellipse cy="115" rx="49" ry="13" fill="url(#chrome)" stroke="white" />
        <ellipse cy="114" rx="17" ry="5" fill="#9886e7" />
        <rect x="-10" y="79" width="20" height="37" rx="5" fill="url(#body)" />
        <use
          href="#fork"
          stroke="#7965db"
          strokeWidth="16"
          strokeLinecap="round"
          transform="translate(2 3)"
        />
        <use href="#fork" stroke="url(#chrome)" strokeWidth="14" strokeLinecap="round" />
        <use href="#fork" stroke="white" strokeWidth="2" opacity=".8" transform="translate(-3 -4)" />
        <rect x="-51" y="14" width="102" height="12" rx="4" fill="#6543d5" />
        <rect
          x="-41"
          y="-76"
          width="84"
          height="141"
          rx="42"
          fill="url(#body)"
          stroke="#ebdeff"
          strokeWidth="2"
        />
        <path d="M-41 -10v-24a42 42 0 0 1 84 0v24Q0 2 -41 -10" fill="url(#mesh)" />
        <path d="M-39 -14v-20a40 40 0 0 1 80 0v20Q0 -3 -39 -14" fill="url(#dots)" opacity=".78" />
        <path d="M-41 -10Q0 2 43 -10" stroke="url(#chrome)" strokeWidth="6" />
        <path d="M-41 -13Q0 -1 43 -13" stroke="#fff" strokeWidth="1.5" />
        <path d="M-31 -49Q-20 -73 5 -71" stroke="white" opacity=".76" strokeLinecap="round" strokeWidth="3" />
        <circle cx="-2" cy="27" r="13" fill="#5935d2" opacity=".6" />
        <circle cx="-3" cy="26" r="11" fill="url(#chrome)" stroke="#fff" />
        <circle cx="-3" cy="26" r="5" fill="#7958ff" />
        <rect x="-8" y="46" width="11" height="3" rx="1.5" fill="white" />
      </g>
      <use href="#glint" x="170" y="67" fill="#9576ff" />
      <use href="#glint" x="397" y="182" fill="#8d7aff" />
      <use href="#glint" x="370" y="44" fill="white" />
      <use href="#glint" transform="translate(188 188) scale(.6)" fill="white" />
      <circle cx="437" cy="76" r="6" fill="url(#body)" />
      <circle cx="120" cy="180" r="4" fill="#b7aaff" />
    </svg>
  );
}

export function EmptyFolder() {
  return (
    <svg viewBox="0 0 170 116" width="150" aria-hidden fill="none">
      <ellipse cx="85" cy="103" rx="61" ry="6" fill="#eeedff" />
      <path d="M34 42q0-7 7-7h25l10 9h51q7 0 7 7v44H34Z" fill="#aa9af8" />
      <g transform="rotate(9 90 50)">
        <rect x="55" y="15" width="64" height="75" rx="7" fill="#f2f1ff" stroke="#cfcafa" />
        <rect x="52" y="19" width="64" height="75" rx="7" fill="white" stroke="#d8d3ff" />
        <path d="M65 33h18m-18 8h37m-37 8h29" stroke="#d3ccff" strokeWidth="4" strokeLinecap="round" />
      </g>
      <path d="M33 61q-1-6 6-6h94q7 0 5 7l-9 34q-1 5-8 5H47q-6 0-7-5Z" fill="url(#folder)" stroke="#c0b7ff" />
      <defs>
        <linearGradient id="folder" x2=".25" y2="1">
          <stop stopColor="#e7e4ff" />
          <stop offset="1" stopColor="#b6a9ff" />
        </linearGradient>
      </defs>
      <path
        d="M72 76v5m6-10v15m6-19v23m6-17v11m6-9v6"
        stroke="white"
        strokeWidth="3.5"
        strokeLinecap="round"
      />
      <path
        d="M24 20q1 9 9 10-8 2-9 10-2-8-9-10 7-1 9-10m117 6q1 6 7 7-6 1-7 7-1-6-7-7 6-1 7-7"
        fill="#b1a3ff"
      />
    </svg>
  );
}
