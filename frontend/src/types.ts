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
  live_enabled: boolean;
  trade_models: Record<string, string>;
  instruction_limit: number;
  AREAS: Record<number, [string, string]>;
  board: Tile[];
  board_size: number;
  cap: number;
  initial: number;
  trade_limit: number;
  bots: Record<string, string>;
};

export type LLMStats = {
  requests: number;
  errors: number;
  model_decisions: number;
  local_decisions: number;
  tool_calls: number;
  fallback_count: number;
  budget_exhaustions: number;
  result: string | null;
};

type PlanReview = {
  round: number;
  trigger: string;
  adopted: boolean;
  reason: string;
  changes: string[];
  skipped?: { invalid: number; excess: number };
};
export type Planner = {
  model: string;
  instruction?: string;
  pending: boolean;
  calls:number; spent:number; max_reviews:number; paused:string; history:PlanReview[];
};

export type Player = {
  planner?: Planner;
  id: number;
  name: string;
  kind: 'human' | 'bot';
  cash: number;
  pos: number;
  jail: number;
  tokens: string[];
  last_roll?: number[];
  llm?: LLMStats;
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

// Клиенту достаточно номера партии и версии для следующего хода.
type SessionRef = { game_id: string; version: number };

export type Game = SessionRef & {
  players: Player[];
  seed: number;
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
  events: { seq: number; round: number; text: string; kind: string; id: number }[];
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
  new: { seed: number; bot_params: { reserve?: number }; negotiator?: { model:string; instruction:string } } & (
    { bot: string; opponents: number } | { bots: string[] }
  );
  action: SessionRef & { action: Action };
  advance: SessionRef;
};

export type BotConfig = {
  model?: string;
  reserve?: number;
  use_tools?: boolean;
  reconsider_auctions?: boolean;
  llm_debt?: boolean;
  llm_redeem?: boolean;
  max_requests?: number;
  max_calls_per_decision?: number;
};

export type TournamentRequest = {
  bots: { name: string; class: string; config: BotConfig }[];
  round_count: number;
  seed_start: number;
};

export type Standing = {
  name: string;
  games: number;
  wins: number;
  draws: number;
  bankruptcies: number;
  win_rate: number;
  avg_place: number;
  buy_rate: number | null;
  auction_success_rate: number | null;
  trade_success_rate: number | null;
  builds_per_turn: number | null;
  net_rent_per_turn: number | null;
  avg_price_ratio: number | null;
  llm_requests?: number;
  llm_errors?: number;
  llm_model_decisions?: number;
  llm_local_decisions?: number;
  llm_tool_calls?: number;
  llm_fallback_count?: number;
  llm_budget_exhaustions?: number;
  llm_games?: (LLMStats & { game_id: number; seed: number; rounds: number; place: number })[];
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
