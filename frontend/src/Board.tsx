import type { Catalog, Game, Tile } from './types';
import { Token, money } from './ui';

const icons: Partial<Record<Tile['kind'],string>> = { start:'←', jail:'▥', parking:'P', go_to_jail:'→', chance:'?', chest:'▣', tax:'%', station:'🚂' };
const levels = ['Без построек','1 дом','2 дома','3 дома','4 дома','Отель'];

function position(i:number) {
  if (i <= 10) return [11,11-i,'bottom'];
  if (i <= 20) return [21-i,1,'left'];
  if (i <= 30) return [1,i-19,'top'];
  return [i-29,11,'right'];
}

function rentLabel(catalog:Catalog, game:Game, i:number) {
  if (catalog.board[i].kind !== 'utility') return money(game.view.rent[i]);
  const both = catalog.board.every((t,j) => t.kind !== 'utility' || game.owners[j] === game.owners[i]);
  return both ? '10 × 🎲' : '4 × 🎲';
}

export function TileDetails({catalog,game,index}: {catalog:Catalog; game:Game; index:number}) {
  const tile = catalog.board[index];
  const owner = game.owners[index];
  const info: Partial<Record<Tile['kind'],string>> = {
    start:'За проход или остановку получите 200 $.',
    jail:'Обычная остановка — просто визит. Из заключения можно выйти за 50 $, бесплатно по карточке или дублем.',
    go_to_jail:'Перейдите в тюрьму без выплаты за старт.',
    parking:'Здесь нет платежей и наград.',
    chance:'Случайное событие из набора «Шанс».',
    chest:'Случайное событие из набора «Общественная казна».',
    tax:'Заплатите банку ' + money(tile.price),
    station:'За 1, 2, 3 или 4 дороги одного владельца рента составляет 25, 50, 100 или 200 $.',
    utility:'Умножьте сумму кубиков на 4 за одну службу или на 10 за обе.',
  };
  return <>
    <h2 style={{borderTop:'12px solid '+(catalog.AREAS[tile.group]?.[1] || '#205747')}}>{tile.name}</h2>
    <p>{info[tile.kind]}</p>
    {['lot','station','utility'].includes(tile.kind) && <>
      <p>Цена {money(tile.price)} · {owner < 0 ? 'Свободно' : 'Владелец — '+game.players[owner].name}</p>
      {owner >= 0 && <strong>Рента {rentLabel(catalog,game,index)} {tile.kind==='lot' && '· '+levels[game.levels[index]]}</strong>}
    </>}
    {tile.kind==='lot' && <>
      <dl>
        <dt>Полный район без домов</dt><dd>{money(tile.base*2)}</dd>
        {tile.rents.map((r,j)=><div key={j}><dt>{levels[j]}</dt><dd>{money(r)}</dd></div>)}
      </dl>
      <p>Дом или замена четырёх домов на отель стоит {money(tile.build)}.</p>
    </>}
  </>;
}

function Skyline() {
  return <div className="sky" aria-hidden="true">
    <svg viewBox="0 0 600 315" preserveAspectRatio="none">
      <defs>
        <pattern id="windows" width="9" height="13" patternUnits="userSpaceOnUse">
          <rect x="3" width="3" height="5" fill="#ffda94" opacity=".76"/>
        </pattern>
        <linearGradient id="sun" x2="0" y2="1"><stop stopColor="#ffd097"/><stop offset="1" stopColor="#c17d83"/></linearGradient>
      </defs>
      {Array.from({length:78},(_,i)=><circle key={i} cx={(i*137)%600} cy={(i*i*73)%220} r={i%3*.45+.45} fill="#fff1ce" opacity=".65"/>)}
      <circle cx="300" cy="254" r="103" stroke="#ffd19e" fill="none" opacity=".45"/>
      <circle cx="300" cy="254" r="97" fill="url(#sun)"/>
      {['#696598','#242844','#181d37'].map((color,j)=>
        <g key={color}>{Array.from({length:24},(_,i)=>{
          const x=i*27-9*j, y=174+j*35+((i*71+j*17)%61);
          return <g key={i}><rect x={x} y={y} width="28" height="160" fill={color}/>
            <rect x={x+4} y={y+6} width="19" height="130" fill="url(#windows)"/></g>;
        })}</g>)}
      {[115,300,485].map(x=><g key={x} transform={'translate('+x+' '+(x===300?0:46)+')'}>
        <path fill="#191f3c" d="M-50 315V250H-31V222H-17V198H-8L0 155L8 198H17V222H31V250H50V315Z"/>
        <path fill="url(#windows)" d="M-43 315V255H-25V228H-12V205H12V228H25V255H43V315Z"/>
        <text y="161" fill="#ffe090" textAnchor="middle" fontSize="20">★</text>
      </g>)}
      <path d="M0 297Q300 327 600 297V315H0Z" fill="#191f39" stroke="#928eb8"/>
    </svg>
    <div className="logo">Монополия</div><div className="moscow">◆ МОСКВА ◆</div>
  </div>;
}

const dots = [[],[5],[1,9],[1,5,9],[1,3,7,9],[1,3,5,7,9],[1,3,4,6,7,9]];
export default function Board({catalog,game,onTile,children}: {catalog:Catalog; game:Game; onTile:(i:number)=>void; children:React.ReactNode}) {
  return <div className="board">
    {catalog.board.map((t,i)=>{
      const [row,column,side]=position(i);
      const owner=game.owners[i], level=game.levels[i];
      const name=t.short || t.name.replace(' улица','').replace('проспект','пр-т').replace('бульвар','б-р').replace('площадь','пл.');
      const price=i===0?'+200 $':owner>=0 ? rentLabel(catalog,game,i) : t.price ? money(t.price) : '';
      const description=t.name+(owner>=0?' · владелец '+game.players[owner].name+' · '+levels[level]+' · рента ':' ')+price;
      return <button key={i} title={description} aria-label={description}
        className={'tile '+side+(i%10===0?' corner':'')+(game.last_move?.to===i?' landed':'')}
        style={{gridArea:row+'/'+column,'--stripe':catalog.AREAS[t.group]?.[1]} as React.CSSProperties}
        onClick={()=>onTile(i)}>
        {t.kind==='lot' ? <span className="stripe"/> : <strong>{icons[t.kind] || (i===12?'⚡':'💧')}</strong>}
        <b>{name}</b>
        {level>0 && <span className={level===5?'hotel':'houses'}>{level===5?'Отель':'⌂ × '+level}</span>}
        {price && <small>{price}</small>}
        {owner>=0 && <i className={'owner tone-'+owner} title={game.players[owner].name}>{owner+1}</i>}
        <span className="pawns">{game.players.filter(p=>!p.out && p.pos===i).map(p=><Token id={p.id} key={p.id}/>)}</span>
      </button>;
    })}
    <div className="center">
      <Skyline/>
      <div className="controls">
        {game.phase==='roll' && <div className="dice" aria-label={game.dice?.join(' + ') || 'До первого броска'}>
          {(game.dice || [3,4]).map((d,i)=><span key={i}>
            {dots[d].map(n=><i key={n} style={{gridArea:Math.ceil(n/3)+'/'+((n-1)%3+1)}}/>)}
          </span>)}
        </div>}
        {children}
      </div>
    </div>
  </div>;
}
