import csv
import io
import numpy as np
import pydicom
import pytest
from pydicom.encaps import encapsulate
from pydicom.uid import (
    ExplicitVRLittleEndian, JPEGLossless, JPEGLosslessSV1, MRImageStorage,
    PositronEmissionTomographyImageStorage, SecondaryCaptureImageStorage,
)

from eclipse_dicom_fix import (
    ELIGIBLE, FAILED, INSPECT_ONLY, REVIEW, UNREADABLE, VERIFIED,
    PreflightError, compare_pixels, convert_selected, scan_folder, viewer_pixels,
)


@pytest.mark.parametrize("syntax", [JPEGLossless, JPEGLosslessSV1])
@pytest.mark.parametrize("signed,stored", [(True, 12), (False, 16)])
@pytest.mark.parametrize("sop,modality", [
    (None, "CT"), (MRImageStorage, "MR"), (PositronEmissionTomographyImageStorage, "PT"),
])
def test_conversion_matches_known_pixels_and_metadata(tmp_path, make_dicom, syntax, signed, stored, sop, modality):
    source = tmp_path / "source"
    path = source / "series" / "extensionless"
    options = {"SOPClassUID": sop, "Modality": modality} if sop else {}
    expected = make_dicom(path, syntax, signed=signed, stored=stored, **options)
    source_bytes = path.read_bytes()
    scan = scan_folder(source)
    record = scan.records[0]
    assert (record.status, record.modality, record.syntax_uid) == (ELIGIBLE, modality, syntax)

    destination = tmp_path / "converted"
    run = convert_selected(scan, [record.label], destination)
    result = run.results[0]
    assert result.status == VERIFIED, result.detail
    assert result.output.relative_to(run.folder).as_posix() == "dicom/series/extensionless"
    assert path.read_bytes() == source_bytes
    original = pydicom.dcmread(path)
    reopened = pydicom.dcmread(result.output)
    assert reopened.file_meta.TransferSyntaxUID == ExplicitVRLittleEndian
    assert reopened.original_encoding == (False, True)
    assert reopened.file_meta.MediaStorageSOPInstanceUID == original.SOPInstanceUID
    assert reopened.SOPInstanceUID == original.SOPInstanceUID
    assert reopened.ImagePositionPatient == original.ImagePositionPatient
    assert reopened.ImageOrientationPatient == original.ImageOrientationPatient
    assert reopened.PixelSpacing == original.PixelSpacing
    assert reopened.SourceImageSequence == original.SourceImageSequence
    assert reopened.RescaleSlope == original.RescaleSlope
    assert reopened.RescaleIntercept == original.RescaleIntercept
    np.testing.assert_array_equal(reopened.pixel_array, expected)
    before, after, _ = viewer_pixels(scan, result)
    np.testing.assert_array_equal(before, expected)
    np.testing.assert_array_equal(after, expected)
    assert result.metrics.changed_pixels == result.metrics.mean_absolute_error == result.metrics.max_absolute_error == 0

    csv_text = (run.folder / "verification.csv").read_text()
    report, = csv.DictReader(io.StringIO(csv_text))
    assert report["pixel_equal"] == report["metadata_equal"] == "True"
    assert report["output_transfer_syntax_uid"] == ExplicitVRLittleEndian
    for value in ("extensionless", "Synthetic", "SYNTHETIC", original.SOPInstanceUID, str(source)):
        assert value not in csv_text

    repeated = convert_selected(scan, [record.label], destination)
    assert repeated.folder != run.folder
    assert repeated.results[0].status == VERIFIED
    assert result.output.is_file()
    assert path.read_bytes() == source_bytes


def test_scan_mixed_folder(tmp_path, make_dicom):
    make_dicom(tmp_path / "native")
    make_dicom(tmp_path / "nested" / "compressed", JPEGLossless)
    (tmp_path / "notes.txt").write_text("Text file")
    by_name = {r.relative_path.name: r for r in scan_folder(tmp_path).records}
    assert by_name["native"].status == INSPECT_ONLY
    assert by_name["native"].compression == "Native"
    assert by_name["compressed"].status == ELIGIBLE
    assert by_name["compressed"].compression == "Lossless compression"
    assert by_name["notes.txt"].status == UNREADABLE
    assert "Part 10" in by_name["notes.txt"].detail


def test_8_bit_odd_pixel_count(tmp_path, make_dicom):
    path = tmp_path / "source" / "odd"
    expected = make_dicom(path, JPEGLosslessSV1, signed=False, stored=8, allocated=8, shape=(7, 9))
    scan = scan_folder(path.parent)
    result, = convert_selected(scan, [scan.records[0].label], tmp_path / "out").results
    assert result.status == VERIFIED, result.detail
    reopened = pydicom.dcmread(result.output)
    assert len(reopened.PixelData) == 64  # Includes one byte of DICOM padding.
    np.testing.assert_array_equal(reopened.pixel_array, expected)


@pytest.mark.parametrize("attrs,status", [
    ({"LossyImageCompression": "01"}, REVIEW),
    ({"ImagePositionPatient": None}, REVIEW),
    ({"ImageOrientationPatient": [1, 0, 0, 1, 0, 0]}, REVIEW),
    ({"NumberOfFrames": 2}, INSPECT_ONLY),
    ({"PhotometricInterpretation": "PALETTE COLOR"}, INSPECT_ONLY),
    ({"SOPClassUID": SecondaryCaptureImageStorage}, INSPECT_ONLY),
])
def test_inspection_only_and_review_rules(tmp_path, make_dicom, attrs, status):
    make_dicom(tmp_path / "file", JPEGLossless, **attrs)
    assert scan_folder(tmp_path).records[0].status == status


