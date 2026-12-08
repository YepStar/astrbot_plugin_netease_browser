"""Exercise native registration and event gates against the real AstrBot runtime."""
import importlib
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT.parent))
module=importlib.import_module(ROOT.name+'.main')

@pytest.fixture
def plugin(tmp_path,monkeypatch):
    monkeypatch.setattr(module.StarTools,'get_data_dir',lambda name:tmp_path)
    cfg={'owner_umo':'qq_bot:FriendMessage:12','owner_uid':'55'}
    p=module.NeteaseBrowser(MagicMock(),cfg)
    p.music_request_actions=AsyncMock(return_value=frozenset({'listen','share','together','browse'}))
    p.store.save_cookie('test')
    p.service.own_uid='99'
    return p

def event(umo='qq_bot:FriendMessage:12'):
    return SimpleNamespace(unified_msg_origin=umo,message_obj=SimpleNamespace(message_id='abc'))

@pytest.mark.asyncio
async def test_adapter_rejects_other_user(plugin):
    plugin.service.search=AsyncMock()
    result=json.loads(await plugin.ncm_search(event('qq_bot:FriendMessage:88'),'song'))
    assert result['status']=='denied'
    plugin.service.search.assert_not_awaited()

@pytest.mark.asyncio
async def test_adapter_requires_current_search_before_send(plugin):
    plugin.service.share=AsyncMock()
    result=json.loads(await plugin.ncm_share(event(),'101','a song'))
    assert result['status']=='unavailable'
    plugin.service.share.assert_not_awaited()

@pytest.mark.asyncio
async def test_adapter_routes_search_result_into_share(plugin):
    e=event();plugin.service.search=AsyncMock(return_value={'songs':[{'id':'101'}]})
    plugin.service.share=AsyncMock(return_value={'status':'sent'})
    await plugin.ncm_search(e,'current intent')
    assert json.loads(await plugin.ncm_share(e,'101','a reason'))['status']=='sent'
    plugin.service.share.assert_awaited_once()

@pytest.mark.asyncio
async def test_comment_requires_current_read(plugin):
    plugin.service.comment=AsyncMock()
    assert json.loads(await plugin.ncm_comment(event(),'101','hi'))['status']=='unavailable'
    plugin.service.comment.assert_not_awaited()

def test_ready_binding_and_switches(plugin):
    assert plugin.intent_bridge_tool_ready('ncm_search')
    assert plugin.intent_bridge_tool_ready('ncm_share')
    assert not plugin.intent_bridge_tool_ready('ncm_comment')
    plugin.settings['owner_uid']=''
    assert not plugin.intent_bridge_tool_ready('ncm_share')
    assert not plugin.intent_bridge_tool_ready('ncm_join')
    assert plugin.intent_bridge_tool_ready('ncm_search')

def test_schemas_have_real_arguments():
    from astrbot.core.provider.register import llm_tools
    for name,expected in {'ncm_search':{'query','limit','source'},'ncm_share':{'song_id','message'},
                          'ncm_invite':{'song_id','message','queue_song_ids'},'ncm_queue_add':{'song_ids','count'},'ncm_listen':{'song_id'},
                          'ncm_comment':{'song_id','content','reply_id'}}.items():
        tool=next(t for t in llm_tools.func_list if t.name==name)
        assert set(tool.parameters['properties'])==expected

class Config(dict):
    def save_config(self):
        self.saved=True

@pytest.fixture
def web_request():
    from astrbot.api.web import PluginRequest,bind_request_context
    from starlette.requests import Request
    def make(body):
        content=json.dumps(body).encode()
        async def receive():return {'type':'http.request','body':content,'more_body':False}
        req=Request({'type':'http','method':'POST','path':'/test','headers':[(b'content-type',b'application/json')],'query_string':b''},receive)
        return bind_request_context(PluginRequest(req,plugin_name='astrbot_plugin_netease_browser',username='test'))
    return make

@pytest.mark.asyncio
async def test_native_web_request_search(plugin,web_request):
    plugin.service.search=AsyncMock(return_value={'status':'ok','songs':[]})
    with web_request({'query':'song'}):response=await plugin.panel.search()
    assert response.status_code==200
    plugin.service.search.assert_awaited_once_with('song')

