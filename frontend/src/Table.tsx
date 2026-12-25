import type { Catalog, TableProps, Tile } from './types';
import Board from './Board';
import TurnPanel from './TurnPanel';
import { Icon, Token, money } from './ui';

function AssetMark({catalog,tile,index}: {catalog:Catalog;tile:Tile;index:number}) {
  if (tile.kind === 'lot') {
    const [name,color] = catalog.AREAS[tile.group];
    return <span className="district" role="img" aria-label={name} title={name} style={{backgroundColor:color}}/>;
  }
  const icon = tile.kind==='station' ? 'train' : index===12 ? 'bolt' : 'water_drop';
  return <Icon name={icon} label={tile.name} className="asset-icon" />;
}

export function Assets({catalog,game,onModal,onAction,busy,owner=0}: TableProps & {owner?:number}) {
  const player=game.players[owner];
  const mine=player.kind==='human';
  const {bank,actor}=game.view;
  const due=game.phase==='debt' ? game.debts[0].amount
    : game.phase==='buy' ? catalog.board[player.pos].price : 0;
  const raisingCash=mine && actor===owner && due>player.cash;
  const lots = game.owners.flatMap((id,i)=>id===owner?[i]:[]);
  return <>
    <h2>{mine?'Ваше имущество':'Имущество · '+player.name}</h2>
    {raisingCash ? <>
      <p>На руках {money(player.cash)} · Не хватает <strong>{money(due-player.cash)}</strong></p>
      <p>Заложенный объект не приносит ренту. Для залога улицы сначала продайте все постройки её района.</p>
    </> : <>
      <p>Капитал {money(game.view.worth[owner])}</p>
      <p>Карточки «Бесплатный выход из тюрьмы» — {player.tokens.length}</p>
    </>}
    {!lots.length && <p>{mine?'Купите первый объект на поле или на аукционе.':'У игрока пока нет собственности.'}</p>}
    {lots.map(i=>{
      const level=game.levels[i], tile=catalog.board[i];
      const sale=bank.sell_building[i] ?? bank.sell_group[i];
      return <div key={i} className="asset">
        <button onClick={()=>onModal({kind:'tile',index:i})}>
          <span className="asset-name">{tile.name} <AssetMark catalog={catalog} tile={tile} index={i}/></span>
          {game.mortgaged[i] ? <small>В залоге · Выкуп {money(tile.mortgage+tile.interest)}</small> :
            <small>{tile.kind==='lot' && (level===5?'Отель':level?'Домов '+level:'Без построек')+' · '}Рента {tile.kind==='utility'?'по кубикам':money(game.view.rent[i])}</small>}
        </button>
        {raisingCash && bank.mortgage[i] && <button className="light" disabled={busy}
          onClick={()=>onAction({type:'mortgage',lot:i})}>
          Заложить за {money(bank.mortgage[i])}
        </button>}
        {raisingCash && sale && <button className="light" onClick={()=>onModal({kind:'tile',index:i})}>
          {bank.sell_group[i]?'Все постройки':level===5?'Отель':'Дом'} · +{money(sale)}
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
  const remaining=catalog.trade_limit-game.trade_count;
  const myTurn=game.active===0 && game.phase!=='end';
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
          className={'seatline tone-'+p.id+(p.id===actor && game.phase!=='end'?' current':'')}>
          <Token id={p.id}/>
          <span><b>{p.name}</b>
            <small>{p.llm?.result ?? (p.out?'Выбыл':(p.jail?'В тюрьме':catalog.board[p.pos].name)+' · '+game.owners.filter(id=>id===p.id).length+' влад.')}</small>
            {p.llm && <><small className="llm-count">Запросов ИИ {p.llm.requests} · с ошибкой {p.llm.errors}</small>
              <small>LLM {p.llm.model_decisions} · Python {p.llm.local_decisions} · инструментов {p.llm.tool_calls} · лимит {p.llm.budget_exhaustions}</small></>}
          </span>
          <strong>{money(p.cash)}</strong>
        </button>)}
        <div className="tools">
          <button className="light icon-button" disabled={busy} onClick={()=>onModal({kind:'assets'})}>
            <span>Имущество</span>{actor===0 && actions.includes('build') && <Icon name="add" />}
          </button>
          <button className="light icon-button" disabled={busy || (myTurn && remaining===0)}
            title={myTurn?'Осталось предложений на этот ход — '+remaining:'Предложить сделку можно перед своим броском'}
            onClick={()=>onModal({kind:'trade',action:actions.includes('offer')?'offer':'sell'})}>
            <Icon name="swap_horiz" />
            <span>Сделка{myTurn && ' · '+remaining+'/'+catalog.trade_limit}</span>
          </button>
        </div>
        <small className="key">Номер в квадрате — владелец, в круге — фишка</small>
      </section>
      <section className="panel row">
        <h3>Банк</h3>
        <span className="icon-label"><Icon name="home" /><span>Домов {stock.houses}</span></span>
        <span className="icon-label"><Icon name="hotel" /><span>Отелей {stock.hotels}</span></span>
      </section>
      <section className="panel feed">
        <div className="row"><h3>История ходов</h3><small>Seed {game.seed}</small></div>
        {!game.events.length && <p>Здесь появятся первые ходы.</p>}
        <ul>{game.events.map((e,i)=><li className={'tone-'+e.id} key={i}><b>{e.round}</b> {e.text}</li>)}</ul>
      </section>
    </aside>
  </div>;
}
