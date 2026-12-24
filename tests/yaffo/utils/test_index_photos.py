import subprocess
import tempfile
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pytest
import numpy as np
from PIL import Image
import piexif

from yaffo.lib.db.models import Face, MediaItem, MediaLabel, PersonFace, Tag
from yaffo.lib.indexing.index_photos import (
    get_photo_files,
    save_face_thumbnail,
    convert_to_degrees,
    get_exif_data_batch,
    get_exif_data_with_exiftool,
    get_signed_gps_from_exiftool,
    get_gps_coordinates,
    get_exif_tags,
    device_from_exif,
    index_photo,
    delete_orphaned_media_items,
    delete_media_items_by_paths,
    delete_media_items_under_dir,
)
from yaffo.lib.faces.face_analysis import DetectedFace, detection_settings_from_config

from yaffo.lib.media.image import image_from_path, upright_image_from_path

DETECTION = detection_settings_from_config(None)


class TestDeviceFromExif:
    def test_model_already_includes_make_not_repeated(self):
        assert device_from_exif({"EXIF:Make": "Canon", "EXIF:Model": "Canon EOS 5D Mark III"}) == "Canon EOS 5D Mark III"

    def test_make_and_model_joined(self):
        assert device_from_exif({"EXIF:Make": "FUJIFILM", "EXIF:Model": "X-T200"}) == "FUJIFILM X-T200"

    def test_bare_keys_without_group_prefix(self):
        assert device_from_exif({"Make": "Apple", "Model": "iPhone 6"}) == "Apple iPhone 6"

    def test_only_make(self):
        assert device_from_exif({"EXIF:Make": "GoPro"}) == "GoPro"

    def test_only_model(self):
        assert device_from_exif({"EXIF:Model": "X-T200"}) == "X-T200"

    def test_neither(self):
        assert device_from_exif({"EXIF:ISO": "100"}) is None

    def test_empty_values_ignored(self):
        assert device_from_exif({"EXIF:Make": "", "EXIF:Model": ""}) is None


def test_index_photo_continues_when_face_detection_fails(monkeypatch, tmp_path):
    photo_path = tmp_path / "photo.jpg"
    photo_path.write_bytes(b"fake")

    # A real PIL image, not a stand-in: index_photo reads its EXIF orientation and
    # transposes it before detection.
    monkeypatch.setattr("yaffo.lib.indexing.index_photos.image_from_path",
                        lambda path: Image.new("RGB", (10, 10)))
    monkeypatch.setattr("yaffo.lib.indexing.index_photos.image_to_numpy", lambda image: np.zeros((10, 10, 3), dtype=np.uint8))
    monkeypatch.setattr("yaffo.lib.indexing.index_photos.get_gps_coordinates", lambda image: (None, None, None))
    monkeypatch.setattr(
        "yaffo.lib.indexing.index_photos.get_photo_date_info",
        lambda path, exif_data: SimpleNamespace(date=None, year=2024, month=6),
    )
    monkeypatch.setattr(
        "yaffo.lib.indexing.index_photos.detect_faces",
        lambda image, detection: (_ for _ in ()).throw(RuntimeError("model missing")),
    )

    result = index_photo(photo_path, tmp_path / "thumbs", DETECTION, None)

    assert result is not None
    assert result["faces_data"] == []
    assert result["year"] == 2024


def test_index_photo_detects_on_the_upright_image_and_records_the_orientation(monkeypatch, tmp_path):
    """A browser rotates by EXIF; detection has to see the same picture it does.

    A box found on the raw buffer of a quarter-turned photo points somewhere else
    once the browser draws it upright — so index_photo transposes first. The tag is
    still recorded, for search.
    """
    photo_path = tmp_path / "sideways.jpg"
    exif = Image.Exif()
    exif[274] = 6  # rotate 90 CW: 40x20 landscape on disk, 20x40 upright on screen
    Image.new("RGB", (40, 20), "white").save(photo_path, exif=exif)

    monkeypatch.setattr(
        "yaffo.lib.indexing.index_photos.get_photo_date_info",
        lambda path, exif_data: SimpleNamespace(date=None, year=2024, month=6),
    )
    seen = {}

    def record_shape(image, detection):
        seen["shape"] = image.shape
        return []

    monkeypatch.setattr("yaffo.lib.indexing.index_photos.detect_faces", record_shape)

    result = index_photo(photo_path, tmp_path / "thumbs", DETECTION, None)

    assert result["orientation"] == 6
    # (height, width, channels) — upright, so the raw 40x20 arrives as 20 wide x 40 tall.
    assert seen["shape"] == (40, 20, 3)


@pytest.fixture
def test_image_path():
    return Path(__file__).parent / "test_data" / "jpg" / "Canon_40D.jpg"


