"""The menu contains engine-legal choices, not a preselected strategy."""
import unittest
from engine import Game, Player, BOARD, GROUPS
from bots.llm.state import snapshot, menu, resolve


class StateTests(unittest.TestCase):
    def setUp(self):
        self.game=Game([Player(0,'Alpha'),Player(1,'Beta')])

    def choose(self, kind, **fields):
        options=menu(self.game)
        choice=next(o for o in options if o['action']==kind and all(o.get(k)==v for k,v in fields.items()))
        return options,choice

    def test_strategic_purchase_never_removed_by_cash_buffer(self):
        g=self.game;g.phase='buy';g.actor.pos=11;g.actor.cash=BOARD[11].price
        self.assertEqual({o['action'] for o in menu(g)},{'buy','auction'})
        options,opt=self.choose('buy');self.assertTrue(g.apply(resolve({'id':opt['id']},options)))
        self.assertEqual(g.players[0].cash,0)

    def test_all_legal_trade_candidates_and_price_bounds_with_mortgage(self):
        g=self.game;g.owners[1]=1;g.mortgaged[1]=True;g.actor.cash=100
        options,opt=self.choose('offer',lot=1)
        self.assertIn('roll',[o['action'] for o in options])
        self.assertEqual(opt['price'],[1,100-BOARD[1].interest])
        for price in (0,100,10.5,'1',True):
            with self.assertRaises(ValueError):resolve({'id':opt['id'],'price':price},options)
        self.assertTrue(g.apply(resolve({'id':opt['id'],'price':1},options)))

    def test_trade_menu_respects_rejected_prices_this_turn(self):
        g = self.game
        g.owners[1], g.owners[3] = 1, 0
        self.assertTrue(g.apply({'type': 'offer', 'lot': 1, 'price': 50}))
        self.assertTrue(g.apply({'type': 'reject'}))
        self.assertEqual(self.choose('offer', lot=1)[1]['price'], [51, g.actor.cash])
        self.assertTrue(g.apply({'type': 'sell', 'lot': 3, 'buyer': 1, 'price': 60}))
        self.assertTrue(g.apply({'type': 'reject'}))
        self.assertEqual(self.choose('sell', lot=3, buyer=1)[1]['price'], [1, 59])

    def test_counter_and_reject(self):
        g=self.game;g.owners[1]=1;g.actor.cash=100
        self.assertTrue(g.apply({'type':'offer','lot':1,'price':50}))
        opts,opt=self.choose('counter');self.assertEqual(opt['price'],[51,100]);self.assertIn('reject',[o['action'] for o in opts])
        self.assertTrue(g.apply(resolve({'id':opt['id'],'price':60},opts)))
        self.assertNotIn('counter',[o['action'] for o in menu(g)])

    def test_build_options_include_decline(self):
        g=self.game
        for i in GROUPS[0]: g.owners[i]=0
        options=menu(g)
        self.assertEqual({o['lot'] for o in options if o['action']=='build'},set(g.developable(g.actor)))
        self.assertIn('roll',[o['action'] for o in options])

    def test_jail_free_or_paid_exit_and_wait(self):
        g=self.game;g.actor.jail=3;g.actor.tokens.append('chance')
        self.assertTrue({'roll','release','bail'}<={o['action'] for o in menu(g)})

    def test_snapshot_is_public_and_detached(self):
        g=self.game;view=snapshot(g)
        for private in ('seed','rng','strategy','events','name'):
            self.assertNotIn(private,repr(view))
        view['owners'][1]=0;view['players'][0]['cash']=0
        self.assertEqual(g.owners[1],-1);self.assertNotEqual(g.actor.cash,0)

    def test_redeem_experiment_only_when_enabled(self):
        g=self.game;g.owners[1]=0;g.mortgaged[1]=True
        self.assertNotIn('redeem',[o['action'] for o in menu(g)])
        self.assertIn('redeem',[o['action'] for o in menu(g,llm_redeem=True)])

if __name__ == '__main__': unittest.main()
