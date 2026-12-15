"""Final serialized text budget for reads, independent of client/model size."""
import copy
import json


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def size(value):
    return len(dumps(value).encode('utf-8'))


def _prefix(text, limit):
    return text.encode('utf-8')[:max(0, limit)].decode('utf-8', errors='ignore')


def _preview(record, text_budget=500, tool_name=None):
    if not isinstance(record, dict):
        return {'preview': _prefix(str(record), text_budget), 'truncated': True}
    result = {k: record[k] for k in ('id', 'node_id', 'asset_id', 'vault_id', 'parent_id', 'version',
                                    'current_version', 'relation', 'distance', 'relation_from',
                                    'status') if k in record}
    if 'title' in record:
        result['title'] = _prefix(record['title'] or '', 320)
        if result['title'] != record['title']:
            result['title_truncated'] = True
    result['truncated'] = True
    if isinstance(record.get('content'), str):
        start = record.get('start_char', 0)
        text = _prefix(record['content'], text_budget)
        result.update(content=text, start_char=start, end_char=start + len(text),
                      content_chars=record.get('content_chars', len(record['content'])))
    is_node = tool_name not in ('get_task', 'list_tasks', 'list_vaults', 'get_vault', 'whoami') and any(
        key in record for key in ('node_id', 'version', 'current_version', 'content_chars'))
    if 'asset_id' in record:
        result['read_with'] = 'get_node_asset'
    elif is_node:
        result['read_with'] = 'read_node_passage'
        if 'content' in result:
            result['next_offset'] = result['end_char'] if result['end_char'] < result['content_chars'] else None
    else:
        result['hint'] = 'Partial metadata. This tool has no continuation for omitted fields.'
    return result


def bound(value, budget, tool_name=None):
    """Keep whole records/Unicode; never slice serialized JSON or invent a cursor.

    Source-paginated responses must already fit, since only their producer can
    compute the correct continuation. Legacy metadata/bundle reads use previews.
    """
    if size(value) <= budget:
        return value
    if isinstance(value, dict) and 'next_cursor' in value:
        raise ValueError('Paged API exceeded the negotiated response budget; narrow the request.')
    result = copy.deepcopy(value)
    if isinstance(result, list):
        result = {'items': result, 'returned': len(result), 'truncated': True,
                  'hint': 'Partial metadata. Omitted entries do not have a continuation in this legacy tool.'}
    if not isinstance(result, dict):
        result = {'preview': _prefix(str(result), budget // 2), 'truncated': True}
    result['truncated'] = True
    for key in ('items', 'results', 'assets', 'versions', 'tasks'):
        rows = result.get(key)
        if not isinstance(rows, list):
            continue
        omitted = 0
        while rows and size(result) > budget:
            if len(rows) == 1:
                rows[0] = _preview(rows[0], min(500, budget // 4), tool_name)
                if size(result) <= budget:
                    break
            rows.pop()
            omitted += 1
            result['omitted_count'] = result.get('omitted_count', 0) + 1
        result['returned'] = len(rows)
        if omitted:
            if tool_name in ('list_tasks', 'list_vaults'):
                result['hint'] = 'Partial metadata. This tool has no continuation for omitted fields.'
            else:
                result['hint'] = 'Partial result. Read selected IDs with read_node_passage; use a narrower bundle for other neighbours.'
    if size(result) > budget and isinstance(result.get('root'), dict):
        result['root'] = _preview(result['root'], budget // 4, tool_name)
    if size(result) > budget:
        result = _preview(result, budget // 2, tool_name)
    if size(result) > budget:
        raise ValueError('Read metadata exceeds the configured response budget; narrow the request.')
    return result
