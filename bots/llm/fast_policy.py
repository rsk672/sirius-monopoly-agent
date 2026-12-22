"""Conservative, testable local policy; LLM is a bounded strategic advisor."""
from bots.analyzing_bot import AnalyzingBot
from engine import BOARD, GROUPS


class PythonPolicy(AnalyzingBot):
    """Keep the proven local strategy; only change calibrated parameters."""
    OFFER_COOLDOWN = 4
    KEY_BUY = False
    MONOPOLY_REPLY_PREMIUM = 1.4

    def __init__(self, reserve=50):
        super().__init__(reserve)
        self.offer_rounds = {}

    def _offer_candidates(self, game, player):
        return [r for r in super()._offer_candidates(game, player)
                if game.round - self.offer_rounds.get((r[2], game.owners[r[2]]), -1000) >= self.OFFER_COOLDOWN]

    def _offer_step(self, game, player, actions, reserve, want):
        action = super()._offer_step(game, player, actions, reserve, want)
        if action:
            self.offer_rounds[(action['lot'], game.owners[action['lot']])] = game.round
        return action

    def _buy_phase(self, game, player, actions):
        if (self.KEY_BUY and 'buy' in actions and
                (self._completes_monopoly(game, player, player.pos) or
                 self._blocks_opponent_monopoly(game, player, player.pos))):
            return {'type': 'buy'}
        return super()._buy_phase(game, player, actions)

    def strategic_options(self, game, local):
        """Only compare legal investments with the local policy as option zero.

        Preserve the local reserve for ordinary trades. Never suggest selling
        a monopoly, repeated irrelevant negotiations, or sacrificing buildings.
        """
        p = game.actor
        if local['type'] == 'build':
            def build(lot):
                tile = BOARD[lot]
                level = game.levels[lot]
                gain = tile.rents[level+1] - game.rent(lot)
                return {'type':'build','lot':lot,'cost':tile.build,'level':level,
                        'rent':game.rent(lot),'next_rent':tile.rents[level+1],
                        'cash_after':p.cash-tile.build,
                        'expected_gain_per_dollar':round(gain*self._lot_traffic(tile)/max(1,tile.build),4)}
            first = build(local['lot'])
            others = [build(i) for i in game.developable(p) if BOARD[i].group != BOARD[local['lot']].group
                      and p.cash - BOARD[i].build >= self._build_reserve(game,p)]
            others = [o for o in others if o['expected_gain_per_dollar'] >= .75*first['expected_gain_per_dollar']]
            return [first]+sorted(others,key=lambda x:-x['expected_gain_per_dollar'])[:2] if others else []
        if local['type'] == 'offer':
            def offer(lot, default):
                tile = BOARD[lot]; group = GROUPS.get(tile.group, ())
                cap = min(game.trade_limit(p, lot)-self._reserve(game,p), int(tile.price*1.4))
                if cap < default or not group or game.mortgaged[lot]: return None
                return {'type':'offer','lot':lot,'value':tile.price,'default_price':default,
                        'price_range':[default,cap], 'set_owners':[game.owners[j] for j in group],
                        'completes_district':self._completes_monopoly(game,p,lot),
                        'blocks_district':self._blocks_opponent_monopoly(game,p,lot),
                        'cash_after':p.cash-default,'house_cost':tile.build}
            first=offer(local['lot'],local['price'])
            if first is None: return []
            others=[]
            for priority,_,lot,completes in self._offer_candidates(game,p):
                if lot==local['lot'] or priority<90: continue
                opt=offer(lot,BOARD[lot].price)
                if opt: others.append(opt)
            # Even one offer may merit a price choice, but no routine resubmission.
            if not others and first['price_range'][1] <= first['default_price']: return []
            return [first]+others[:2]
        return []
