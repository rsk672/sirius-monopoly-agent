import { Icon } from './ui';

export default function Skyline({ banner = false }: {banner?:boolean}) {
  return <div className="sky" aria-hidden="true">
    <svg viewBox="0 0 600 315" preserveAspectRatio={banner ? 'xMidYMax slice' : 'none'}>
      <defs>
        <pattern id="windows" width="9" height="13" patternUnits="userSpaceOnUse">
          <rect x="3" width="3" height="5" fill="#ffda94" opacity=".76"/>
        </pattern>
        <linearGradient id="sun" x2="0" y2="1"><stop stopColor="#ffd097"/><stop offset="1" stopColor="#c17d83"/></linearGradient>
      </defs>
      {Array.from({length:78},(_,i)=><circle className="star" key={i} cx={(i*137)%600} cy={(i*i*73)%220} r={i%3*.45+.45} fill="#fff1ce" opacity=".65"/>)}
      <circle className="sun-halo" cx="300" cy="254" r="103" stroke="#ffd19e" fill="none" opacity=".45"/>
      <circle className="sun" cx="300" cy="254" r="97" fill="url(#sun)"/>
      {['#696598','#242844','#181d37'].map((color,j)=>
        <g key={color}>{Array.from({length:24},(_,i)=>{
          const x=i*27-9*j, y=174+j*35+((i*71+j*17)%61);
          return <g key={i}><rect className={'building layer-'+j} x={x} y={y} width="28" height="160" fill={color}/>
            <rect className="snowcap" x={x-1} y={y-3} width="30" height="5" rx="2.5"/>
            <rect x={x+4} y={y+6} width="19" height="130" fill="url(#windows)"/></g>;
        })}</g>)}
      {[115,300,485].map(x=><g key={x} transform={'translate('+x+' '+(x===300?0:46)+')'}>
        <path className="tower" fill="#191f3c" d="M-50 315V250H-31V222H-17V198H-8L0 155L8 198H17V222H31V250H50V315Z"/>
        <path className="snowcap" d="M-12 201L0 150L12 201Q6 194 0 200Q-6 194-12 201Z"/>
        <path fill="url(#windows)" d="M-43 315V255H-25V228H-12V205H12V228H25V255H43V315Z"/>
        <text y="161" fill="#ffe090" textAnchor="middle" fontSize="20">★</text>
      </g>)}
      <path className="ground" d="M0 297Q300 327 600 297V315H0Z" fill="#191f39" stroke="#928eb8"/>
      <g className="flurry" fill="#f4f9ff">
        {Array.from({length:30},(_,i)=><circle key={i} cx={(i*191+37)%600} cy={(i*i*57)%290} r={i%4*.55+.55} opacity={(i%3+2)*.2}/>)}
      </g>
    </svg>
    {!banner && <>
      <div className="logo">Монополия</div>
      <div className="moscow"><Icon name="diamond" /><span>МОСКВА</span><Icon name="diamond" /></div>
    </>}
  </div>;
}
