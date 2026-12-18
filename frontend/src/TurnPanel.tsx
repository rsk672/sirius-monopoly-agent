import type { FormEvent } from 'react';
import type { Action, Catalog, Game, TableProps, TradeAction } from './types';
import { Landmark, money } from './ui';

const actionNames = {
  buy: 'Купить',
  auction: 'На аукцион',
  accept: 'Принять',
  reject: 'Отказаться',
  roll: 'Бросить кубики',
  pass: 'Пас',
  bid: 'Ставка',
  build: 'Построить',
  offer: 'Предложить сделку',
  counter: 'Встречная цена',
};

type TradeFormProps = {
  catalog: Catalog;
  game: Game;
  action: TradeAction;
  onSubmit: (action: Action) => void;
};

export function TradeForm({ catalog, game, action, onSubmit }: TradeFormProps) {
  const lots = action === 'build' ? game.view.build : game.view.sale;
  const max = game.trade ? game.players[game.trade.from].cash : game.players[game.view.actor].cash;
  const min = action === 'counter' && game.trade ? game.trade.price + 1 : 1;
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    const lot = Number(data.get('lot'));
    const price = Number(data.get('price'));
    if (action === 'build') onSubmit({ type: action, lot });
    if (action === 'offer') onSubmit({ type: action, lot, price });
    if (action === 'counter') onSubmit({ type: action, price });
  }
  return (
    <>
      <h2>{actionNames[action]}</h2>
      <form id="deal" onSubmit={submit}>
        {action !== 'counter' && (
          <label>
            Участок
            <select name="lot">
              {lots.map((i) => (
                <option key={i} value={i}>
                  {catalog.board[i].name} ·{' '}
                  {action === 'build'
                    ? money(catalog.board[i].build)
                    : game.players[game.owners[i]].name}
                </option>
              ))}
            </select>
          </label>
        )}
        {action !== 'build' && (
          <label>
            Цена, ₽
            <input
              name="price"
              type="number"
              required
              min={min}
              max={max}
              defaultValue={Math.min(max, action === 'counter' ? min + 9 : 100)}
            />
          </label>
        )}
        <button className="primary">Подтвердить</button>
      </form>
    </>
  );
}

export default function TurnPanel({ catalog, game, busy, paused, onPause, onStep, onAction, onModal }: TableProps) {
  if (game.phase === 'end')
    return (
      <div className="decision">
        <small>Партия завершена</small>
        <h2>{game.winner_ids.map((id) => game.players[id].name).join(', ')}</h2>
        <p>
          {game.winner_ids.length > 1
            ? 'Первое место разделили несколько игроков.'
            : 'Победитель партии.'}{' '}
          {game.end_type === 'capital' ? 'Итог по капиталу' : 'Остальные участники выбыли'} ·{' '}
          {money(game.view.worth[game.winner_ids[0]])}.
        </p>
      </div>
    );

  const player = game.players[game.view.actor];
  const human = player.kind === 'human';
  const names = {
    roll: 'Бросок кубиков',
    buy: 'Покупка участка',
    auction: 'Аукцион',
    reply: 'Переговоры',
  };
  const { auction, trade } = game;
  const lot = game.phase === 'buy' ? player.pos : (auction?.lot ?? trade?.lot);
  const tile = lot === undefined ? undefined : catalog.board[lot];
  let text = game.view.actions.length === 1
    ? 'Бросьте кубики, чтобы передвинуть фишку.'
    : 'До броска можно распорядиться имуществом.';
  if (game.phase === 'buy' && tile)
    text = `«${tile.name}» · останется ${money(player.cash - tile.price)}, аренда ${money(tile.base * (game.owners[tile.mate] === player.id ? 2 : 1))}.`;
  if (game.phase === 'buy' && tile && player.cash < tile.price)
    text = 'На покупку «' + tile.name + '» не хватает денег. Начните аукцион.';
  if (game.phase === 'auction' && tile && auction)
    text = `«${tile.name}» · следующая ставка ${money(auction.bid + 10)}.`;
  if (game.phase === 'reply' && tile && trade)
    text = '«' + tile.name + '» · ' + money(trade.price) + '.';

  if (!human && game.phase === 'roll') text = 'Бот выбирает действие перед броском.';

  function choose(action: Action['type']) {
    if (action === 'build' || action === 'offer' || action === 'counter') {
      onModal({ kind: 'trade', action });
      return;
    }
    // Кнопка «Бросить кубики» отправляет { type: 'roll' }. Кубики бросает Python.
    onAction({ type: action });
  }
  return (
    <div className="decision">
      {tile && lot !== undefined && (
        <button
          className="decision-art"
          aria-label={'Карточка участка ' + tile.name}
          onClick={() => onModal({ kind: 'tile', index: lot })}
        >
          <Landmark tile={tile} index={lot} />
        </button>
      )}
      <small>{human ? 'Ваш ход' : 'Ходит ' + player.name} · {money(player.cash)}</small>
      <h2>{names[game.phase]}</h2>
      <p>{text}</p>
      <div className="buttons">
        {human ? (
          <>
            {game.view.actions.map((action, i) => {
              let label = actionNames[action];
              if (action === 'buy' && tile) label += ' за ' + money(tile.price);
              if (action === 'bid' && auction) label += ' ' + money(auction.bid + 10);
              return (
                <button
                  key={action}
                  className={i === 0 ? 'primary' : 'light'}
                  disabled={busy}
                  onClick={() => choose(action)}
                >
                  {label}
                </button>
              );
            })}
            {game.phase === 'auction' && auction && player.cash >= auction.bid + 50 && (
              <button
                className="light"
                disabled={busy}
                onClick={() => onAction({ type: 'bid', amount: auction.bid + 50 })}
              >
                Сразу {money(auction.bid + 50)}
              </button>
            )}
          </>
        ) : (
          <>
            <button className="primary" onClick={onPause}>
              {paused ? 'Продолжить' : 'Пауза'}
            </button>
            {paused && <button className="light" disabled={busy} onClick={onStep}>Шаг</button>}
          </>
        )}
      </div>
    </div>
  );
}
