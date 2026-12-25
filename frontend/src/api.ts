import type { Catalog, Game, Requests } from './types';

// Запросы к серверу в play.py. Тело запроса и ответ передаём как JSON.
export function api(path: 'catalog'): Promise<Catalog>;
export function api<P extends keyof Requests>(path: P, body: Requests[P]): Promise<Game>;
export async function api(path: string, body?: object) {
  const options = body ? {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  } : {};
  const response = await fetch('/api/' + path, options).catch(() => {
    throw new Error('Нет связи с сервером игры. Проверьте соединение и повторите попытку.');
  });
  if (!response.headers.get('content-type')?.includes('application/json')) {
    throw new Error('Сервер игры не ответил. Проверьте соединение и повторите попытку.');
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}
