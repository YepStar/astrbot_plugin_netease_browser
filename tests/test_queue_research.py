from datetime import date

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
