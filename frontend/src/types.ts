// Ответ GET /api/catalog. Одинаков для всех партий.
export type Tile = {
  name: string;
  kind: 'lot'
      | 'start'
      | 'community_chest'
      | 'income_tax'
      | 'chance'
      | 'jail'
      | 'parking'
      | 'luxury_tax';
  group: number;
  price: number;
  base: number;
  build: number;
  neighborhood: string | null;
  color: string | null;
  house_modifiers: number[];
};

export type Catalog = {
  board: Tile[];
  board_size: number;
  cap: number;
  initial: number;
  bots: Record<string, string>;
};

type Player = {
  id: number;
  name: string;
  kind: 'human' | 'bot';
  style: string;
  bot_params: { reserve?: number };
  cash: number;
  pos: number;
  out: boolean;
};

// Команды, которые принимает Game.apply() в engine.py.
export type Action =
  | { type: 'roll' | 'buy' | 'auction' | 'pass' | 'accept' | 'reject' }
  | { type: 'bid'; amount?: number }
  | { type: 'build'; lot: number }
  | { type: 'offer'; lot: number; price: number }
  | { type: 'counter'; price: number };

// Снимок партии из play.py. Браузер передаёт его обратно целиком.
export type Game = {
  players: Player[];
  seed: number;
  rng: { dice: number; event: number; bot: number };
  owners: number[];
  levels: number[];
  active: number;
  round: number;
  phase: 'roll' | 'buy' | 'auction' | 'reply' | 'end';
  built: boolean;
  traded: boolean;
  dice: [number, number] | null;
  last_move: { from: number; to: number; id: number } | null;
  auction: { lot: number; bid: number; leader: number; next: number; dropped: boolean[] } | null;
  trade: { from: number; to: number; lot: number; price: number; countered?: boolean } | null;
  winner_ids: number[];
  end_type: 'capital' | 'survival' | null;
  record: boolean;
  events: { round: number; text: string; kind: string; id: number }[];
  view: {
    actor: number;
    actions: Action['type'][];
    build: number[];
    sale: number[];
    rent: number[];
    worth: number[];
  };
};

// Тело каждого POST-запроса. Все три возвращают новый снимок Game.
export type Requests = {
  new: { bot: string; seed: number; bot_params: { reserve: number } };
  action: { state: Game; action: Action };
  advance: { state: Game };
};

export type TradeAction = 'build' | 'offer' | 'counter';

export type Modal =
  | { kind: 'rules' }
  | { kind: 'error'; text: string }
  | { kind: 'tile'; index: number }
  | { kind: 'trade'; action: TradeAction };

export type TableProps = {
  catalog: Catalog;
  game: Game;
  busy: boolean;
  paused: boolean;
  onPause: () => void;
  onStep: () => void;
  onAction: (action: Action) => void;
  onModal: (modal: Modal) => void;
};