@pytest.fixture
def temp_dir():
    """Create a temporary directory for test outputs."""
    temp = tempfile.mkdtemp()
    yield Path(temp)
    shutil.rmtree(temp)


@pytest.fixture
def sample_photo_dir(temp_dir):
    """Create a sample directory structure with photo files."""
    photo_dir = temp_dir / "photos"
    photo_dir.mkdir()

    # Create some test files
    (photo_dir / "photo1.jpg").touch()
    (photo_dir / "photo2.JPEG").touch()
    (photo_dir / "photo3.png").touch()
    (photo_dir / "photo4.heic").touch()
    (photo_dir / ".hidden.jpg").touch()  # Should be excluded
    (photo_dir / "document.txt").touch()  # Should be excluded

    # Create subdirectory with photos
    subdir = photo_dir / "subdir"
    subdir.mkdir()
    (subdir / "photo5.jpg").touch()

    return photo_dir


@pytest.fixture
def test_image_with_exif(temp_dir):
    """Create a test JPEG image with EXIF data."""
    img_path = temp_dir / "test_with_exif.jpg"
    img = Image.new('RGB', (100, 100), color='red')

    # Create EXIF data with GPS coordinates
    exif_dict = {
        "0th": {
            piexif.ImageIFD.Make: b"TestCamera",
            piexif.ImageIFD.Model: b"TestModel",
            piexif.ImageIFD.DateTime: b"2024:01:15 10:30:00"
        },
        "Exif": {
            piexif.ExifIFD.DateTimeOriginal: b"2024:01:15 10:30:00",
            piexif.ExifIFD.DateTimeDigitized: b"2024:01:15 10:30:00",
            piexif.ExifIFD.LensModel: b"TestLens"
        },
        "GPS": {
            piexif.GPSIFD.GPSLatitude: ((40, 1), (42, 1), (51, 1)),
            piexif.GPSIFD.GPSLatitudeRef: b'N',
            piexif.GPSIFD.GPSLongitude: ((74, 1), (0, 1), (21, 1)),
            piexif.GPSIFD.GPSLongitudeRef: b'W'
        }
    }

    exif_bytes = piexif.dump(exif_dict)
    img.save(img_path, "JPEG", exif=exif_bytes)

    return img_path


@pytest.fixture
def mock_db_session():
    """Create a mock database session."""
    session = Mock()
    session.query = Mock()
    session.add = Mock()
    session.commit = Mock()
    session.flush = Mock()
    return session


class TestGetPhotoFiles:
    def test_get_photo_files_finds_all_photos(self, sample_photo_dir):
        files = get_photo_files(sample_photo_dir)

        # Should find 5 photos (4 in root, 1 in subdir), excluding .hidden.jpg and document.txt
        assert len(files) == 5

        # Check that all files have photo extensions
        for file in files:
            assert file.suffix.lower() in {'.jpg', '.jpeg', '.png', '.heic'}

    def test_get_photo_files_excludes_hidden(self, sample_photo_dir):
        files = get_photo_files(sample_photo_dir)

        # Hidden files should be excluded
        hidden_files = [f for f in files if f.name.startswith('.')]
        assert len(hidden_files) == 0

    def test_get_photo_files_empty_directory(self, temp_dir):
        empty_dir = temp_dir / "empty"
        empty_dir.mkdir()

        files = get_photo_files(empty_dir)
        assert len(files) == 0

    def test_get_photo_files_recursive(self, sample_photo_dir):
        files = get_photo_files(sample_photo_dir)

        # Should find files in subdirectories
        subdir_files = [f for f in files if "subdir" in str(f)]
        assert len(subdir_files) == 1


class TestSaveFaceThumbnail:
    def test_save_face_thumbnail_creates_file(self, test_image_path, temp_dir):
        if not test_image_path.exists():
            pytest.skip("test.jpg not provided yet")

        # Mock face location (top, right, bottom, left)
        face_location = (50, 150, 150, 50)

        thumb_path = save_face_thumbnail(
            upright_image_from_path(test_image_path), test_image_path.stem, 0, temp_dir, face_location)

        assert thumb_path.exists()
        assert thumb_path.suffix == '.jpg'
        assert thumb_path.parent == temp_dir
        assert "face_" in thumb_path.name

    def test_save_face_thumbnail_correct_dimensions(self, test_image_path, temp_dir):
        if not test_image_path.exists():
            pytest.skip("test.jpg not provided yet")

        face_location = (50, 150, 150, 50)
        thumb_path = save_face_thumbnail(
            upright_image_from_path(test_image_path), test_image_path.stem, 0, temp_dir, face_location)

        # Check thumbnail dimensions (should be max 150x150)
        img = Image.open(thumb_path)
        assert img.width <= 150
        assert img.height <= 150

    def test_save_face_thumbnail_unique_names(self, test_image_path, temp_dir):
        if not test_image_path.exists():
            pytest.skip("test.jpg not provided yet")

        face_location = (50, 150, 150, 50)

        thumb1 = save_face_thumbnail(
            upright_image_from_path(test_image_path), test_image_path.stem, 0, temp_dir, face_location)
        thumb2 = save_face_thumbnail(
            upright_image_from_path(test_image_path), test_image_path.stem, 1, temp_dir, face_location)

        # Should create unique filenames
        assert thumb1 != thumb2


