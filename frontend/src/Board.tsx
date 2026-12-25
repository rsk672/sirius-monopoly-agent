import type { Catalog, Game, TableProps, Tile } from './types';
import { WinterScene, Train } from './Winter';
import { Icon, Token, money } from './ui';

const icons: Partial<Record<Tile['kind'],string>> = {
  start: 'arrow_back', jail: 'local_police', parking: 'local_parking',
  go_to_jail: 'arrow_forward', chance: 'help', chest: 'inventory_2',
  tax: 'percent', station: 'train',
};
const levels = ['Без построек','1 дом','2 дома','3 дома','4 дома','Отель'];

function position(i:number) {
  if (i <= 10) return [11,11-i,'bottom'];
  if (i <= 20) return [21-i,1,'left'];
  if (i <= 30) return [1,i-19,'top'];
  return [i-29,11,'right'];
}

function utilityRent(catalog:Catalog, game:Game, i:number) {
  const both = catalog.board.every((t,j) => t.kind !== 'utility' || game.owners[j] === game.owners[i]);
  return both ? 10 : 4;
}

function rentLabel(catalog:Catalog, game:Game, i:number) {
  if (game.mortgaged[i]) return money(0);
  if (catalog.board[i].kind !== 'utility') return money(game.view.rent[i]);
  return utilityRent(catalog, game, i) + ' × кубики';
}

function UtilityRent({catalog,game,index}: {catalog:Catalog; game:Game; index:number}) {
  return <span className="icon-label">
    <span>{utilityRent(catalog, game, index)} ×</span>
    <Icon name="casino" label="кубики" />
  </span>;
}

type TileProps = Pick<TableProps,'catalog'|'game'|'busy'|'onAction'> & {index:number};

function BankOptions({catalog,game,index,busy,onAction}: TileProps) {
  const tile = catalog.board[index];
  const {bank,actor} = game.view;
  const pledged = game.mortgaged[index];
  const level = game.levels[index];
  const mine = game.owners[index]===actor && game.players[actor].kind==='human';
  const canManage = mine && ['roll','debt','buy'].includes(game.phase);
  const repayment = tile.mortgage + tile.interest;
  return <section className="bank-options" aria-label="Операции с банком">
    <b>{pledged?'В залоге · без ренты':'Залог '+money(tile.mortgage)} · Выкуп {money(repayment)}</b>
    {canManage && <>
      {bank.mortgage[index] && <button className="light" disabled={busy}
        onClick={()=>onAction({type:'mortgage',lot:index})}>Заложить за {money(tile.mortgage)}</button>}
      {bank.redeem[index] && <button className="primary" disabled={busy}
        onClick={()=>onAction({type:'redeem',lot:index})}>Снять залог за {money(repayment)}</button>}
      {pledged && game.phase==='roll' && !bank.redeem[index] &&
        <small>Для выкупа не хватает {money(repayment-game.players[actor].cash)}.</small>}
      {bank.sell_building[index] && <>
        <button className="light" disabled={busy} onClick={()=>onAction({type:'sell_building',lot:index})}>
          Продать {level===5?'отель':'дом'} за {money(bank.sell_building[index])}
        </button>
        {level===5 && <small>После продажи отеля останутся четыре дома.</small>}
      </>}
      {bank.sell_group[index] && <>
        <small>В банке нет четырёх домов для размена отеля. Можно продать все постройки в районе.</small>
        <button className="light" disabled={busy} onClick={()=>onAction({type:'sell_group',lot:index})}>
          Продать все постройки района за {money(bank.sell_group[index])}
        </button>
      </>}
      {!pledged && !bank.mortgage[index] &&
        <small>Для залога продайте все постройки района, начиная с самых застроенных улиц.</small>}
    </>}
  </section>;
}

function Construction({catalog,game,index,busy,onAction}: TileProps) {
  const tile = catalog.board[index];
  const level = game.levels[index];
  const owner = game.owners[index];
  const player = game.players[owner];
  if (player?.kind !== 'human' || level === 5 || game.mortgaged[index] || ['end','debt'].includes(game.phase)) return null;
  if (game.view.actor !== owner || game.phase !== 'roll') return <p>Строить можно перед своим броском.</p>;
  if (game.view.actions.includes('build') && game.view.build.includes(index)) {
    return <>
      <p>После постройки рента вырастет до {money(tile.rents[level+1])}.</p>
      <button type="button" className="primary" disabled={busy} onClick={()=>onAction({type:'build',lot:index})}>
        {level===4?'Купить отель':'Купить дом'} за {money(tile.build)}
      </button>
    </>;
  }
  const district = catalog.board.flatMap((t,i)=>t.group===tile.group?[i]:[]);
  if (district.some(i=>game.owners[i]!==owner)) return <p>Для стройки соберите все улицы этого цвета.</p>;
  if (district.some(i=>game.mortgaged[i])) return <p>Для стройки снимите залог со всех улиц района.</p>;
  const lower = district.find(i=>game.levels[i]<level);
  if (lower !== undefined) return <p>Сначала постройте дом на улице «{catalog.board[lower].name}».</p>;
  if (player.cash < tile.build) return <p>Для стройки не хватает {money(tile.build-player.cash)}.</p>;
  return <p>В банке закончились {level===4?'отели':'дома'}.</p>;
}

