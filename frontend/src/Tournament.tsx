import { useState } from 'react';
import { api } from './api';
import type { BotConfig, Catalog, Standing } from './types';
import { Token, usesManualReserve } from './ui';
import './tournament.css';

function pct(value: number | null) {
  return value === null ? '—' : (value * 100).toFixed(1) + '%';
}

function num(value: number | null, signed = false) {
  if (value === null) return '—';
  return (signed && value > 0 ? '+' : '') + value.toFixed(2);
}

export default function Tournament({ catalog }: { catalog: Catalog }) {
  const [count, setCount] = useState(2);
  const [codes, setCodes] = useState(() => Array<string>(4).fill(Object.keys(catalog.bots)[0]));
  const [games, setGames] = useState(25);
  const [busy, setBusy] = useState(false);
  const [rows, setRows] = useState<Standing[]>([]);
  const [error, setError] = useState('');
  const seats = Array.from({ length: count }, (_, i) => i);

  async function run(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const bots = seats.map(i => {
      const config: BotConfig = {};
      if (codes[i] === 'llm') {
        const tools = form.get('llm_tools' + i);
        if (tools === 'true' || tools === 'false') config.use_tools = tools === 'true';
        config.reconsider_auctions = form.has('reconsider_auctions' + i);
        config.llm_debt = form.has('llm_debt' + i);
        config.llm_redeem = form.has('llm_redeem' + i);
        const budget = form.get('max_requests' + i);
        if (budget !== null && budget !== '') config.max_requests = Number(budget);
      } else if (codes[i] === 'strategy_agent') {
        config.model = String(form.get('trade_model' + i) ?? 'gemma');
      } else if (usesManualReserve(codes[i])) {
        config.reserve = Number(form.get('reserve' + i));
      }
      return { name: 'Бот ' + (i + 1), class: codes[i], config };
    });
    setBusy(true);
    setRows([]);
    setError('');
    try {
      const ranking = await api('tournament', {
        bots, round_count: games, seed_start: Number(form.get('start')),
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
    <p>Каждая партия играется на новом seed, а порядок участников случайно перемешивается. Рейтинг учитывает долю побед, затем среднее место.</p>
    <form onSubmit={run} onChange={() => { setRows([]); setError(''); }}>
      <fieldset disabled={busy}>
        <div className="panel tournament-options">
          <label>Участники
            <select value={count} onChange={e => setCount(Number(e.target.value))}>
              {[2, 3, 4].map(n => <option key={n}>{n}</option>)}
            </select>
          </label>
          <label>Первый seed
            <input name="start" type="number" defaultValue="0" min="0" max={4294967296 - games} required />
          </label>
          <label>Количество партий
            <select value={games} onChange={e => setGames(Number(e.target.value))}>
              {[10, 25, 50, 100].map(n => <option key={n}>{n}</option>)}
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
              {codes[i] === 'strategy_agent' && <>
                <label>Модель переговорщика
                  <select name={'trade_model' + i} defaultValue="gemma" disabled={!catalog.live_enabled}>
                    {Object.entries(catalog.trade_models).map(([id,name]) =>
                      <option key={id} value={id}>{name}</option>)}
                  </select>
                </label>
                <small>{catalog.live_enabled
                  ? 'До ' + 4 * games + ' платных запросов к OpenRouter за турнир для этого игрока.'
                  : 'Нет ключа OpenRouter. Цены не будут адаптироваться.'}</small>
              </>}
              {(!usesManualReserve(codes[i]) && codes[i] !== 'llm' && codes[i] !== 'strategy_agent') && (
                <label>Резерв
                  <input value={codes[i] === 'random' ? 'Нет' : 'Авто'} disabled />
                </label>
              )}
              {codes[i] === 'llm' && <>
                <label>Инструменты
                  <select name={'llm_tools' + i} defaultValue="env">
                    <option value="env">Из .env</option><option value="true">Включены</option><option value="false">Выключены</option>
                  </select>
                </label>
                <label>Лимит запросов на партию
                  <input name={'max_requests' + i} type="number" min="0" max="999999" step="1" placeholder="Из .env" />
                </label>
                <div className="llm-experiments">
                  <label><input name={'reconsider_auctions' + i} type="checkbox" /> Пересмотр лимита аукциона</label>
                  <label><input name={'llm_debt' + i} type="checkbox" /> Долги через LLM</label>
                  <label><input name={'llm_redeem' + i} type="checkbox" /> Выкуп залогов через LLM</label>
                </div>
              </>}
              {usesManualReserve(codes[i]) && (
                <label>Резерв, $
                  <input name={'reserve' + i} type="number" defaultValue={100 * i} min="0" required />
                </label>
              )}
            </div>
          </article>)}
        </div>
        <div className="launch">
          <strong>Всего партий · {games}</strong>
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
          <th>Покупки</th><th>Аукционы</th><th>Сделки</th>
          <th>Стройка/ход</th><th>Рента/ход</th><th>Цена/номинал</th>
        </tr></thead>
        <tbody>{rows.map(row => <tr key={row.name}>
          <th scope="row">{row.name}</th><td>{row.games}</td><td>{row.wins}</td>
          <td>{row.draws}</td><td>{row.bankruptcies}</td>
          <td><b>{(row.win_rate * 100).toFixed(1)}%</b></td><td>{row.avg_place.toFixed(2)}</td>
          <td>{pct(row.buy_rate)}</td><td>{pct(row.auction_success_rate)}</td>
          <td>{pct(row.trade_success_rate)}</td><td>{num(row.builds_per_turn)}</td>
          <td>{num(row.net_rent_per_turn, true)}</td><td>{num(row.avg_price_ratio)}</td>
        </tr>)}</tbody>
      </table>
      {rows.map(row => row.llm_games && <details className="llm-games" key={row.name} open={row.games <= 4}>
        <summary>{row.name} · запросов {row.llm_requests} · с ошибкой {row.llm_errors}</summary>
        <p>Решений модели {row.llm_model_decisions ?? 0} · локальных {row.llm_local_decisions ?? 0} · инструментов {row.llm_tool_calls ?? 0} · fallback {row.llm_fallback_count ?? 0} · исчерпаний бюджета {row.llm_budget_exhaustions ?? 0}</p>
        <ol>{row.llm_games.map(game => <li key={game.game_id}>
          <div>
            <b>Партия №{game.game_id + 1} · место {game.place}</b>
            <small>Seed {game.seed} · раундов {game.rounds}</small>
          </div>
          <div>{game.result}</div>
          <div>Запросов {game.requests}<small>С ошибкой {game.errors}</small>
            <small>LLM {game.model_decisions} · Python {game.local_decisions}</small>
            <small>Tools {game.tool_calls} · fallback {game.fallback_count} · лимит {game.budget_exhaustions}</small></div>
        </li>)}</ol>
      </details>)}
    </div>}
  </section>;
}
