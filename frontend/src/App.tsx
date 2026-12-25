import type { Action, Catalog, Game, Modal, Requests } from './types';
import { useEffect, useState } from 'react';
import { api } from './api.js';
import Setup from './Setup';
import Tournament from './Tournament';
import Table, { Assets } from './Table';
import { TradeForm } from './TurnPanel';
import { TileDetails } from './Board';
import { Dialog, Icon } from './ui';
import Rules from './Rules';
import Snow from './Snow';
import Fireworks from './Fireworks';

const speeds: [number,string][] = [
  [0, 'Без задержки (0 мс)'],
  [80, 'Очень маленькая (80 мс)'],
  [250, 'Маленькая (250 мс)'],
  [850, 'Средняя (850 мс)'],
];
const speedKey = 'monopoly.botDelay';
const soundKey = 'monopoly.sound';

function savedDelay() {
  try {
    const saved = localStorage.getItem(speedKey);
    return speeds.find(([ms]) => String(ms) === saved)?.[0] ?? 250;
  } catch {
    return 250;
  }
}

function savedSound() {
  try {
    return localStorage.getItem(soundKey) === 'on';
  } catch {
    return false;
  }
}

export default function App({ catalog }: {catalog:Catalog}) {
  const [tournament, setTournament] = useState(false);
  const [game, setGame] = useState<Game|null>(null);
  const [modal, setModal] = useState<Modal|null>(null);
  const [busy, setBusy] = useState(false);
  const [paused, setPaused] = useState(false);
  const [celebration, setCelebration] = useState(0);

  const [delay, setDelay] = useState(savedDelay);

  const [theme, setTheme] = useState(document.documentElement.dataset.theme || 'dark');
  const [sound, setSound] = useState(savedSound);

  function changeTheme(value:string) {
    setTheme(value);
    document.documentElement.dataset.theme = value;
    const color = value === 'light' ? '#f5f6fb' : value === 'newyear' ? '#0c1713' : '#101322';
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', color);
    try {
      localStorage.setItem('monopoly.theme', value);
    } catch {
      // Без доступа к хранилищу тема действует до обновления страницы.
    }
  }

  function toggleSound() {
    setSound(value => {
      const next = !value;
      try {
        localStorage.setItem(soundKey, next ? 'on' : 'off');
      } catch {
        // При отключённом хранилище настройка действует до обновления страницы.
      }
      return next;
    });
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
      const deal = game && next.game_id === game.game_id ? game.trade : null;
      if (deal && next.trade === null && next.owners[deal.lot] === deal.from) {
        setCelebration(value => value + 1);
      }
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
      <Fireworks burst={celebration} sound={theme === 'newyear' && sound} />
      {theme === 'newyear' && <Snow />}
      <header className="mast">
        <div className="shell mast-inner">
          <a className="brand" href="/" title="На главную">
            <span className="brand-mark"><img className="mark" src="/dice.svg" alt="" aria-hidden="true" /><img className="hat" src="/hat.png" alt="" aria-hidden="true" /></span>
            Монополия
          </a>
          {!game && <button className="light icon-button" disabled={busy} onClick={() => setTournament(!tournament)}>
            {tournament ? <><Icon name="arrow_back" /><span>К игре</span></> : <><Icon name="emoji_events" /><span>Турнир ботов</span></>}
          </button>}
          <button className="rules compact icon-button" aria-label="Правила" title="Правила" onClick={() => setModal({ kind: 'rules' })}><Icon name="menu_book" /><span>Правила</span></button>
          <button className="light settings compact icon-button" aria-label="Настройки" title="Настройки" onClick={() => setModal({ kind: 'settings' })}>
            <Icon name="settings" /><span>Настройки</span>
          </button>
          {game && <button className="light compact new-game icon-button" aria-label="Новая игра" title="Новая игра" disabled={busy} onClick={() => setGame(null)}>
            <Icon name="add" /><span>Новая игра</span>
          </button>}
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
              <button className="light icon-button" aria-pressed={theme === 'light'} onClick={() => changeTheme('light')}>
                <Icon name="light_mode" /><span>Светлая</span>
              </button>
              <button className="light icon-button" aria-pressed={theme === 'dark'} onClick={() => changeTheme('dark')}>
                <Icon name="dark_mode" /><span>Темная</span>
              </button>
              <button className="light icon-button" aria-pressed={theme === 'newyear'} onClick={() => changeTheme('newyear')}>
                <Icon name="ac_unit" /><span>Новый год</span>
              </button>
            </fieldset>
            {theme === 'newyear' && <>
              <button className="light icon-button sound-toggle" aria-pressed={sound} onClick={toggleSound}>
                <Icon name={sound ? 'volume_up' : 'volume_off'} /><span>{sound ? 'Выключить звуки' : 'Включить звуки'}</span>
              </button>
              <p>Звук фейерверков в новогодней теме.</p>
            </>}
            <label>Задержка между ходами
              <select value={delay} onChange={changeSpeed}>
                {speeds.map(([ms, name]) => <option key={ms} value={ms}>{name}</option>)}
              </select>
            </label>
            <p>Применяется сразу.</p>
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
