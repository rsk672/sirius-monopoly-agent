import { useEffect, useState } from 'react';
import { api } from './api.js';
import Setup from './Setup.jsx';
import Table from './Table.jsx';
import { TradeForm } from './TurnPanel.jsx';
import { TileDetails } from './Board.jsx';
import { Dialog, Rules } from './ui.jsx';

export default function App({ catalog }) {
  const [game, setGame] = useState(null);
  const [modal, setModal] = useState(null);
  const [busy, setBusy] = useState(false);
  const [paused, setPaused] = useState(false);

  async function request(path, body) {
    if (busy) return;
    setBusy(true);
    setModal(null);
    try {
      const next = await api(path, body);
      setGame(next);
      if (path === 'new') setPaused(false);
    } catch (error) {
      setPaused(true);
      setModal({ kind: 'error', text: error.message });
    } finally {
      setBusy(false);
    }
  }

  function sendAction(action) {
    return request('action', { state: game, action });
  }

  function step() {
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
          {modal.kind === 'tile' && <TileDetails catalog={catalog} game={game} index={modal.index} />}
          {modal.kind === 'trade' && (
            <TradeForm catalog={catalog} game={game} action={modal.action} onSubmit={sendAction} />
          )}
        </Dialog>
      )}
    </>
  );
}
