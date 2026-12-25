import './winter.css';

function Fir({x, y, size}: {x:number; y:number; size:number}) {
  return <g transform={'translate('+x+' '+y+') scale('+size+')'}>
    <path d="M0 -68 L-17 -38 H-10 L-25 -18 H-16 L-30 0 H30 L16 -18 H25 L10 -38 H17Z" fill="#125160"/>
    <path d="M0 -70 L-17 -38 L-5 -43 L0 -40 L9 -44 L17 -38Z M-11 -37 L-25 -18 L-2 -25 L6 -22 L20 -23 L9 -36 L14 -29 L-14 -27Z M-16 -17 L-30 0 L-7 -7 L4 -3 L14 -9 L30 0 L16 -17 L19 -11 L-19 -9Z" fill="#e1f4ff"/>
    <circle cx="-7" cy="-33" r="2" fill="#ffb143"/><circle cx="10" cy="-16" r="2" fill="#ff7869"/>
  </g>;
}

function Dome({x, y, color, size}: {x:number; y:number; color:string; size:number}) {
  return <g transform={'translate('+x+' '+y+') scale('+size+')'}>
    <path d="M-17 0V120H17V0" fill="#f3d9ac"/>
    <path d="M-14 120V25Q0 -7 14 25V120" fill="#c84236"/>
    <path d="M-6 44V29Q0 15 6 29V44Z" fill="#ffd47a"/>
    <path d="M0 -49V-76M-5 -70H5" stroke="#ffd277" strokeWidth="2"/>
    <path d="M-18 2C-53 -30 -5 -39 0 -62C6 -36 52 -29 18 2Z" fill={color}/>
    <path d="M-18 1Q-32 -19 -7 -36L0 -60Q-7 -44 -21 -34Q-43 -17 -18 1M-6 1Q-3 -12 8 -21Q20 -33 0 -60Q10 -38 1 -29Q-21 -12 -6 1M21 -1Q37 -23 15 -36Q26 -22 13 -15L6 2Z" fill="#fff3cd"/>
    <path d="M-21 2H21" stroke="#fff" strokeWidth="5" strokeLinecap="round"/>
  </g>;
}

function Snowman() {
  return <g className="rider">
    <g className="snowball">
      <circle r="19" fill="#c2e0f3"/>
      <circle r="16" cx="-2" cy="-2" fill="white"/>
      <path d="M-12 -4Q-7 -15 5 -10M7 8L10 6" fill="none" stroke="#bedcea" strokeWidth="3" strokeLinecap="round"/>
    </g>
    <g className="snowman">
      <path d="M-7 -21L-20 -33L-20 -40M-20 -33L-26 -34M7 -21L19 -29L19 -38M19 -29L25 -32" stroke="#603a2e" fill="none" strokeWidth="2.5"/>
      <circle cy="-24" r="12" fill="white"/>
      <circle cy="-42" r="11" fill="white"/>
      <path d="M-10 -33Q0 -29 10 -34L10 -29Q5 -25 -5 -28L-22 -19L-24 -25L-10 -31Z" fill="#ef5144"/>
      <path d="M-10 -46Q-10 -62 7 -55L13 -46M-13 -44H14" fill="#e24335" stroke="#e24335" strokeWidth="3"/>
      <circle cx="-6" cy="-56" r="4" fill="white"/>
      <circle cx="5" cy="-41" r="1.8"/><circle cy="-22" r="1.8"/>
      <path d="M7 -40L20 -37L7 -36Z" fill="#ed7a26"/>
    </g>
  </g>;
}

