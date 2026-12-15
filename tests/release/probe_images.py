# Run inside an isolated release MCP container, never the public connector.
import os
if os.environ.get('NEXIDION_BASE_URL') not in {
    'http://nexidion-release-app-amd64:5001',
    'http://nexidion-release-app-arm64:5001',
}:
    raise SystemExit('Refusing to probe outside the isolated release-test network.')

import asyncio
import json
import os
import platform
import sys
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientMetadata

URL = 'http://localhost:5002/mcp'
SOURCE = '# Maintenance\nReplace the impeller seal every 400 operating hours.\n' + 'Appendix 日本語 👩🏽‍💻 exact source.\n' * 10000
def identifier(name):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'nexidion-release-fixture/' + name))

class Storage(TokenStorage):
    tokens = None
    client_info = None
    async def get_tokens(self): return self.tokens
    async def set_tokens(self, value): self.tokens = value
    async def get_client_info(self): return self.client_info
    async def set_client_info(self, value): self.client_info = value

async def main():
    async with httpx.AsyncClient() as client:
        for attempt in range(120):
            try:
                ready = await client.get('http://localhost:5002/healthz')
                if ready.status_code == 200: break
            except httpx.HTTPError: pass
            await asyncio.sleep(.5)
        else: raise RuntimeError('MCP did not become ready')
        unauthorized = await client.post(URL, json={'jsonrpc':'2.0','id':1,'method':'tools/list','params':{}},
            headers={'Accept':'application/json, text/event-stream'})
        assert unauthorized.status_code == 401
        assert (await client.get('http://localhost:5002/.well-known/oauth-authorization-server')).status_code == 200
    if '--reuse' in sys.argv:
        async with httpx.AsyncClient(headers={'Authorization':'Bearer '+Path('/tmp/release-oauth-token').read_text()}) as http:
            async with streamable_http_client(URL, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool('whoami', {})
                    assert not result.isError
        print(json.dumps({'restart_retains_oauth': True}), flush=True)
        return
    storage, callback = Storage(), {}
    async def redirect_handler(authorization_url):
        async with httpx.AsyncClient(follow_redirects=False,timeout=30) as client:
            response = await client.get(authorization_url)
            assert response.status_code in (302,303,307,308), response.text
            login_url = response.headers['location']
            txn = parse_qs(urlparse(login_url).query)['txn'][0]
            response = await client.post(login_url, data={'txn':txn,'username':'release-check','password':'fixture-password'})
            assert response.status_code in (302,303,307,308), response.text
            query = parse_qs(urlparse(response.headers['location']).query)
            callback.update(code=query['code'][0], state=query.get('state',[None])[0])
    async def callback_handler(): return callback['code'], callback['state']
    auth = OAuthClientProvider(URL, OAuthClientMetadata(client_name='Nexidion release smoke',
        redirect_uris=['http://127.0.0.1:8765/callback'], grant_types=['authorization_code','refresh_token'],
        response_types=['code'],scope='nexidion'), storage,
        redirect_handler=redirect_handler,callback_handler=callback_handler)
    maximum, raw_maximum, calls = 0, 0, 0
    async def measure_response(response):
        nonlocal raw_maximum
        if response.request.url.path == '/mcp':
            request = json.loads(response.request.content)
            if request.get('method') == 'tools/call':
                raw_maximum = max(raw_maximum, len(await response.aread()))
    async with httpx.AsyncClient(auth=auth,timeout=60,event_hooks={'response':[measure_response]}) as http:
        async with streamable_http_client(URL,http_client=http) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                names={t.name for t in (await session.list_tools()).tools}
                assert 'read_node_passage' in names and 'delete_node' not in names
                async def call(name, args):
                    nonlocal maximum,calls
                    result=await session.call_tool(name,args)
                    assert not result.isError, result
                    text=''.join(b.text for b in result.content if hasattr(b,'text'))
                    maximum=max(maximum,len(text.encode()));calls+=1
                    assert len(text.encode())<=5120
                    return json.loads(text)
                assert (await call('whoami',{}))['username']=='release-check'
                assert len(await call('list_vaults',{}))==1
                instructions=await call('find_node_by_title',{'vault_id':1,'title':'CLAUDE.md'})
                assert instructions[0]['next_offset'] is None
                visited,queue=set(),[None]
                while queue:
                    parent=queue.pop(0);cursor=None
                    while True:
                        args={'vault_id':1,'limit':50}
                        if parent:args['parent_id']=parent
                        if cursor:args['cursor']=cursor
                        page=await call('list_nodes',args)
                        for item in page['items']:
                            assert item['id'] not in visited
                            assert set(item)<= {'id','parent_id','title','has_children','title_truncated'}
                            visited.add(item['id'])
                            if item['has_children']:queue.append(item['id'])
                        cursor=page['next_cursor']
                        if '--quick' in sys.argv:
                            queue.clear()
                            break
                        if not cursor:break
                expected={identifier(f'index-{i}') for i in range(2400)}|{identifier('instructions'),identifier('long-note')}
                if '--quick' in sys.argv:
                    assert visited and visited <= expected and cursor
                else:
                    assert visited==expected,(len(visited),len(expected))
                result=await call('search',{'vault_id':1,'query':'impeller'})
                hit=result['results'][0];match=hit['matches'][0]
                assert hit['id']==identifier('long-note') and 'ai_summary' not in hit and 'content' not in hit
                passage=await call('read_node_passage',{'vault_id':1,'node_id':hit['id'],'offset':match['start_char'],
                    'length':len(match['text']),'version':hit['version']})
                assert passage['content']==match['text']==SOURCE[match['start_char']:match['end_char']]
                first=await call('read_node_passage',{'vault_id':1,'node_id':hit['id'],'length':20000})
                second=await call('read_node_passage',{'vault_id':1,'node_id':hit['id'],'offset':first['next_offset'],
                    'length':20000,'version':first['version']})
                assert first['content']==SOURCE[:first['end_char']]
                assert second['content']==SOURCE[second['start_char']:second['end_char']]
                assert second['next_offset']>first['next_offset']
                for name in ['hidden-root','hidden-child','quarantined-root','quarantined-child']:
                    denied=await session.call_tool('get_node',{'vault_id':1,'node_id':identifier(name)})
                    assert denied.isError
                allowed=await call('get_node',{'vault_id':1,'node_id':identifier('quarantined-child'),'include_quarantined':True})
                assert allowed['id']==identifier('quarantined-child')
                denied=await session.call_tool('get_node',{'vault_id':1,'node_id':identifier('hidden-child'),'include_quarantined':True})
                assert denied.isError
                assert (await session.call_tool('get_vault',{'vault_id':2})).isError
    Path('/tmp/release-oauth-token').write_text(storage.tokens.access_token)
    Path('/tmp/release-oauth-token').chmod(0o600)
    env={**os.environ,'NEXIDION_MCP_ENV':'/dev/null','NEXIDION_USER':'release-check','NEXIDION_PASSWORD':'fixture-password'}
    async with stdio_client(StdioServerParameters(command='python',args=['/app/server.py'],env=env)) as (read,write):
        async with ClientSession(read,write) as session:
            await session.initialize()
            assert 'delete_node' in {t.name for t in (await session.list_tools()).tools}
            result=await session.call_tool('whoami',{})
            assert not result.isError
            assert (await session.call_tool('get_node',{'vault_id':1,'node_id':identifier('hidden-child')})).isError
    print(json.dumps({'architecture':platform.machine(),'complete_traversal':'--quick' not in sys.argv,
        'visible_nodes':len(visited),'http_tool_calls':calls,
        'largest_tool_text_bytes':maximum,'largest_raw_tool_response_bytes':raw_maximum,
        'oauth_pkce_login':True,'stdio_actor_exchange':True,'policy_checks':True,'exact_passages':True}),flush=True)

asyncio.run(main())