@pytest.mark.asyncio
async def test_web_settings_save_and_ready(plugin,web_request):
    plugin.config=Config(plugin.config)
    with web_request({'share_enabled':False,'owner_uid':'777'}):response=await plugin.panel.settings()
    assert response.status_code==200
    assert plugin.config.saved
    assert plugin.settings['owner_uid']=='777'
    assert not plugin.intent_bridge_tool_ready('ncm_share')

@pytest.mark.asyncio
async def test_web_rejects_invalid_uid_without_saving(plugin,web_request):
    plugin.config=Config(plugin.config)
    with web_request({'owner_uid':'abc'}):response=await plugin.panel.settings()
    assert response.status_code==400
    assert plugin.settings['owner_uid']=='55'
    assert not hasattr(plugin.config,'saved')

@pytest.mark.asyncio
async def test_web_qr_has_no_credential_output(plugin):
    plugin.api.call=AsyncMock(side_effect=[{'data':{'unikey':'qrkey'}},{'data':{'qrimg':'data:image/png;base64,AA'}}])
    response=await plugin.panel.qr()
    assert response.status_code==200
    assert 'cookie' not in response.body.decode()
    assert 'qrkey' not in response.body.decode()

@pytest.mark.asyncio
async def test_web_status_never_exposes_cookie(plugin):
    response=await plugin.panel.status()
    assert 'private_test_cookie' not in response.body.decode()
    assert '"cookie"' not in response.body.decode()

@pytest.mark.asyncio
async def test_comment_records_exclude_uncertain_and_keep_content(plugin,web_request):
    plugin.store.reserve('ok','comment',song_id='101',song={'id':'101','name':'A song'},content='First line\nSecond line')
    plugin.store.finish('ok','posted',posted_at=1234,comment_id='345')
    plugin.store.reserve('unknown','comment',song_id='102',content='Uncertain')
    plugin.store.finish('unknown','unknown')
    with web_request({}):response=await plugin.panel.comments()
    data=json.loads(response.body)
    assert data['total']==1
    assert data['items'][0]['song']['name']=='A song'
    assert data['items'][0]['content']=='First line\nSecond line'
    assert data['items'][0]['posted_at']==1234
    assert 'Uncertain' not in response.body.decode()

@pytest.mark.asyncio
async def test_comment_history_paginates_newest_first_with_legacy_records(plugin,web_request):
    plugin.store.data['operations']={str(i):{'kind':'comment','status':'posted','song_id':str(i+1),'at':i} for i in range(55)}
    with web_request({}):response=await plugin.panel.comments()
    data=json.loads(response.body)
    assert data['total']==55 and len(data['items'])==50
    assert data['items'][0]['song_id']=='55'
    assert data['items'][0]['content'] is None

@pytest.mark.asyncio
async def test_pending_offer_context_and_reply_stay_in_bound_session(plugin):
    import time
    plugin.store.data['together_offer']={'id':'offer1','status':'pending','qq_status':'sent','expires_at':time.time()+60,'owner_umo':plugin.settings['owner_umo'],'recipient':'55','song':{'id':'101','name':'Test'}}
    assert plugin.intent_bridge_context(event())['pending_offer']['offer_id']=='offer1'
    assert plugin.intent_bridge_context(event('qq_bot:FriendMessage:88'))=={}
    plugin.flow.reply=AsyncMock(return_value={'status':'sent'})
    out=json.loads(await plugin.ncm_reply_together(event(),'offer1',True))
    assert out['status']=='sent'
    await plugin.ncm_reply_together(event('qq_bot:FriendMessage:88'),'offer1',True)
    assert plugin.flow.reply.await_count==1

@pytest.mark.asyncio
async def test_room_pause_adapter_passes_action_without_argument_collision(plugin):
    plugin.service.control=AsyncMock(return_value={'status':'applied'})
    out=json.loads(await plugin.ncm_room_control(event(),'pause','先聊两句'))
    assert out['status']=='applied'
    assert plugin.service.control.await_args.kwargs['action']=='pause'
    assert plugin.service.control.await_args.kwargs['reason']=='先聊两句'

