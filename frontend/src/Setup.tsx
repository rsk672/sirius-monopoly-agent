import type { Catalog, Requests } from './types';
import { Token, money } from './ui';

export default function Setup({ catalog, busy, onStart }: {catalog:Catalog; busy:boolean; onStart:(options:Requests['new'])=>void}) {
  function start(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const seed = form.get('seed');
    onStart({
      bot: String(form.get('bot')),
      opponents: Number(form.get('opponents')),
      seed: seed === '' ? (Date.now() >>> 0) : Number(seed),
      bot_params: { reserve: Number(form.get('reserve')) },
    });
  }

  return (
    <form onSubmit={start}>
      <section className="hero">
        <div className="hero-text">
          <h1>Москва</h1>
          <p>Соберите улицы одного цвета, стройте дома и отели, получайте ренту.</p>
          <div className="facts">
            <span><b>{money(catalog.initial)}</b> на старте</span>
            <span>до <b>{catalog.cap}</b> раундов</span>
          </div>
        </div>
        <div className="map" role="img" aria-label="План города" />
      </section>
      <div className="cards">
        <article className="seat-card tone-0">
          <div className="seat-top"><Token id={0} /> Первый ход</div>
          <h3 className="pick">Вы</h3>
          <p>Бросьте кубики. Нажмите на участок, чтобы посмотреть его цену и аренду.</p>
          <label>Соперники
            <select name="opponents"><option value="1">1 бот</option><option value="2">2 бота</option><option value="3">3 бота</option></select>
          </label>
        </article>
        <article className="seat-card tone-1">
          <label className="seat-top" htmlFor="bot"><Token id={1} /> Соперник</label>
          <select className="pick" name="bot" id="bot">
            {Object.entries(catalog.bots).map(([id, name]) =>
              <option key={id} value={id}>{name}</option>
            )}
          </select>
          <p>Резерв задаёт сумму, которую бот старается сохранить при покупках.</p>
        </article>
      </div>
      <div className="launch">
        <div className="config">
          <label>Начальное число (seed)
            <input name="seed" type="number" min="0" max="4294967295" placeholder="Авто по времени" />
          </label>
          <label>Резерв бота, $
            <input name="reserve" type="number" min="0" step="1" defaultValue="0" required />
          </label>
        </div>
        <button className="primary" disabled={busy}>Начать партию →</button>
      </div>
    </form>
  );
}
