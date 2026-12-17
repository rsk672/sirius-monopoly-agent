import { Landmark, Token, money } from './ui.jsx';

const symbols = { start: '↤', chance: '✳', park: '♧', tax: '%', station: '▣', fest: '✦' };

/** @returns [y, x] */
function coordinates(i, size) {
  if (i <= size * 2) return [size * 2 + 1, size * 2 + 1 - i];
  if (i <= size * 4) return [size * 4 + 1 - i, 1];
  if (i <= size * 6) return [1, i - (size * 4 - 1)];
  return [i - (size * 6 - 1), size * 2 + 1];
}

export function TileDetails({ catalog, game, index }) {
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

export default function Board({ catalog, game, onTile }) {
  return (
    <div className="board" style={{
      '--grid-size': catalog.board.length / 4 + 1,
      '--landmark-display': 'block',
      '--tile-name-font-size': `${(7 * 9) / (catalog.board.length / 4 + 1)}px`,
      '--tile-small-font-size': `${(7 * 9) / (catalog.board.length / 4 + 1)}px`,
    }}>
      {catalog.board.map((tile, i) => {
        const [row, col] = coordinates(i, catalog.board.length / 8);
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
              {lot ? money(owner < 0 ? tile.price : game.view.rent[i]) : symbols[tile.kind]}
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