class TestConvertToDegrees:
    def test_convert_to_degrees_basic(self):
        # 40 degrees, 42 minutes, 51 seconds = 40.7141666...
        value = ((40, 1), (42, 1), (51, 1))
        result = convert_to_degrees(value)

        assert abs(result - 40.7141666) < 0.0001

    def test_convert_to_degrees_fractional(self):
        # Test with fractional values
        value = ((40, 2), (30, 2), (0, 1))
        result = convert_to_degrees(value)

        # 40/2 + 30/(2*60) + 0 = 20 + 0.25 = 20.25
        assert abs(result - 20.25) < 0.0001

    def test_convert_to_degrees_zero(self):
        value = ((0, 1), (0, 1), (0, 1))
        result = convert_to_degrees(value)

        assert result == 0.0


class TestGetGpsCoordinates:
    def test_get_gps_coordinates_valid_data(self, test_image_with_exif):
        img = Image.open(test_image_with_exif)

        latitude, longitude, location_name = get_gps_coordinates(img)

        # Expected: 40°42'51"N = ~40.7141666
        # Expected: 74°0'21"W = ~-74.0058333
        assert latitude is not None
        assert longitude is not None
        assert abs(latitude - 40.7141666) < 0.0001
        assert abs(longitude - (-74.0058333)) < 0.0001

    def test_get_gps_coordinates_no_exif(self, temp_dir):
        # Create image without EXIF
        img_path = temp_dir / "no_exif.jpg"
        img = Image.new('RGB', (100, 100), color='blue')
        img.save(img_path, "JPEG")

        img = Image.open(img_path)
        latitude, longitude, location_name = get_gps_coordinates(img)

        assert latitude is None
        assert longitude is None
        assert location_name is None

    def test_get_gps_coordinates_no_gps_data(self, temp_dir):
        # Create image with EXIF but no GPS
        img_path = temp_dir / "no_gps.jpg"
        img = Image.new('RGB', (100, 100), color='green')

        exif_dict = {
            "0th": {piexif.ImageIFD.Make: b"TestCamera"},
            "Exif": {}
        }

        exif_bytes = piexif.dump(exif_dict)
        img.save(img_path, "JPEG", exif=exif_bytes)

        img = Image.open(img_path)
        latitude, longitude, location_name = get_gps_coordinates(img)

        assert latitude is None
        assert longitude is None


class TestGetSignedGpsFromExiftool:
    """exiftool's -n flag reports EXIF:GPS* as unsigned magnitudes; the
    hemisphere lives in the ...Ref tag. Composite:GPS* is already signed.
    """

    def test_western_longitude_is_negative(self):
        # Regression: 90.482583 W was stored as +90.48 (wrong hemisphere).
        exif_data = {
            "EXIF:GPSLatitude": 38.775258,
            "EXIF:GPSLatitudeRef": "N",
            "EXIF:GPSLongitude": 90.482583,
            "EXIF:GPSLongitudeRef": "W",
        }

        latitude, longitude = get_signed_gps_from_exiftool(exif_data)

        assert latitude == 38.775258
        assert longitude == -90.482583

    def test_southern_latitude_is_negative(self):
        exif_data = {
            "EXIF:GPSLatitude": 33.8688,
            "EXIF:GPSLatitudeRef": "S",
            "EXIF:GPSLongitude": 151.2093,
            "EXIF:GPSLongitudeRef": "E",
        }

        latitude, longitude = get_signed_gps_from_exiftool(exif_data)

        assert latitude == -33.8688
        assert longitude == 151.2093

    def test_prefers_signed_composite_tags(self):
        # Composite is already signed; EXIF magnitude + ref must agree, and the
        # signed Composite value should win when present.
        exif_data = {
            "EXIF:GPSLatitude": 38.775258,
            "EXIF:GPSLatitudeRef": "N",
            "EXIF:GPSLongitude": 90.482583,
            "EXIF:GPSLongitudeRef": "W",
            "Composite:GPSLatitude": 38.775258,
            "Composite:GPSLongitude": -90.482583,
        }

        latitude, longitude = get_signed_gps_from_exiftool(exif_data)

        assert latitude == 38.775258
        assert longitude == -90.482583

    def test_missing_gps_returns_none(self):
        latitude, longitude = get_signed_gps_from_exiftool({"EXIF:Make": "Canon"})

        assert latitude is None
        assert longitude is None


