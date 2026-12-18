import { useEffect, useRef } from 'react';
import type { ReactNode } from 'react';
import type { Tile } from './types';

const formatter = new Intl.NumberFormat('ru-RU');
export const money = (n: number) => formatter.format(n) + '\u00a0₽';

export function Token({ id }: { id: number }) {
  return <span className={'token tone-' + id} aria-hidden="true">{id + 1}</span>;
}

export function Landmark({ tile, index }: { tile: Tile; index: number }) {
  const slot = 2 * tile.group + 0; //Number(index > tile.mate);
  return (
    <span
      className="landmark"
      aria-hidden="true"
      style={{
        backgroundPosition: `${((slot % 4) * 100) / 3}% ${(Math.floor(slot / 4) * 100) / 3}%`,
      }}
    />
  );
}

export function Dialog({ onClose, children }: { onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    element.showModal();
    return () => element.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label="Подробности"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      {children}
      <form
        method="dialog"
        onSubmit={(event) => {
          event.preventDefault();
          onClose();
        }}
      >
        <button className="primary">Закрыть</button>
      </form>
    </dialog>
  );
}

export function Rules() {
  return (
    <>
      <h2>Правила «Монополии»</h2>
      <p>Каждый начинает с 650 ₽. Бросайте два кубика. За проход старта вы получаете 90 ₽.</p>
      <ol>
        <li>Свободный участок можно купить или выставить на аукцион. Минимальный шаг — 10 ₽.</li>
        <li>
          Два участка одного района удваивают аренду. За ход можно построить один дом. На каждом
          участке допускается до двух домов, район застраивается равномерно.
        </li>
        <li>
          Перед броском можно предложить деньги за незастроенный участок. Продавец принимает
          предложение, отказывается или называет одну встречную цену.
        </li>
        <li>Если денег на обязательный платёж не хватает, участки возвращаются городу.</li>
      </ol>
      <p>
        Побеждает последний оставшийся игрок или обладатель наибольшего капитала после 32 раундов.
      </p>
    </>
  );
}
