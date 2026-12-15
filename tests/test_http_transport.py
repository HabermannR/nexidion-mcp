"""Exercise the actual HTTP middleware, protocol encoding, and resource check."""
import os
import subprocess
import sys


def test_authenticated_http_transport_and_final_read_budget(tmp_path):
    # A subprocess keeps HTTP-mode initialization isolated from stdio unit tests.
    script = r'''
import asyncio, json, httpx, server
from mcp.types import LATEST_PROTOCOL_VERSION

async def fixture_request(*args, **kwargs):
    return {'root': {'id': '11111111-2222-4333-8444-555555555555',
                     'version': 1, 'content': 'Exact synthetic source. 日本語 ' * 10000},
            'items': [], 'omitted_count': 0, 'truncated': False}

async def main():
    server._request = fixture_request
    app = server.mcp.streamable_http_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url='https://mcp.example') as client:
            headers = {'Accept': 'application/json, text/event-stream'}
            request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}}
            assert (await client.post('/mcp', json=request, headers=headers)).status_code == 401
            tokens = server._provider._issue('fixture-client', '42', ['nexidion'])
            headers['Authorization'] = 'Bearer ' + tokens.access_token
            request = {'jsonrpc': '2.0', 'id': 2, 'method': 'initialize', 'params': {
                'protocolVersion': LATEST_PROTOCOL_VERSION, 'capabilities': {},
                'clientInfo': {'name': 'release-test', 'version': '1'}}}
            response = await client.post('/mcp', json=request, headers=headers)
            assert response.status_code == 200, response.text
            headers['MCP-Protocol-Version'] = response.json()['result']['protocolVersion']
            response = await client.post('/mcp', json={'jsonrpc': '2.0', 'id': 3,
                'method': 'tools/list', 'params': {}}, headers=headers)
            names = {t['name'] for t in response.json()['result']['tools']}
            assert 'read_node_passage' in names and 'delete_node' not in names
            response = await client.post('/mcp', json={'jsonrpc': '2.0', 'id': 4,
                'method': 'tools/call', 'params': {'name': 'get_context_bundle',
                'arguments': {'vault_id': 1, 'node_id': 'fixture'}}}, headers=headers)
            result = response.json()['result']
            assert not result.get('isError'), result
            assert not result.get('structuredContent')
            text = ''.join(p['text'] for p in result['content'] if p['type'] == 'text')
            assert len(text.encode('utf-8')) <= server.READ_MAX_BYTES
            assert json.loads(text)['truncated'] is True
            original = server._provider.load_access_token
            async def foreign_resource(token):
                access = await original(token)
                return access.model_copy(update={'resource': 'https://other.example/mcp'})
            server._provider.load_access_token = foreign_resource
            assert (await client.post('/mcp', json=request, headers=headers)).status_code == 401

asyncio.run(main())
'''
    env = {**os.environ, 'NEXIDION_MCP_ENV': '/dev/null',
           'NEXIDION_PUBLIC_URL': 'https://mcp.example',
           'NEXIDION_BASE_URL': 'http://127.0.0.1:1',
           'JWT_SECRET_KEY': 'synthetic-release-test-key-32-bytes',
           'MCP_STATE_DB': str(tmp_path / 'oauth.db')}
    result = subprocess.run([sys.executable, '-c', script, '--http'], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
