import { createRoot } from 'react-dom/client';
import { api } from './api';
import App from './App';
import './arena.css';

const root = createRoot(document.getElementById('app')!);

async function start() {
  try {
    const catalog = await api('catalog');
    let savedGame = null;
    try {
      const id = sessionStorage.getItem('sirius.game');
      if (id) savedGame = await api('resume', {game_id: id});
    } catch { /* Хранилище недоступно или партия уже удалена. */ }
    root.render(<App catalog={catalog} savedGame={savedGame} />);
  } catch (error) {
    if (!(error instanceof Error)) throw error;
    root.render(<main role="alert">Ошибка запуска. {error.message}</main>);
  }
}
start();