def test_duplicate_instances_blocked(tmp_path, make_dicom):
    path = tmp_path / "first"
    make_dicom(path, JPEGLossless)
    (tmp_path / "second").write_bytes(path.read_bytes())
    assert all(r.status == REVIEW and "Duplicate" in r.detail for r in scan_folder(tmp_path).records)


@pytest.mark.parametrize("failure", ["missing pixels", "bad codestream", "decoder missing", "metadata changed", "pixel changed"])
def test_failure_never_publishes_dicom(tmp_path, make_dicom, monkeypatch, failure):
    import eclipse_dicom_fix as core
    path = tmp_path / "source" / "bad"
    make_dicom(path, JPEGLossless)
    ds = pydicom.dcmread(path)
    if failure == "missing pixels":
        del ds.PixelData
    elif failure == "bad codestream":
        ds.PixelData = encapsulate([b"not a JPEG"])
    elif failure == "decoder missing":
        monkeypatch.setattr(core, "decoder_status", lambda: {str(JPEGLossless): False})
    elif failure in ("metadata changed", "pixel changed"):
        write = core.pydicom.dcmwrite

        def changed_write(file, dataset, **kwargs):
            if failure == "metadata changed":
                dataset.ImagePositionPatient = [100, 100, 100]
            else:
                dataset.PixelData = b"\x00" * len(dataset.PixelData)
            write(file, dataset, **kwargs)

        pydicom.dcmwrite(path, ds, enforce_file_format=True)
        monkeypatch.setattr(core.pydicom, "dcmwrite", changed_write)
    if failure in ("missing pixels", "bad codestream"):
        pydicom.dcmwrite(path, ds, enforce_file_format=True)
    original = path.read_bytes()
    scan = scan_folder(path.parent)
    run = convert_selected(scan, [scan.records[0].label], tmp_path / "out")
    result, = run.results
    assert result.status == FAILED
    assert result.output is None
    assert list(run.folder.iterdir()) == [run.folder / "verification.csv"]
    assert path.read_bytes() == original
    if failure == "metadata changed":
        assert result.metadata_equal is False
    if failure == "pixel changed":
        assert result.metrics.changed_pixels > 0


def test_source_output_overlap_and_stale_candidate(tmp_path, make_dicom):
    path = tmp_path / "source" / "item"
    make_dicom(path, JPEGLossless)
    scan = scan_folder(path.parent)
    labels = [scan.records[0].label]
    for target in (path.parent, path.parent / "nested", tmp_path):
        with pytest.raises(PreflightError, match="separate"):
            convert_selected(scan, labels, target)
    make_dicom(path, JPEGLossless)  # Replaces the SOP Instance UID after the scan.
    run = convert_selected(scan, labels, tmp_path / "out")
    assert run.results[0].status == FAILED
    assert not (run.folder / "dicom").exists()


@pytest.mark.parametrize("mismatch", ["dimensions", "process"])
def test_jpeg_stream_must_match_its_header(tmp_path, make_dicom, mismatch):
    source = tmp_path / "source"
    bad = source / "bad"
    make_dicom(bad, JPEGLossless)
    make_dicom(source / "good", JPEGLosslessSV1)
    ds = pydicom.dcmread(bad)
    if mismatch == "dimensions":
        ds.Rows, ds.Columns = ds.Columns, ds.Rows  # Same pixel count, wrong shape.
    else:
        ds.file_meta.TransferSyntaxUID = JPEGLosslessSV1  # Actual stream uses predictor 2.
    pydicom.dcmwrite(bad, ds, enforce_file_format=True)
    scan = scan_folder(source)
    run = convert_selected(scan, [record.label for record in scan.records], tmp_path / "out")
    failed, verified = run.results
    assert failed.status == FAILED and "declared lossless process" in failed.detail
    assert verified.status == VERIFIED
    assert [p.name for p in (run.folder / "dicom").iterdir()] == ["good"]


def test_links_are_not_followed(tmp_path, make_dicom):
    source = tmp_path / "source"
    source.mkdir()
    other = tmp_path / "outside" / "image"
    make_dicom(other, JPEGLossless)
    try:
        (source / "file-link").symlink_to(other)
        (source / "dir-link").symlink_to(other.parent, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks requires additional privileges on this host.")
    scan = scan_folder(source)
    assert len(scan.records) == 1
    assert scan.records[0].status == UNREADABLE
    with pytest.raises(PreflightError, match="eligible"):
        convert_selected(scan, [scan.records[0].label], tmp_path / "out")


@pytest.mark.parametrize("dtype,low,high", [(np.int16, -32768, 32767), (np.uint16, 0, 65535)])
def test_difference_widens_before_subtraction(dtype, low, high):
    before, after = (np.array([[value]], dtype=dtype) for value in (low, high))
    metrics = compare_pixels(before, after)
    assert not metrics.equal
    assert metrics.max_absolute_error == metrics.mean_absolute_error == 65535
    assert metrics.changed_pixels == 1


def test_viewer_rejects_changed_output(tmp_path, make_dicom):
    path = tmp_path / "source" / "item"
    make_dicom(path, JPEGLossless)
    scan = scan_folder(path.parent)
    result, = convert_selected(scan, [scan.records[0].label], tmp_path / "out").results
    result.output.write_bytes(b"changed")
    with pytest.raises(PreflightError, match="changed after verification"):
        viewer_pixels(scan, result)
