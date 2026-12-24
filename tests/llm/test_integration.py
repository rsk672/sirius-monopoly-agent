"""Statistics in the real web endpoint, terminal and tournament."""
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import httpx
from bots.bots import BotConfig
from engine import Game, Player, BOARD
from game_stats import llm_stats
from play import handle_api, sessions
from tournament import load_games, run_tournament, save_tournament, standings


def response(message, finish='stop'):
    return httpx.Response(200, json={'choices':[{'message':message,'finish_reason':finish}]})


class LLMStatsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'OPENROUTER_API_KEY':'test-key','OPENROUTER_MAX_REQUESTS':'100'},clear=True))
        self.enterContext(patch('bots.llm.agent.ENV_FILE',Path(self.enterContext(TemporaryDirectory()))/'.env'))
        os.environ["LLM_LOG_DIR"] = self.enterContext(TemporaryDirectory())
        self.http=self.enterContext(patch.object(httpx.HTTPTransport,'handle_request'))
        self.stdout=self.enterContext(redirect_stdout(io.StringIO()))

    def new(self, **params):
        state=handle_api('/api/new', {'bot':'llm','seed':42,**params})
        ident=state['game_id'];self.addCleanup(sessions.pop,ident)
        return state,sessions[ident].game

    def test_default_empty_and_custom_styles_are_distinct(self):
        os.environ["LLM_STYLE"] = "Собирай станции"
        initial, g = self.new(bots=["llm", "llm", "llm"],
                              llm_options=[{}, {"style": ""}, {"style": "Строй дома"}])
        self.assertEqual([p.strategy.style for p in g.players[1:]], ["Собирай станции", "", "Строй дома"])
        self.assertNotIn("Собирай станции", json.dumps(initial, ensure_ascii=False))
        self.http.assert_not_called()

    def test_per_seat_memory_modes_in_mixed_game(self):
        initial, g = self.new(bots=["llm", "experienced", "llm"],
                              llm_options=[{"memory_mode": "strategy", "style": "Строй дома"},
                                           None, {"memory_mode": "history"}],
                              bot_params={"reserve": 100})
        self.assertEqual(g.players[1].strategy.memory.mode, "strategy")
        self.assertEqual(g.players[3].strategy.memory.mode, "history")
        self.assertEqual(g.players[1].strategy.style, "Строй дома")
        self.assertEqual(g.players[3].strategy.style, "")
        self.assertNotIn("Строй дома", json.dumps(initial, ensure_ascii=False))
        self.assertNotIn("memory", initial["players"][1])
        self.http.assert_not_called()
        with self.assertRaises(ValueError):
            self.new(bots=["llm"], llm_options=[])
        with self.assertRaises(ValueError):
            self.new(bots=["llm"], llm_options=[{"memory_mode": "wrong"}])
        with self.assertRaises(ValueError):
            self.new(bots=["llm"], llm_options=[{"max_requests": 500}])

    def test_initial_zero_calls_and_successful_model_decision(self):
        initial,g=self.new(bot_params={'use_tools':False})
        self.assertNotIn('llm',initial['players'][0]);self.http.assert_not_called()
        self.assertEqual(initial['players'][1]['llm']['requests'],0)
        g.active,g.phase=1,'buy';g.actor.pos=11;g.actor.cash=240
        self.http.return_value=response({'content':'{"action":"buy"}'})
        state=handle_api('/api/advance',{'game_id':initial['game_id'],'version':0})
        stats=state['players'][1]['llm']
        self.assertEqual((stats['requests'],stats['errors'],stats['model_decisions']),(1,0,1))
        self.assertEqual(g.owners[11],1)

    def test_failed_request_leaves_web_session_retryable(self):
        initial,g=self.new(bot_params={'use_tools':True})
        g.active,g.phase=1,'buy';g.actor.pos=11;g.actor.cash=240
        self.http.side_effect=[response({'role':'assistant','content':None,'tool_calls':[{'id':'board','type':'function','function':{'name':'evaluate_purchase','arguments':json.dumps({'price':BOARD[11].price})}}]},'tool_calls'),httpx.Response(400,json={'error':{'message':'provider error','code':400}})]
        request = {"game_id": initial["game_id"], "version": 0}
        with self.assertRaisesRegex(ValueError, "400"):
            handle_api("/api/advance", request)
        stats = llm_stats(g, g.actor)
        self.assertEqual((stats["requests"], stats["errors"], stats["tool_calls"], stats["fallback_count"]), (2,1,1,0))
        self.assertEqual(stats["model_decisions"], 0)
        self.assertEqual(g.owners[11], -1)
        self.http.side_effect = [response({"content": '{"action":"buy"}'})]
        state = handle_api("/api/advance", request)
        self.assertEqual(state["version"], 1)
        self.assertEqual(g.owners[11], 1)

    def test_browser_cannot_read_the_other_bidders_limit(self):
        state, game = self.new(bot_params={"use_tools": False})
        game.phase = "auction"
        game.auction = dict(lot=11, leader=0, next=1, bid=10, dropped=[False, False])
        self.http.return_value = response({"content": '{"action":"limit","amount":321}'})
        after = handle_api("/api/advance", {"game_id": state["game_id"], "version": 0})
        self.assertEqual(after["auction"]["bid"], 20)
        self.assertEqual(game.players[1].strategy.last_diagnostic["model_action"]["amount"], 321)
        self.assertFalse({"memory", "note", "feedback", "model_action", "previous_limit",
                          "skipped", "tool_results"} & after["llm"].keys())
        self.assertEqual(after["llm"]["action"], "bid")

    def test_last_bot_action_announced_once_with_bankruptcy_shortfall(self):
        with self.assertLogs('monopoly.llm','INFO') as logs:
            initial,g=self.new();g.active=1;g.actor.cash=25;g.round=19
            req={'game_id':initial['game_id'],'version':0}
            final=handle_api('/api/advance',req);self.assertEqual(final,handle_api('/api/advance',req))
        self.assertEqual(final['phase'],'end');stats=final['players'][1]['llm']
        self.assertEqual((stats['requests'],stats['errors']),(0,0));self.assertIn('налог',stats['result']);self.assertIn('175 $',stats['result'])
        self.assertEqual(self.stdout.getvalue().count('Партия завершена'),1)
        self.assertEqual(sum('Итог партии' in line for line in logs.output),1);self.http.assert_not_called()

    def test_final_human_action_zero_network_usage(self):
        os.environ['OPENROUTER_MAX_REQUESTS']='0';initial,g=self.new();g.players[0].cash=0
        with self.assertLogs('monopoly.llm','INFO') as logs:
            state=handle_api('/api/action',{'game_id':initial['game_id'],'version':0,'action':{'type':'roll'}})
        self.assertEqual(state['end_type'],'survival');self.assertIn('Победа',state['players'][1]['llm']['result'])
        self.assertIn('запросов 0',logs.output[-1]);self.http.assert_not_called()

    def test_early_bankruptcy_survives_history_truncation(self):
        os.environ['OPENROUTER_MAX_REQUESTS']='0';_,g=self.new(bots=['llm','llm']);p=g.players[1]
        g.round,p.cash=7,40;g._transfer(p,90,g.players[0],'аренда · Арбат');g._advance()
        self.assertNotEqual(g.phase,'end');g.events.clear();g.round=200;g._finish('capital')
        self.assertIn('раунде 7',llm_stats(g,p)['result']);self.assertIn('50 $',llm_stats(g,p)['result'])

    def test_capital_includes_assets_and_draws_are_not_losses(self):
        bot=BotConfig('ИИ','llm',{}).create(1,42);g=Game([Player(0,'A'),bot]);g.owners[1]=1;bot.cash=1440
        g._finish('capital');self.assertIn('Ничья',llm_stats(g,bot)['result'])
        g=Game([Player(0,'A'),bot]);g.owners[1]=1;bot.cash=1400;g._finish('capital');self.assertIn('1460 $ против 1500 $',llm_stats(g,bot)['result'])

    def test_tournament_random_seats_and_all_counters(self):
        config = {
            "round_count": 2, "seed_start": 42,
            "bots": [{"name": name, "class": "llm", "config": {"max_requests": 100}} for name in ("A", "B")],
        }

        def decide(state, options, *args):
            for action in ("roll", "buy", "auction", "pass", "reject"):
                if action in options:
                    return {"type": action}
            raise AssertionError(options)

        with patch("engine.ROUND_LIMIT", 3), patch("bots.llm.agent.decide", side_effect=decide):
            games = list(run_tournament(config))
        self.assertEqual([g.seed for g in games], [42, 43])
        self.assertEqual([[b.name for b in g.bots] for g in games], [['B', 'A'], ['B', 'A']])
        self.http.assert_not_called()
        with TemporaryDirectory() as folder:
            save_tournament(folder, games)
            self.assertEqual(load_games(folder), games)
        counters=('model_decisions','local_decisions','tool_calls','fallback_count','budget_exhaustions')
        for row in standings(games):
            self.assertEqual(row['llm_requests'],0);self.assertGreater(row['llm_model_decisions'],0)
            self.assertEqual([g['game_id'] for g in row['llm_games']],[0,1]);self.assertGreater(row['llm_local_decisions'],0)
            for k in counters:self.assertEqual(row['llm_'+k],sum(g[k] for g in row['llm_games']))

if __name__ == '__main__': unittest.main()
