import { useEffect, useState } from 'react';
import { api } from './api';
import Setup from './Setup';
import Table from './Table';
import { TradeForm } from './TurnPanel';
import { TileDetails } from './Board';
import { Dialog, Rules } from './ui';
import type { Action, Catalog, Game, Modal, Requests } from './types';

export default function App({ catalog }: { catalog: Catalog }) {
  const [game, setGame] = useState<Game | null>(null);
  const [modal, setModal] = useState<Modal | null>(null);
  const [busy, setBusy] = useState(false);
  const [paused, setPaused] = useState(false);

  async function request<P extends keyof Requests>(path: P, body: Requests[P]) {
    if (busy) return;
    setBusy(true);
    setModal(null);
    try {
      const next = await api(path, body);
      setGame(next);
      if (path === 'new') setPaused(false);
    } catch (error) {
      setPaused(true);
      setModal({ kind: 'error', text: error instanceof Error ? error.message : String(error) });
    } finally {
      setBusy(false);
    }
  }

  function sendAction(action: Action) {
    if (!game) return;
    return request('action', { state: game, action });
  }

  function step() {
    if (!game) return;
    return request('advance', { state: game });
  }

  // Как только ход переходит боту, просим Python сделать одно действие.
  useEffect(() => {
    if (!game || busy || paused || modal || game.phase === 'end') return;
    if (game.players[game.view.actor].kind === 'human') return;
    const timer = setTimeout(step, 850);
    return () => clearTimeout(timer);
  }, [game, busy, paused, modal]);

  return (
    <>
      <header className="mast">
        <div className="shell mast-inner">
          <div className="brand">
            <span className="mark" aria-hidden="true"><i /><i /><i /><i /></span>
            Монополия
          </div>
          <button className="rules" onClick={() => setModal({ kind: 'rules' })}>Правила ↗</button>
          {game && <button className="light" disabled={busy} onClick={() => setGame(null)}>Новая игра</button>}
          <button className="light" onClick={() => document.body.classList.toggle("dark")}>Тема</button>
        </div>
      </header>
      <main className="shell">
        {game ? (
          <Table catalog={catalog} game={game} busy={busy} paused={paused}
            onPause={() => setPaused(!paused)} onStep={step}
            onAction={sendAction} onModal={setModal} />
        ) : (
          <Setup catalog={catalog} busy={busy} onStart={options => request('new', options)} />
        )}
      </main>
      {modal && (
        <Dialog onClose={() => setModal(null)}>
          {modal.kind === 'rules' && <Rules />}
          {modal.kind === 'error' && <p role="alert">{modal.text}</p>}
          {game && modal.kind === 'tile' && <TileDetails catalog={catalog} game={game} index={modal.index} />}
          {game && modal.kind === 'trade' && (
            <TradeForm catalog={catalog} game={game} action={modal.action} onSubmit={sendAction} />
          )}
        </Dialog>
      )}
    </>
  );
}
