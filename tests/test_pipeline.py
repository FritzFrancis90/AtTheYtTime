"""Unit tests for pipeline date parsing and local file cleanup."""

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import xml.etree.ElementTree as ET
from podtube.config import AppConfig
from podtube.models import Channel, Video
from podtube.pipeline import (
    cleanup_channel_local_files,
    parse_video_published_date,
    run_sync,
)


def _make_test_config(tmp_path: Path) -> AppConfig:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text('previousRun: "2025-01-19T12:00:00+0000"\n', encoding="utf-8")
    return AppConfig(
        project_root=tmp_path,
        config_file=cfg_file,
        days_back=7,
        included_font=tmp_path / "font.ttf",
        save_location=str(tmp_path),
        save_dir=tmp_path,
        spreadsheet_url="https://example.com/sheet.csv",
        api_key="test-key",
        last_run_timestamp=datetime(2026, 10, 1, tzinfo=timezone.utc),
        aws_bucket_name="test-bucket",
        aws_bucket_location="https://s3-{0}.amazonaws.com/{1}/{2}",
    )


XML_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def _make_xml_video(
    video_id: str,
    title: str,
    published: str = "2026-10-20T14:30:00+00:00",
) -> Video:
    xml_doc = f"""
    <feed xmlns="http://www.w3.org/2005/Atom"
          xmlns:yt="http://www.youtube.com/xml/schemas/2015"
          xmlns:media="http://search.yahoo.com/mrss/">
      <entry>
        <yt:videoId>{video_id}</yt:videoId>
        <title>{title}</title>
        <published>{published}</published>
        <author><name>Test Creator</name></author>
        <media:group>
          <media:description>Show notes</media:description>
          <media:thumbnail url="https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"/>
        </media:group>
      </entry>
    </feed>
    """
    entry = ET.fromstring(xml_doc).find("atom:entry", XML_NS)
    return Video(entry, XML_NS)