class TestGetExifTags:
    def test_get_exif_tags_valid_data(self, test_image_with_exif):
        img = Image.open(test_image_with_exif)
        tags = get_exif_tags(img)

        assert isinstance(tags, list)
        assert len(tags) > 0

        # Check tag structure
        for tag in tags:
            assert 'tag_name' in tag
            assert 'tag_value' in tag
            assert isinstance(tag['tag_name'], str)
            assert isinstance(tag['tag_value'], str)

    def test_get_exif_tags_excludes_datetime(self, test_image_with_exif):
        img = Image.open(test_image_with_exif)
        tags = get_exif_tags(img)

        # DateTime tags should be excluded
        datetime_tags = [t for t in tags if 'DateTime' in t['tag_name']]
        assert len(datetime_tags) == 0

    def test_get_exif_tags_no_exif(self, temp_dir):
        img_path = temp_dir / "no_tags.jpg"
        img = Image.new('RGB', (100, 100), color='yellow')
        img.save(img_path, "JPEG")

        img = Image.open(img_path)
        tags = get_exif_tags(img)

        assert isinstance(tags, list)
        assert len(tags) == 0

class TestIndexPhoto:
    @patch('yaffo.lib.indexing.index_photos.detect_faces')
    @patch('yaffo.lib.indexing.index_photos.save_face_thumbnail')
    def test_index_photo_no_faces(self, mock_save_thumb, mock_detect, test_image_with_exif, temp_dir):
        # No faces detected
        mock_detect.return_value = []

        result = index_photo(
            test_image_with_exif, temp_dir, DETECTION, get_exif_data_with_exiftool(test_image_with_exif))

        assert result is not None
        assert 'latitude' in result
        assert 'longitude' in result
        assert 'device' in result
        assert 'faces_data' in result
        assert len(result['faces_data']) == 0

    @patch('yaffo.lib.indexing.index_photos.detect_faces')
    @patch('yaffo.lib.indexing.index_photos.save_face_thumbnail')
    def test_index_photo_with_faces(self, mock_save_thumb, mock_detect, test_image_with_exif, temp_dir):
        # One detected face (boxes in top/right/bottom/left, 512-d ArcFace embedding)
        mock_detect.return_value = [DetectedFace(
            location_top=50, location_right=150, location_bottom=150, location_left=50,
            embedding=np.array([0.1] * 512, dtype=np.float32),
        )]
        mock_save_thumb.return_value = temp_dir / "face_thumb.jpg"

        result = index_photo(
            test_image_with_exif, temp_dir, DETECTION, get_exif_data_with_exiftool(test_image_with_exif))

        assert result is not None
        assert len(result['faces_data']) == 1

        face = result['faces_data'][0]
        assert 'embedding' in face
        assert 'location_top' in face
        assert 'location_right' in face
        assert 'location_bottom' in face
        assert 'location_left' in face
        assert face['location_top'] == 50
        assert face['location_right'] == 150

    def test_index_photo_extracts_gps(self, test_image_with_exif, temp_dir):
        with patch('yaffo.lib.indexing.index_photos.detect_faces') as mock_detect:
            mock_detect.return_value = []

            result = index_photo(
            test_image_with_exif, temp_dir, DETECTION, get_exif_data_with_exiftool(test_image_with_exif))

            assert result is not None
            assert result['latitude'] is not None
            assert result['longitude'] is not None


class TestRealFileHemispheres:
    """Real-file GPS parsing through index_photo (the exiftool path).

    DSCN0010.jpg sits at 43.467448 N, 11.885127 E. The *_NW/_SE/_SW copies
    flip only the GPS reference tags so each hemisphere combination is covered;
    they guard the W/S sign bug that DSCN0010.jpg (N/E only) could not catch.
    """

    @pytest.fixture
    def gps_dir(self) -> Path:
        return Path(__file__).parent / "test_data" / "jpg" / "gps"

    @pytest.mark.parametrize("filename, expected_lat, expected_lon", [
        ("DSCN0010.jpg", 43.467448, 11.885127),
        ("DSCN0010_NW.jpg", 43.467448, -11.885127),
        ("DSCN0010_SE.jpg", -43.467448, 11.885127),
        ("DSCN0010_SW.jpg", -43.467448, -11.885127),
    ])
    @patch('yaffo.lib.indexing.index_photos.detect_faces')
    def test_index_photo_signs_coordinates_by_hemisphere(
        self, mock_detect, gps_dir, temp_dir, filename, expected_lat, expected_lon
    ):
        mock_detect.return_value = []

        result = index_photo(
            gps_dir / filename, temp_dir, DETECTION, get_exif_data_with_exiftool(gps_dir / filename))

        assert result is not None
        assert abs(result['latitude'] - expected_lat) < 0.0001
        assert abs(result['longitude'] - expected_lon) < 0.0001


