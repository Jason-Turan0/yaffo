import tempfile
import shutil
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock
import pytest
from PIL import Image, ImageCms, PngImagePlugin
import piexif
import subprocess
import json
from yaffo.lib.media.exiftool_path import get_exiftool_path

from yaffo.lib.media.write_metadata import (
    write_photo_metadata,
    _write_heic_metadata,
    _write_jpeg_metadata,
    _write_png_metadata,
    _write_video_metadata,
    _run_exiftool
)


@pytest.fixture
def test_image_path():
    """Path to the test image provided by the user."""
    return Path(__file__).parent / "test_data" / "jpg" / "Canon_40D.jpg"

@pytest.fixture
def test_heic_image_path():
    """Path to the test image provided by the user."""
    return Path(__file__).parent / "test_data" / "heic" / "IMG_5195.HEIC"

@pytest.fixture
def test_heic_image_path():
    """Path to the test image provided by the user."""
    return Path(__file__).parent / "test_data" / "heic" / "IMG_5195.HEIC"

@pytest.fixture
def temp_dir():
    """Create a temporary directory for test outputs."""
    temp = tempfile.mkdtemp()
    yield Path(temp)
    shutil.rmtree(temp)


@pytest.fixture
def temp_jpeg(temp_dir):
    """Create a temporary JPEG file with minimal EXIF."""
    img_path = temp_dir / "test.jpg"
    img = Image.new('RGB', (200, 200), color='red')

    # Add minimal EXIF to avoid piexif errors with empty data
    exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}}
    exif_bytes = piexif.dump(exif_dict)
    img.save(img_path, "JPEG", exif=exif_bytes)
    return img_path


@pytest.fixture
def temp_png(temp_dir):
    """Create a temporary PNG file."""
    img_path = temp_dir / "test.png"
    img = Image.new('RGB', (200, 200), color='blue')
    img.save(img_path, "PNG")
    return img_path


@pytest.fixture
def temp_jpeg_with_exif(temp_dir):
    """Create a JPEG with existing EXIF data."""
    img_path = temp_dir / "test_with_exif.jpg"
    img = Image.new('RGB', (200, 200), color='green')

    exif_dict = {
        "0th": {
            piexif.ImageIFD.Make: b"OriginalCamera",
        },
        "Exif": {}
    }

    exif_bytes = piexif.dump(exif_dict)
    img.save(img_path, "JPEG", exif=exif_bytes)
    return img_path


class TestWritePhotoMetadata:
    def test_write_photo_metadata_file_not_found(self):
        non_existent = Path("/nonexistent/photo.jpg")
        success, error = write_photo_metadata(non_existent)

        assert success is False
        assert "File not found" in error

    def test_write_photo_metadata_unsupported_format(self, temp_dir):
        unsupported_file = temp_dir / "test.bmp"
        unsupported_file.touch()

        success, error = write_photo_metadata(unsupported_file)

        assert success is False
        assert "Unsupported file format" in error

    @patch('yaffo.lib.media.write_metadata._write_jpeg_metadata')
    def test_write_photo_metadata_jpeg(self, mock_write_jpeg, temp_jpeg):
        mock_write_jpeg.return_value = (True, None)

        success, error = write_photo_metadata(
            temp_jpeg,
            date_taken="2024-01-15",
            location_name="Test Location",
            people_names=["Alice", "Bob"]
        )

        assert success is True
        mock_write_jpeg.assert_called_once()
        args = mock_write_jpeg.call_args[0]
        assert args[0] == temp_jpeg
        assert args[1] == "2024-01-15 00:00:00"  # Date should be extended
        assert args[2] == "Test Location"
        assert args[3] == ["Alice", "Bob"]

    @patch('yaffo.lib.media.write_metadata._write_png_metadata')
    def test_write_photo_metadata_png(self, mock_write_png, temp_png):
        mock_write_png.return_value = (True, None)

        success, error = write_photo_metadata(
            temp_png,
            date_taken="2024-01-15 10:30:00"
        )

        assert success is True
        mock_write_png.assert_called_once()

    def test_write_photo_metadata_date_extension(self, temp_jpeg):
        with patch('yaffo.lib.media.write_metadata._write_jpeg_metadata') as mock:
            mock.return_value = (True, None)

            # Short date should be extended with time
            write_photo_metadata(temp_jpeg, date_taken="2024-01-15")

            args = mock.call_args[0]
            assert args[1] == "2024-01-15 00:00:00"

    def test_write_photo_metadata_date_no_extension(self, temp_jpeg):
        with patch('yaffo.lib.media.write_metadata._write_jpeg_metadata') as mock:
            mock.return_value = (True, None)

            # Full datetime should not be modified
            write_photo_metadata(temp_jpeg, date_taken="2024-01-15 14:30:45")

            args = mock.call_args[0]
            assert args[1] == "2024-01-15 14:30:45"


