import type { Action, Catalog, Game, Modal, Requests } from './types';
import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import Setup from './Setup';
import Results from './Results';
import Table, { Assets } from './Table';
import { TradeForm } from './TurnPanel';
import { TileDetails } from './Board';
import { Dialog, Icon, DialogTitle } from './ui';
import Rules from './Rules';
import Snow, { PurchaseSnow } from './Snow';
import Fireworks from './Fireworks';
import hat from './hat.png?inline';

const speeds: [number,string][] = [
  [0, 'Без задержки (0 мс)'],
  [80, 'Маленькая (80 мс)'],
  [250, 'Обычная (250 мс)'],
  [850, 'Большая (850 мс)'],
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

export default function App({ catalog, savedGame }: {catalog:Catalog; savedGame:Game|null}) {
  const [purchase, setPurchase] = useState(0);
  const [game, setGame] = useState<Game|null>(savedGame);
  const [modal, setModal] = useState<Modal|null>(null);
  const generation = useRef(0);
  const [busy, setBusy] = useState(false);
  const [paused, setPaused] = useState(false);
  const [celebration, setCelebration] = useState(0);

  const [delay, setDelay] = useState(savedDelay);

  const [theme, setTheme] = useState(document.documentElement.dataset.theme || 'newyear');
  const [sound, setSound] = useState(savedSound);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      // Физическая клавиша F работает и в русской раскладке.
      if (event.code !== 'KeyF' || event.defaultPrevented || event.repeat || event.isComposing) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      const target = event.target;
      if (target instanceof HTMLElement && (target.isContentEditable || target.closest('input, textarea, select'))) return;
      setCelebration(value => value + 1);
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  function changeTheme(value:string) {
    setCelebration(0);
    setPurchase(0);
    setTheme(value);
    document.documentElement.dataset.theme = value;
    const color = value === 'light' ? '#f4f6fb' : value === 'newyear' ? '#19372f' : '#171a25';
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', color);
    try {
      sessionStorage.setItem('monopoly.theme', value);
    } catch {
      // Без доступа к хранилищу тема действует до обновления страницы.
    }
  }

  function toggleSound() {
    setCelebration(0);
    const next = !sound;
    setSound(next);
    try {
      localStorage.setItem(soundKey, next ? 'on' : 'off');
    } catch {
      // При отключённом хранилище настройка действует до обновления страницы.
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

  function restart() {
    try { sessionStorage.removeItem('sirius.game'); } catch { /* Хранилище отключено. */ }
    setGame(null);
    // Ответ на ход в прошлой партии может прийти уже после выхода на главную.
    generation.current++;
    setBusy(false);
    setModal(null);
    setPaused(false);
    setPurchase(0);
    setCelebration(0);
    window.scrollTo(0, 0);
  }

  async function request<P extends keyof Requests>(path:P, body:Requests[P]) {
    if (busy) return;
    const current = generation.current;
    setBusy(true);
    setModal(null);
    try {
      const next = await api(path, body);
      if (current !== generation.current) return;
      if (next.stats || path === 'new') window.scrollTo(0, 0);
      if (game && next.game_id === game.game_id && next.version > game.version) {
        // Последним на торгах может спасовать соперник. Победу определяет новый владелец.
        const wonAuction = game.auction && !next.auction && next.owners[game.auction.lot] === 0;
        if (wonAuction || next.last_action === 'accept') setCelebration(value => value + 1);
        if (theme === 'newyear' && path === 'action' && next.last_action === 'buy') setPurchase(value => value + 1);
      }
      if (path === 'new') {
        try { sessionStorage.setItem('sirius.game', next.game_id); } catch { /* Хранилище отключено. */ }
      }
      setGame(next);
      setPaused(false);
    } catch (error) {
      if (current !== generation.current) return;
      if (path === 'advance') {
        setPaused(true);
        window.scrollTo(0, 0);
      }
      setModal({ kind: 'error', text: error instanceof Error ? error.message : String(error) });
    } finally {
      if (current === generation.current) setBusy(false);
    }
  }

  function sendAction(action:Action) {
    if (!game) return;
    return request('action', { game_id: game.game_id, version: game.version, action });
  }

  function step(replaceAgent = false) {
    if (!game) return;
    return request('advance', { game_id: game.game_id, version: game.version, replace_agent: replaceAgent });
  }

  // Как только ход переходит боту, просим Python сделать одно действие.
  useEffect(() => {
    if (!game || busy || modal || paused || game.stats) return;
    if (game.players[game.view.actor].kind === 'human') return;
    const timer = setTimeout(step, delay);
    return () => clearTimeout(timer);
  }, [game, busy, modal, paused, delay]);

  return (
    <>
      {theme === 'newyear' && <Snow />}
      {celebration > 0 && <Fireworks key={celebration} sound={theme === 'newyear' && sound} />}
      {purchase > 0 && <PurchaseSnow key={'buy-' + purchase} />}
      <header className="mast">
        <div className="shell mast-inner">
          <button type="button" className="brand" aria-label="Монополия — на главную" onClick={restart}>
            <span className="brand-mark">
              <img className="mark" src="/dice.svg" alt="" />
              {theme === 'newyear' && <img className="hat" src={hat} alt="" />}
            </span>
            Монополия
          </button>
          <button className="rules compact icon-button" aria-label="Правила" title="Правила" onClick={() => setModal({ kind: 'rules' })}><Icon name="menu_book" /><span>Правила</span></button>
          <button className="light settings compact icon-button" aria-label="Настройки" title="Настройки" onClick={() => setModal({ kind: 'settings' })}>
            <Icon name="settings" /><span>Настройки</span>
          </button>
          {game && !game.stats && <button className="light compact new-game icon-button" aria-label="Новая игра" title="Новая игра" disabled={busy} onClick={() => setModal({kind:'restart'})}>
            <Icon name="add" /><span>Новая игра</span>
          </button>}
        </div>
      </header>
      <main className="shell">
        {paused && game && (
          <section className="retry" role="status">
            <p>Ход бота не завершён.</p>
            <button className="primary" disabled={busy} onClick={() => step()}>Повторить ход</button>
            {!catalog.guest && game.players[game.view.actor].llm &&
              <button className="light" disabled={busy} onClick={() => step(true)}>
                Заменить агента опытным ботом до конца партии
              </button>}
          </section>
        )}
        {game?.stats ? (
          <Results game={game} onRestart={restart} />
        ) : game ? (
          <Table catalog={catalog} game={game} busy={busy}
            onAction={sendAction} onModal={setModal} />
        ) : (
          <Setup catalog={catalog} busy={busy} theme={theme} onStart={options => request('new', options)} />
        )}
      </main>
      {modal && (
        <Dialog key={modal.kind} kind={modal.kind} onClose={() => setModal(null)}>
          {modal.kind === 'restart' && <>
            <DialogTitle>Начать новую игру?</DialogTitle>
            <p>Вернуться к текущей партии будет нельзя.</p>
            <button className="light" onClick={restart}>Завершить партию</button>
          </>}
          {modal.kind === 'settings' && <>
            <fieldset className="theme-choice">
              <legend>Тема</legend>
              <button className="light icon-button" aria-pressed={theme === 'light'} onClick={() => changeTheme('light')}>
                <Icon name="light_mode" /><span>Светлая</span>
              </button>
              <button className="light icon-button" aria-pressed={theme === 'dark'} onClick={() => changeTheme('dark')}>
                <Icon name="dark_mode" /><span>Тёмная</span>
              </button>
              <button className="light icon-button" aria-pressed={theme === 'newyear'} onClick={() => changeTheme('newyear')}>
                <Icon name="ac_unit" /><span>Новогодняя</span>
              </button>
            </fieldset>
            {theme === 'newyear' && <>
              <button className="light icon-button sound-toggle" aria-pressed={sound} onClick={toggleSound}>
                <Icon name={sound ? 'volume_up' : 'volume_off'} /><span>{sound ? 'Выключить звуки фейерверков' : 'Включить звуки фейерверков'}</span>
              </button>
            </>}
            <label>Задержка между ходами
              <select value={delay} onChange={changeSpeed}>
                {speeds.map(([ms, name]) => <option key={ms} value={ms}>{name}</option>)}
              </select>
            </label>
          </>}
          {modal.kind === 'rules' && <Rules catalog={catalog} />}
          {modal.kind === 'error' && <><DialogTitle>Ошибка</DialogTitle><p role="alert">{modal.text}</p></>}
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