class TestDeleteOrphanedPhotos:
    # Queuing removal from sync targets has its own tests (tests/yaffo/sync); here the
    # mocked session only answers the delete's own queries.
    @patch('yaffo.lib.indexing.index_photos.announce_deleted')
    @patch('yaffo.lib.indexing.index_photos.queue_target_removals', return_value=[])
    def test_delete_orphaned_photos_success(self, mock_queue, mock_announce, mock_db_session):
        media_item_ids = [1, 2, 3]

        # Mock the query chains
        mock_face_query = Mock()
        mock_tag_query = Mock()
        mock_photo_query = Mock()
        mock_dependent_query = Mock()

        mock_face_query.filter.return_value.all.return_value = []  # no thumbnails to unlink
        mock_face_query.filter.return_value.delete.return_value = 5
        mock_tag_query.filter.return_value.delete.return_value = 2
        mock_photo_query.filter.return_value.delete.return_value = 3

        # Setup query to return appropriate mocks (identity, since columns
        # overload == to build SQL clauses rather than booleans)
        def query_side_effect(model):
            if model is Face.full_file_path or model is Face:
                return mock_face_query
            elif model is Tag:
                return mock_tag_query
            elif model is MediaItem:
                return mock_photo_query
            elif model is MediaLabel or model is PersonFace:
                return mock_dependent_query

        mock_db_session.query.side_effect = query_side_effect

        deleted = delete_orphaned_media_items(mock_db_session, media_item_ids)

        assert deleted == 3
        mock_db_session.commit.assert_called_once()
        mock_queue.assert_called_once_with(mock_db_session, media_item_ids)
        mock_announce.assert_called_once_with(media_item_ids, [])

    def test_delete_orphaned_photos_empty_list(self, mock_db_session):
        deleted = delete_orphaned_media_items(mock_db_session, [])

        assert deleted == 0
        mock_db_session.query.assert_not_called()


class TestDeletePhotosByPaths:
    @patch('yaffo.lib.indexing.index_photos.delete_orphaned_media_items')
    def test_resolves_paths_to_ids(self, mock_delete, mock_db_session):
        mock_db_session.query.return_value.filter.return_value.all.return_value = [(1,), (2,)]
        mock_delete.return_value = 2

        result = delete_media_items_by_paths(mock_db_session, ['/m/a.jpg', '/m/b.jpg'])

        mock_delete.assert_called_once_with(mock_db_session, [1, 2])
        assert result == 2

    def test_empty_paths_short_circuits(self, mock_db_session):
        assert delete_media_items_by_paths(mock_db_session, []) == 0
        mock_db_session.query.assert_not_called()


class TestDeletePhotosUnderDir:
    @patch('yaffo.lib.indexing.index_photos.delete_orphaned_media_items')
    def test_selects_only_photos_under_directory(self, mock_delete, mock_db_session):
        rows = [
            (1, '/media/organized/2020/a.jpg'),
            (2, '/media/organized/2020/sub/b.jpg'),
            (3, '/media/organized/2021/c.jpg'),          # different directory
            (4, '/media/organized/2020-backup/d.jpg'),   # sibling prefix must NOT match
        ]
        mock_db_session.query.return_value.all.return_value = rows
        mock_delete.return_value = 2

        result = delete_media_items_under_dir(mock_db_session, '/media/organized/2020')

        mock_delete.assert_called_once_with(mock_db_session, [1, 2])
        assert result == 2

    @patch('yaffo.lib.indexing.index_photos.delete_orphaned_media_items')
    def test_no_matches_deletes_nothing(self, mock_delete, mock_db_session):
        mock_db_session.query.return_value.all.return_value = [
            (1, '/media/organized/2021/a.jpg'),
        ]
        mock_delete.return_value = 0

        result = delete_media_items_under_dir(mock_db_session, '/media/organized/2020')

        mock_delete.assert_called_once_with(mock_db_session, [])
        assert result == 0