class TestWriteJpegMetadata:
    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', True)
    @patch('yaffo.lib.media.write_metadata._run_exiftool')
    def test_write_jpeg_with_exiftool(self, mock_exiftool, temp_jpeg):
        success, error = _write_jpeg_metadata(
            temp_jpeg,
            "2024:01:15 10:30:00",
            "New York",
            ["Alice", "Bob"]
        )

        assert success is True
        assert error is None
        mock_exiftool.assert_called_once()

        args = mock_exiftool.call_args[0][0]
        assert "-overwrite_original" in args
        assert "-DateTimeOriginal=2024:01:15 10:30:00" in args
        assert "-CreateDate=2024:01:15 10:30:00" in args
        assert "-XMP:Location=New York" in args
        assert "-XMP:PersonInImage=Alice" in args
        assert "-XMP:PersonInImage=Bob" in args

    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', False)
    def test_write_jpeg_without_exiftool_leaves_the_photo_alone(self, temp_jpeg_with_exif):
        before = temp_jpeg_with_exif.read_bytes()

        success, error = _write_jpeg_metadata(
            temp_jpeg_with_exif, "2024:01:15 10:30:00", "New York", ["Alice"], ["beach"])

        assert success is False
        assert "No tool available" in error
        assert temp_jpeg_with_exif.read_bytes() == before


class TestWritePngMetadata:
    def test_write_png_metadata_basic(self, temp_png):
        success, error = _write_png_metadata(
            temp_png,
            "2024-01-15 10:30:00",
            "Test Location",
            ["Alice", "Bob"]
        )

        assert success is True
        assert error is None

        # Verify metadata was written
        img = Image.open(temp_png)
        assert img.info.get("DateTaken") == "2024-01-15 10:30:00"
        assert img.info.get("Location") == "Test Location"
        assert img.info.get("Person_0") == "Alice"
        assert img.info.get("Person_1") == "Bob"

    def test_write_png_metadata_preserves_existing(self, temp_dir):
        # Create PNG with existing metadata
        img_path = temp_dir / "test_with_meta.png"
        img = Image.new('RGB', (200, 200), color='yellow')
        png_info = PngImagePlugin.PngInfo()
        png_info.add_text("CustomField", "CustomValue")
        img.save(img_path, "PNG", pnginfo=png_info)

        success, error = _write_png_metadata(
            img_path,
            "2024-01-15 10:30:00",
            None,
            None
        )

        assert success is True

        # Verify existing metadata is preserved
        img = Image.open(img_path)
        assert img.info.get("CustomField") == "CustomValue"
        assert img.info.get("DateTaken") == "2024-01-15 10:30:00"

    def test_write_png_metadata_people_sorted(self, temp_png):
        success, error = _write_png_metadata(
            temp_png,
            None,
            None,
            ["Zara", "Alice", "Bob"]
        )

        assert success is True

        img = Image.open(temp_png)
        # People should be sorted alphabetically
        assert img.info.get("Person_0") == "Alice"
        assert img.info.get("Person_1") == "Bob"
        assert img.info.get("Person_2") == "Zara"

    def test_write_png_metadata_removes_old_people(self, temp_dir):
        # Create PNG with existing person metadata
        img_path = temp_dir / "test_with_people.png"
        img = Image.new('RGB', (200, 200), color='cyan')
        png_info = PngImagePlugin.PngInfo()
        png_info.add_text("Person_0", "OldPerson1")
        png_info.add_text("Person_1", "OldPerson2")
        png_info.add_text("CustomField", "KeepThis")
        img.save(img_path, "PNG", pnginfo=png_info)

        success, error = _write_png_metadata(
            img_path,
            None,
            None,
            ["NewPerson"]
        )

        assert success is True

        img = Image.open(img_path)
        # Old person tags should be removed
        assert img.info.get("Person_0") == "NewPerson"
        assert img.info.get("Person_1") is None
        # Other metadata should be preserved
        assert img.info.get("CustomField") == "KeepThis"


    def test_write_png_keeps_pixels_color_profile_and_exif(self, temp_dir):
        path = temp_dir / "profile.png"
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        exif = piexif.dump({"0th": {piexif.ImageIFD.Make: b"Camera"}})
        Image.effect_noise((60, 40), 50).convert("RGB").save(path, "PNG", icc_profile=profile, exif=exif, dpi=(300, 300))
        pixels = Image.open(path).tobytes()

        assert write_photo_metadata(path, people_names=["Alice"]) == (True, None)

        img = Image.open(path)
        assert img.tobytes() == pixels
        assert img.info["icc_profile"] == profile
        assert round(img.info["dpi"][0]) == 300
        assert img.getexif()[piexif.ImageIFD.Make] == "Camera"
        assert img.info["Person_0"] == "Alice"
        assert [f.name for f in temp_dir.iterdir()] == ["profile.png"]

    def test_failed_png_save_keeps_the_original(self, temp_png, temp_dir):
        before = temp_png.read_bytes()

        def fail_part_way(_img, target, *args, **kwargs):
            Path(target).write_bytes(b"half")
            raise OSError("disk full")

        with patch.object(Image.Image, "save", fail_part_way):
            success, error = write_photo_metadata(temp_png, people_names=["Alice"])

        assert success is False
        assert "disk full" in error
        assert temp_png.read_bytes() == before
        assert list(temp_dir.iterdir()) == [temp_png]

    def test_animated_png_is_left_alone(self, temp_dir):
        path = temp_dir / "animated.png"
        frames = [Image.new("RGB", (20, 20), color) for color in ("red", "blue")]
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=100)
        before = path.read_bytes()

        success, _ = write_photo_metadata(path, people_names=["Alice"])

        assert success is False
        assert path.read_bytes() == before

    def test_jpeg_named_png_is_left_alone(self, temp_jpeg, temp_dir):
        path = temp_jpeg.rename(temp_dir / "really_a_jpeg.png")
        before = path.read_bytes()

        success, _ = write_photo_metadata(path, people_names=["Alice"])

        assert success is False
        assert path.read_bytes() == before


