import asyncio
from unittest.mock import AsyncMock

import pytest
from test_music import SONG, setup  # noqa: F401
from music.api import ApiError
from music.together import TogetherFlow


@pytest.mark.asyncio
async def test_real_search_queue_is_bounded_deduplicated_and_starts_with_selected(setup):
    _, store, api, svc = setup
    api.search.return_value = [{**SONG, 'id': str(n)} for n in range(101, 115)]
    result = await TogetherFlow(svc.cfg, store, svc).propose('101', '要不要一起听这首？', 'offer')
    assert result['status'] == 'awaiting_confirmation'
    assert store.data['together_offer']['queue'] == [str(n) for n in range(101, 111)]
    svc.notice.assert_awaited_once_with('要不要一起听《Test》？')
    api.call.assert_not_awaited()  # Consent has not been given; no room or platform invite.


@pytest.mark.asyncio
async def test_generic_invitation_stays_generic_and_no_daily_recommendation_api(setup):
    _, store, api, svc = setup
    await TogetherFlow(svc.cfg, store, svc).propose('101', '想一起听会儿歌，要来吗？', 'offer')
    svc.notice.assert_awaited_once_with('想一起听会儿歌，要来吗？')
    api.call.assert_not_awaited()


@pytest.mark.asyncio
async def test_search_disabled_does_not_bypass_switch_for_queue(setup):
    cfg, store, api, svc = setup
    cfg['browse_enabled'] = False
    assert await svc.prepare_room_queue(SONG) == ['101']
    api.search.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_invite_publishes_the_consented_multi_track_queue(setup):
    cfg, store, api, svc = setup
    store.data['together_offer'] = {'id': 'consent', 'status': 'accepted', 'song': SONG,
        'recipient': '55', 'owner_umo': cfg['owner_umo'], 'queue': ['101', '202', '303']}
    async def call(path, **kw):
        if path == 'listentogether/status': return {'data': {'inRoom': False}}
        if path == 'listentogether/room/create':
            return {'data': {'roomInfo': {'roomId': '123'}}}
        return {'code': 200}
    api.call.side_effect = call
    await svc.invite('101', '', 'invite', consent_id='consent')
    await svc.play_task
    change = next(c.kwargs for c in api.call.await_args_list if c.args[0] == 'listentogether/sync/list/command')
    assert change['displayList'] == change['randomList'] == '101,202,303'
    assert store.data['room']['queue'] == ['101', '202', '303']


@pytest.fixture
def queued_room(setup):
    cfg, store, api, svc = setup
    store.data['room'] = {'id': '123', 'owned': True, 'joined_at': 1, 'seq': 1,
                          'queue': ['101', '202', '303']}
    command = {'targetSongId': '101', 'playStatus': 'PLAY', 'progress': 0, 'clientSeq': 1}
    async def call(path, **kw):
        if path == 'listentogether/status':
            return {'data': {'inRoom': True, 'roomInfo': {'roomId': '123', 'roomUsers': [{'userId': '55'}]}}}
        if path == 'listentogether/sync/playlist/get': return {'data': {'playCommand': dict(command)}}
        if path == 'listentogether/play/command':
            command.update(targetSongId=kw['targetSongId'], playStatus=kw['playStatus'], progress=kw['progress'], clientSeq=kw['clientSeq'])
        return {'code': 200}
    api.call.side_effect = call
    api.detail.side_effect = lambda sid: {**SONG, 'id': sid}
    svc.room_progress('123', command)
    store.data['queue_advance'] = {'room_id': '123', 'song_id': '101',
                                  'command': svc.room_clock['command'], 'token': 'completed-1'}
    return cfg, store, api, svc, command


@pytest.mark.asyncio
async def test_automatic_next_preserves_queue_and_uses_model_expression(queued_room):
    cfg, store, api, svc, command = queued_room
    svc.report = AsyncMock(return_value={'mode':'silent','delivery':'silent'})
    await svc.advance_room_queue()
    await svc.play_task
    assert command['targetSongId'] == '202'
    change = next(c.kwargs for c in api.call.await_args_list if c.args[0] == 'listentogether/sync/list/command')
    assert change['displayList'] == '101,202,303'
    svc.report.assert_awaited_once()
    assert svc.report.await_args.args[0] == 'queue_song_advanced'
    assert svc.report.await_args.args[1]['change_origin'] == 'natural_next'
    assert store.data['room']['queue'] == ['101', '202', '303']


@pytest.mark.asyncio
async def test_queue_does_not_override_remote_pause_or_song_change(queued_room):
    cfg, store, api, svc, command = queued_room
    command['playStatus'] = 'PAUSE'
    await svc.advance_room_queue()
    assert not any(c.args[0] == 'listentogether/play/command' for c in api.call.await_args_list)
    command.update(playStatus='PLAY', targetSongId='303')
    await svc.advance_room_queue()
    assert 'queue_advance' not in store.data
    assert not any(c.args[0] == 'listentogether/play/command' for c in api.call.await_args_list)