class TestGetExifDataWithExiftool:
    @patch('yaffo.lib.indexing.index_photos.subprocess.run')
    @patch('yaffo.lib.indexing.index_photos._EXIFTOOL_PATH', '/usr/bin/exiftool')
    def test_get_exif_data_success(self, mock_run):
        test_path = Path("/test/photo.jpg")

        mock_result = Mock()
        mock_result.returncode = 0
        mock_result.stdout = '[{"Make": "Canon", "Model": "EOS 5D"}]'
        mock_run.return_value = mock_result

        result = get_exif_data_with_exiftool(test_path)

        assert result is not None
        assert result['Make'] == 'Canon'
        assert result['Model'] == 'EOS 5D'

    @patch('yaffo.lib.indexing.index_photos._EXIFTOOL_PATH', None)
    def test_get_exif_data_no_exiftool(self):
        test_path = Path("/test/photo.jpg")

        result = get_exif_data_with_exiftool(test_path)

        assert result is None

    @patch('yaffo.lib.indexing.index_photos.subprocess.run')
    @patch('yaffo.lib.indexing.index_photos._EXIFTOOL_PATH', '/usr/bin/exiftool')
    def test_get_exif_data_error(self, mock_run):
        test_path = Path("/test/photo.jpg")

        mock_result = Mock()
        mock_result.returncode = 1
        mock_run.return_value = mock_result

        result = get_exif_data_with_exiftool(test_path)

        assert result is None


class TestDSCN0010RealFile:
    """Tests using the real test file DSCN0010.jpg with known EXIF data.

    File: tests/yaffo/utils/test_data/jpg/gps/DSCN0010.jpg
    Camera: Nikon COOLPIX P6000
    DateTimeOriginal: 2008:10:22 16:28:39
    GPS: 43°28'2.814"N, 11°53'6.456"E (Tuscany, Italy)
    MaxApertureValue: 2.9 (stored as 29/10)
    """

    @pytest.fixture
    def dscn0010_path(self) -> Path:
        return Path(__file__).parent / "test_data" / "jpg" / "gps" / "DSCN0010.jpg"

    def test_extracts_gps_coordinates(self, dscn0010_path: Path):
        """Should extract correct GPS coordinates from DSCN0010.jpg.

        Expected coordinates: 43°28'2.814"N, 11°53'6.456"E
        Decimal: ~43.467448, ~11.885127
        """
        img = Image.open(dscn0010_path)
        latitude, longitude, location_name = get_gps_coordinates(img)

        assert latitude is not None
        assert longitude is not None
        assert abs(latitude - 43.467448) < 0.0001
        assert abs(longitude - 11.885127) < 0.0001

    def test_gps_latitude_is_north(self, dscn0010_path: Path):
        """GPS latitude should be positive (Northern hemisphere)."""
        img = Image.open(dscn0010_path)
        latitude, longitude, _ = get_gps_coordinates(img)

        assert latitude > 0

    def test_gps_longitude_is_east(self, dscn0010_path: Path):
        """GPS longitude should be positive (Eastern hemisphere)."""
        img = Image.open(dscn0010_path)
        latitude, longitude, _ = get_gps_coordinates(img)

        assert longitude > 0

    def test_extracts_max_aperture_value_tag(self, dscn0010_path: Path):
        """Should extract MaxApertureValue tag (2.9) from EXIF tags."""
        img = Image.open(dscn0010_path)
        tags = get_exif_tags(img)

        tag_names = [t['tag_name'] for t in tags]
        assert 'MaxApertureValue' in tag_names

        max_aperture_tag = next(t for t in tags if t['tag_name'] == 'MaxApertureValue')
        assert max_aperture_tag['tag_value'] == '2.9'

    def test_extracts_camera_make_model(self, dscn0010_path: Path):
        """Should extract camera Make and Model from EXIF tags."""
        img = Image.open(dscn0010_path)
        tags = get_exif_tags(img)

        tag_dict = {t['tag_name']: t['tag_value'] for t in tags}

        assert 'Make' in tag_dict
        assert 'Model' in tag_dict
        assert tag_dict['Make'] == 'NIKON'
        assert tag_dict['Model'] == 'COOLPIX P6000'

    def test_extracts_focal_length(self, dscn0010_path: Path):
        """Should extract FocalLength from EXIF tags."""
        img = Image.open(dscn0010_path)
        tags = get_exif_tags(img)

        tag_dict = {t['tag_name']: t['tag_value'] for t in tags}

        assert 'FocalLength' in tag_dict
        assert float(tag_dict['FocalLength']) == 24.0

    def test_extracts_iso(self, dscn0010_path: Path):
        """Should extract ISOSpeedRatings from EXIF tags."""
        img = Image.open(dscn0010_path)
        tags = get_exif_tags(img)

        tag_dict = {t['tag_name']: t['tag_value'] for t in tags}

        assert 'ISOSpeedRatings' in tag_dict
        assert tag_dict['ISOSpeedRatings'] == '64'

    @patch('yaffo.lib.indexing.index_photos.detect_faces')
    def test_index_photo_extracts_all_metadata(self, mock_detect, dscn0010_path: Path, temp_dir):
        """index_photo should extract date, GPS, and the capture device from DSCN0010.jpg."""
        mock_detect.return_value = []

        result = index_photo(
            dscn0010_path, temp_dir, DETECTION, get_exif_data_with_exiftool(dscn0010_path))

        assert result is not None
        assert result['latitude'] is not None
        assert result['longitude'] is not None
        assert abs(result['latitude'] - 43.467448) < 0.0001
        assert abs(result['longitude'] - 11.885127) < 0.0001

        assert result['date_taken'] is not None
        assert '2008-10-22' in result['date_taken']

        # Make/Model promoted to a single device string (Make + Model, not repeated)
        assert result['device'] == 'NIKON COOLPIX P6000'

