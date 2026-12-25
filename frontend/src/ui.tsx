import { useEffect, useRef, useState } from 'react';
import { strategies } from './strategies';
import type { AgentOptions, MemoryMode, Modal } from './types';

const formatter = new Intl.NumberFormat('ru-RU');
export const money = (n: number) => formatter.format(n) + '\u00a0$';

export function usesManualReserve(code: string) {
  return !['llm', 'smart', 'math', 'random', 'arena'].includes(code);
}

export const memoryNames = {
  planner: 'Долгосрочная цель и история сделок',
  adaptive: 'Только история сделок',
  off: 'Без памяти',
} satisfies Record<MemoryMode, string>;

export function readAgentOptions(form: FormData, index: number): AgentOptions {
  const mode = form.get('memory' + index) as MemoryMode;
  const style = String(form.get('style' + index) ?? '').trim();
  // Отсутствие style оставляет LLM_STYLE сервера, пустая строка отключает его.
  const inherit = form.get('preset' + index) === 'server' && !style;
  return { memory_mode: mode, style: inherit ? undefined : style };
}

export function AgentSettings({ index }: { index: number }) {
  const [preset, setPreset] = useState('server');
  const [draft, setDraft] = useState('');
  const selected = strategies.find(s => s.id === preset);
  const text = selected ? selected.text ?? '' : draft;
  return <div className="agent-settings">
    <label>Память ИИ
      <select name={'memory' + index} defaultValue="planner">
        {Object.entries(memoryNames).map(([id, label]) =>
          <option key={id} value={id}>{label}</option>
        )}
      </select>
    </label>
    <label>Стратегия агента
      <select name={'preset' + index} value={preset} onChange={event => setPreset(event.target.value)}>
        {strategies.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
        <option value="custom">Свой текст</option>
      </select>
    </label>
    <label>Инструкция · {text.length}/400
      <textarea name={'style' + index} rows={text ? 5 : 2} maxLength={400} value={text}
        onChange={event => {
          setDraft(event.target.value);
          setPreset('custom');
        }}
        placeholder={preset === 'server' ? 'Используется LLM_STYLE сервера, если задан' :
          'Например, собирай станции и вкладывай ренту в дома'} />
    </label>
  </div>;
}

export function Token({ id }: {id:number}) {
  return <span className={'token tone-' + id} aria-hidden="true">{id + 1}</span>;
}

export function Icon({ name, label, className }: {name:string; label?:string; className?:string}) {
  return <span
    className={'material-symbols-rounded' + (className ? ' ' + className : '')}
    aria-hidden={label ? undefined : true}
    role={label ? 'img' : undefined}
    aria-label={label}
  >{name}</span>;
}

function outside(event: React.MouseEvent<HTMLDialogElement>) {
  const box = event.currentTarget.getBoundingClientRect();
  return event.target === event.currentTarget && (
    event.clientX < box.left || event.clientX >= box.right ||
    event.clientY < box.top || event.clientY >= box.bottom
  );
}

export function Dialog({ onClose, children, kind }: {
  onClose: () => void;
  children: React.ReactNode;
  kind: Modal['kind'];
}) {
  const title = kind === 'rules' ? 'Правила «Монополии»' : kind === 'settings' ? 'Настройки' : null;
  const ref = useRef<HTMLDialogElement>(null);
  const startedOutside = useRef(false);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    element.showModal();
    return () => element.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className={kind === 'rules' ? 'rulebook' : undefined}
      aria-label={title ?? 'Подробности'}
      onPointerDown={event => { startedOutside.current = !!title && outside(event); }}
      onClick={event => {
        if (startedOutside.current && outside(event)) onClose();
        startedOutside.current = false;
      }}
      onCancel={event => {
        event.preventDefault();
        onClose();
      }}
    >
      {title && <header className="dialog-heading">
        <h2>{title}</h2>
        <button type="button" className="light icon-button" onClick={onClose} aria-label={kind === 'rules' ? 'Закрыть правила' : 'Закрыть настройки'}>
          <span className="close-label">Закрыть</span><Icon name="close" />
        </button>
      </header>}
      {children}
      {!title && <form method="dialog" onSubmit={event => {
        event.preventDefault();
        onClose();
      }}>
        <button className="primary">Закрыть</button>
      </form>}
    </dialog>
  );
}
