import { useState } from 'react';
import type { Catalog, Requests } from './types';
import { Token, money, usesManualReserve } from './ui';

const descriptions: Record<string,string> = {
  strategy_agent: 'Использует торговый план Sonnet, отобранный в симуляциях. Играет локально без ключа API.',
  strategy_auto: 'Те же правила игры. Цены и условия сделок подобраны автоматическим поиском без языковой модели.',
  scout: 'Базовая стратегия. Покупает участки и строит дома без изученного плана перепродаж.',
  arena: 'Оценивает изменение ценности районов с помощью обученной модели. Играет локально.',
  simple: 'Покупает свободные объекты и участвует в торгах с учётом резерва.',
  build: 'Строит дома в собранных районах и предлагает выкупить недостающие участки.',
  trading: 'Предлагает сделки, чтобы собрать район, и отвечает на предложения соперников.',
  smart: 'Сам рассчитывает резерв, строит дома и делает встречные предложения.',
  experienced: 'Собирает районы, блокирует соперников и оценивает доходность строительства.',
  math: 'Считает вероятности попадания, ожидаемую ренту и ценность покупок, торгов и стройки.',
  random: 'Выбирает случайное действие без учёта резерва.',
  llm: 'Через OpenRouter планирует покупки, торги, сделки, стройку и залоги. Каждые 10 раундов пересматривает резерв. Без ключа играет локально.',
};

export default function Setup({ catalog, busy, onStart }: {catalog:Catalog; busy:boolean; onStart:(options:Requests['new'])=>void}) {
  const [count,setCount] = useState(1);
  const [bots,setBots] = useState(() => Array<string>(3).fill(Object.keys(catalog.bots)[0]));
  const selectedBots = bots.slice(0, count);
  const showReserve = selectedBots.some(usesManualReserve);
  function start(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const seed = form.get('seed');
    onStart({
      bots: selectedBots,
      seed: seed === '' ? (Date.now() >>> 0) : Number(seed),
      bot_params: showReserve ? { reserve: Number(form.get('reserve')) } : {},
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
            <select name="opponents" value={count} onChange={event=>setCount(Number(event.target.value))}><option value="1">1 бот</option><option value="2">2 бота</option><option value="3">3 бота</option></select>
          </label>
        </article>
        {selectedBots.map((code,i) =>
          <article key={i} className={'seat-card tone-'+(i+1)}>
            <label className="seat-top" htmlFor={'bot-'+i}><Token id={i+1} /> Соперник {i+1}</label>
            <select className="pick" name="bot" id={'bot-'+i} value={code}
              onChange={event => {
                const value = event.target.value;
                setBots(previous => previous.map((bot,j) => i===j ? value : bot));
              }}>
              {Object.entries(catalog.bots).map(([id,name]) =>
                <option key={id} value={id}>{name}</option>
              )}
            </select>
            <p>{descriptions[code] ?? 'Выбранная стратегия будет управлять этим соперником.'}</p>
          </article>
        )}
      </div>
      <div className="launch">
        <div className="config">
          <label>Начальное число (seed)
            <input name="seed" type="number" min="0" max="4294967295" placeholder="Авто по времени" />
          </label>
          {showReserve && (
            <label>Резерв для ботов с ручной настройкой, $
              <input name="reserve" type="number" min="0" step="1" defaultValue="0" required />
            </label>
          )}
        </div>
        <button className="primary" disabled={busy}>
          {busy && selectedBots.includes('llm') ? 'ИИ выбирает резерв…' : 'Начать партию →'}
        </button>
      </div>
    </form>
  );
}
