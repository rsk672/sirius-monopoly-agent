import { createRoot } from 'react-dom/client';
import { api } from './api';
import App from './App';
import './arena.css';

const root = createRoot(document.getElementById('app')!);

async function start() {
  try {
    const catalog = await api('catalog');
    root.render(<App catalog={catalog} />);
  } catch (error) {
    if (!(error instanceof Error)) throw error;
    root.render(<main role="alert">Ошибка запуска. {error.message}</main>);
  }
}
start();
