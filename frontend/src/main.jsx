import { createRoot } from 'react-dom/client';
import { api } from './api.js';
import App from './App.jsx';
import './arena.css';

const root = createRoot(document.getElementById('app'));

async function start() {
  try {
    const catalog = await api('catalog');
    root.render(<App catalog={catalog} />);
  } catch (error) {
    root.render(<main role="alert">Ошибка запуска. {error.message}</main>);
  }
}
start();
