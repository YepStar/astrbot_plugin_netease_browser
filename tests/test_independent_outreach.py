from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from types import SimpleNamespace
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from music.autonomy import outreach_allowed
from music.config import validate


def test_share_and_invite_budgets_and_cooldowns_are_independent():
    stamp = datetime(2026,11,16,12,tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
    cfg = validate({'daily_share_limit':1,'daily_invite_limit':1})
    store = SimpleNamespace(data={'operations':{}})
    assert outreach_allowed(store,cfg,'share',stamp)
    assert outreach_allowed(store,cfg,'together_proposal',stamp)
    store.data['operations']['share']={'kind':'share','at':stamp-1}
    assert not outreach_allowed(store,cfg,'share',stamp)
    assert outreach_allowed(store,cfg,'together_proposal',stamp)
    store.data['operations']['proposal']={'kind':'together_proposal','at':stamp-1}
    assert not outreach_allowed(store,cfg,'together_proposal',stamp)
    assert not outreach_allowed(store,cfg,'share',stamp)
    # New Beijing date restores each budget; old shared cap cannot interfere.
    cfg['daily_outreach_limit']=1
    assert outreach_allowed(store,cfg,'share',stamp+86400)
    assert outreach_allowed(store,cfg,'together_proposal',stamp+86400)


def test_confirmed_room_invite_is_not_counted_twice():
    stamp = datetime(2026,11,16,12,tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
    cfg=validate({'daily_invite_limit':1})
    store=SimpleNamespace(data={'operations':{'room':{'kind':'invite','at':stamp-1}}})
    assert outreach_allowed(store,cfg,'together_proposal',stamp)
    cfg['daily_invite_limit']=0
    assert not outreach_allowed(store,cfg,'together_proposal',stamp)

import time
import pytest
from unittest.mock import AsyncMock, MagicMock
from test_music import SONG
from music.autonomy import Autonomy
pytest_plugins = ('test_music',)

@pytest.mark.asyncio
@pytest.mark.parametrize('existing,expected',[('share','invite'),('together_proposal','share')])
async def test_real_autonomy_can_use_other_budget_after_first_is_spent(setup,existing,expected):
    cfg,store,api,svc=setup
    cfg.update(autonomous_enabled=True,autonomous_share=True,autonomous_invite=True,
               start_hour=0,end_hour=24,daily_share_limit=1,daily_invite_limit=1)
    store.data['operations']['used']={'kind':existing,'at':time.time()-1,'status':'sent'}
    api.search.return_value=[SONG]
    flow=SimpleNamespace(pending=lambda:None,propose=AsyncMock())
    async def generate(phase,data):
        if phase=='plan':return {'action':'listen','query':'music'}
        if phase=='select':return {'song_id':SONG['id']}
        assert expected in data['allowed']
        assert ('share' if existing=='share' else 'invite') not in data['allowed']
        return {'action':expected,'note':'note','private_message':'一起听这首歌' if expected=='invite' else '分享这首歌'}
    await Autonomy(cfg,store,svc,MagicMock(),generate,flow=flow).tick()
    if expected=='invite':flow.propose.assert_awaited_once()
    else:assert any(call.args[0]=='send/song' for call in api.call.await_args_list)
