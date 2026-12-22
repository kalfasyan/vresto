"""Tests for the two fast display paths: public COGs read in place, and CDSE JP2s downloaded in parallel.

Nothing here touches the network.
"""

import io
import os
import threading
from unittest.mock import patch

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from vresto.services import public_s2, sentinel_stream, tiles
from vresto.services.gdal_env import _GDAL_TUNING_DEFAULTS, apply_gdal_tuning
from vresto.services.overlay_base import reference_grid
from vresto.services.sentinel_stream import SentinelStreamService

HREF = "https://example.test/TCI.tif"


def _scene(path, driver="GTiff", size=1200, overviews=True):
    data = np.random.default_rng(0).integers(1, 255, (3, size, size), dtype="uint8")
    options = {"QUALITY": "100", "REVERSIBLE": "YES"} if driver == "JP2OpenJPEG" else {"tiled": True}
    with rasterio.open(path, "w", driver=driver, height=size, width=size, count=3, dtype="uint8", crs="EPSG:32631", transform=from_origin(600000, 5700000, 10, 10), **options) as dst:
        dst.write(data)
    if overviews and driver == "GTiff":
        with rasterio.open(path, "r+") as dst:
            dst.build_overviews([2, 4])
    return data


class FakeS3:
    """Serves one object by byte range and records how many requests overlap."""

    def __init__(self, body: bytes, truncate: bool = False):
        self.body, self.truncate = body, truncate
        self.ranges, self.active, self.peak = [], 0, 0
        self.lock = threading.Lock()

    def get_object(self, Bucket, Key, Range):  # noqa: N803 - boto3 argument names
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.ranges.append(Range)
        threading.Event().wait(0.01)
        start, end = (int(n) for n in Range.removeprefix("bytes=").split("-"))
        part = self.body[start : end + 1]
        with self.lock:
            self.active -= 1
        return {"Body": io.BytesIO(part[:-1] if self.truncate else part), "ContentRange": f"bytes {start}-{start + len(part) - 1}/{len(self.body)}"}


class TestOpenVisualCog:
    def test_returns_the_remote_path_and_writes_an_empty_grid(self, tmp_path):
        source = tmp_path / "TCI.tif"
        _scene(source)
        reference = tmp_path / "ref.tif"
        with patch.dict(os.environ), patch.object(public_s2, "_vsicurl_url", return_value=str(source)):
            assert public_s2.open_visual_cog(HREF, reference) == str(source)

        with rasterio.open(source) as src, rasterio.open(reference) as ref:
            assert ref.crs == src.crs
            assert tuple(ref.bounds) == pytest.approx(tuple(src.bounds))
            assert ref.res == (60.0, 60.0)
        assert reference.stat().st_size < 20_000
        assert not list(tmp_path.glob("*.part.tif"))

    def test_grid_matches_the_downloaded_preview(self, tmp_path):
        source = tmp_path / "TCI.tif"
        _scene(source)
        reference, preview = tmp_path / "ref.tif", tmp_path / "preview.tif"
        with patch.dict(os.environ), patch.object(public_s2, "_vsicurl_url", return_value=str(source)):
            public_s2.open_visual_cog(HREF, reference)
            public_s2.stream_visual_cog(HREF, preview, "60m")
        assert reference_grid(str(reference)) == reference_grid(str(preview))

    def test_a_file_without_overviews_is_left_to_the_download_path(self, tmp_path):
        source = tmp_path / "TCI.tif"
        _scene(source, overviews=False)
        with patch.dict(os.environ), patch.object(public_s2, "_vsicurl_url", return_value=str(source)):
            assert public_s2.open_visual_cog(HREF, tmp_path / "ref.tif") is None

    def test_unreadable_source_returns_none(self, tmp_path):
        with patch.dict(os.environ), patch.object(public_s2, "_vsicurl_url", return_value=str(tmp_path / "missing.tif")):
            assert public_s2.open_visual_cog(HREF, tmp_path / "ref.tif") is None
        assert not list(tmp_path.iterdir())

    def test_overlays_find_the_grid_but_the_display_cache_does_not(self, tmp_path):
        service = SentinelStreamService(cache_root=tmp_path)
        grid = service._reference_path("31UFS", "20240101")
        grid.write_bytes(b"x")
        assert service.find_any_cached_tci("31UFS", "20240101") == str(grid)
        assert service.get_cached_tci_path("31UFS", "20240101", "60m") is None


