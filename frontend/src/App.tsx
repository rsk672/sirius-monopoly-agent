import type { Action, Catalog, Game, Modal, Requests } from './types';
import { useEffect, useState } from 'react';
import { api } from './api.js';
import Setup from './Setup';
import Tournament from './Tournament';
import Table, { Assets } from './Table';
import { TradeForm } from './TurnPanel';
import { TileDetails } from './Board';
import { Dialog } from './ui';
import Rules from './Rules';

const speeds: [number,string][] = [
  [850, 'Обычная · 850 мс'],
  [250, 'Быстрая · 250 мс'],
  [80, 'Очень быстрая · 80 мс'],
  [0, 'Без задержки'],
];
const speedKey = 'monopoly.botDelay';

function savedDelay() {
  try {
    const saved = localStorage.getItem(speedKey);
    return speeds.find(([ms]) => String(ms) === saved)?.[0] ?? 250;
  } catch {
    return 250;
  }
}

export default function App({ catalog }: {catalog:Catalog}) {
  const [tournament, setTournament] = useState(false);
  const [game, setGame] = useState<Game|null>(null);
  const [modal, setModal] = useState<Modal|null>(null);
  const [busy, setBusy] = useState(false);
  const [paused, setPaused] = useState(false);

  const [delay, setDelay] = useState(savedDelay);

  const [theme, setTheme] = useState(document.documentElement.dataset.theme || 'dark');

  function changeTheme(value:string) {
    setTheme(value);
    document.documentElement.dataset.theme = value;
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', value === 'light' ? '#f5f6fb' : '#101322');
    try {
      localStorage.setItem('monopoly.theme', value);
    } catch {
      // Без доступа к хранилищу тема действует до обновления страницы.
    }
  }

  function changeSpeed(event:React.ChangeEvent<HTMLSelectElement>) {
    setDelay(Number(event.target.value));
    try {
      localStorage.setItem(speedKey, event.target.value);
    } catch {
      // При отключённом хранилище настройка действует до обновления страницы.
    }
  }

  async function request<P extends keyof Requests>(path:P, body:Requests[P]) {
    if (busy) return;
    setBusy(true);
    setModal(null);
    try {
      const next = await api(path, body);
      setGame(next);
      setPaused(false);
    } catch (error) {
      if (path === 'advance') setPaused(true);
      setModal({ kind: 'error', text: error instanceof Error ? error.message : String(error) });
    } finally {
      setBusy(false);
    }
  }

  function sendAction(action:Action) {
    if (!game) return;
    return request('action', { game_id: game.game_id, version: game.version, action });
  }

  function step() {
    if (!game) return;
    return request('advance', { game_id: game.game_id, version: game.version });
  }

  // Как только ход переходит боту, просим Python сделать одно действие.
  useEffect(() => {
    if (!game || busy || modal || paused || game.phase === 'end') return;
    if (game.players[game.view.actor].kind === 'human') return;
    const timer = setTimeout(step, delay);
    return () => clearTimeout(timer);
  }, [game, busy, modal, paused, delay]);

  return (
    <>
      <header className="mast">
        <div className="shell mast-inner">
          <a className="brand" href="/" title="На главную">
            <span className="mark" aria-hidden="true"><i /><i /><i /><i /></span>
            Монополия
          </a>
          {!game && <button className="light" disabled={busy} onClick={() => setTournament(!tournament)}>
            {tournament ? '← К игре' : 'Турнир ботов'}
          </button>}
          <button className="rules" onClick={() => setModal({ kind: 'rules' })}>Правила</button>
          <button className="light settings" aria-label="Настройки" onClick={() => setModal({ kind: 'settings' })}>
            <span aria-hidden="true">⚙</span><span> Настройки</span>
          </button>
          {game && <button className="light" disabled={busy} onClick={() => setGame(null)}>+ Новая игра</button>}
        </div>
      </header>
      <main className="shell">
        {paused && game && (
          <p role="status">Ход бота не завершён. <button disabled={busy} onClick={step}>Повторить ход</button></p>
        )}
        {game ? (
          <Table catalog={catalog} game={game} busy={busy}
            onAction={sendAction} onModal={setModal} />
        ) : tournament ? (
          <Tournament catalog={catalog} />
        ) : (
          <Setup catalog={catalog} busy={busy} onStart={options => request('new', options)} />
        )}
      </main>
      {modal && (
        <Dialog kind={modal.kind} onClose={() => setModal(null)}>
          {modal.kind === 'settings' && <>
            <fieldset className="theme-choice">
              <legend>Тема</legend>
              <button className="light" aria-pressed={theme === 'light'} onClick={() => changeTheme('light')}>☀ Белая</button>
              <button className="light" aria-pressed={theme === 'dark'} onClick={() => changeTheme('dark')}>☾ Чёрная</button>
            </fieldset>
            <label>Скорость ходов ботов
              <select value={delay} onChange={changeSpeed}>
                {speeds.map(([ms, name]) => <option key={ms} value={ms}>{name}</option>)}
              </select>
            </label>
            <p>Задержка перед каждым действием бота. Изменение действует и в текущей партии.</p>
          </>}
          {modal.kind === 'rules' && <Rules catalog={catalog} />}
          {modal.kind === 'error' && <p role="alert">{modal.text}</p>}
          {game && modal.kind === "assets" && <Assets owner={modal.owner} catalog={catalog} game={game}
            onModal={setModal} onAction={sendAction} busy={busy} />}
          {game && modal.kind === 'tile' && <TileDetails catalog={catalog} game={game} index={modal.index}
            busy={busy} onAction={sendAction} />}
          {game && modal.kind === 'trade' && (
            <TradeForm initialLot={modal.lot} catalog={catalog} game={game} action={modal.action} onSubmit={sendAction} />
          )}
        </Dialog>
      )}
    </>
  );
}