@pytest.mark.asyncio
async def test_song_direction_is_restored_in_next_turn_and_scoped(plugin):
    from astrbot.core.agent.message import TextPart
    from astrbot.core.provider.entities import ProviderRequest

    plugin.store.reserve('outgoing','share',song_id='101',recipient='55')
    plugin.store.finish('outgoing','sent')
    existing = TextPart(text='existing context')
    req = ProviderRequest(system_prompt='persona', extra_user_content_parts=[existing])
    e = event()
    await plugin.inject_music_action_facts(e, req)
    await plugin.inject_music_action_facts(e, req)
    assert req.system_prompt == 'persona'
    assert req.extra_user_content_parts[0] is existing
    guide, facts = req.extra_user_content_parts[1:]
    assert module.MUSIC_REQUEST_GUIDE in guide.text
    assert 'bot_to_user' in facts.text and '101' in facts.text
    assert all(part.model_dump_for_context()['_no_save'] for part in (guide, facts))

    other = ProviderRequest(system_prompt='other persona')
    await plugin.inject_music_action_facts(event('qq_bot:FriendMessage:88'), other)
    assert other.system_prompt == 'other persona'
    assert other.extra_user_content_parts == []

class DeliveryEvent(SimpleNamespace):
    def get_extra(self,key,default=None):return self.extras.get(key,default)
    def set_extra(self,key,value):self.extras[key]=value

@pytest.mark.asyncio
async def test_tool_notice_is_delivered_once_and_model_echo_is_empty_before_tts(plugin):
    from astrbot.core.provider.entities import LLMResponse
    e=DeliveryEvent(unified_msg_origin=plugin.settings['owner_umo'],message_obj=SimpleNamespace(message_id='dedup'),extras={})
    plugin.context.send_message=AsyncMock(return_value=True)
    plugin.context.conversation_manager.get_curr_conversation_id=AsyncMock(return_value=None)
    token=plugin.interaction.set({'text':'再邀请一次','event':e})
    try:assert await plugin.notice('一起听《Test》？')=='sent'
    finally:plugin.interaction.reset(token)
    response=LLMResponse(role='assistant',completion_text='一起听《Test》？')
    await plugin.suppress_delivered_notice_echo(e,response)
    assert response.completion_text==''
    plugin.context.send_message.assert_awaited_once()
    assert e.get_extra('_send_message_to_user_current_session_plain_texts')==['一起听《Test》？']
    response=LLMResponse(role='assistant',completion_text='这是另外一个问题的回答')
    await plugin.suppress_delivered_notice_echo(e,response)
    assert response.completion_text=='这是另外一个问题的回答'

@pytest.mark.asyncio
async def test_new_invite_tool_reuses_exact_accepted_offer_only_after_preflight_failure(plugin):
    e=event();e.message_str='再邀请我一次';e._ncm_candidates={'101'}
    plugin.store.data['together_offer']={'id':'accepted','status':'failed','retry_safe':True,'accepted_at':1,'expires_at':time.time()+60,'owner_umo':plugin.settings['owner_umo'],'recipient':'55','song':{'id':'101'},'reply_source_event':'previous'}
    plugin.flow.reply=AsyncMock(return_value={'status':'sent','channel':'netease_native_invite'})
    plugin.flow.propose=AsyncMock()
    out=json.loads(await plugin.run_action(e,'propose',song_id='101',message='再邀请一次'))
    assert out['status']=='sent'
    assert plugin.flow.reply.await_args.args[:2]==('accepted',True)
    plugin.flow.propose.assert_not_awaited()


