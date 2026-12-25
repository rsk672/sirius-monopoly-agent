import { useState } from 'react';
import type { Catalog, Requests } from './types';
import { AgentSettings, Icon, Token, money, readAgentOptions, usesManualReserve } from './ui';

const descriptions: Record<string,string> = {
  simple: 'Покупает свободные объекты и участвует в торгах с учётом резерва.',
  build: 'Строит дома в собранных районах и предлагает выкупить недостающие участки.',
  trading: 'Предлагает сделки, чтобы собрать район, и отвечает на предложения соперников.',
  smart: 'Сам рассчитывает резерв, строит дома и делает встречные предложения.',
  experienced: 'Собирает районы, блокирует соперников и оценивает доходность строительства.',
  math: 'Считает вероятности попадания, ожидаемую ренту и ценность покупок, торгов и стройки.',
  random: 'Выбирает случайное действие без учёта резерва.',
  llm: 'Через OpenRouter планирует покупки, торги, сделки, стройку и залоги. Нужен ключ API. При ошибке можно повторить ход.',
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
    const playerNames = [
      String(form.get('player-name') ?? '').trim() || null,
      ...selectedBots.map((_, i) => String(form.get('name-' + i) ?? '').trim() || null),
    ];
    onStart({
      bots: selectedBots,
      llm_options: selectedBots.map((code, i) => code === 'llm' ? readAgentOptions(form, i) : null),
      seed: seed === '' ? (Date.now() >>> 0) : Number(seed),
      bot_params: showReserve ? { reserve: Number(form.get('reserve')) } : {},
      ...(playerNames.some(Boolean) ? { player_names: playerNames } : {}),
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
          <label>Ваше имя
            <input name="player-name" maxLength={24} placeholder="Вы" autoComplete="off" />
          </label>
          <p>Бросьте кубики. Нажмите на участок, чтобы посмотреть его цену и аренду.</p>
          <label>Соперники
            <select name="opponents" value={count} onChange={event=>setCount(Number(event.target.value))}><option value="1">1 бот</option><option value="2">2 бота</option><option value="3">3 бота</option></select>
          </label>
        </article>
        {selectedBots.map((code,i) => {
          const baseName = catalog.bots[code] ?? 'Бот';
          const sameType = selectedBots.filter(c => c === code).length;
          const defaultName = sameType > 1
            ? baseName + ' ' + selectedBots.slice(0, i + 1).filter(c => c === code).length
            : baseName;
          return (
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
            <label>Имя соперника
              <input name={'name-' + i} maxLength={24} placeholder={defaultName} autoComplete="off" />
            </label>
            <p>{descriptions[code] ?? 'Выбранная стратегия будет управлять этим соперником.'}</p>
            {code === 'llm' && <AgentSettings index={i} />}
          </article>
          );
        })}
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
        <button className="primary icon-button" disabled={busy}>
          <span>{busy ? 'Начинаем партию…' : 'Начать партию'}</span><Icon name="arrow_forward" />
        </button>
      </div>
    </form>
  );
}