export function TileDetails(props: TileProps) {
  const {catalog,game,index} = props;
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
    <h2 className="tile-title" style={{borderTop:'12px solid '+(catalog.AREAS[tile.group]?.[1] || '#205747')}}>{tile.name}</h2>
    {tile.kind === 'station' && <Train />}
    {info[tile.kind] && <p>{info[tile.kind]}</p>}
    {['lot','station','utility'].includes(tile.kind) && <>
      <p>Цена {money(tile.price)} · {owner < 0 ? 'Свободно' : 'Владелец — '+game.players[owner].name}</p>
      {owner >= 0 && <strong className="rent-line">
        Рента {tile.kind==='utility' && !game.mortgaged[index]
          ? <UtilityRent catalog={catalog} game={game} index={index}/>
          : rentLabel(catalog,game,index)}
        {tile.kind==='lot' && ' · '+levels[game.levels[index]]}
      </strong>}
      {tile.mortgage>0 && <BankOptions {...props}/>}
    </>}
    {tile.kind==='lot' && <>
      <Construction {...props}/>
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
    <div className="logo">Монополия</div>
    <div className="moscow"><Icon name="diamond" /><span>МОСКВА</span><Icon name="diamond" /></div>
  </div>;
}

// Мягкий перенос разделяет длинное название только на узкой клетке.
function tileLabel(tile: Tile) {
  const name = tile.short || tile.name.replace(' улица', '').replace('проспект', 'пр-т')
    .replace('бульвар', 'б-р').replace('площадь', 'пл.');
  return name.replace(/ская/g, '\u00adская').replace(/ский/g, '\u00adский')
    .replace('Маяковского', 'Маяков\u00adского').replace('Парковая', 'Парко\u00adвая');
}

const dots = [[],[5],[1,9],[1,5,9],[1,3,7,9],[1,3,5,7,9],[1,3,4,6,7,9]];
export default function Board({catalog,game,onTile,children}: {catalog:Catalog; game:Game; onTile:(i:number)=>void; children:React.ReactNode}) {
  const actor = game.players[game.view.actor];
  const payment = game.events[0];
  const showRoll = game.phase === 'roll' && !actor.jail;
  return <div className="board-frame">
    <div className="board">
      {catalog.board.map((t,i)=>{
        const [row,column,side]=position(i);
        const owner=game.owners[i], level=game.levels[i];
        const pledged=game.mortgaged[i];
        const price=pledged?'В залоге':i===0?'+200 $':owner>=0 ? rentLabel(catalog,game,i) : t.price ? money(t.price) : '';
        const description=t.name+(owner>=0?' · владелец '+game.players[owner].name+(pledged?' · ':' · '+levels[level]+' · рента '):' ')+price;
        return <button key={i} title={description} aria-label={description}
          className={'tile '+side+(i%10===0?' corner':'')+(game.phase!=='end' && (game.auction?.lot ?? game.trade?.lot ?? actor.pos)===i?' landed':'')}
          style={{gridArea:row+'/'+column,'--stripe':catalog.AREAS[t.group]?.[1]} as React.CSSProperties}
          onClick={()=>onTile(i)}>
          {t.kind==='lot' ? <>
            <span className="stripe"/>
            <strong className="lot-icon"><Icon name="home" /></strong>
          </> : (
            <strong><Icon name={icons[t.kind] || (i===12?'bolt':'water_drop')} /></strong>
          )}
          <b>{tileLabel(t)}</b>
          {level>0 && <span className={level===5?'hotel':'houses'}>
            {level===5 ? 'Отель' : <><Icon name="home" /><span>× {level}</span></>}
          </span>}
          {price && <small className={pledged?'pledged':undefined}>
            {owner>=0 && !pledged && i!==0 && t.kind==='utility'
              ? <UtilityRent catalog={catalog} game={game} index={i}/>
              : price}
          </small>}
          {owner>=0 && <i className={'owner tone-'+owner} title={game.players[owner].name}>{owner+1}</i>}
          <span className="pawns">{game.players.filter(p=>!p.out && p.pos===i).map(p=><Token id={p.id} key={p.id}/>)}</span>
        </button>;
      })}
      <div className="center">
        <Skyline/>
        <WinterScene />
        <div className="balance">
          <span>Ваш баланс</span>
          <strong>{money(game.players[0].cash)}</strong>
          <span>Раунд {game.round} из {catalog.cap}</span>
        </div>
      </div>
    </div>
    <div className="controls">
      {showRoll && payment && ['buy','cash','build'].includes(payment.kind) && <div className="payment" aria-live="polite">{payment.text}</div>}
      {(showRoll || game.phase === 'buy') && game.dice && <div className="dice" role="img" aria-label={`На кубиках ${game.dice.join(' и ')}`}>
        {game.dice.map((d,i)=><span key={i}>
          {dots[d].map(n=><i key={n} style={{gridArea:Math.ceil(n/3)+'/'+((n-1)%3+1)}}/>)}
        </span>)}
      </div>}
      {children}
    </div>
  </div>;
}
