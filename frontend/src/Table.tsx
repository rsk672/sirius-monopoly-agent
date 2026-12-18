import type { Catalog, TableProps, Tile } from './types';
import Board from './Board';
import TurnPanel from './TurnPanel';
import { Token, money } from './ui';

function AssetMark({catalog,tile,index}: {catalog:Catalog;tile:Tile;index:number}) {
  if (tile.kind === 'lot') {
    const [name,color] = catalog.AREAS[tile.group];
    return <span className="district" role="img" aria-label={name} title={name} style={{backgroundColor:color}}/>;
  }
  return <span role="img" aria-label={tile.name}>{tile.kind==='station'?'🚂':index===12?'⚡':'💧'}</span>;
}

export function Assets({catalog,game,onModal,owner=0}: Pick<TableProps,'catalog'|'game'|'onModal'> & {owner?:number}) {
  const player=game.players[owner];
  const mine=player.kind==='human';
  const {bank,actor}=game.view;
  const raisingCash=mine && game.phase==='debt' && actor===owner;
  const lots = game.owners.flatMap((id,i)=>id===owner?[i]:[]);
  return <>
    <h2>{mine?'Ваше имущество':'Имущество · '+player.name}</h2>
    <p>Капитал {money(game.view.worth[owner])}</p>
    {raisingCash && <p>Не хватает {money(game.debts[0].amount-player.cash)}. Выберите объект для залога или продажи построек.</p>}
    <p>Карточки «Бесплатный выход из тюрьмы» — {player.tokens.length}</p>
    {!lots.length && <p>{mine?'Купите первый объект на поле или на аукционе.':'У игрока пока нет собственности.'}</p>}
    {lots.map(i=>{
      const level=game.levels[i], tile=catalog.board[i];
      const proceeds=bank.mortgage[i] ?? bank.sell_building[i] ?? bank.sell_group[i];
      return <div key={i} className="asset">
        <button onClick={()=>onModal({kind:'tile',index:i})}>
          <span className="asset-name">{tile.name} <AssetMark catalog={catalog} tile={tile} index={i}/></span>
          {game.mortgaged[i] ? <small>В залоге · Выкуп {money(tile.mortgage+tile.interest)}</small> :
            <small>{tile.kind==='lot' && (level===5?'Отель':level?'Домов '+level:'Без построек')+' · '}Рента {tile.kind==='utility'?'по кубикам':money(game.view.rent[i])}</small>}
        </button>
        {raisingCash && proceeds && <button className="light" onClick={()=>onModal({kind:'tile',index:i})}>
          {bank.mortgage[i]?'Залог':bank.sell_group[i]?'Все постройки':'Продажа'} · +{money(proceeds)}
        </button>}
        {mine && game.view.actor===owner && game.view.actions.includes('build') && game.view.build.includes(i) &&
          <button className="light" onClick={()=>onModal({kind:'trade',action:'build',lot:i})}>
            {level===4?'Отель':'Дом'} · {money(tile.build)}
          </button>}
      </div>
    })}
    {mine && !raisingCash && <p>Нажмите на объект для залога, выкупа или продажи построек. В полном районе можно строить несколько раз за ход. Застраивайте улицы равномерно.</p>}
  </>;
}

export default function Table(props:TableProps) {
  const { catalog, game, onModal, busy } = props;
  const {stock,actor,actions}=game.view;
  return <div className="table-layout">
    <Board catalog={catalog} game={game} onTile={index=>onModal({kind:'tile',index})}>
      <TurnPanel {...props}/>
    </Board>
    <aside>
      <section className="panel">
        <div className="row"><h3>Игроки</h3><small>Раунд {game.round} / {catalog.cap}</small></div>
        {game.players.map(p=><button key={p.id} disabled={busy}
          title={'Посмотреть имущество · '+p.name}
          onClick={()=>onModal({kind:'assets',owner:p.id})}
          className={'seatline tone-'+p.id+(p.id===actor?' current':'')}>
          <Token id={p.id}/>
          <span><b>{p.name}</b>
            <small>{p.out?'Выбыл':(p.jail?'В тюрьме':catalog.board[p.pos].name)+' · '+game.owners.filter(id=>id===p.id).length+' влад.'}</small>
          </span>
          <strong>{money(p.cash)}</strong>
        </button>)}
        <div className="tools">
          <button className="light" disabled={busy} onClick={()=>onModal({kind:'assets'})}>Имущество{actor===0 && actions.includes('build')?' +':''}</button>
          <button className="light" disabled={busy} onClick={()=>onModal({kind:'trade',action:actions.includes('offer')?'offer':'sell'})}>⇄ Сделка</button>
        </div>
        <small className="key">Номер в квадрате — владелец, в круге — фишка</small>
      </section>
      <section className="panel row"><h3>Банк</h3><span>⌂ Домов {stock.houses}</span><span>▥ Отелей {stock.hotels}</span></section>
      <section className="panel feed">
        <div className="row"><h3>История ходов</h3><small>Seed {game.seed}</small></div>
        {!game.events.length && <p>Здесь появятся первые ходы.</p>}
        <ul>{game.events.map((e,i)=><li className={'tone-'+e.id} key={i}><b>{e.round}</b> {e.text}</li>)}</ul>
      </section>
    </aside>
  </div>;
}
