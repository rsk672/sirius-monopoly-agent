import type { Action, Game, Player, TableProps, TradeAction } from './types';
import { useState } from 'react';
import { money } from './ui';

export function TradeForm({catalog,game,action,initialLot,onSubmit}: Pick<TableProps,'catalog'|'game'> & {initialLot?:number; action:TradeAction; onSubmit:(a:Action)=>void}) {
  const [mode,setMode]=useState(action);
  const {actor,actions,sale,sell,build}=game.view;
  const buying=mode==='offer', building=mode==='build', counter=mode==='counter';
  const partners=game.players.filter(p=>!p.out && p.id!==actor &&
    (buying?sale.some(i=>game.owners[i]===p.id):p.cash>0));
  const [partner,setPartner]=useState(partners[0]?.id);
  const [selected,select]=useState(initialLot);
  const lots=building?build:buying?sale.filter(i=>game.owners[i]===partner):sell;
  const lot=counter?game.trade!.lot:selected!==undefined && lots.includes(selected)?selected:lots[0];
  const tile=catalog.board[lot];
  const pledged=game.mortgaged[lot];
  const buyerCash=game.players[counter?game.trade!.from:mode==='sell'?partner:actor]?.cash;
  const max=buyerCash-(pledged?tile.interest:0);
  const min=counter?game.trade!.price+1:1;
  if (actor!==0 || !actions.includes(mode)) return <>
    <h2>Сделка</h2><p>{game.phase!=='roll' || actor!==0?'Предложить сделку можно перед своим броском.':game.trade_count>=catalog.trade_limit?'Лимит предложений на этот ход исчерпан.':'Нет доступных объектов для сделки. Участки застроенного района нельзя передавать.'}</p>
  </>;
  function submit(e:React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const price=Number(new FormData(e.currentTarget).get('price'));
    if (mode==='build') onSubmit({type:mode,lot});
    else if (mode==='counter') onSubmit({type:mode,price});
    else if (mode==='sell') onSubmit({type:mode,lot,price,buyer:partner});
    else onSubmit({type:mode,lot,price});
  }
  return <>
    <h2>{building?'Построить':counter?'Встречная цена':'Сделка'}</h2>
    {!building && !counter && <div className="tools">{(['offer','sell'] as const).map(m=>
      <button key={m} className={m===mode?'primary':'light'} disabled={!actions.includes(m)}
        onClick={()=>{
          const next=game.players.find(p=>p.id!==actor && !p.out && (m==='offer'?sale.some(i=>game.owners[i]===p.id):p.cash>0));
          if (!next) return;
          setPartner(next.id);setMode(m);select(undefined);
        }}>{m==='offer'?'Купить':'Продать'}</button>)}</div>}
    <form onSubmit={submit}>
      {!building && !counter && <label>Соперник<select value={partner} onChange={e=>setPartner(+e.target.value)}>
        {partners.map(p=><option key={p.id} value={p.id}>{p.name} · {money(p.cash)}</option>)}
      </select></label>}
      {!counter && <label>Объект<select value={lot} onChange={e=>select(+e.target.value)}>
        {lots.map(i=><option key={i} value={i}>{catalog.board[i].name}{game.mortgaged[i]?' · в залоге':''}</option>)}
      </select></label>}
      {building?<p>{game.levels[lot]===4?'Отель':'Дом №'+(game.levels[lot]+1)} за {money(tile.build)} · рента вырастет до {money(tile.rents[game.levels[lot]+1])}</p>:<>
        {pledged && <p>Объект в залоге. Покупатель дополнительно платит банку {money(tile.interest)}, чтобы оставить залог, или {money(tile.mortgage+tile.interest)}, чтобы его снять.</p>}
        <p>Номинал {money(tile.price)} · {max<min?'У покупателя недостаточно денег':'Максимальная цена '+money(max)}</p>
        <label>Цена, $<input key={mode+lot+':'+partner} name="price" type="number" min={min} max={max} required defaultValue={Math.min(max,Math.max(min,tile.price))}/></label>
      </>}
      <button className="primary" disabled={!building && max<min}>{building?'Построить':'Отправить предложение'}</button>
    </form>
  </>;
}

function Bid({game,onAction,busy}: Pick<TableProps,'game'|'onAction'|'busy'>) {
  const {bid}=game.auction!, cash=game.players[game.view.actor].cash;
  const [amount,setAmount]=useState<number | string>(Math.min(cash,bid+10));
  return <form className="bids" onSubmit={e=>{e.preventDefault();onAction({type:'bid',amount:Number(amount)})}}>
    <div className="buttons">
      <input aria-label="Ставка в долларах" type="number" inputMode="numeric" min={bid+1} max={cash} required value={amount} onChange={e=>setAmount(e.target.value)}/>
      {[10,50,100].map(n=><button type="button" className="light" key={n} disabled={+amount+n>cash} onClick={()=>setAmount(+amount+n)}>+{n}</button>)}
    </div>
    <div className="buttons"><button disabled={busy} className="primary">Поставить</button>
      <button disabled={busy} type="button" className="light" onClick={()=>onAction({type:'pass'})}>Пас</button></div>
  </form>;
}

