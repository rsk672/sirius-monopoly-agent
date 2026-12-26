import { useEffect, useRef, useState } from 'react';
import type { Game } from './types';
import { Icon } from './ui';

type Notice = {
  card: NonNullable<Game['last_card']>;
  player: Game['players'][number];
};

export default function CardNotice({game}: {game:Game}) {
  const previous = useRef(game);
  const [notice, setNotice] = useState<Notice | null>(null);

  useEffect(() => {
    const before = previous.current;
    previous.current = game;
    if (game.version <= before.version) return;

    // Бросок сбрасывает last_card. При погашении долга движение может завершиться позже.
    const card = game.last_card;
    if (!card && game.last_action === 'roll' && before.view.actor === 0) setNotice(null);
    if (!card || (game.last_action !== 'roll' && before.last_card)) return;
    const player = game.players[game.last_move?.id ?? before.view.actor];
    // При быстрых ходах соперников оставляем игроку время прочесть свою карточку.
    setNotice(current => current?.player.kind === 'human' && player.kind === 'bot'
      ? current : {card, player});
  }, [game]);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 5500);
    return () => window.clearTimeout(timer);
  }, [notice]);

  if (!notice) return null;
  const {card, player} = notice;
  return <section className="card-notice" key={player.id + card.title}>
    <div role="status" aria-atomic="true">
      <small><Icon name={card.kind === 'Шанс' ? 'help' : 'inventory_2'} />
        {card.kind} · {player.kind === 'human' ? 'Вы' : player.name}
      </small>
      <strong>{card.title.replace(/(\d)\$/g, '$1 $')}</strong>
    </div>
    <button type="button" aria-label="Скрыть событие" onClick={()=>setNotice(null)}>
      <Icon name="close" />
    </button>
  </section>;
}