class TestPipeline(unittest.TestCase):
    def test_parse_video_published_date_handles_xml_and_api_formats(self):
        xml_dt = parse_video_published_date("2026-10-04T23:58:25+00:00")
        api_dt = parse_video_published_date("2026-10-04T23:58:25Z")
        api_ms_dt = parse_video_published_date("2026-10-04T23:58:25.500Z")

        expected = datetime(2026, 10, 4, 23, 58, 25, tzinfo=timezone.utc)
        self.assertEqual(xml_dt, expected)
        self.assertEqual(api_dt, expected)
        self.assertEqual(
            api_ms_dt,
            datetime(2026, 10, 4, 23, 58, 25, 500000, tzinfo=timezone.utc),
        )

    def test_cleanup_channel_local_files_removes_channel_dir_and_root_jpgs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            ch = Channel(
                {
                    "Youtube Channel ID": "UC999",
                    "Youtube Channel Name": "Cleanup Test",
                    "Key Words To Exclude": "",
                    "Key Words To Include": "",
                    "Minute Limit Per Video": "0",
                    "Active": "Y",
                }
            )
            vid = Video(
                {
                    "id": "vid123",
                    "snippet": {
                        "channelTitle": "Cleanup Test",
                        "title": "Ep 1",
                        "description": "Desc",
                        "publishedAt": "2026-10-20T12:00:00.250Z",
                        "liveBroadcastContent": "none",
                        "thumbnails": {"high": {"url": "https://example.com/t.jpg"}},
                    },
                    "contentDetails": {"duration": "PT5M"},
                }
            )
            ch.videoList = [vid]

            channel_dir = base_dir / "UC999"
            channel_dir.mkdir(parents=True)
            (channel_dir / "vid123.mp3").write_bytes(b"mp3data")
            (channel_dir / "UC999.xml").write_text("<rss/>", encoding="utf-8")
            root_jpg = base_dir / "vid123.jpg"
            root_jpg.write_bytes(b"jpgdata")

            cleanup_channel_local_files(ch, base_dir)

            self.assertFalse(channel_dir.exists())
            self.assertFalse(root_jpg.exists())

    def test_run_sync_with_fractional_seconds_and_cleanup_local(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            cfg = _make_test_config(base_dir)

            ch = Channel(
                {
                    "Youtube Channel ID": "UC123",
                    "Youtube Channel Name": "Test Channel",
                    "Key Words To Exclude": "",
                    "Key Words To Include": "",
                    "Minute Limit Per Video": "0",
                    "Active": "Y",
                }
            )
            vid = Video(
                {
                    "id": "v001",
                    "snippet": {
                        "channelTitle": "Test Channel",
                        "title": "API Fallback Video",
                        "description": "Desc",
                        "publishedAt": "2026-10-20T12:00:00.123Z",
                        "liveBroadcastContent": "none",
                        "thumbnails": {"high": {"url": "https://example.com/t.jpg"}},
                    },
                    "contentDetails": {"duration": "PT5M"},
                }
            )

            def fake_download(save_dir, channel_id, ffmpeg_location=None):
                mp3_file = Path(save_dir) / "v001.mp3"
                mp3_file.write_bytes(b"fake-mp3")
                vid.fileLocation = str(mp3_file)
                return True

            vid.DownloadVideoAsAudio = MagicMock(side_effect=fake_download)

            with patch("podtube.pipeline.get_channels", return_value=[ch]), patch(
                "podtube.pipeline.VideoQuery"
            ) as mock_vq_cls, patch(
                "podtube.pipeline.AWSStorage"
            ) as mock_s3_cls, patch(
                "podtube.pipeline.create_podcast_image",
                return_value=str(base_dir / "UC123" / "cover.jpg"),
            ), patch(
                "podtube.services.feed.podgen.Media.populate_duration_from"
            ):
                mock_vq = mock_vq_cls.return_value
                mock_vq.GetVideosFromChannel.return_value = [vid]

                mock_s3 = mock_s3_cls.return_value
                mock_s3.FileExists.return_value = False
                mock_s3.GetProposedNewFileLocation.return_value = (
                    "https://s3.amazonaws.com/test-bucket/UC123/v001.mp3"
                )
                mock_s3.UploadFile.return_value = (
                    "https://s3.amazonaws.com/test-bucket/UC123/v001.mp3"
                )

                stats = run_sync(
                    cfg,
                    dry_run=False,
                    update_timestamp=False,
                    cleanup_local=True,
                )

                self.assertEqual(stats.episodes_downloaded, 1)
                self.assertEqual(stats.feeds_updated, 1)
                self.assertFalse((base_dir / "UC123").exists())

    def test_run_sync_does_not_update_timestamp_when_download_fails(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            cfg = _make_test_config(base_dir)
            ch = Channel(
                {
                    "channel_id": "UC123",
                    "channel_name": "Test Channel",
                    "active": True,
                    "minute_limit": 0,
                    "include_keywords": "",
                    "exclude_keywords": "",
                }
            )
            vid = Video(
                {
                    "id": "v_fail",
                    "snippet": {
                        "channelTitle": "Test Channel",
                        "title": "Blocked Video",
                        "description": "Desc",
                        "publishedAt": "2026-10-20T12:00:00Z",
                        "liveBroadcastContent": "none",
                        "thumbnails": {"high": {"url": "https://example.com/t.jpg"}},
                    },
                    "contentDetails": {"duration": "PT5M"},
                }
            )
            vid.DownloadVideoAsAudio = MagicMock(return_value=False)

            with patch("podtube.pipeline.get_channels", return_value=[ch]), patch(
                "podtube.pipeline.VideoQuery"
            ) as mock_vq_cls, patch("podtube.pipeline.AWSStorage") as mock_s3_cls, patch(
                "podtube.pipeline.update_previous_run"
            ) as mock_update_ts:
                mock_vq_cls.return_value.GetVideosFromChannel.return_value = [vid]
                mock_s3_cls.return_value.FileExists.return_value = False

                stats = run_sync(cfg, dry_run=False, update_timestamp=True)

                self.assertEqual(stats.failed_downloads, 1)
                mock_update_ts.assert_not_called()

    def test_run_sync_skips_rss_livestream_and_over_limit_videos_without_error(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            cfg = _make_test_config(base_dir)
            ch = Channel(
                {
                    "channel_id": "UC123",
                    "channel_name": "Test Channel",
                    "active": True,
                    "minute_limit": 10,
                    "include_keywords": "",
                    "exclude_keywords": "",
                }
            )
            v_live = _make_xml_video("v_live", "Live Stream")
            v_long = _make_xml_video("v_long", "Long Episode")
            v_ok = _make_xml_video("v_ok", "Short Episode")

            def mark_live(proxy_url=None):
                v_live.isValidDownload = 0
                v_live.isLive = True
                v_live.metadataLoaded = True
                return True

            def mark_long(proxy_url=None):
                v_long.duration = 900.0
                v_long.metadataLoaded = True
                return True

            def mark_ok(proxy_url=None):
                v_ok.duration = 300.0
                v_ok.metadataLoaded = True
                return True

            v_live.PopulateMetadata = MagicMock(side_effect=mark_live)
            v_long.PopulateMetadata = MagicMock(side_effect=mark_long)
            v_ok.PopulateMetadata = MagicMock(side_effect=mark_ok)

            with patch("podtube.pipeline.get_channels", return_value=[ch]), patch(
                "podtube.pipeline.VideoQuery"
            ) as mock_vq_cls, patch("podtube.pipeline.AWSStorage") as mock_s3_cls:
                mock_vq_cls.return_value.GetVideosFromChannel.return_value = [
                    v_live,
                    v_long,
                    v_ok,
                ]
                mock_s3_cls.return_value.FileExists.return_value = False

                stats = run_sync(cfg, dry_run=True, update_timestamp=False)

                self.assertEqual([v.ID for v in ch.videoList], ["v_ok"])
                self.assertEqual(stats.channels_with_new_videos, 1)
                self.assertEqual(stats.failed_downloads, 0)
                self.assertEqual(stats.channel_errors, 0)

    def test_run_sync_counts_metadata_error_as_failed_download_and_skips_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            cfg = _make_test_config(base_dir)
            ch = Channel(
                {
                    "channel_id": "UC123",
                    "channel_name": "Test Channel",
                    "active": True,
                    "minute_limit": 0,
                    "include_keywords": "",
                    "exclude_keywords": "",
                }
            )
            v_err = _make_xml_video("v_err", "Blocked Metadata Video")
            v_err.PopulateMetadata = MagicMock(return_value=False)
            v_err.DownloadVideoAsAudio = MagicMock()

            with patch("podtube.pipeline.get_channels", return_value=[ch]), patch(
                "podtube.pipeline.VideoQuery"
            ) as mock_vq_cls, patch("podtube.pipeline.AWSStorage") as mock_s3_cls, patch(
                "podtube.pipeline.update_previous_run"
            ) as mock_update_ts:
                mock_vq_cls.return_value.GetVideosFromChannel.return_value = [v_err]
                mock_s3_cls.return_value.FileExists.return_value = False

                stats = run_sync(cfg, dry_run=False, update_timestamp=True)

                self.assertEqual(stats.failed_downloads, 1)
                v_err.DownloadVideoAsAudio.assert_not_called()
                mock_update_ts.assert_not_called()


if __name__ == "__main__":
    unittest.main()

