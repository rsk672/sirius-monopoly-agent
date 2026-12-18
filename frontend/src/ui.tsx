import { useEffect, useRef } from 'react';

const formatter = new Intl.NumberFormat('ru-RU');
export const money = (n: number) => formatter.format(n) + '\u00a0$';

export function Token({ id }: {id:number}) {
  return <span className={'token tone-' + id} aria-hidden="true">{id + 1}</span>;
}

export function Dialog({ onClose, children }: {onClose:()=>void; children:React.ReactNode}) {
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

export function Rules({cap}: {cap:number}) {
  return (
    <>
      <h2>Правила «Монополии»</h2>
      <p>Каждый начинает с 1 500 $. Бросайте два кубика. За проход старта вы получаете 200 $.</p>
      <ol>
        <li>Свободную улицу, вокзал или коммунальную службу можно купить или выставить на аукцион.</li>
        <li>
          Соберите все улицы одного цвета, чтобы получать двойную ренту без домов. Стройте до четырёх
          домов на каждой улице равномерно по району. Отель возвращает четыре дома банку. В банке 32 дома и 12 отелей.
        </li>
        <li>На аукционе любая целая ставка выше текущей допустима в пределах баланса. Пас выводит из торгов.</li>
        <li>До броска можно предложить одну сделку за ход. Участки застроенного района не продаются.</li>
        <li>Дубль даёт ещё один бросок. Три подряд отправляют в тюрьму. Выйдите за 50 $, бесплатно по карточке или дублем за три попытки. После третьей неудачи заплатите 50 $ и двигайтесь по броску.</li>
        <li>На клетках «Шанс» и «Общественная казна» игрок получает случайную карту.</li>
        <li>Если денег на обязательный платёж не хватает, игрок банкротится.</li>
      </ol>
      <p>
        Побеждает последний оставшийся игрок или обладатель наибольшего капитала после {cap} раундов.
      </p>
    </>
  );
}
