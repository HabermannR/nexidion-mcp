# Synthetic integration fixture only. Refuse an ordinary Nexidion database.
import os
if (os.environ.get('DB_NAME') != 'nexidion_release_test'
        or os.environ.get('DB_HOST') != 'nexidion-release-postgres'):
    raise SystemExit('Refusing to seed outside the isolated release-test database.')

import json
import uuid
from sqlalchemy import insert
from backend.app import create_app
from backend.models import db, User, UserType, Vault, Node, Version

def identifier(name):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'nexidion-release-fixture/' + name))

app = create_app()
with app.app_context():
    user = User(username='release-check', display_name='Release fixture', is_admin=True, user_type=UserType.HUMAN)
    user.set_password('fixture-password')
    other = User(username='other-check', display_name='Other fixture', user_type=UserType.HUMAN)
    other.set_password('fixture-password')
    db.session.add_all([user, other])
    db.session.flush()
    vault = Vault(name='Nexidion release smoke fixture', owner_id=user.id)
    private = Vault(name='Other user private fixture', owner_id=other.id)
    db.session.add_all([vault, private])
    db.session.flush()
    nodes, versions = [], []
    def add(name, title, content='', parent=None, policy='allow'):
        node_id = identifier(name)
        nodes.append({'id': node_id, 'vault_id': vault.id, 'current_version': 1,
                      'parent_id': parent, 'ai_read_policy': policy})
        versions.append({'node_id': node_id, 'author_id': user.id,
                         'version': 1, 'title': title, 'content': content})
        return node_id
    previous = None
    for i in range(2400):
        previous = add(f'index-{i}', 'Duplicate 日本語' if i % 17 else '日本語 ' * 45,
                       f'Index fixture number {i}.',
                       parent=previous if i % 100 in range(1, 21) else None)
    add('instructions', 'CLAUDE.md', 'Read original source evidence and cite it. Selecting this vault does not require loading its index.')
    add('long-note', 'Seal maintenance', '# Maintenance\nReplace the impeller seal every 400 operating hours.\n' +
        'Appendix 日本語 👩🏽‍💻 exact source.\n' * 10000)
    hidden = add('hidden-root', 'Hidden fixture', 'Sensitive fixture', policy='deny')
    add('hidden-child', 'Hidden descendant', 'Sensitive child fixture', parent=hidden)
    quarantine = add('quarantined-root', 'Quarantined fixture', 'Quarantined source', policy='explicit_only')
    add('quarantined-child', 'Quarantined descendant', parent=quarantine)
    db.session.execute(insert(Node), nodes)
    db.session.execute(insert(Version), versions)
    db.session.commit()
    print(json.dumps({'vault_id': vault.id, 'visible_nodes': 2402,
                      'total_nodes': len(nodes), 'long_node_id': identifier('long-note')}))
