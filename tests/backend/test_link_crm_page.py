from unittest.mock import Mock, patch

from campaign_manager.services import notion

PAGE = '2c9a1b2c-3d4e-5f60-7a8b-9c0d1e2f3a4b'


def _put(client, slug, body, headers=None):
    return client.put(f'/api/campaign/{slug}/crm-page', json=body, headers=headers or {})


def _crm_page_reads(ok=True):
    reply = Mock(status_code=200 if ok else 404)
    reply.json.return_value = {'properties': {}}
    return patch.object(notion.requests, 'get', return_value=reply)


def test_a_hand_made_campaign_gets_linked_to_its_crm_row(db, client, monkeypatch):
    monkeypatch.setenv('NOTION_API_KEY', 'test-only')
    db.save_campaign('manual', {'title': 'Manual'})
    with _crm_page_reads():
        reply = _put(client, 'manual', {'notion_page_id': PAGE.replace('-', '').upper(), 'expected': None})
    assert reply.status_code == 200
    assert reply.get_json() == {'slug': 'manual', 'notion_page_id': PAGE}
    assert db.get_campaign('manual')['notion_page_id'] == PAGE
    assert db.get_campaign_by_notion_page_id(PAGE)['slug'] == 'manual'


def test_a_crm_row_already_on_another_campaign_is_refused(db, client, monkeypatch):
    monkeypatch.setenv('NOTION_API_KEY', 'test-only')
    db.save_campaign('synced', {'title': 'Synced', 'notion_page_id': PAGE})
    db.save_campaign('manual', {'title': 'Manual'})
    with _crm_page_reads():
        reply = _put(client, 'manual', {'notion_page_id': PAGE, 'expected': None})
    assert reply.status_code == 409
    assert reply.get_json()['slug'] == 'synced'
    assert not db.get_campaign('manual')['notion_page_id']


def test_a_stale_link_is_refused_with_the_current_one(db, client, monkeypatch):
    monkeypatch.setenv('NOTION_API_KEY', 'test-only')
    other = '11111111-2222-3333-4444-555555555555'
    db.save_campaign('manual', {'title': 'Manual', 'notion_page_id': other})
    with _crm_page_reads():
        reply = _put(client, 'manual', {'notion_page_id': PAGE, 'expected': None})
    assert reply.status_code == 409
    assert reply.get_json()['notion_page_id'] == other
    assert db.get_campaign('manual')['notion_page_id'] == other


def test_a_crm_page_that_cannot_be_read_links_nothing(db, client, monkeypatch):
    monkeypatch.setenv('NOTION_API_KEY', 'test-only')
    db.save_campaign('manual', {'title': 'Manual'})
    with _crm_page_reads(ok=False):
        reply = _put(client, 'manual', {'notion_page_id': PAGE, 'expected': None})
    assert reply.status_code == 502
    assert not db.get_campaign('manual')['notion_page_id']


def test_bad_bodies_and_unknown_campaigns_are_refused_by_name(db, client, monkeypatch):
    monkeypatch.setenv('NOTION_API_KEY', 'test-only')
    db.save_campaign('manual', {'title': 'Manual'})
    with _crm_page_reads() as fetched:
        assert _put(client, 'manual', {'notion_page_id': PAGE}).status_code == 400
        assert _put(client, 'manual', {'notion_page_id': 'not-a-page', 'expected': None}).status_code == 400
        assert _put(client, 'manual', {'notion_page_id': PAGE, 'expected': 5}).status_code == 400
        assert _put(client, 'missing', {'notion_page_id': PAGE, 'expected': None}).status_code == 404
    fetched.assert_not_called()


def test_linking_needs_the_write_key(db, anon_client, monkeypatch):
    monkeypatch.setenv('NOTION_API_KEY', 'test-only')
    db.save_campaign('manual', {'title': 'Manual'})
    with _crm_page_reads() as fetched:
        reply = _put(anon_client, 'manual', {'notion_page_id': PAGE, 'expected': None},
                     {'X-Hub-Write-Key': 'wrong'})
    assert reply.status_code == 401
    fetched.assert_not_called()
    assert not db.get_campaign('manual')['notion_page_id']
