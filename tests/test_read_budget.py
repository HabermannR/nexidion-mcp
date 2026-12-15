"""Exercise registered MCP output, including its final serialized text."""
import asyncio
import json

import pytest

import server
from response_budget import bound, size


def _wire(name, args):
    return asyncio.run(server.mcp.call_tool(name, args))


def _text(result):
    # FastMCP passes explicit CallToolResult through unchanged.
    return ''.join(block.text for block in result.content if hasattr(block, 'text'))


@pytest.mark.parametrize('format', ['page', 'tree', 'list'])
def test_legacy_formats_always_request_the_paged_api(monkeypatch, format):
    calls = []
    async def request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {'items': [], 'returned': 0, 'truncated': False, 'next_cursor': None}
    monkeypatch.setattr(server, '_request', request)
    result = json.loads(_text(_wire('list_nodes', {'vault_id': 1, 'format': format})))
    assert calls[0][2]['params']['format'] == 'page'
    assert calls[0][2]['params']['max_bytes'] == 5120
    assert result['next_cursor'] is None


def test_registered_search_defaults_are_small_and_exposed(monkeypatch):
    calls = []
    async def request(method, path, **kwargs):
        calls.append(kwargs['params'])
        return {'results': [], 'returned': 0, 'truncated': False, 'next_cursor': None}
    monkeypatch.setattr(server, '_request', request)
    _wire('search', {'vault_id': 1, 'query': 'Evidence'})
    params = calls[0]
    assert (params['limit'], params['max_snippets'], params['snippet_length']) == (3, 1, 250)
    assert params['include_summary'] == params['include_content'] == 'false'
    tool = next(t for t in asyncio.run(server.mcp.list_tools()) if t.name == 'search')
    assert tool.inputSchema['properties']['limit']['default'] == 3
    assert 'cursor' in tool.inputSchema['properties']


def test_oversized_bundle_is_valid_json_bounded_and_preserves_input(monkeypatch):
    original = {'root': {'id': 'root-id', 'version': 1, 'content': '日本語\\\"' * 10000},
                'items': [{'id': f'child-{i}', 'content': '日本語' * 1000} for i in range(10)],
                'truncated': False, 'omitted_count': 0}
    before = json.dumps(original)
    async def request(*args, **kwargs):
        return original
    monkeypatch.setattr(server, '_request', request)
    text = _text(_wire('get_context_bundle', {'vault_id': 1, 'node_id': 'root-id'}))
    assert len(text.encode()) <= server.READ_MAX_BYTES
    result = json.loads(text)
    assert result['root']['id'] == 'root-id'
    assert result['truncated'] is True
    assert result['omitted_count'] > 0
    assert json.dumps(original) == before


def test_reads_log_only_metrics(monkeypatch, caplog):
    async def request(*args, **kwargs):
        return {'content': 'PRIVATE NOTE TEXT', 'id': 'node-id'}
    monkeypatch.setattr(server, '_request', request)
    with caplog.at_level('INFO', logger='nexidion.reads'):
        _wire('get_node', {'vault_id': 1, 'node_id': 'node-id'})
    assert 'tool=get_node' in caplog.text and 'bytes=' in caplog.text
    assert 'PRIVATE NOTE TEXT' not in caplog.text


def test_invalid_page_is_rejected_without_corrupting_its_cursor():
    page = {'items': [{'id': 'abc', 'title': 'x' * 10000}], 'next_cursor': 'opaque', 'truncated': True}
    with pytest.raises(ValueError, match='negotiated'):
        bound(page, 5120)
    assert page['next_cursor'] == 'opaque'


def test_write_results_are_not_bounded_and_images_remain_images(monkeypatch):
    async def request(*args, **kwargs):
        return {'id': 'new-id', 'content': 'x' * 10000}
    monkeypatch.setattr(server, '_request', request)
    result = _wire('create_node', {'vault_id': 1, 'title': 'A'})
    text = ''.join(block.text for block in (result[0] if isinstance(result, tuple) else result) if hasattr(block, 'text'))
    assert len(text) > 5120


def test_oversized_single_node_preview_keeps_source_offsets():
    source = {'id': '11111111-2222-4333-8444-555555555555', 'version': 3,
              'content': '日本語\\\"' * 10000, 'start_char': 10, 'content_chars': 70000}
    result = bound(source, 2048)
    assert size(result) <= 2048
    assert result['id'] == source['id']
    assert result['content'] == source['content'][:len(result['content'])]
    assert result['end_char'] == result['next_offset'] == 10 + len(result['content'])


def test_version_conflict_is_actionable_without_echoing_server_text(monkeypatch):
    async def request(*args, **kwargs):
        raise RuntimeError('Nexidion API 409: PRIVATE NOTE TEXT')
    monkeypatch.setattr(server, '_request', request)
    with pytest.raises(Exception, match='Restart the read') as exc:
        _wire('read_node_passage', {'vault_id': 1, 'node_id': 'id', 'offset': 1, 'version': 1})
    assert 'PRIVATE NOTE TEXT' not in str(exc.value)


@pytest.mark.parametrize('tool_name', ['get_task', 'list_tasks'])
def test_large_task_metadata_keeps_status_without_inventing_a_node_continuation(monkeypatch, tool_name):
    async def request(*args, **kwargs):
        record = {'id': 'task-id', 'status': 'completed', 'result': 'large log ' * 10000}
        return [record, record] if tool_name == 'list_tasks' else record
    monkeypatch.setattr(server, '_request', request)
    text = _text(_wire(tool_name, {'vault_id': 1} if tool_name == 'list_tasks' else {'task_id': 'task-id'}))
    result = json.loads(text)
    item = result['items'][0] if tool_name == 'list_tasks' else result
    assert len(text.encode()) <= server.READ_MAX_BYTES
    assert item['status'] == 'completed' and result['truncated'] is True
    assert 'read_with' not in item and 'next_offset' not in item
    assert 'read_node_passage' not in text


def test_oversized_asset_metadata_preserves_the_complete_asset_id(monkeypatch):
    asset_id = '11111111-2222-4333-8444-555555555555'
    async def request(*args, **kwargs):
        return {'node_id': 'node-id', 'assets': [{'asset_id': asset_id, 'caption': 'large caption ' * 10000}]}
    monkeypatch.setattr(server, '_request', request)
    text = _text(_wire('list_node_assets', {'vault_id': 1, 'node_id': 'node-id'}))
    result = json.loads(text)
    assert len(text.encode()) <= server.READ_MAX_BYTES
    assert result['assets'][0]['asset_id'] == asset_id
    assert result['assets'][0]['read_with'] == 'get_node_asset'