class TestWriteHeicMetadata:
    @patch('yaffo.lib.media.write_metadata._IS_MAC', False)
    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', True)
    @patch('yaffo.lib.media.write_metadata._run_exiftool')
    def test_write_heic_exiftool(self, mock_exiftool, temp_dir):
        heic_path = temp_dir / "test.heic"
        heic_path.touch()

        success, error = _write_heic_metadata(
            heic_path,
            "2024:01:15 10:30:00",
            "Test Location",
            ["Alice"]
        )

        assert success is True
        mock_exiftool.assert_called_once()

        args = mock_exiftool.call_args[0][0]
        assert "-overwrite_original" in args
        assert "-DateTimeOriginal=2024:01:15 10:30:00" in args
        assert "-XMP:Location=Test Location" in args
        assert "-XMP:PersonInImage=Alice" in args

    @patch('yaffo.lib.media.write_metadata._IS_MAC', False)
    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', False)
    def test_write_heic_no_tool(self, temp_dir):
        heic_path = temp_dir / "test.heic"
        heic_path.touch()

        success, error = _write_heic_metadata(
            heic_path,
            "2024:01:15 10:30:00",
            None,
            None
        )

        assert success is False
        assert "No tool available" in error


class TestRunExiftool:
    @patch('yaffo.lib.media.write_metadata._EXIFTOOL_PATH', '/usr/bin/exiftool')
    @patch('yaffo.lib.media.write_metadata.subprocess.run')
    def test_run_exiftool_success(self, mock_run):
        mock_run.return_value = Mock(returncode=0, stdout="Success")

        result = _run_exiftool(["-version"])

        mock_run.assert_called_once()
        call_args = mock_run.call_args
        assert call_args[0][0][0] == '/usr/bin/exiftool'
        assert call_args[0][0][1] == '-version'

    @patch('yaffo.lib.media.write_metadata.get_exiftool_path', return_value=None)
    @patch('yaffo.lib.media.write_metadata._EXIFTOOL_PATH', None)
    def test_run_exiftool_not_available(self, mock_get_path):
        # With no cached path and none discoverable on the host, exiftool is unavailable.
        with pytest.raises(FileNotFoundError, match="exiftool not available"):
            _run_exiftool(["-version"])

    @patch('yaffo.lib.media.write_metadata._EXIFTOOL_PATH', '/usr/bin/exiftool')
    @patch('yaffo.lib.media.write_metadata.subprocess.run')
    def test_run_exiftool_command_error(self, mock_run):
        mock_run.side_effect = Exception("Command failed")

        with pytest.raises(Exception, match="Command failed"):
            _run_exiftool(["-version"])


