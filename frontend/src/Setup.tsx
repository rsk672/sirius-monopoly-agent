import { useState } from 'react';
import type { Catalog, Requests } from './types';
import { AgentSettings, Icon, Token, money, readAgentOptions } from './ui';
import Skyline from './Skyline';
import { WinterScene } from './Winter';

const descriptions: Record<string, string> = {
  simple: 'Покупает свободные участки. На торгах не платит больше цены на поле.',
  build: 'Выкупает последнюю улицу района и начинает строить дома.',
  trading: 'Предлагает сделки, чтобы собрать все улицы одного цвета.',
  smart: 'Готов переплатить за последнюю улицу в районе. В ответ на сделку может поднять цену.',
  experienced: 'Скупает участки, мешает соперникам собрать монополию и строит по 3–4 дома.',
  math: 'Считает, как часто соперники попадут на участок и сколько ренты он принесёт.',
  random: 'Решает случайно, покупать ли участок, делать ставку или пасовать.',
  hunter: 'После 20-го раунда перехватывает участки, нужные игроку с наименьшим капиталом.',
  arena: 'Оценивает ходы с помощью модели, обученной на партиях ботов.',
  llm: 'Учитывает вашу инструкцию при выборе хода. На ответ может уйти несколько секунд.',
};

type Props = {
  catalog: Catalog;
  busy: boolean;
  theme: string;
  onStart: (options: Requests['new']) => void;
};

export default function Setup({ catalog, busy, theme, onStart }: Props) {
  const [count, setCount] = useState(1);
  const [bots, setBots] = useState(['simple', 'experienced', 'math']);
  const selected = bots.slice(0, count);
  const unavailable = selected.includes('llm') && !catalog.llm_available;

  function start(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    onStart({
      bots: selected,
      player_names: form.getAll('name').map(name => String(name).trim() || null),
      llm_options: selected.map((code, i) => code === 'llm' ? readAgentOptions(form, i) : null),
    });
  }

  return <form className="setup" onSubmit={start}>
    <section className="hero">
      <div className="hero-art">
        {theme === 'dark' && <Skyline banner />}
        {theme === 'newyear' && <WinterScene banner />}
      </div>
      <div className="hero-text">
        <h1>Москва</h1>
        <p>Покупайте улицы, заключайте сделки<br/>и стройте дома.</p>
        <div className="facts">{money(catalog.initial)} на старте <span>·</span> до {catalog.cap} раундов</div>
      </div>
    </section>
    <div className="lineup">
      <div className="roster-head">
        <h2>Новая партия</h2>
        <div className="opponents" role="group" aria-label="Число соперников">
          {[1, 2, 3].map(n => <button key={n} type="button" aria-pressed={count === n}
            onClick={() => { setCount(n); setBots(bots.map((bot, i) => i >= n && bot === 'llm' ? 'experienced' : bot)); }}>{n} {n === 1 ? 'бот' : 'бота'}</button>)}
        </div>
      </div>
      <div className="seat">
        <label className="seat-name" htmlFor="human-name"><Token id={0} /></label>
        <input id="human-name" aria-label="Ваше имя" name="name" maxLength={24} placeholder="Вы" autoComplete="off" />
        <p>Вы ходите первым.</p>
      </div>
      {selected.map((code, i) => {
        const duplicate = selected.filter(c => c === code).length > 1;
        const suffix = duplicate ? ' ' + selected.slice(0, i + 1).filter(c => c === code).length : '';
        return <div key={i} className="seat">
          <label className="seat-name" htmlFor={'name-' + i}><Token id={i+1} /></label>
          <input id={'name-' + i} aria-label={'Имя соперника ' + (i + 1)} name="name" maxLength={24}
            placeholder={code === 'llm' ? 'Агент' : catalog.bots[code] + suffix} autoComplete="off" />
          <select id={'bot-' + i} aria-label={'Стратегия соперника ' + (i + 1)}
            aria-describedby={'bot-info-' + i} value={code} onChange={event => {
            const value = event.target.value;
            setBots(bots.map((bot, j) => i === j ? value : bot));
          }}>
            {Object.entries(catalog.bots).map(([id,name]) => <option key={id} value={id}
              disabled={id === 'llm' && code !== 'llm' && selected.includes('llm')}>
              {name}{id === 'llm' && !catalog.llm_available ? ' · недоступен' : ''}
            </option>)}
          </select>
          <div className="bot-info">
            <p id={'bot-info-' + i} aria-live="polite">{descriptions[code]}</p>
          </div>
          {code === 'llm' && <><AgentSettings index={i} />
            <p className="bot-info">Промпт и данные партии передаются через OpenRouter. Не указывайте личные данные.</p></>}
        </div>;
      })}
      <div className="launch">
        {unavailable && <p role="status">ИИ-агент сейчас недоступен. Выберите другого бота.</p>}
        <button className="primary icon-button" disabled={busy || unavailable}>
          {busy ? 'Начинаем партию…' : 'Начать партию'}<Icon name="arrow_forward" />
        </button>
      </div>
    </div>
  </form>;
}
