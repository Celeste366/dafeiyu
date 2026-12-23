"""Exercise the subscription worker with a synthetic OAuth issuer and model replies."""
import base64
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from platforms import native
from windows import gateway, supervisor
from windows.credentials import CredentialVault


ROOT = Path(__file__).resolve().parents[2]


class ProcessContainer:
    """Run the same pipe protocol on the developer's machine without impersonating Windows."""

    def __init__(self, _name):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def sid_string(self):
        return ''

    @contextmanager
    def start(self, executable, args, *, stdio, directory, service):
        with subprocess.Popen([str(executable), *args], cwd=directory, stdin=stdio[0],
                              stdout=stdio[1], stderr=stdio[2]) as process:
            try:
                yield process.pid, lambda timeout: process.wait(timeout)
            finally:
                process.terminate()


class MemoryVault:
    def __init__(self):
        self.values = {}

    def get_document(self, name):
        return self.values.get(name)

    def set_document(self, name, value):
        self.values[name] = value


class Gateway(unittest.TestCase):
    def test_login_callback_persists_and_runs_a_subscription_turn(self):
        node = Path(shutil.which('node')).resolve()
        with tempfile.TemporaryDirectory(prefix='subscription-') as temporary, ExitStack() as stack:
            base = Path(temporary).absolute()
            release = base / 'release'
            for filename in ('web/plan.mjs', 'web/profile_gateway.mjs', 'windows/plan-worker.mjs'):
                file = release / filename
                file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / filename, file)
            if sys.platform == 'win32':
                runtime = release / 'node.exe'
                shutil.copyfile(node, runtime)
                records = base / 'records'
                native.private_mkdir(records)
                vault = CredentialVault(records)
                grant = supervisor.grant_read
            else:
                runtime = node
                vault = MemoryVault()
                grant = lambda *_: None
                stack.enter_context(patch.object(gateway, 'AppContainer', ProcessContainer))
                stack.enter_context(patch.object(gateway, 'open_workbench',
                                                 lambda port: socket.create_server(('127.0.0.1', port))))
            log = stack.enter_context(tempfile.TemporaryFile())
            response = {}
            seen = []

            def upstream(payload):
                url = payload['url']
                seen.append(url)
                data = json.dumps(response[url]).encode('utf-8')
                if url.endswith('/responses'):
                    data = b'data: '+data+b'\n\n'
                return dict(status=200, body=base64.b64encode(data).decode('ascii'))

            stack.enter_context(patch.object(gateway, 'upstream', upstream))

            def send(path, *, key=None, post=False, content=None):
                headers = {'Authorization':'Bearer '+key} if key else {}
                if content is not None:
                    headers['Content-Type'] = 'application/json'
                    content = json.dumps(content)
                with closing(HTTPConnection('127.0.0.1', gateway.PORT, timeout=8)) as connection:
                    connection.request('POST' if post else 'GET', path, content, headers)
                    reply = connection.getresponse()
                    return reply.status, reply.getheader('Location'), reply.read()

            @contextmanager
            def start():
                try:
                    with gateway.serve(runtime, release, release, 'fixture-subscription', vault, log, grant_read=grant) as key:
                        yield key
                except OSError as error:
                    log.seek(0)
                    self.fail(f'{error}\n{log.read(4096).decode("utf-8", "replace")}')

            with start() as key:
                self.assertEqual(send('/health')[0], 403)
                self.assertEqual(send('/auth/callback?state=invalid')[0], 400)
                self.assertFalse(seen)
                status, _, body = send('/authorize', key=key, post=True)
                self.assertEqual(status, 200)
                authorization = urlsplit(json.loads(body)['url'])
                self.assertEqual(authorization.netloc, 'auth.openai.com')
                query = parse_qs(authorization.query)
                self.assertEqual(query['redirect_uri'], ['http://127.0.0.1:18766/auth/callback'])
                fixture = subprocess.run([str(node), '-e', """
                  const {generateKeyPairSync,sign}=require('node:crypto');
                  const {privateKey,publicKey}=generateKeyPairSync('rsa',{modulusLength:2048});
                  const encode=x=>Buffer.from(JSON.stringify(x)).toString('base64url');
                  const claims={iss:'https://auth.openai.com',sub:'synthetic-account',
                    aud:'synthetic-client',nonce:process.argv[1],exp:Math.floor(Date.now()/1000)+600};
                  const input=encode({alg:'RS256',kid:'fixture'})+'.'+encode(claims);
                  console.log(JSON.stringify({token:input+'.'+sign('RSA-SHA256',Buffer.from(input),privateKey).toString('base64url'),
                    key:{...publicKey.export({format:'jwk'}),kid:'fixture'}}));
                """, '--', query['nonce'][0]], capture_output=True, check=True, timeout=20)
                token = json.loads(fixture.stdout)
                response.update({
                    'https://auth.openai.com/api/accounts/oauth/token': {
                        'id_token': token['token'], 'access_token': 'synthetic-model-access',
                        'refresh_token': 'synthetic-refresh', 'expires_in': 3600,
                        'scope': 'resource.invoke chatgpt.tokens.use.direct',
                    },
                    'https://auth.openai.com/.well-known/jwks.json': {'keys':[token['key']]},
                    'https://api.openai.com/v1/models': {'models':[{'slug':'gpt-6.1-terra','visibility':'list'}]},
                    'https://api.openai.com/v1/responses': {'type':'response.completed','response':{
                        'status':'completed','output_text':'{"say":["synthetic answer"]}'}},
                })
                callback = '/auth/callback?'+urlencode(dict(state=query['state'][0], code='synthetic-code',
                                                            client_id='synthetic-client'))
                self.assertEqual(send(callback)[:2], (303,'http://127.0.0.1:8000/subscription-return'))
                self.assertEqual(send(callback)[0], 400)  # The successful state cannot be reused.
                self.assertEqual(vault.get_document('subscription.json')['refresh_token'],'synthetic-refresh')
                if sys.platform == 'win32':
                    self.assertNotIn(b'synthetic-refresh',(records / 'subscription.json.dpapi').read_bytes())

            with start() as key:
                self.assertTrue(json.loads(send('/health',key=key)[2])['subscription'])
                body = dict(model='gpt-6.1-terra',stream=False,max_tokens=1536,response_format={'type':'json_object'},
                            messages=[{'role':'system','content':'Synthetic only'},{'role':'user','content':'Fixture'}])
                code, _, content = send('/v1/chat/completions',key=key,post=True,content=body)
                self.assertEqual(code,200,content)
                self.assertIn('synthetic answer', json.loads(content)['choices'][0]['message']['content'])

    def test_rejects_non_provider_https_and_other_auth_paths_before_opening_a_socket(self):
        for url in ('https://127.0.0.1/internal','https://auth.openai.com/admin',
                    'https://api.openai.com:443/v1/models','https://api.openai.com/v1/models?secret=fixture'):
            with self.subTest(url=url), patch.object(gateway,'_connect',side_effect=AssertionError):
                with self.assertRaises((KeyError,ValueError)):
                    gateway.upstream(dict(url=url,method='GET',headers={},body=''))