class TestPersonInImageMerging:
    """Tests for merging PersonInImage metadata without duplicates."""

    def test_write_jpeg_merges_people_case_insensitive(self, test_image_path, temp_dir):
        """
        Bug reproduction test: Writing people_names should merge with existing
        PersonInImage values case-insensitively, not create duplicates.
        """
        exiftool_path = get_exiftool_path()
        if exiftool_path is None:
            pytest.skip("app-managed ExifTool package is not installed")
        test_copy = temp_dir / "test_merge.jpg"
        shutil.copy(test_image_path, test_copy)

        # First write: add "Alice" and "Bob"
        success, error = write_photo_metadata(
            test_copy,
            people_names=["Alice", "Bob"]
        )
        assert success is True

        # Second write: add "alice" (lowercase) and "Charlie"
        # Expected: Should result in ["Alice", "Bob", "Charlie"], not ["Alice", "Bob", "alice", "Charlie"]
        success, error = write_photo_metadata(
            test_copy,
            people_names=["alice", "Charlie"]
        )
        assert success is True

        # Read back the metadata
        result = subprocess.run(
            [str(exiftool_path), "-json", "-XMP:PersonInImage", str(test_copy)],
            capture_output=True,
            text=True
        )
        metadata = json.loads(result.stdout)[0]
        person_in_image = metadata.get("PersonInImage", [])

        # Normalize to list
        if isinstance(person_in_image, str):
            person_in_image = [person_in_image]

        # Should have exactly 3 unique people (case-insensitive)
        assert len(person_in_image) == 3
        # Check names are present (case-insensitive)
        lower_names = [p.lower() for p in person_in_image]
        assert "alice" in lower_names
        assert "bob" in lower_names
        assert "charlie" in lower_names

    def test_write_jpeg_no_duplicates_on_repeated_sync(self, test_image_path, temp_dir):
        """
        Bug reproduction test: Syncing the same metadata multiple times
        should not create duplicate PersonInImage entries.
        """
        exiftool_path = get_exiftool_path()
        if exiftool_path is None:
            pytest.skip("app-managed ExifTool package is not installed")
        test_copy = temp_dir / "test_no_dupes.jpg"
        shutil.copy(test_image_path, test_copy)

        # Write the same people multiple times
        for _ in range(3):
            success, error = write_photo_metadata(
                test_copy,
                people_names=["Alice", "Bob"]
            )
            assert success is True

        # Read back the metadata
        result = subprocess.run(
            [str(exiftool_path), "-json", "-XMP:PersonInImage", str(test_copy)],
            capture_output=True,
            text=True
        )
        metadata = json.loads(result.stdout)[0]
        person_in_image = metadata.get("PersonInImage", [])

        # Normalize to list
        if isinstance(person_in_image, str):
            person_in_image = [person_in_image]

        # Should have exactly 2 people, not 6 (2 * 3 syncs)
        assert len(person_in_image) == 2
        lower_names = [p.lower() for p in person_in_image]
        assert "alice" in lower_names
        assert "bob" in lower_names


class TestIntegrationWithRealImage:
    def test_write_metadata_to_real_jpeg(self, test_image_path, temp_dir):
        exiftool_path = get_exiftool_path()
        if exiftool_path is None:
            pytest.skip("app-managed ExifTool package is not installed")

        # Copy the test image to temp directory
        test_copy = temp_dir / "test_copy.jpg"
        shutil.copy(test_image_path, test_copy)
        success, error = write_photo_metadata(
            test_copy,
            date_taken="2024-01-15 10:30:00",
            location_name="Test Location",
            people_names=["Alice", "Bob"]
        )

        assert success is True
        assert error is None

        result = subprocess.run(
            [str(exiftool_path), "-json", "-DateTimeOriginal", "-XMP:Location", "-XMP:PersonInImage", str(test_copy)],
            capture_output=True,
            text=True
        )

        metadata = json.loads(result.stdout)[0]
        assert metadata.get("DateTimeOriginal") == "2024:01:15 10:30:00"
        assert metadata.get("Location") == "Test Location"

        # PersonInImage can be a list or string depending on exiftool version
        person_in_image = metadata.get("PersonInImage")
        if isinstance(person_in_image, list):
            assert sorted(person_in_image) == ["Alice", "Bob"]
        else:
            # Single value or not set
            assert "Alice" in str(person_in_image) or "Bob" in str(person_in_image)