// Общая панорама стартового экрана и игрового поля.
export function WinterScene({ banner = false }: { banner?: boolean }) {
  return <svg className="winter-scene" viewBox="0 0 640 290" aria-hidden="true" preserveAspectRatio={banner ? 'xMaxYMax meet' : 'xMidYMax meet'}>
    <defs>
      <radialGradient id="twilight" cx=".55" cy=".72" r=".65">
        <stop stopColor="#5185a6"/><stop offset="1" stopColor="#102d4d"/>
      </radialGradient>
      <pattern id="lit" width="12" height="14" patternUnits="userSpaceOnUse">
        <rect x="2" y="3" width="5" height="7" rx="1" fill="#ffd287"/>
      </pattern>
    </defs>
    <path d="M0 0H640V290H0Z" fill="url(#twilight)"/>
    <circle cx="456" cy="72" r="45" fill="#fff6d0"/>
    <circle cx="456" cy="72" r="59" stroke="#fff6d0" fill="none" opacity=".24"/>
    <g className="flakes" fill="#fff">
      {Array.from({ length: 122 }, (_, i) =>
        <circle key={i} cx={(i*83)%640} cy={(i*73)%263-22} r={i%4*.47+.6} opacity={.35+i%6*.1}/>)}
    </g>
    {Array.from({ length: 17 }, (_, i) => {
      const y = 132 + i*37%64;
      return <g key={i} transform={'translate('+i*39+' '+y+')'}>
        <rect width="40" height="126" fill={i%2 ? '#245171' : '#1f4260'}/>
        <rect x="5" y="1" width="31" height="88" fill="url(#lit)" opacity={i%3 ? .55 : .8}/>
        <rect y="-3" width="40" height="6" rx="3" fill="#b9dbe9"/>
      </g>;
    })}
    <g transform="translate(222 0)">
      <path d="M-36 254V136H-24V103H24V136H36V254" fill="#c44938"/>
      <path d="M-26 104L0 28L26 104Z" fill="#197166"/>
      <path d="M-26 104L0 28L-9 104M-30 104H30M-36 138H36M-36 209H36" stroke="#fefbef" fill="#deebe0" strokeWidth="6"/>
      <path d="M0 10L3 21H14L5 28L9 39L0 32L-9 39L-5 28L-14 21H-3Z" fill="#ffd16d"/>
      {[-14,0,14].map(x=><rect key={x} x={x-4} y="112" width="8" height="20" rx="4" fill="#ffdc8d"/>)}
      <circle cy="172" r="27" fill="#142d45" stroke="#ffcb64" strokeWidth="4"/>
      <circle cy="172" r="21" fill="none" stroke="#fbd488" strokeWidth="4" strokeDasharray="1.95 9.05"/>
      <path d="M-10 162L0 172L7 156" stroke="#fff1bc" strokeWidth="3" fill="none"/>
    </g>
    <Dome x={407} y={140} color="#f0a228" size={1.42}/>
    <Dome x={350} y={173} color="#d73d44" size={1.05}/>
    <Dome x={473} y={166} color="#17867a" size={1.1}/>
    <Dome x={400} y={203} color="#14826e" size={.91}/>
    <Dome x={450} y={214} color="#da483e" size={.76}/>
    <path d="M0 218H640V266H0Z" fill="#993c3a"/>
    {Array.from({length:40},(_,i)=><g key={i}>
      <rect x={i*16} y="208" width="11" height="14" fill="#b94a3c"/>
      <rect x={i*16-1} y="206" width="13" height="5" rx="2" fill="#fff"/>
    </g>)}
    <path d="M0 223Q130 258 238 239T488 234T640 230V290H0Z" fill="#c5e1ef"/>
    <Fir x={64} y={241} size={1.75}/><Fir x={120} y={248} size={1.17}/>
    <Fir x={571} y={240} size={1.85}/><Fir x={619} y={242} size={1.3}/>
    <path d="M0 241Q160 262 300 254T640 244V290H0Z" fill="#effaff"/>
    <path d="M0 275Q150 261 337 277T640 273V290H0Z" fill="#daedfa"/>
    <Snowman/>
  </svg>;
}

export function FatherFrost() {
  return <svg className="frost" viewBox="0 0 80 90" aria-hidden="true">
    <path fill="#d53e3d" d="M8 80Q3 45 38 44Q80 41 73 80Z"/>
    <ellipse cx="22" cy="81" rx="14" ry="7" fill="#482c2c"/><ellipse cx="58" cy="81" rx="14" ry="7" fill="#482c2c"/>
    <path d="M14 30Q4 58 40 77Q73 59 66 29" fill="white"/>
    <ellipse cx="40" cy="35" rx="22" ry="15" fill="#ffcb9c"/>
    <path fill="#da3b39" d="M11 26Q22 -11 56 7L72 23L61 20L65 28Z"/>
    <circle cx="72" cy="22" r="7" fill="white"/>
    <path d="M12 27Q37 21 66 27" fill="none" stroke="white" strokeWidth="10" strokeLinecap="round"/>
    <circle cx="31" cy="36" r="2"/><circle cx="49" cy="36" r="2"/>
    <path fill="white" d="M40 43Q24 38 17 53Q31 54 40 48Q52 55 63 53Q53 37 40 43"/>
    <circle cx="40" cy="42" r="5" fill="#ed7862"/>
  </svg>;
}

export function Train() {
  return <div className="railway" aria-hidden="true">
    <svg viewBox="0 0 250 76">
      <Fir x={32} y={55} size={.65}/>
      <path d="M0 56H246" stroke="#ffbe57" strokeWidth="7"/>
      {[0,75,150].map(x=><g key={x} transform={'translate('+x+' 0)'}>
        <rect x="2" y={x ? 22 : 47} width="66" height={x ? 34 : 9} rx="4" fill="#da463d"/>
        {x>0 && <>
          <path d="M1 22H69" stroke="white" strokeWidth="6" strokeLinecap="round"/>
          {[12,31,50].map(i=><rect key={i} x={i} y="29" width="12" height="16" rx="3" fill="#ffdf92"/>)}
        </>}
        {[16,53].map(i=><circle key={i} cx={i} cy="64" r="8" fill="#102b43" stroke="#ffbd58" strokeWidth="3"/>)}
      </g>)}
      <path d="M218 33H244V54H218M226 33V14H238V33" fill="#1e9276"/>
      <ellipse cx="222" cy="11" rx="14" ry="5" fill="white" opacity=".65"/>
      <circle cx="245" cy="42" r="5" fill="#fff3c8"/>
    </svg>
  </div>;
}