class TestOrphanedThumbnailsKeepPosters:
    """get_orphaned_thumbnails must treat video poster frames as referenced (they
    live in thumbnail_dir but aren't tied to any Face), or cleanup would delete them."""

    def _session(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from yaffo.lib.db import db
        engine = create_engine("sqlite:///:memory:")
        db.metadata.create_all(engine)
        return Session(engine)

    def test_poster_is_not_orphaned_but_stray_file_is(self, tmp_path):
        from yaffo.lib.db.models import MediaItem, Face, MEDIA_TYPE_VIDEO
        from yaffo.lib.indexing.index_photos import get_orphaned_thumbnails

        poster = tmp_path / "poster_abc.jpg"
        poster.write_bytes(b"\xff\xd8\xff")
        face_crop = tmp_path / "face_x_0_1234.jpg"
        face_crop.write_bytes(b"\xff\xd8\xff")
        stray = tmp_path / "stray.jpg"
        stray.write_bytes(b"\xff\xd8\xff")

        session = self._session()
        session.add(MediaItem(full_file_path="/lib/clip.mov",
                              media_type=MEDIA_TYPE_VIDEO, poster_path=str(poster)))
        session.add(Face(full_file_path=str(face_crop)))
        session.commit()

        orphaned = get_orphaned_thumbnails(session, tmp_path)

        assert poster not in orphaned
        assert face_crop not in orphaned
        assert stray in orphaned


def test_clearing_faces_takes_their_person_assignments_with_them(tmp_path):
    """Re-indexing deletes a photo's faces and detects new ones, so the assignments on
    the old faces have nothing left to point at.

    people_face declares ON DELETE CASCADE, but SQLite only honours that with PRAGMA
    foreign_keys=ON, which this app doesn't set — so the rows have to go explicitly,
    or they'd outlive their faces and dangle."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from yaffo.lib.db import db
    from yaffo.lib.db.models import Face, MediaItem, Person, PersonFace
    from yaffo.lib.indexing.index_photos import clear_faces_for_media_items

    engine = create_engine(f"sqlite:///{tmp_path / 'faces.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        media_item = MediaItem(full_file_path="/photos/assigned.jpg")
        person = Person(name="Ada")
        session.add_all([media_item, person])
        session.flush()
        face = Face(media_item_id=media_item.id, full_file_path="/thumbs/face.jpg")
        session.add(face)
        session.flush()
        session.add(PersonFace(person_id=person.id, face_id=face.id))
        session.commit()

        thumbnails = clear_faces_for_media_items(session, [media_item.id])
        session.commit()

        assert thumbnails == ["/thumbs/face.jpg"]  # the caller unlinks these after committing
        assert session.query(Face).count() == 0
        assert session.query(PersonFace).count() == 0
        assert session.query(Person).count() == 1  # the person survives, just unlinked


def test_reset_for_reindex_returns_items_to_imported_and_strips_their_faces(tmp_path):
    """A reindex resets the row up front rather than leaving it INDEXED with stale faces
    until the queued job gets to it — the photo reads as un-indexed, and shows no boxes
    or names from a detection pass that's about to be replaced."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from yaffo.lib.db import db
    from yaffo.lib.db.models import (
        Face, MediaItem, Person, PersonFace, MEDIA_STATUS_IMPORTED, MEDIA_STATUS_INDEXED,
    )
    from yaffo.lib.indexing.index_photos import reset_media_items_for_reindex

    engine = create_engine(f"sqlite:///{tmp_path / 'reset.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        target = MediaItem(full_file_path="/photos/a.jpg", status=MEDIA_STATUS_INDEXED)
        untouched = MediaItem(full_file_path="/photos/b.jpg", status=MEDIA_STATUS_INDEXED)
        person = Person(name="Ada")
        session.add_all([target, untouched, person])
        session.flush()
        face = Face(media_item_id=target.id, full_file_path="/thumbs/a_face.jpg")
        other_face = Face(media_item_id=untouched.id, full_file_path="/thumbs/b_face.jpg")
        session.add_all([face, other_face])
        session.flush()
        session.add(PersonFace(person_id=person.id, face_id=face.id))
        session.commit()

        reset = reset_media_items_for_reindex(session, [target.id])
        session.commit()

        assert session.get(MediaItem, target.id).status == MEDIA_STATUS_IMPORTED
        assert session.get(MediaItem, untouched.id).status == MEDIA_STATUS_INDEXED  # untouched
        assert session.query(Face).filter_by(media_item_id=target.id).count() == 0
        assert session.query(Face).filter_by(media_item_id=untouched.id).count() == 1
        assert session.query(PersonFace).count() == 0  # the assignment went with the face
        assert session.query(Person).count() == 1      # the person did not

        # Handed back for the caller to finish after committing.
        assert reset.thumbnails == ["/thumbs/a_face.jpg"]
        assert reset.person_ids == [person.id]  # their gallery was built from a face that's gone


def test_reset_for_reindex_is_a_no_op_for_an_empty_list(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from yaffo.lib.db import db
    from yaffo.lib.indexing.index_photos import reset_media_items_for_reindex

    engine = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        reset = reset_media_items_for_reindex(session, [])

    assert reset.thumbnails == []
    assert reset.person_ids == []


class TestExifBatch:
    DATA = Path(__file__).parent / "test_data" / "jpg"

    def test_matches_the_single_file_read_for_good_bad_and_missing_files(self, tmp_path):
        """The bad files matter most: index_photo falls back to PIL when a file reads
        as None, so the batch must say None exactly when the single read does."""
        not_an_image = tmp_path / "text.jpg"
        not_an_image.write_text("not an image")
        empty = tmp_path / "empty.jpg"
        empty.touch()
        unicode_name = tmp_path / "Zoë's café 日本.jpg"
        unicode_name.write_bytes((self.DATA / "Canon_40D.jpg").read_bytes())
        paths = [
            self.DATA / "gps" / "DSCN0010.jpg", not_an_image, tmp_path / "missing.jpg",
            unicode_name, empty, *sorted((self.DATA / "invalid").glob("*.jpg"))[:4],
        ]

        batch = get_exif_data_batch(paths)

        def comparable(data):
            # Access time moves whenever a file is read, including by this test.
            return data and {k: v for k, v in data.items() if k != "File:FileAccessDate"}

        assert list(batch) == paths
        assert batch[paths[0]] and batch[unicode_name]
        assert batch[tmp_path / "missing.jpg"] is None
        for path in paths:
            assert comparable(batch[path]) == comparable(get_exif_data_with_exiftool(path)), path

    def test_reads_good_files_with_a_single_process(self):
        paths = sorted((self.DATA / "gps").glob("DSCN0010*.jpg"))
        with patch("yaffo.lib.indexing.index_photos.subprocess.run", wraps=subprocess.run) as run:
            batch = get_exif_data_batch(paths)
        assert run.call_count == 1
        assert len(paths) > 1 and all(batch.values())

    def test_a_failed_batch_falls_back_to_reading_each_file(self):
        paths = sorted((self.DATA / "gps").glob("DSCN0010*.jpg"))
        with patch("yaffo.lib.indexing.index_photos.subprocess.run",
                   side_effect=subprocess.TimeoutExpired("exiftool", 30)), \
             patch("yaffo.lib.indexing.index_photos.get_exif_data_with_exiftool",
                   side_effect=lambda path: {"SourceFile": str(path)}):
            batch = get_exif_data_batch(paths)
        assert batch == {path: {"SourceFile": str(path)} for path in paths}


def test_index_photo_decodes_once_however_many_faces(tmp_path, monkeypatch):
    photo_path = tmp_path / "group.jpg"
    exif = Image.Exif()
    exif[274] = 6
    source = Image.new("RGB", (400, 200), "white")
    source.paste("red", (0, 0, 100, 100))
    source.save(photo_path, exif=exif)
    # Raw top-left turns 90 degrees clockwise to the upright image's top-right.
    boxes = [(10, 190, 90, 110), (210, 90, 290, 10)]
    monkeypatch.setattr("yaffo.lib.indexing.index_photos.detect_faces", lambda image, detection: [
        DetectedFace(*box, embedding=np.zeros(512, dtype=np.float32)) for box in boxes])

    with patch("yaffo.lib.indexing.index_photos.image_from_path", wraps=image_from_path) as load:
        result = index_photo(photo_path, tmp_path, DETECTION, {"SourceFile": str(photo_path)})

    assert load.call_count == 1
    red, white = [Image.open(f["full_file_path"]).getpixel((40, 40)) for f in result["faces_data"]]
    assert red[0] > 200 and red[1] < 60
    assert min(white) > 200
