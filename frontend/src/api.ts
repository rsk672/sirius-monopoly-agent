import type { Catalog, Game, Requests, Standing, TournamentRequest } from './types';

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
  return data;
}
