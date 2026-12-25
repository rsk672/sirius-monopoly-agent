import { createContext, useContext, useEffect, useRef, useState } from 'react';
import { FatherFrost } from './Winter';
import { strategies } from './strategies';
import type { AgentOptions, MemoryMode, Modal, Player } from './types';

const formatter = new Intl.NumberFormat('ru-RU');
export const money = (n: number) => formatter.format(n) + '\u00a0$';

export const memoryNames = {
  planner: 'Долгосрочная цель и история сделок',
  adaptive: 'Только история сделок',
  off: 'Без памяти',
} satisfies Record<MemoryMode, string>;

export function readAgentOptions(form: FormData, index: number): AgentOptions {
  const mode = form.get('memory' + index) as MemoryMode;
  const style = String(form.get('style' + index) ?? '').trim();
  // Отсутствие style оставляет LLM_STYLE сервера, пустая строка отключает его.
  const preset = String(form.get('preset' + index) ?? 'server');
  const inherit = preset === 'server' && !style;
  return { memory_mode: mode, style: inherit ? undefined : style, preset };
}

function strategyLabel(player: Player) {
  if (player.replacement) return 'Теперь играет ' + player.replacement;
  if (!player.preset || player.preset === 'server') return player.bot_name;
  const preset = player.preset === 'custom' ? 'Свой текст'
    : strategies.find(s => s.id === player.preset)?.label;
  return [player.bot_name, preset].filter(Boolean).join(' · ');
}

export function StrategyLabel({ player }: { player: Player }) {
  const label = strategyLabel(player);
  return label ? <small className="strategy-label">{label}</small> : null;
}

export function playerLabel(player: Player) {
  const strategy = strategyLabel(player);
  return strategy ? player.name + ' · ' + strategy : player.name;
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
    <label>Промпт агента · {text.length}/400
      <textarea name={'style' + index} rows={text ? 5 : 2} maxLength={400} value={text}
        onChange={event => {
          setDraft(event.target.value);
          setPreset('custom');
        }}
        placeholder="Например, собирай вокзалы и вкладывай ренту в дома" />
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

const CloseDialog = createContext<() => void>(() => {});

export function DialogTitle({children, stripe, kind}: {
  children: React.ReactNode;
  stripe?: string;
  kind?: Modal['kind'];
}) {
  const close = useContext(CloseDialog);
  const label = kind === 'rules' ? 'Закрыть правила' : kind === 'settings' ? 'Закрыть настройки' : 'Закрыть';
  return <header className="dialog-heading" style={stripe ? {borderTop:'10px solid '+stripe} : undefined}>
    {kind === 'rules' && <FatherFrost />}
    <h2 id="dialog-title">{children}</h2>
    <button type="button" className="light icon-button" onClick={close} aria-label={label}>
      <span className="close-label">Закрыть</span><Icon name="close" />
    </button>
  </header>;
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
      aria-labelledby="dialog-title"
      onPointerDown={event => { startedOutside.current = outside(event); }}
      onClick={event => {
        if (startedOutside.current && outside(event)) onClose();
        startedOutside.current = false;
      }}
      onCancel={event => {
        event.preventDefault();
        onClose();
      }}
    >
      <CloseDialog.Provider value={onClose}>
        {title && <DialogTitle kind={kind}>{title}</DialogTitle>}
        {children}
      </CloseDialog.Provider>
    </dialog>
  );
}
