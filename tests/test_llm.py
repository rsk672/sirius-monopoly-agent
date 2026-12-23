"""Transport regression tests through the official OpenAI SDK; no network."""
import json
import os
import unittest
from unittest.mock import patch
import httpx
from bots.llm.openrouter import open_client, chat
from bots.llm.diagnostics import ModelError, safe_text


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.http = self.enterContext(patch.object(httpx.HTTPTransport, 'handle_request'))
        self.settings = {'OPENROUTER_URL':'https://example.test/api/v1', 'OPENROUTER_API_KEY':'test-key',
                         'OPENROUTER_TIMEOUT':'8', 'OPENROUTER_MODEL':'openrouter/free',
                         'OPENROUTER_PROVIDER':'','OPENROUTER_REASONING':'false','OPENROUTER_MAX_TOKENS':''}
        self.messages=[{'role':'system','content':'Верни JSON.'},{'role':'user','content':'{}'}]
        self.report={'requests':0,'step':'тест'}

    def reply(self, **message):
        self.http.return_value = httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':message}]})

    def ask(self, tools=(), messages=None):
        with open_client(self.settings) as client:
            return chat(client, messages or self.messages, self.settings, list(tools), self.report)

    def test_sdk_path_and_json_object(self):
        self.reply(content='{"id":0}')
        self.assertEqual(self.ask()['content'],'{"id":0}')
        req=self.http.call_args.args[0]
        self.assertEqual(str(req.url),'https://example.test/api/v1/chat/completions')
        self.assertEqual(json.loads(req.content)['response_format'],{'type':'json_object'})
        self.assertEqual(req.headers['Authorization'],'Bearer test-key')
        self.assertEqual(self.report['requests'],1)

    def test_legacy_endpoint_not_duplicated(self):
        self.settings['OPENROUTER_URL']+='/chat/completions'
        self.reply(content='{"id":0}')
        self.ask()
        self.assertEqual(str(self.http.call_args.args[0].url),'https://example.test/api/v1/chat/completions')

    def test_insecure_url_never_sends_key(self):
        for url in ('http://example.test/api/v1','https://user:secret@example.test/api/v1','https://example.test:99999/api/v1'):
            self.settings['OPENROUTER_URL']=url
            with self.assertRaises(ModelError): self.ask()
        self.http.assert_not_called()

    def test_redirect_is_not_followed(self):
        self.http.return_value=httpx.Response(307,headers={'Location':'https://other.test/'})
        with self.assertRaises(ModelError): self.ask()
        self.http.assert_called_once()

    def test_groq_compatibility_and_refusal_field_removed(self):
        self.settings.update(OPENROUTER_MODEL='openai/gpt-oss-20b',OPENROUTER_PROVIDER='groq')
        self.reply(role='assistant',content='{"id":0}',refusal=None)
        msg=self.ask()
        payload=json.loads(self.http.call_args.args[0].content)
        self.assertNotIn('response_format',payload)
        self.assertNotIn('refusal',msg)
        self.assertEqual(payload['reasoning']['effort'],'low')
        self.assertEqual(payload['provider']['only'],['groq'])

    def test_provider_error_detail_is_separate_and_redacted_for_log(self):
        self.http.return_value=httpx.Response(400,json={'error':{'message':'Upstream error', 'code':400,
            'metadata':{'raw':json.dumps({'error':{'message':"attempted to call tool 'json' which was not in request.tools",'failed_generation':'PRIVATE_OUTPUT'}})}}})
        with self.assertRaises(ModelError) as err: self.ask()
        self.assertIn('HTTP 400',str(err.exception))
        self.assertIn('инструмент',str(err.exception))
        self.assertNotIn('PRIVATE_OUTPUT',err.exception.detail)
        self.assertNotIn('test-key',safe_text('Bearer test-key','test-key'))
        self.assertEqual(self.report['requests'],1)

    def test_timeout_and_no_implicit_retry(self):
        self.http.side_effect=httpx.ReadTimeout('timeout')
        with self.assertRaises(ModelError) as err: self.ask()
        self.assertIn('8 с',str(err.exception));self.http.assert_called_once()

    def test_missing_sdk_is_safe_error(self):
        with patch.dict('sys.modules',{'openai':None}):
            with self.assertRaises(ModelError): self.ask()
        self.http.assert_not_called()

    def test_reasoning_usage(self):
        self.http.return_value=httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':'{"id":0}'}}],
            'usage':{'total_tokens':40,'completion_tokens_details':{'reasoning_tokens':10}}})
        self.ask(); self.assertEqual((self.report['tokens'],self.report['reasoning_tokens']),(40,10))

if __name__ == '__main__': unittest.main()