class TestRemoteTileSource:
    def test_only_https_vsicurl_or_existing_files_are_accepted(self, tmp_path):
        local = tmp_path / "a.tif"
        local.write_bytes(b"x")
        assert tiles._is_readable_source(str(local))
        assert tiles._is_readable_source(f"/vsicurl/{HREF}")
        assert not tiles._is_readable_source("/vsicurl/http://169.254.169.254/x.tif")
        assert not tiles._is_readable_source(str(tmp_path / "missing.tif"))

    def test_tuning_keeps_user_values(self):
        with patch.dict(os.environ, {"GDAL_CACHEMAX": "64"}, clear=True):
            apply_gdal_tuning()
            assert os.environ["GDAL_CACHEMAX"] == "64"
            assert os.environ["VSI_CACHE"] == _GDAL_TUNING_DEFAULTS["VSI_CACHE"]


class TestParallelDownload:
    def test_parts_are_joined_in_order_within_the_connection_limit(self):
        body = os.urandom(10_500)
        client = FakeS3(body)
        with patch.object(sentinel_stream, "_DOWNLOAD_PART_BYTES", 1000):
            assert sentinel_stream._download_object(client, "eodata", "k") == body
        assert len(client.ranges) == 11
        assert client.peak <= 4

    def test_a_small_object_takes_one_request(self):
        client = FakeS3(b"abc")
        assert sentinel_stream._download_object(client, "eodata", "k") == b"abc"
        assert len(client.ranges) == 1

    def test_a_short_read_is_an_error(self):
        with pytest.raises(OSError, match="Incomplete"):
            sentinel_stream._download_object(FakeS3(b"abcdef", truncate=True), "eodata", "k")

    def test_stream_tci_writes_the_decoded_pixels(self, tmp_path):
        jp2 = tmp_path / "TCI.jp2"
        data = _scene(jp2, driver="JP2OpenJPEG", size=600)
        service = SentinelStreamService(cache_root=tmp_path / "cache")
        with patch.dict(os.environ), patch.object(sentinel_stream, "_cdse_s3_client", return_value=FakeS3(jp2.read_bytes())):
            cached = service.stream_tci("s3://eodata/x.SAFE/", "31UFS", "20240101", "/vsis3/eodata/x/TCI.jp2")
        with rasterio.open(cached) as src:
            np.testing.assert_array_equal(src.read(), data)
            assert src.overviews(1) == [2, 4, 8]
        assert [p.name for p in service.cache_root.iterdir()] == ["31UFS_20240101_60m_tci.tif"]

    def test_failed_download_falls_back_to_vsis3(self, tmp_path):
        service = SentinelStreamService(cache_root=tmp_path)
        with patch.object(sentinel_stream, "_cdse_s3_client", side_effect=RuntimeError("offline")), service._local_copy("/vsis3/eodata/x/TCI.jp2") as path:
            assert path == "/vsis3/eodata/x/TCI.jp2"


@pytest.mark.parametrize("satellite", ["S2A", "S2B", "S2C"])
def test_fast_tci_lookup_covers_every_satellite(satellite):
    prefix = f"Sentinel-2/MSI/L2A/2026/06/28/{satellite}_MSIL2A_20260628T090551_N0512_R050_T34TGK_20260628T124815.SAFE/"
    assert SentinelStreamService._extract_product_datetime(prefix) == "20260628T090551"