class TestWriteKeywords:
    """Labels + custom tags are written as keywords across the three formats."""

    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', True)
    @patch('yaffo.lib.media.write_metadata._get_existing_keywords', return_value=[])
    @patch('yaffo.lib.media.write_metadata._run_exiftool')
    def test_jpeg_keywords_via_exiftool(self, mock_exiftool, _existing, temp_jpeg):
        _write_jpeg_metadata(temp_jpeg, None, None, None, ["beach", "sunset"])

        args = mock_exiftool.call_args[0][0]
        # written to both standard keyword fields
        assert "-XMP:Subject=beach" in args
        assert "-IPTC:Keywords=beach" in args
        assert "-XMP:Subject=sunset" in args
        assert "-IPTC:Keywords=sunset" in args

    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', True)
    @patch('yaffo.lib.media.write_metadata._get_existing_keywords', return_value=["beach"])
    @patch('yaffo.lib.media.write_metadata._run_exiftool')
    def test_keywords_merge_with_existing(self, mock_exiftool, _existing, temp_jpeg):
        _write_jpeg_metadata(temp_jpeg, None, None, None, ["BEACH", "city"])

        subjects = [a for a in mock_exiftool.call_args[0][0] if a.startswith("-XMP:Subject=")]
        # existing 'beach' kept (first casing wins), new 'city' added, no duplicate
        assert subjects == ["-XMP:Subject=beach", "-XMP:Subject=city"]

    def test_png_keywords(self, temp_png):
        _write_png_metadata(temp_png, None, None, None, ["sunset", "beach"])
        assert Image.open(temp_png).info.get("Keywords") == "beach, sunset"


class TestWriteVideoMetadata:
    """Video write-back: XMP keywords (labels/tags/favorite) + location into MP4/MOV
    containers; people are intentionally not written (docs/development/video.md)."""

    @pytest.fixture
    def temp_mov(self):
        d = Path(tempfile.mkdtemp())
        f = d / "clip.mov"
        f.write_bytes(b"\x00\x00\x00\x18ftypqt  ")  # just needs to exist
        yield f
        shutil.rmtree(d, ignore_errors=True)

    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', True)
    @patch('yaffo.lib.media.write_metadata._get_existing_keywords', return_value=[])
    @patch('yaffo.lib.media.write_metadata._run_exiftool')
    def test_dispatch_routes_mov_to_video_writer(self, mock_exiftool, _kw, temp_mov):
        success, error = write_photo_metadata(temp_mov, keywords=["barbecue", "favorite"])
        assert success is True and error is None
        args = mock_exiftool.call_args[0][0]
        assert "-XMP:Subject=barbecue" in args
        assert "-XMP:Subject=favorite" in args

    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', True)
    @patch('yaffo.lib.media.write_metadata._get_existing_keywords', return_value=[])
    @patch('yaffo.lib.media.write_metadata._run_exiftool')
    def test_writes_keywords_and_location_not_people(self, mock_exiftool, _kw, temp_mov):
        _write_video_metadata(temp_mov, "2024:01:15 10:30:00", "Backyard", ["summer"])
        args = mock_exiftool.call_args[0][0]
        assert "-XMP:Location=Backyard" in args
        assert "-XMP:Subject=summer" in args
        assert "-XMP:DateTimeOriginal=2024:01:15 10:30:00" in args
        # people are never written to video containers
        assert not any("PersonInImage" in a for a in args)

    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', True)
    @patch('yaffo.lib.media.write_metadata._get_existing_keywords', return_value=["barbecue"])
    @patch('yaffo.lib.media.write_metadata._run_exiftool')
    def test_merges_with_existing_keywords(self, mock_exiftool, _kw, temp_mov):
        _write_video_metadata(temp_mov, None, None, ["picnic", "barbecue"])
        subjects = [a for a in mock_exiftool.call_args[0][0] if a.startswith("-XMP:Subject=")]
        # existing 'barbecue' kept, 'picnic' added, no duplicate
        assert sorted(subjects) == ["-XMP:Subject=barbecue", "-XMP:Subject=picnic"]

    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', True)
    @patch('yaffo.lib.media.write_metadata._run_exiftool')
    def test_nothing_applicable_is_noop_success(self, mock_exiftool, temp_mov):
        # only people would apply (which video skips) -> no exiftool call, still ok
        success, error = _write_video_metadata(temp_mov, None, None, None)
        assert success is True and error is None
        mock_exiftool.assert_not_called()

    @patch('yaffo.lib.media.write_metadata._HAS_EXIFTOOL', False)
    def test_no_exiftool_returns_failure(self, temp_mov):
        success, error = _write_video_metadata(temp_mov, None, None, ["x"])
        assert success is False
