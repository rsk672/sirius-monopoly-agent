import { useState } from 'react';
import type { Catalog, Requests } from './types';
import { Token, money, usesManualReserve } from './ui';

const descriptions: Record<string,string> = {
  strategy_agent: 'Стратег меняет цены для каждого соперника по ходу партии. До пяти платных запросов к модели за игру.',
  strategy_sonnet: 'Использует торговый план Sonnet, отобранный в симуляциях. Играет локально без ключа API.',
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

const examples = {
  'Беречь деньги': 'Береги деньги. Покупай станции только по выгодной цене, не ввязывайся в дорогие торги. Одиночные участки оставляй себе.',
  'Собрать сеть': 'Мне важнее быстро собрать сеть, чем сэкономить. Сразу предлагай щедрую цену за станции, чтобы продавец согласился с первого раза. Одиночные участки оставляй себе.',
};

function DealSettings({ catalog }: {catalog:Catalog}) {
  const [instruction, setInstruction] = useState('');
  return (
    <section className="deal-settings" aria-label="Настройки переговорщика">
      <div>
        <label>Модель переговорщика
          <select name="trade-model" defaultValue="gemma">
            {Object.entries(catalog.trade_models).map(([id,name]) =>
              <option key={id} value={id}>{name}</option>)}
          </select>
        </label>
        <p>Без инструкции бот начнёт с номинала за станцию и 150% за продажу одиночного участка.</p>
      </div>
      <div>
        <div className="row">
          <label htmlFor="trade-style">Инструкция для агента</label>
          <small>{instruction.length} / {catalog.instruction_limit}</small>
        </div>
        <textarea id="trade-style" name="trade-style" rows={3} maxLength={catalog.instruction_limit}
          value={instruction} onChange={event => setInstruction(event.target.value)}
          placeholder="Например, не продавай одиночные участки и копи на станции." />
        <div className="style-choices">
          {Object.entries(examples).map(([name,text]) =>
            <button type="button" className="light" key={name}
              onClick={() => setInstruction(text)}>{name}</button>)}
          {instruction && <button type="button" onClick={() => setInstruction('')}>Очистить</button>}
        </div>
        <p>Настройки общие для всех Стратегов-переговорщиков за столом. Инструкция отправляется в OpenRouter.</p>
      </div>
    </section>
  );
}

export default function Setup({ catalog, busy, onStart }: {catalog:Catalog; busy:boolean; onStart:(options:Requests['new'])=>void}) {
  const [count,setCount] = useState(1);
  const [bots,setBots] = useState(() => {
    const seats = Array<string>(3).fill(Object.keys(catalog.bots)[0]);
    const requested = new URLSearchParams(location.search).get('bot');
    if (requested === 'strategy_deals') seats[0] = 'strategy_agent';
    else if (requested && Object.hasOwn(catalog.bots, requested)) seats[0] = requested;
    return seats;
  });
  const selectedBots = bots.slice(0, count);
  const showReserve = selectedBots.some(usesManualReserve);
  const showNegotiator = selectedBots.includes('strategy_agent') && catalog.live_enabled;
  function start(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const seed = form.get('seed');
    onStart({
      bots: selectedBots,
      seed: seed === '' ? (Date.now() >>> 0) : Number(seed),
      bot_params: showReserve ? { reserve: Number(form.get('reserve')) } : {},
      negotiator: showNegotiator ? {
        model: String(form.get('trade-model')), instruction: String(form.get('trade-style')).trim(),
      } : undefined,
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
            <p>{code === 'strategy_agent' && !catalog.live_enabled
              ? 'Нет ключа OpenRouter. Стратег сыграет по стартовым ценам без адаптации.'
              : descriptions[code] ?? 'Выбранная стратегия будет управлять этим соперником.'}</p>
          </article>
        )}
      </div>
      {showNegotiator && <DealSettings catalog={catalog} />}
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