@pytest.mark.asyncio
async def test_queue_unknown_write_is_not_repeated(queued_room):
    cfg, store, api, svc, command = queued_room
    prior = api.call.side_effect
    async def fail(path, **kw):
        if path == 'listentogether/play/command': raise ApiError('network')
        return await prior(path, **kw)
    api.call.side_effect = fail
    with pytest.raises(ApiError): await svc.advance_room_queue()
    await svc.advance_room_queue()
    assert sum(c.args[0] == 'listentogether/play/command' for c in api.call.await_args_list) == 1


@pytest.mark.asyncio
async def test_segment_cap_is_not_full_completion_or_permission_to_advance(setup):
    cfg, store, api, svc = setup
    cfg['max_listen_seconds'] = 600
    svc.player.play.return_value = {'played_seconds': 600, 'complete': True}
    svc.start_audio({**SONG, 'duration_ms': 1200000}, 'fixture', 'together')
    await svc.play_task
    assert store.data['observations'][-1]['status'] == 'partial'
    assert 'queue_advance' not in store.data



@pytest.mark.asyncio
async def test_initial_requested_queue_has_thirty_tracks_without_artist_fallback(setup):
    cfg, store, api, svc = setup

    async def call(path, **kwargs):
        if path == "listentogether/room/create":
            return {"data": {"roomInfo": {"roomId": "123"}}}
        return {"code": 200}

    api.call.side_effect = call
    candidates = [{**SONG, "id": str(sid)} for sid in range(102, 132)]
    flow = TogetherFlow(cfg, store, svc)
    result = await flow.propose("101", "", "request", source_event="qq-msg",
                                user_requested=True, queue_candidates=candidates, exact_queue=True)
    assert result["queue_count"] == 30
    change = next(c.kwargs for c in api.call.await_args_list
                  if c.args[0] == "listentogether/sync/list/command")
    assert change["displayList"].split(",") == [str(sid) for sid in range(101, 131)]
    api.search.assert_not_awaited()
    await svc.play_task


@pytest.mark.asyncio
@pytest.mark.parametrize("requested_count,expected_count", [(None, 10), (2, 2)])
async def test_append_preserves_remote_order_and_does_not_write_play_command(
    setup, requested_count, expected_count,
):
    cfg, store, api, svc = setup
    store.data["room"] = {"id": "123", "seq": 2, "queue": ["101", "808"]}
    remote_ids = ["101", "202"]
    command = {"targetSongId": "101", "progress": 750, "playStatus": "PAUSE"}

    async def call(path, **kwargs):
        if path == "listentogether/status":
            return {"data": {"inRoom": True, "roomInfo": {"roomId": "123",
                    "roomUsers": [{"userId": cfg["owner_uid"]}]}}}
        if path == "listentogether/sync/playlist/get":
            return {"data": {"playCommand": command, "playlist": {
                "displayList": {"result": [{"songId": sid} for sid in remote_ids]}}}}
        assert path == "listentogether/sync/list/command"
        remote_ids[:] = kwargs["displayList"].split(",")
        return {"code": 200}

    api.call.side_effect = call
    candidates = ["202", "404", "303", "404"] + [str(n) for n in range(501, 513)]
    options = {} if requested_count is None else {"count": requested_count}
    result = await svc.queue_add(candidates, "append", **options)
    expected = list(dict.fromkeys(candidates[1:]))[:expected_count]
    assert result["song_ids"] == expected
    assert store.data["room"]["queue"] == ["101", "202"] + expected
    assert command == {"targetSongId": "101", "progress": 750, "playStatus": "PAUSE"}
    api.audio.assert_not_awaited()
    svc.player.stop.assert_not_awaited()
    assert (await svc.queue_add(["303"], "append"))["status"] == "duplicate"
    assert sum(c.args[0] == "listentogether/sync/list/command" for c in api.call.await_args_list) == 1



@pytest.mark.asyncio
@pytest.mark.parametrize("eventually_visible", [True, False])
async def test_queue_append_waits_for_readback_without_repeating_write(setup, eventually_visible):
    cfg, store, api, svc = setup
    store.data["room"] = {"id": "123", "seq": 1, "queue": ["101"]}
    reads = 0

    async def call(path, **kwargs):
        nonlocal reads
        if path == "listentogether/status":
            return {"data": {"inRoom": True, "roomInfo": {
                "roomId": "123", "roomUsers": [{"userId": cfg["owner_uid"]}]}}}
        if path == "listentogether/sync/playlist/get":
            reads += 1
            songs = ["101", "202"] if eventually_visible and reads >= 3 else ["101"]
            return {"data": {"playlist": {"displayList": {"result": songs}}}}
        assert path == "listentogether/sync/list/command"
        return {"code": 200}

    api.call.side_effect = call
    result = await svc.queue_add(["202"], "append")
    assert sum(c.args[0] == "listentogether/sync/list/command" for c in api.call.await_args_list) == 1
    assert reads >= 3
    assert result["status"] == ("applied" if eventually_visible else "unknown")
    assert store.data["room"]["queue"] == (["101", "202"] if eventually_visible else ["101"])