@pytest.mark.asyncio
async def test_bot_notice_archive_keeps_existing_roles_without_fabricating_a_user_turn(plugin):
    old=[{'role':'user','content':'我会取书'}, {'role':'assistant','content':'那我等你'}]
    manager=plugin.context.conversation_manager
    manager.get_curr_conversation_id=AsyncMock(return_value='cid')
    manager.get_conversation=AsyncMock(return_value=SimpleNamespace(history=json.dumps(old)))
    manager.update_conversation=AsyncMock()
    manager.add_message_pair=AsyncMock()
    plugin.context.send_message=AsyncMock(return_value=True)
    assert await plugin.notice('我选好歌曲了')=='sent'
    archived=manager.update_conversation.await_args.kwargs['history']
    assert archived[:2]==old
    assert archived[2:]==[{'role':'assistant','content':'我选好歌曲了'}]
    manager.add_message_pair.assert_not_awaited()

@pytest.mark.asyncio
async def test_third_party_identity_facade_returns_only_public_identity(plugin):
    plugin.service.account=AsyncMock(return_value={'uid':'99','nickname':'音乐昵称','cookie':'must-not-escape'})
    result=await plugin.third_party_account_status()
    assert result=={'login_ready':True,'uid':'99','nickname':'音乐昵称'}
    plugin.store.save_cookie('')
    assert await plugin.third_party_account_status()=={'login_ready':False,'nickname':'','uid':''}

@pytest.mark.asyncio
async def test_third_party_identity_facade_clears_expired_identity(plugin):
    plugin.account_view={'nickname':'old account'}
    plugin.service.account=AsyncMock(side_effect=module.ApiError('login_expired'))
    assert (await plugin.third_party_account_status())['login_ready'] is False
    assert plugin.account_view=={}


@pytest.mark.asyncio
async def test_invite_recovers_with_a_refined_current_search(plugin):
    e = event()
    plugin.service.search = AsyncMock(side_effect=[
        {'songs': [{'id': '101'}]},
        {'songs': [{'id': '202'}]},
    ])
    plugin.flow.propose = AsyncMock(return_value={'status': 'awaiting_confirmation'})

    await plugin.ncm_search(e, '近期好听的温柔歌曲')
    rejected = json.loads(await plugin.ncm_invite(e, '202', '一起听吗？'))
    assert rejected['status'] == 'search_required'
    assert rejected['next_tools'] == ['ncm_search', 'ncm_invite']
    assert rejected['qq_notice_sent'] is False
    plugin.flow.propose.assert_not_awaited()

    await plugin.ncm_search(e, '理想 赵雷')
    result = json.loads(await plugin.ncm_invite(e, '202', '一起听吗？'))
    assert result['status'] == 'awaiting_confirmation'
    plugin.flow.propose.assert_awaited_once()
    assert plugin.flow.propose.await_args.kwargs['song_id'] == '202'


@pytest.mark.asyncio
@pytest.mark.parametrize("action,direct", [("invite", True), ("together", False)])
async def test_invite_uses_current_request_direction(plugin, action, direct):
    e = event()
    plugin.music_request_actions.return_value = frozenset({action})
    plugin.service.search = AsyncMock(return_value={"songs": [{"id": "101"}]})
    plugin.flow.propose = AsyncMock(return_value={"status": "sent" if direct else "awaiting_confirmation"})

    await plugin.ncm_search(e, "理想")
    await plugin.ncm_invite(e, "101", "一起听吗？")

    assert plugin.flow.propose.await_args.kwargs.get("user_requested", False) is direct


