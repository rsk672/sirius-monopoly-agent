import { Landmark, Token, money } from './ui';
import type { Catalog, Game } from './types';

declare module 'react' {
  interface CSSProperties {
    '--stripe'?: string;
  }
}

type BoardProps = {
  catalog: Catalog;
  game: Game;
  onTile: (index: number) => void;
};

const symbols = { start: '↤', chance: '✳', park: '♧', tax: '%', station: '▣', fest: '✦' };

function coordinates(i: number) {
  if (i <= 6) return [7, 7 - i];
  if (i <= 12) return [13 - i, 1];
  if (i <= 18) return [1, i - 11];
  return [i - 17, 7];
}

export function TileDetails({ catalog, game, index }: { catalog: Catalog; game: Game; index: number }) {
  const t = catalog.board[index],
    owner = game.owners[index];
  const info = {
    start: 'Стартовый доход 90 ₽.',
    chance: 'Случайная выплата или сбор от −55 до +65 ₽.',
    park: 'Здесь можно остановиться бесплатно.',
    tax: 'Налог 65 ₽.',
    station: 'Доход 25 ₽.',
    fest: 'Доход 35 ₽.',
  };
  if (t.kind !== 'lot')
    return (
      <>
        <h2>{t.name}</h2>
        <p>{info[t.kind]}</p>
      </>
    );
  return (
    <>
      <div className="deed-art" style={{ '--stripe': catalog.AREAS[t.group][1] }}>
        <Landmark tile={t} index={index} />
      </div>
      <h2>{t.name}</h2>
      <p>
        Район «{catalog.AREAS[t.group][0]}» · пара с участком «{catalog.board[t.mate].name}».
      </p>
      <dl>
        <dt>Покупка / один дом</dt>
        <dd>
          {money(t.price)} / {money(t.build)}
        </dd>
        <dt>Аренда / за полный район</dt>
        <dd>
          {money(t.base)} / {money(2 * t.base)}
        </dd>
        <dt>Аренда с 1 / 2 домами</dt>
        <dd>
          {money(4 * t.base)} / {money(7 * t.base)}
        </dd>
      </dl>
      <p>
        {owner < 0
          ? 'Участок свободен.'
          : `Владелец — ${game.players[owner].name}. Домов: ${game.levels[index]}.`}
      </p>
    </>
  );
}

export default function Board({ catalog, game, onTile }: BoardProps) {
  return (
    <div className="board">
      {catalog.board.map((tile, i) => {
        const [row, col] = coordinates(i);
        const lot = tile.kind === 'lot';
        const owner = game.owners[i];
        const landed = game.last_move?.to === i;
        return (
          <button
            key={i}
            className={'tile ' + (lot ? 'lot' : 'special') + (landed ? ' landed' : '')}
            title={tile.name}
            onClick={() => onTile(i)}
            style={{
              gridArea: `${row}/${col}`,
              '--stripe': lot ? catalog.AREAS[tile.group][1] : '#e4c975',
            }}
          >
            {lot && <Landmark tile={tile} index={i} />}
            <b>{tile.name}</b>
            <small>
              {tile.kind === 'lot' ? money(owner < 0 ? tile.price : game.view.rent[i]) : symbols[tile.kind]}
              {' ▪'.repeat(game.levels[i])}
            </small>
            {owner >= 0 && <i className={`owner tone-${owner}`} title={game.players[owner].name} />}
            <span className="pawns">
              {game.players
                .filter(p => !p.out && p.pos === i)
                .map(p => <Token key={p.id} id={p.id} />)}
            </span>
          </button>
        );
      })}
      <div className="city">
        <b>Монополия</b>
        {game.dice && <span className="dice">{game.dice.map(n => '⚀⚁⚂⚃⚄⚅'[n - 1]).join(' ')}</span>}
      </div>
    </div>
  );
}
