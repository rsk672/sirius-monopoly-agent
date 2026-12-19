// Ответ GET /api/catalog. Одинаков для всех партий.
export type Tile = {
  name: string;
  kind: 'lot' | 'start' | 'chest' | 'tax' | 'chance' | 'jail' | 'parking' | 'station' | 'utility' | 'go_to_jail';
  short: string | null;
  group: number;
  price: number;
  mortgage: number;
  interest: number;
  base: number;
  build: number;
  rents: number[];
};

export type Catalog = {
  AREAS: Record<number, [string, string]>;
  board: Tile[];
  board_size: number;
  cap: number;
  initial: number;
  trade_limit: number;
  bots: Record<string, string>;
};

export type Player = {
  id: number;
  name: string;
  kind: 'human' | 'bot';
  style: string;
  bot_params: { reserve?: number };
  cash: number;
  pos: number;
  jail: number;
  tokens: string[];
  last_roll?: number[];
  out: boolean;
};

// Команды, которые принимает Game.apply() в engine.py.
export type BankAction = 'mortgage' | 'redeem' | 'sell_building' | 'sell_group';
export type Action =
  | { type: 'bail' | 'release' | 'roll' | 'buy' | 'auction' | 'pass' | 'accept' | 'reject' | 'keep_mortgage' }
  | { type: 'bid'; amount?: number }
  | { type: 'build' | BankAction; lot: number }
  | { type: 'sell'; lot: number; buyer: number; price: number }
  | { type: 'offer'; lot: number; price: number }
  | { type: 'counter'; price: number };

// Снимок партии из play.py. Браузер передаёт его обратно целиком.
export type Game = {
  players: Player[];
  seed: number;
  rng: { dice: number; event: number; bot: number };
  owners: number[];
  mortgaged: boolean[];
  debts: {payer:number; recipient:number|null; amount:number; reason:string; move_after:boolean}[];
  levels: number[];
  active: number;
  round: number;
  phase: 'roll' | 'buy' | 'auction' | 'reply' | 'end' | 'transfer' | 'debt';
  built: boolean;
  trade_count: number;
  doubles: number;
  last_card: {kind:string; title:string} | null;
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
    bank: Record<BankAction,Record<number,number>>;
    build: number[];
    sell: number[];
    stock: { houses: number; hotels: number };
    sale: number[];
    rent: number[];
    worth: number[];
  };
};

// Тело каждого POST-запроса. Все три возвращают новый снимок Game.
export type Requests = {
  new: { bots: string[]; seed: number; bot_params: { reserve: number } };
  action: { state: Game; action: Action };
  advance: { state: Game };
};

export type TradeAction = 'sell' | 'build' | 'offer' | 'counter';

export type Modal =
  | { kind: 'rules' | 'settings' }
  | { kind: 'assets'; owner?: number }
  | { kind: 'error'; text: string }
  | { kind: 'tile'; index: number }
  | { kind: 'trade'; lot?: number; action: TradeAction };

export type TableProps = {
  catalog: Catalog;
  game: Game;
  busy: boolean;
  onAction: (action: Action) => void;
  onModal: (modal: Modal) => void;
};