function JailChoice({player, actions, busy, onAction}: Pick<TableProps,'busy'|'onAction'> & {player:Player; actions:Game['view']['actions']}) {
  const canPay = actions.includes('bail');
  const hasCard = actions.includes('release');
  return <section className="decision jail-choice" aria-label="Выход из тюрьмы">
    <h2>Вы в тюрьме · попытка {4 - player.jail} из 3</h2>
    <p>{player.jail > 1
      ? 'Дубль освобождает сразу. Без дубля ход закончится.'
      : canPay
        ? 'Без дубля вы заплатите 50 $ и пойдёте по броску.'
        : 'Без дубля придётся найти 50 $ для выхода или объявить банкротство.'}</p>
    <div className="buttons">
      <button className="primary" disabled={busy} onClick={() => onAction({type:'roll'})}>
        Бросить на дубль
      </button>
      <button className="light" disabled={busy || !canPay} onClick={() => onAction({type:'bail'})}>
        {canPay ? 'Выйти за 50 $' : 'Недостаточно денег (50 $)'}
      </button>
      <button className="light" disabled={busy || !hasCard} onClick={() => onAction({type:'release'})}>
        {hasCard ? 'Выйти по карточке' : 'Нет карточки выхода'}
      </button>
    </div>
  </section>;
}

export default function TurnPanel({catalog,game,busy,onAction,onModal}: TableProps) {
  const {phase,auction,trade,view}=game, p=game.players[view.actor], human=p.kind==='human';
  if (phase==='debt') {
    const debt=game.debts[0];
    const target=debt.recipient===null?'Банк':game.players[debt.recipient].name;
    return <section className="decision" aria-live="polite">
      <h2>{human?'Не хватает денег':p.name+' ищет средства'}</h2>
      <p>{debt.reason} · {target} · {money(debt.amount)}</p>
      {human && <>
        <p>Нужно ещё {money(debt.amount-p.cash)}. Платёж пройдёт автоматически.</p>
        <button className="primary" disabled={busy} onClick={()=>onModal({kind:'assets',owner:p.id})}>Заложить или продать постройки</button>
      </>}
    </section>;
  }
  if (phase==='transfer') {
    const lot=trade!.lot, tile=catalog.board[lot];
    return <section className="decision">
      <h2>{tile.name} в залоге</h2>
      <p>При выкупе позже проценты придётся заплатить ещё раз.</p>
      {human && <div className="buttons">
        <button className="primary" disabled={busy || !view.bank.redeem[lot]}
          onClick={()=>onAction({type:'redeem',lot})}>Снять за {money(tile.mortgage+tile.interest)}</button>
        <button className="light" disabled={busy} onClick={()=>onAction({type:'keep_mortgage'})}>Оставить за {money(tile.interest)}</button>
      </div>}
    </section>;
  }
  if (human && phase === 'roll' && p.jail > 0) {
    return <JailChoice player={p} actions={view.actions} busy={busy} onAction={onAction}/>;
  }
  const labels: Partial<Record<Action['type'],string>>={roll:'Бросить кубики',
    buy:'Купить за '+money(catalog.board[p.pos].price),auction:'На аукцион',accept:'Принять',reject:'Отказаться',counter:'Встречная цена'};
  if(phase==='end') return <div className="decision"><h2>Партия завершена</h2><p>Первое место · {game.winner_ids.map(i=>game.players[i].name).join(', ')} · {money(view.worth[game.winner_ids[0]])}</p></div>;
  const title={roll:human?'Ваш ход':p.name,buy:human?'Купить объект?':'Покупка',auction:'Аукцион',reply:trade?.countered?'Цена продавца':'Предложение'}[phase];
  let info=p.jail?'Тюрьма · попытка '+(4-p.jail)+' из 3':game.doubles?'Дубль · ещё один бросок':'';
  if(phase==='buy') info=human && !view.actions.includes('buy')?'Недостаточно денег':('После покупки '+money(p.cash-catalog.board[p.pos].price));
  if(auction) info=(auction.leader<0?'Первая ставка от 1 $':game.players[auction.leader].name+' · '+money(auction.bid))+' · '+(human?'до '+money(p.cash):'ставит '+p.name);
  if(trade) info=catalog.board[trade.lot].name+' · '+money(trade.price);
  if(trade && game.mortgaged[trade.lot]) info+=' · в залоге, покупатель платит банку от '+money(catalog.board[trade.lot].interest);
  return <div className="decision">
    <h2>{title}</h2>
    {info && <p>{info}</p>}
    {human && (auction ? <Bid key={auction.bid} game={game} busy={busy} onAction={onAction}/> :
      <div className="buttons">
        {view.actions.filter((a): a is ('roll'|'buy'|'auction'|'accept'|'reject'|'counter')=>!!labels[a]).map((a,i)=><button key={a} className={i?'light':'primary'} disabled={busy}
          onClick={()=>a==='counter'?onModal({kind:'trade',action:a}):onAction({type:a})}>{labels[a]}</button>)}
      </div>)}
  </div>;
}
