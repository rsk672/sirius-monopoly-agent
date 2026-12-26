import { useState } from 'react';
import type { Game } from './types';
import { money, Token, playerLabel, StrategyLabel } from './ui';

export default function Results({ game, onRestart }: { game: Game; onRestart: () => void }) {
  const [opponent, setOpponent] = useState(1);
  const won = game.winner_ids.includes(0);
  const draw = won && game.winner_ids.length > 1;
  const title = draw ? 'Ничья!' : won ? 'Ты победил!' : 'Ты проиграл!';
  const winners = game.winner_ids.map(id => playerLabel(game.players[id])).join(', ');
  const stats = game.stats!;
  const rows = [
    ['Капитал', ...game.view.worth.map(money)],
    ['Наличные', ...game.players.map(p => money(p.cash))],
    ['Ходы', ...stats.map(p => p.turns_played)],
    ['Покупки на поле', ...stats.map(p => p.buys)],
    ['Победы на аукционах', ...stats.map(p => p.auctions_won)],
    ['Принятые предложения', ...stats.map(p => p.trade_successes)],
    ['Постройки', ...stats.map(p => p.build_actions)],
    ['Получено ренты', ...stats.map(p => money(p.rent_received))],
    ['Уплачено ренты', ...stats.map(p => money(p.rent_paid))],
  ];
  return <section className="results">
    <h1>{title}</h1>
    <p>Раунд {game.round} · {game.phase !== 'end' ? 'Статистика на момент вашего банкротства' :
      (game.winner_ids.length > 1 ? 'Делят первое место — ' : 'Первое место — ') + winners}</p>
    {game.players.length > 2 && <label className="compare">Сравнить с соперником
      <select value={opponent} onChange={event => setOpponent(Number(event.target.value))}>
        {game.players.slice(1).map(p => <option value={p.id} key={p.id}>{playerLabel(p)}</option>)}
      </select>
    </label>}
    <div className="scores" tabIndex={0} role="region" aria-label="Статистика игроков">
      <table>
        <thead><tr><th>За партию</th>{game.players.map(p =>
          <th key={p.id} scope="col" className={p.id && p.id !== opponent ? "other" : undefined}><Token id={p.id} /> {p.name}
            <StrategyLabel player={p} />
          </th>)}</tr></thead>
        <tbody>{rows.map(([label, ...cells]) =>
          <tr key={label}><th scope="row">{label}</th>
            {cells.map((value, i) => <td key={i} className={i && i !== opponent ? "other" : undefined}>{value}</td>)}
          </tr>)}</tbody>
      </table>
    </div>
    <button className="primary" onClick={onRestart}>Сыграть ещё</button>
  </section>;
}
