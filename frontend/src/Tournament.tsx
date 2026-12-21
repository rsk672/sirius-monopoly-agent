import { useState } from 'react';
import { api } from './api';
import type { Catalog, Standing } from './types';
import { Token } from './ui';
import './tournament.css';

export default function Tournament({ catalog }: { catalog: Catalog }) {
  const [count, setCount] = useState(2);
  const [codes, setCodes] = useState(() => Array<string>(4).fill(Object.keys(catalog.bots)[0]));
  const [seeds, setSeeds] = useState(10);
  const [busy, setBusy] = useState(false);
  const [rows, setRows] = useState<Standing[]>([]);
  const [error, setError] = useState('');
  const seats = Array.from({ length: count }, (_, i) => i);

  async function run(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const bots = seats.map(i => ({
      name: 'Бот ' + (i + 1),
      class: codes[i],
      config: codes[i] === 'llm' ? {} : { reserve: Number(form.get('reserve' + i)) },
    }));
    setBusy(true);
    setRows([]);
    setError('');
    try {
      const ranking = await api('tournament', {
        bots, round_count: seeds * count, seed_start: Number(form.get('start')),
      });
      const names = new Map(bots.map(bot => [bot.name, catalog.bots[bot.class]]));
      setRows(ranking.map(row => ({ ...row, name: row.name + ' · ' + names.get(row.name) })));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return <section className="tournament">
    <h1>Турнир ботов</h1>
    <p>На каждом seed все боты по очереди ходят первыми. Рейтинг учитывает долю побед, затем среднее место.</p>
    <form onSubmit={run} onChange={() => { setRows([]); setError(''); }}>
      <fieldset disabled={busy}>
        <div className="panel tournament-options">
          <label>Участники
            <select value={count} onChange={e => setCount(Number(e.target.value))}>
              {[2, 3, 4].map(n => <option key={n}>{n}</option>)}
            </select>
          </label>
          <label>Первый seed
            <input name="start" type="number" defaultValue="0" min="0" max={4294967296 - seeds} required />
          </label>
          <label>Количество seed
            <select value={seeds} onChange={e => setSeeds(Number(e.target.value))}>
              {[1, 5, 10, 25].map(n => <option key={n}>{n}</option>)}
            </select>
          </label>
        </div>
        <div className="tournament-seats">
          {seats.map(i => <article key={i} className="seat-card">
            <h3 className="seat-top"><Token id={i}/> Бот {i + 1}</h3>
            <div className="config">
              <label>Стратегия
                <select name={'bot' + i} value={codes[i]} onChange={event => {
                  const value = event.target.value;
                  setCodes(codes.map((code, index) => index === i ? value : code));
                }}>
                  {Object.entries(catalog.bots).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
                </select>
              </label>
              {(codes[i] === 'smart' || codes[i] === 'random') && (
                <label>Резерв
                  <input value={codes[i] === 'smart' ? 'Авто' : 'Нет'} disabled />
                </label>
              )}
              {!['llm', 'smart', 'random'].includes(codes[i]) && (
                <label>Резерв, $
                  <input name={'reserve' + i} type="number" defaultValue={100 * i} min="0" required />
                </label>
              )}
            </div>
          </article>)}
        </div>
        <div className="launch">
          <strong>Всего партий · {seeds * count}</strong>
          <button className="primary">{busy ? 'Идут партии…' : 'Запустить турнир'}</button>
        </div>
      </fieldset>
    </form>
    {error && <p role="alert">{error}</p>}
    {rows.length > 0 && <div className="panel results" aria-live="polite">
      <div className="row"><h2>Итоги турнира</h2><small>Завершено партий · {rows[0].games}</small></div>
      <table>
        <thead><tr>
          <th>Участник</th><th>Партий</th><th>Побед</th><th>Ничьих</th>
          <th>Банкротств</th><th>Доля побед</th><th>Среднее место</th>
        </tr></thead>
        <tbody>{rows.map(row => <tr key={row.name}>
          <th scope="row">{row.name}</th><td>{row.games}</td><td>{row.wins}</td>
          <td>{row.draws}</td><td>{row.bankruptcies}</td>
          <td><b>{(row.win_rate * 100).toFixed(1)}%</b></td><td>{row.avg_place.toFixed(2)}</td>
        </tr>)}</tbody>
      </table>
      {rows.map(row => row.llm_games && <details className="llm-games" key={row.name} open={row.games <= 4}>
        <summary>{row.name} · запросов {row.llm_requests} · с ошибкой {row.llm_errors}</summary>
        <ol>{row.llm_games.map(game => <li key={game.game_id}>
          <div>
            <b>Партия №{game.game_id + 1} · место {game.place}</b>
            <small>Seed {game.seed} · раундов {game.rounds}</small>
          </div>
          <div>{game.result}</div>
          <div>Запросов {game.requests}<small>С ошибкой {game.errors}</small></div>
        </li>)}</ol>
      </details>)}
    </div>}
  </section>;
}
