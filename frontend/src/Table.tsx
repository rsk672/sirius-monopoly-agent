import Board from './Board';
import TurnPanel from './TurnPanel';
import { Token, money } from './ui';
import type { TableProps } from './types';

export default function Table(props: TableProps) {
  const { catalog, game, onModal } = props;
  return (
    <>
      <div className="page-head">
        <h1>Игровой стол</h1>
        <span className="tag">Раунд {game.round} / {catalog.cap}</span>
      </div>
      <div className="table-layout">
        <div>
          <Board catalog={catalog} game={game} onTile={index => onModal({ kind: 'tile', index })} />
          <div className="legend">
            <span>{game.dice && game.last_move
              ? 'Бросок ' + game.dice.join(' + ') + ' · ' + catalog.board[game.last_move.to].name
              : 'Все фишки на старте'}</span>
            <span>Seed {game.seed}</span>
          </div>
        </div>
        <aside>
          <TurnPanel {...props} />
          <section className="panel">
            <h3>Участники</h3>
            {game.players.map(p => (
              <div key={p.id} className="seatline">
                <Token id={p.id} />
                <span>
                  <b>{p.name}</b>
                  <small>{p.out ? 'Выбыл' : 'Капитал ' + money(game.view.worth[p.id])}</small>
                  {p.kind === 'bot' && !p.out && <small>Резерв {money(p.bot_params.reserve ?? 0)}</small>}
                </span>
                <strong>{money(p.cash)}</strong>
              </div>
            ))}
          </section>
          <section className="panel feed">
            <h3>Журнал партии</h3>
            {!game.events.length && <p>Здесь появятся первые ходы.</p>}
            <ul>
              {game.events.map((event, i) => (
                <li key={i}><small>{event.round}</small>{event.text}</li>
              ))}
            </ul>
          </section>
        </aside>
      </div>
    </>
  );
}
