import asyncio
import sys
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from music import queue_research
from music.queue_research import matching_evidence, requires_recent_evidence, track_evidence


def test_requires_fresh_sources_only_when_time_sensitive():
    assert requires_recent_evidence("加几首最近抖音主流的伤感歌")
    assert not requires_recent_evidence("加几首伤感歌")


def test_evidence_requires_recent_dates_and_urls_from_actual_search():
    url = "https://example.org/music-chart"
    row = {"title": "一首歌（加速版）", "artist": "歌手", "date": "2026-12-01",
           "url": url, "reason": "抖音榜单"}
    result = track_evidence([
        row, {**row, "url": "https://missing.example/song"},
        {**row, "date": "2026-11-01"}, {**row, "date": "2026-12-06"},
    ], f"来源：[{url}]({url})", date(2026, 12, 5), recent_only=True)
    assert result == [row]
    assert matching_evidence({"name": "一首歌 (加速版)", "artists": "歌手"}, result) == row
    assert matching_evidence({"name": "一首歌", "artists": "歌手"}, result) is None
    assert matching_evidence({"name": "一首歌（加速版）", "artists": "其他歌手"}, result) is None



def test_timeless_track_accepts_undated_source_but_requires_title_and_artist():
    row = {"title": "僕が死のうと思ったのは", "artist": "中島美嘉",
           "url": "https://example.org/discography", "reason": "日语原单曲"}
    assert track_evidence([row], row["url"], date(2026, 12, 5)) == [row]


async def test_web_research_awaits_gemini_async_client_and_keeps_grounding(monkeypatch):
    class GeminiProvider(SimpleNamespace):
        def get_model(self):
            return "gemini-test"

    sdk_types = SimpleNamespace(GenerateContentConfig=SimpleNamespace, Tool=SimpleNamespace,
                                GoogleSearch=object)
    monkeypatch.setitem(sys.modules, "google.genai", SimpleNamespace(types=sdk_types))
    monkeypatch.setitem(sys.modules, "google.genai.errors", SimpleNamespace(APIError=ValueError))
    monkeypatch.setitem(sys.modules, "astrbot.core.provider.sources.gemini_source",
                        SimpleNamespace(ProviderGoogleGenAI=GeminiProvider))
    uri = "https://example.org/recording"
    chunk = SimpleNamespace(web=SimpleNamespace(uri=uri))
    candidate = SimpleNamespace(grounding_metadata=SimpleNamespace(grounding_chunks=[chunk]))
    other_task_ran = asyncio.Event()

    async def generate(**kwargs):
        asyncio.get_running_loop().call_soon(other_task_ran.set)
        await other_task_ran.wait()
        return SimpleNamespace(text="发行信息", candidates=[candidate])

    generate_async = AsyncMock(side_effect=generate)
    generate_sync = Mock(side_effect=AssertionError("synchronous SDK used"))
    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_sync),
                             aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_async)))
    context = SimpleNamespace(get_all_providers=lambda: [GeminiProvider(client=client)])
    public_search = AsyncMock()
    monkeypatch.setattr(queue_research, "search_public_feed", public_search)

    assert await queue_research.search_music_web(context, "歌名") == f"发行信息\n{uri}"
    assert other_task_ran.is_set()
    generate_async.assert_awaited_once()
    assert generate_async.await_args.kwargs["contents"] == "歌名"
    assert generate_async.await_args.kwargs["model"] == "gemini-test"
    generate_sync.assert_not_called()
    public_search.assert_not_awaited()
