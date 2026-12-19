"""Unit tests for Channel and Video models."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import xml.etree.ElementTree as ET
from podtube.models import Channel, Video


SAMPLE_XML_ENTRY = """
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/">
  <entry>
    <yt:videoId>abc123xyz</yt:videoId>
    <title>Episode 42 - Deep Dive</title>
    <published>2026-10-20T14:30:00+00:00</published>
    <author>
      <name>Test Creator</name>
    </author>
    <media:group>
      <media:description>Show notes go here</media:description>
      <media:thumbnail url="https://i.ytimg.com/vi/abc123xyz/hqdefault.jpg"/>
    </media:group>
  </entry>
</feed>
"""

XML_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def make_channel_row(**overrides) -> dict:
    row = {
        "Youtube Channel ID": " UC1234567890 ",
        "Youtube Channel Name": " Test Channel ",
        "Key Words To Exclude": "",
        "Key Words To Include": "",
        "Minute Limit Per Video": "0",
        "Active": "Y",
    }
    row.update(overrides)
    return row


def make_api_video_item(
    video_id: str = "vid001",
    title: str = "Sample Video",
    published_at: str = "2026-10-20T12:00:00Z",
    duration: str = "PT10M",
    live_content: str = "none",
) -> dict:
    return {
        "id": video_id,
        "snippet": {
            "channelTitle": "Test Creator",
            "title": title,
            "description": "API description",
            "publishedAt": published_at,
            "liveBroadcastContent": live_content,
            "thumbnails": {
                "high": {"url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"}
            },
        },
        "contentDetails": {
            "duration": duration,
        },
    }


class TestModels(unittest.TestCase):
    def test_channel_strips_whitespace_and_parses_limits(self):
        ch = Channel(
            make_channel_row(
                **{
                    "Minute Limit Per Video": " 15 ",
                    "Active": "N",
                }
            )
        )
        self.assertEqual(ch.ID, "UC1234567890")
        self.assertEqual(ch.Name, "Test Channel")
        self.assertEqual(ch.maxLength, 900)
        self.assertEqual(ch.isActive, 0)

    def test_video_from_xml_entry(self):
        root = ET.fromstring(SAMPLE_XML_ENTRY)
        entry = root.find("atom:entry", XML_NS)
        video = Video(entry, XML_NS)

        self.assertEqual(video.ID, "abc123xyz")
        self.assertEqual(video.Creator, "Test Creator")
        self.assertEqual(video.Title, "Episode 42 - Deep Dive")
        self.assertEqual(video.description, "Show notes go here")
        self.assertEqual(video.datePublished, "2026-10-20T14:30:00+00:00")
        self.assertEqual(
            video.thumbnailURL, "https://i.ytimg.com/vi/abc123xyz/hqdefault.jpg"
        )
        self.assertEqual(video.isValidDownload, 1)

    def test_video_from_api_dict_and_live_broadcast(self):
        normal_video = Video(make_api_video_item(duration="PT5M30S"))
        self.assertEqual(normal_video.duration, 330.0)
        self.assertEqual(normal_video.isValidDownload, 1)

        live_video = Video(make_api_video_item(live_content="live"))
        self.assertEqual(live_video.isValidDownload, 0)
        self.assertEqual(live_video.duration, 0)

    def test_channel_apply_filters(self):
        ch = Channel(
            make_channel_row(
                **{
                    "Key Words To Include": "Podcast,Interview",
                    "Key Words To Exclude": "Shorts,#shorts",
                    "Minute Limit Per Video": "20",
                }
            )
        )
        v_valid = Video(
            make_api_video_item(
                video_id="v1", title="Podcast Ep 1", duration="PT15M"
            )
        )
        v_too_long = Video(
            make_api_video_item(
                video_id="v2", title="Podcast Ep 2", duration="PT25M"
            )
        )
        v_missing_include = Video(
            make_api_video_item(
                video_id="v3", title="Random Vlog", duration="PT10M"
            )
        )
        v_excluded = Video(
            make_api_video_item(
                video_id="v4", title="Podcast Clip #shorts", duration="PT1M"
            )
        )
        v_already_loaded = Video(
            make_api_video_item(
                video_id="v5", title="Interview Guest", duration="PT10M"
            )
        )
        v_already_loaded.alreadyLoaded = 1

        ch.videoList = [
            v_valid,
            v_too_long,
            v_missing_include,
            v_excluded,
            v_already_loaded,
        ]
        ch.ApplyFilters()

        self.assertEqual([v.ID for v in ch.videoList], ["v1"])

    def test_get_most_recent_video(self):
        ch = Channel(make_channel_row())
        v_older = Video(
            make_api_video_item(
                video_id="old", published_at="2026-10-18T12:00:00Z"
            )
        )
        v_newer = Video(
            make_api_video_item(
                video_id="new", published_at="2026-10-21T12:00:00Z"
            )
        )
        ch.videoList = [v_older, v_newer]
        self.assertEqual(ch.GetMostRecentVideo().ID, "new")

    def test_download_video_as_audio_passes_proxy_url_when_present(self):
        vid = Video(make_api_video_item(video_id="vid_proxy"))
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            proxy = "http://user:pass@proxy.example.com:12321"
            captured_opts = {}

            class FakeYDL:
                def __init__(self, opts):
                    captured_opts.update(opts)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def download(self, urls):
                    raise RuntimeError("stop after checking opts")

            with patch("podtube.models.youtube_dl.YoutubeDL", FakeYDL):
                result = vid.DownloadVideoAsAudio(
                    base_dir, "UC123", proxy_url=proxy
                )
                self.assertFalse(result)
                self.assertEqual(captured_opts.get("proxy"), proxy)

    def test_xml_video_starts_with_unknown_duration_and_passes_initial_length_filter(self):
        root = ET.fromstring(SAMPLE_XML_ENTRY)
        entry = root.find("atom:entry", XML_NS)
        video = Video(entry, XML_NS)

        self.assertIsNone(video.duration)
        self.assertFalse(video.metadataLoaded)

        ch = Channel(make_channel_row(**{"Minute Limit Per Video": "10"}))
        self.assertTrue(ch.FilterVideosByLength(video))

    def test_populate_metadata_skips_active_and_upcoming_livestreams(self):
        root = ET.fromstring(SAMPLE_XML_ENTRY)
        entry = root.find("atom:entry", XML_NS)

        cases = [
            (
                {"is_live": True, "live_status": "is_live", "duration": None},
                None,
            ),
            (
                {"is_live": False, "live_status": "is_upcoming", "duration": None},
                None,
            ),
            (
                None,
                RuntimeError("This live event will begin in 2 hours."),
            ),
        ]

        for info_response, side_effect in cases:
            video = Video(entry, XML_NS)

            class FakeYDL:
                def __init__(self, opts):
                    self.opts = opts

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def extract_info(self, url, download=False):
                    if side_effect is not None:
                        raise side_effect
                    return info_response

            with patch("podtube.models.youtube_dl.YoutubeDL", FakeYDL):
                result = video.PopulateMetadata()
                self.assertTrue(result)
                self.assertEqual(video.isValidDownload, 0)
                self.assertTrue(video.isLive)
                self.assertTrue(video.metadataLoaded)

    def test_populate_metadata_populates_duration_for_rss_video(self):
        root = ET.fromstring(SAMPLE_XML_ENTRY)
        entry = root.find("atom:entry", XML_NS)
        video = Video(entry, XML_NS)

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def extract_info(self, url, download=False):
                return {"is_live": False, "live_status": "not_live", "duration": 1500}

        with patch("podtube.models.youtube_dl.YoutubeDL", FakeYDL):
            result = video.PopulateMetadata()
            self.assertTrue(result)
            self.assertEqual(video.duration, 1500.0)
            self.assertEqual(video.isValidDownload, 1)
            self.assertTrue(video.metadataLoaded)

        ch = Channel(make_channel_row(**{"Minute Limit Per Video": "20"}))
        ch.videoList = [video]
        ch.ApplyFilters()
        self.assertEqual(ch.videoList, [])

    def test_populate_metadata_returns_false_on_non_live_error(self):
        root = ET.fromstring(SAMPLE_XML_ENTRY)
        entry = root.find("atom:entry", XML_NS)
        video = Video(entry, XML_NS)

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def extract_info(self, url, download=False):
                raise RuntimeError("Sign in to confirm you're not a bot")

        with patch("podtube.models.youtube_dl.YoutubeDL", FakeYDL):
            self.assertFalse(video.PopulateMetadata())

    def test_download_video_as_audio_configures_livestream_match_filter(self):
        vid = Video(make_api_video_item(video_id="vid_live_guard"))
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            captured_opts = {}

            class FakeYDL:
                def __init__(self, opts):
                    captured_opts.update(opts)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def download(self, urls):
                    raise RuntimeError("stop after checking opts")

            with patch("podtube.models.youtube_dl.YoutubeDL", FakeYDL):
                vid.DownloadVideoAsAudio(base_dir, "UC123")

            match_filter = captured_opts.get("match_filter")
            self.assertTrue(callable(match_filter))
            self.assertIsInstance(
                match_filter({"is_live": True, "live_status": "is_live"}), str
            )
            self.assertIsInstance(
                match_filter({"is_live": False, "live_status": "is_upcoming"}), str
            )
            self.assertIsInstance(
                match_filter({"is_live": False, "live_status": "post_live"}), str
            )
            self.assertIsNone(
                match_filter({"is_live": False, "live_status": "not_live"})
            )
            self.assertIsNone(
                match_filter({"is_live": False, "live_status": "was_live"})
            )

    def test_keyword_filters_are_case_insensitive_and_ignore_surrounding_whitespace(self):
        ch = Channel(
            make_channel_row(
                **{
                    "Key Words To Include": " Podcast , INTERVIEW ",
                    "Key Words To Exclude": " Shorts , #SHORTS ",
                }
            )
        )
        v1 = Video(make_api_video_item(video_id="v1", title="daily podcast ep 1"))
        v2 = Video(make_api_video_item(video_id="v2", title="Guest Interview Highlights"))
        v3 = Video(make_api_video_item(video_id="v3", title="podcast clip #shorts"))
        v4 = Video(make_api_video_item(video_id="v4", title="INTERVIEW SHORTS"))
        v5 = Video(make_api_video_item(video_id="v5", title="Daily Vlog"))

        ch.videoList = [v1, v2, v3, v4, v5]
        ch.ApplyFilters()
        self.assertEqual([v.ID for v in ch.videoList], ["v1", "v2"])

        blank_ch = Channel(
            make_channel_row(
                **{
                    "Key Words To Include": " , ",
                    "Key Words To Exclude": " , ",
                }
            )
        )
        self.assertTrue(blank_ch.FilterVideosByIncludedTitle(v5))
        self.assertTrue(blank_ch.FilterVideosByExcludedTitle(v5))


if __name__ == "__main__":
    unittest.main()

