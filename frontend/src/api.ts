import type { Catalog, Game, Requests, Standing, TournamentRequest } from './types';

let lastGame = '';
let lastEvent = 0;

function logEvents(game: Game) {
  if (game.game_id !== lastGame) {
    lastGame = game.game_id;
    lastEvent = 0;
  }
  // История приходит в обратном порядке, в том числе при повторе запроса.
  const fresh = game.events.filter(event => event.seq > lastEvent);
  for (const event of fresh.reverse()) {
    if (event.kind === 'end' || event.kind === 'bankruptcy') {
      console.info(`[GAME] Раунд ${event.round} · ${event.text} · seed ${game.seed}`);
      if (event.kind === 'end') {
        for (const { name, llm } of game.players) {
          if (llm) console.info(`[LLM] Итог партии · ${name} · запросов ${llm.requests} · с ошибкой ${llm.errors} · ${llm.result}`);
        }
      }
      continue;
    }
    if (event.kind !== 'move' && event.kind !== 'reserve') continue;
    const tag = event.kind === 'reserve' ? '[LLM]' : '[MOVE]';
    console.info(`${tag} Раунд ${event.round} · игрок ${event.id} · ${event.text}`);
  }
  lastEvent = Math.max(lastEvent, game.events[0]?.seq ?? 0);
}

// Запросы к серверу в play.py. Тело запроса и ответ передаём как JSON.
export function api(path: 'catalog'): Promise<Catalog>;
export function api(path: 'tournament', body: TournamentRequest): Promise<Standing[]>;
export function api<P extends keyof Requests>(path: P, body: Requests[P]): Promise<Game>;
export async function api(path: string, body?: object) {
  const options = body ? {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  } : {};
  const response = await fetch('/api/' + path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  if (path === 'advance' && data.llm) {
    const { round, player, lot, model, provider, step, ms, error, action, skipped, tokens, requests_used } = data.llm;
    const { topic, decision } = data.llm;
    const subject = topic ? ` · ${topic}` : '';
    const location = lot === undefined ? '' : ` · клетка ${lot}`;
    const context = `[LLM] Раунд ${round} · игрок ${player}${subject}${location}`;
    const usage = tokens === undefined ? '' : ` · токенов за решение ${tokens}`;
    const stats = `запросов за партию ${requests_used}${usage}`;
    if (skipped) {
      console.info(`${context} · ${skipped} · без запроса · ${action} · ${stats}`);
    } else {
      const time = ms === undefined ? '' : ` · ${ms} мс`;
      const details = `${context} · ${model} / ${provider}${time} · ${stats}`;
      if (error) {
        console.warn(`${details} · ${step} · ${error} Локальный бот выбрал ${action}.`);
      } else {
        console.info(`${details} · решение ${decision ?? action}`);
      }
    }
  }
  if (path === 'new' || path === 'action' || path === 'advance') logEvents(data);
  if (path === 'tournament') {
    for (const row of data as Standing[]) {
      for (const game of row.llm_games ?? []) {
        console.info(`[LLM] Партия №${game.game_id + 1} завершена · ${row.name} · запросов ${game.requests} · с ошибкой ${game.errors} · ${game.result}`);
      }
    }
  }
  return data;
}
