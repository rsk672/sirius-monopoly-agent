import unittest
from unittest.mock import patch
from engine import Game, Player, BOARD


class TradeHistoryTests(unittest.TestCase):
    def test_records_only_successful_public_actions_without_event_recording(self):
        game = Game([Player(0, 'A'), Player(1, 'B')], record=False)
        game.owners[1] = 1
        self.assertFalse(game.apply({'type': 'offer', 'lot': 1, 'price': 0}))
        self.assertEqual(game.trade_history, [])
        self.assertTrue(game.apply({'type': 'offer', 'lot': 1, 'price': 50}))
        self.assertFalse(game.apply({'type': 'counter', 'price': 49}))
        self.assertTrue(game.apply({'type': 'counter', 'price': 60}))
        self.assertTrue(game.apply({'type': 'reject'}))
        self.assertEqual(game.trade_history, [
            {'round': 1, 'type': kind, 'buyer': 0, 'seller': 1, 'lot': 1, 'price': price}
            for kind, price in [('offer', 50), ('counter', 60), ('reject', 60)]])
        self.assertEqual(game.events, [])

    def test_mortgaged_sale_accept_survives_transfer(self):
        game = Game([Player(0, 'A'), Player(1, 'B')], record=False)
        game.owners[1] = 0
        game.mortgaged[1] = True
        self.assertTrue(game.apply({'type': 'sell', 'buyer': 1, 'lot': 1, 'price': 50}))
        self.assertTrue(game.apply({'type': 'accept'}))
        self.assertEqual(game.phase, 'transfer')
        self.assertEqual(game.trade_history[-1], {'round': 1, 'type': 'accept', 'buyer': 1,
                                                  'seller': 0, 'lot': 1, 'price': 50})

    @patch('engine.TRADE_LIMIT', 100)
    def test_bounded_history(self):
        game = Game([Player(0, 'A'), Player(1, 'B')], record=False)
        game.owners[1] = 1
        for i in range(60):
            self.assertTrue(game.apply({'type': 'offer', 'lot': 1, 'price': i+1}))
            self.assertTrue(game.apply({'type': 'reject'}))
        self.assertEqual(len(game.trade_history),100)
        self.assertEqual(game.trade_history[0]['price'],11)
        self.assertEqual(game.trade_history[-1]['price'],60)

if __name__ == '__main__':
    unittest.main()