@pytest.mark.asyncio
async def test_append_uses_ordered_results_from_current_searches(plugin, monkeypatch):
    e = event()
    plugin.music_request_actions.return_value = frozenset({"queue_add"})
    plugin.service.search = AsyncMock(side_effect=[
        {"songs": [{"id": "101", "name": "理想", "artists": "赵雷"}]},
        {"songs": [{"id": "202", "name": "小半", "artists": "陈粒"}]},
    ])
    plugin.service.queue_add = AsyncMock(return_value={"status": "applied", "song_ids": ["202", "101"]})
    e.message_str = "再加赵雷和陈粒的歌"
    url = "https://example.org/artists"
    web_search = AsyncMock(return_value=url)
    monkeypatch.setattr(module, "search_music_web", web_search)
    plugin.generate = AsyncMock(side_effect=[
        {"criteria": "赵雷和陈粒", "public_query": "赵雷 陈粒 代表曲"},
        {"tracks": [
            {"title": "理想", "artist": "赵雷", "url": url, "reason": "发行资料"},
            {"title": "小半", "artist": "陈粒", "url": url, "reason": "发行资料"},
        ]},
        {"song_ids": ["202", "101", "999"]},
    ])
    assert json.loads(await plugin.ncm_search(e, "赵雷"))["status"] == "plan_required"
    assert json.loads(await plugin.ncm_plan_queue(e))["status"] == "ok"

    web_search.assert_awaited_once_with(plugin.context, "赵雷 陈粒 代表曲")
    await plugin.ncm_search(e, "理想 赵雷", limit=30)
    result = json.loads(await plugin.ncm_search(e, "小半 陈粒"))
    assert result["next_tools"] == ["ncm_queue_add"]
    assert json.loads(await plugin.ncm_queue_add(e, "202,999"))["status"] == "unavailable"
    plugin.service.queue_add.assert_not_awaited()
    assert json.loads(await plugin.ncm_queue_add(e, "202,101"))["status"] == "applied"
    assert plugin.service.queue_add.await_args.kwargs["song_ids"] == ["202", "101"]



@pytest.mark.asyncio
async def test_queue_plan_requests_research_before_accepting_ambiguous_version(plugin, monkeypatch):
    monkeypatch.setattr(module, "search_music_web", AsyncMock(return_value=""))
    e = event()
    e.message_str = "追加日语版《我也曾想一了百了》"
    plugin.music_request_actions.return_value = frozenset({"queue_add"})
    plugin.service.search = AsyncMock()
    plugin.generate = AsyncMock(side_effect=[
        {"criteria": "日语正式发行版", "public_query": "我也曾想一了百了 日语原唱 正式发行"},
    ])
    result = json.loads(await plugin.ncm_plan_queue(e))
    assert result["status"] == "research_needed"
    assert json.loads(await plugin.ncm_search(e, "我也曾想一了百了"))["status"] == "plan_required"
    plugin.service.search.assert_not_awaited()
    result = json.loads(await plugin.ncm_plan_queue(e, "Sony Music 确认为中島美嘉原单曲"))
    assert result["status"] == "research_needed"


@pytest.mark.asyncio
async def test_douyin_queue_needs_real_web_result_and_matching_version(plugin, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(module, "search_music_web", AsyncMock(return_value=""))
    e = event()
    e.message_str = "加几首最近抖音主流的伤感歌"
    plugin.music_request_actions.return_value = frozenset({"queue_add"})
    plugin.service.queue_add = AsyncMock(return_value={"status": "applied", "song_ids": ["101"]})
    url = "https://example.org/douyin-music"
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    plugin.generate = AsyncMock(side_effect=[
        {"criteria": "近期抖音伤感歌曲", "public_query": "近30天 抖音 伤感歌曲榜"},
        {"tracks": [
            {"title": "一首歌（原版）", "artist": "歌手", "url": url, "date": today, "reason": "榜单"},
        ]},
        {"song_ids": ["101"]},
    ])
    assert json.loads(await plugin.ncm_plan_queue(e, url))["status"] == "research_needed"
    e._ncm_queue_candidates = {
        "101": {"id": "101", "name": "一首歌（原版）", "artists": "歌手"},
        "202": {"id": "202", "name": "一首歌（翻唱版）", "artists": "歌手"},
    }
    assert json.loads(await plugin.ncm_queue_add(e, "202"))["status"] == "plan_required"
    plugin.service.queue_add.assert_not_awaited()
    result = SimpleNamespace(content=[SimpleNamespace(type="text", text=f"搜索结果:\n{url}")])
    await plugin.capture_queue_sources(e, SimpleNamespace(name="grok_web_search"), {}, result)
    assert json.loads(await plugin.ncm_plan_queue(e))["status"] == "ok"
    assert json.loads(await plugin.ncm_queue_add(e, "202"))["status"] == "no_verified_songs"
    plugin.service.queue_add.assert_not_awaited()
    response = json.loads(await plugin.ncm_queue_add(e, "101,202"))
    assert response["sources"][0]["url"] == url
    assert plugin.service.queue_add.await_args.kwargs["song_ids"] == ["101"]
