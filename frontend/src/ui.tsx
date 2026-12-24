import { useEffect, useRef } from 'react';
import type { Modal } from './types';

const formatter = new Intl.NumberFormat('ru-RU');
export const money = (n: number) => formatter.format(n) + '\u00a0$';

export function usesManualReserve(code: string) {
  return !['llm', 'smart', 'math', 'random', 'strategy_agent', 'strategy_sonnet', 'strategy_auto', 'scout', 'arena'].includes(code);
}

export function Token({ id }: {id:number}) {
  return <span className={'token tone-' + id} aria-hidden="true">{id + 1}</span>;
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
        <button type="button" className="light" onClick={onClose} aria-label={kind === 'rules' ? 'Закрыть правила' : 'Закрыть настройки'}>
          <span>Закрыть</span> <b aria-hidden="true">×</b>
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
