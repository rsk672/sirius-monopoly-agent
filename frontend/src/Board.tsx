import { Landmark, Token, money } from './ui';
import type { Catalog, Game } from './types';

declare module 'react' {
  interface CSSProperties {
    '--stripe'?: string;
    '--grid-size'?: string,
    '--landmark-display'?: string,
    '--tile-name-font-size'?: string,
    '--tile-small-font-size'?: string,
  }
}

type BoardProps = {
  catalog: Catalog;
  game: Game;
  onTile: (index: number) => void;
};

const symbols = {
  start: '↤',
  chance: '✳',
  community_chest: '✳',
  income_tax: '%',
  luxury_tax: '%',
  jail: '▣',
  parking: '♧'
};

function coordinates(i: number, size: number): number[] {
  if (i <= size - 1) return [size, size - i];
  if (i <= size * 2 - 2) return [size * 2 - 1 - i, 1];
  if (i <= size * 3 - 3) return [1, i - (size * 2 - 3)];
  return [i - (size * 3 - 4), size];
}

export function TileDetails({ catalog, game, index }: { catalog: Catalog; game: Game; index: number }) {
  const t = catalog.board[index],
    owner = game.owners[index];
  const info = {
    start: 'Стартовый доход 90 ₽.',
    chance: 'Случайная выплата или сбор от −55 до +65 ₽.',
    community_chest: 'Случайная выплата или сбор от −55 до +65 ₽.',
    park: 'Здесь можно остановиться бесплатно.',
    income_tax: 'Налог 65 ₽.',
    luxury_tax: 'Налог 65 ₽.',
    jail: 'Тюрьма.',
    parking: 'Здесь можно остановиться бесплатно.',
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
      <div className="deed-art" style={{ '--stripe': t.color ?? '#e4c975' }}>
        <Landmark tile={t} index={index} />
      </div>
      <h2>{t.name}</h2>
      {/*<p>
        Район «{t.neighborhood}» · пара с участком «{catalog.board[t.mate].name}».
      </p>*/}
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
    <div className="board" style={{
      '--grid-size': catalog.board_size.toString(),
      '--landmark-display': 'block',
      '--tile-name-font-size': `${(7 * 9) / (catalog.board_size)}px`,
      '--tile-small-font-size': `${(7 * 9) / (catalog.board_size)}px`,
    }}>
      {catalog.board.map((tile, i) => {
        const [row, col] = coordinates(i, catalog.board_size);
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
              '--stripe': lot ? tile.color ?? '#e4c975' : '#e4c975',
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
