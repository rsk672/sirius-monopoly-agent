import { Landmark, money } from './ui.jsx';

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

export function TradeForm({ catalog, game, action, onSubmit }) {
  const lots = action === 'build' ? game.view.build : game.view.sale;
  const max = game.trade ? game.players[game.trade.from].cash : game.players[game.view.actor].cash;
  const min = action === 'counter' ? game.trade.price + 1 : 1;
  function submit(e) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    const chosen = { type: action };
    if (data.has('lot')) chosen.lot = Number(data.get('lot'));
    if (data.has('price')) chosen.price = Number(data.get('price'));
    onSubmit(chosen);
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

export default function TurnPanel({ catalog, game, busy, paused, onPause, onStep, onAction, onModal }) {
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
  const lot = game.phase === 'buy' ? player.pos : (game.auction?.lot ?? game.trade?.lot);
  const tile = catalog.board[lot];
  let text = game.view.actions.length === 1
    ? 'Бросьте кубики, чтобы передвинуть фишку.'
    : 'До броска можно распорядиться имуществом.';
  if (game.phase === 'buy')
    text = `«${tile.name}» · останется ${money(player.cash - tile.price)}, аренда ${money(tile.base * (game.owners[tile.mate] === player.id ? 2 : 1))}.`;
  if (game.phase === 'buy' && player.cash < tile.price)
    text = 'На покупку «' + tile.name + '» не хватает денег. Начните аукцион.';
  if (game.phase === 'auction')
    text = `«${tile.name}» · следующая ставка ${money(game.auction.bid + 10)}.`;
  if (game.phase === 'reply')
    text = '«' + tile.name + '» · ' + money(game.trade.price) + '.';

  if (!human && game.phase === 'roll') text = 'Бот выбирает действие перед броском.';

  function choose(action) {
    if (['build', 'offer', 'counter'].includes(action)) {
      onModal({ kind: 'trade', action });
      return;
    }
    // Кнопка «Бросить кубики» отправляет { type: 'roll' }. Кубики бросает Python.
    onAction({ type: action });
  }
  return (
    <div className="decision">
      {tile && (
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
              if (action === 'buy') label += ' за ' + money(tile.price);
              if (action === 'bid') label += ' ' + money(game.auction.bid + 10);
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
            {game.phase === 'auction' && player.cash >= game.auction.bid + 50 && (
              <button
                className="light"
                disabled={busy}
                onClick={() => onAction({ type: 'bid', amount: game.auction.bid + 50 })}
              >
                Сразу {money(game.auction.bid + 50)}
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
