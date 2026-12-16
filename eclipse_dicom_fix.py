"""Inventory DICOM folders and verify representation-only JPEG Lossless conversions."""

from __future__ import annotations

import csv
import hashlib
import io
import math
import os
import re
import stat
import tempfile
import time
import warnings
import zipfile
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable

import numpy as np
import pydicom
from pydicom.dataset import Dataset, validate_file_meta
from pydicom.encaps import get_frame
from pydicom.errors import InvalidDicomError
from pydicom.pixels import get_decoder, pixel_array
from pydicom.tag import Tag
from pydicom.uid import (
    CTImageStorage,
    ExplicitVRLittleEndian,
    JPEGLossless,
    JPEGLosslessSV1,
    MRImageStorage,
    PositronEmissionTomographyImageStorage,
    UID,
)

SOURCE_SYNTAXES = (JPEGLossless, JPEGLosslessSV1)
IMAGE_CLASSES = {
    CTImageStorage: "CT",
    MRImageStorage: "MR",
    PositronEmissionTomographyImageStorage: "PT",
}
LOSSLESS_COMPRESSED = {
    *SOURCE_SYNTAXES,
    "1.2.840.10008.1.2.4.80",  # JPEG-LS Lossless
    "1.2.840.10008.1.2.4.90",  # JPEG 2000 Lossless
    "1.2.840.10008.1.2.4.92",  # JPEG 2000 Part 2 Lossless
    "1.2.840.10008.1.2.4.201",  # HTJ2K Lossless
    "1.2.840.10008.1.2.4.202",  # HTJ2K Lossless RPCL
    "1.2.840.10008.1.2.5",  # RLE Lossless
}
PIXEL_DATA = Tag(0x7FE00010)
ENCODING_ELEMENTS = {PIXEL_DATA, Tag(0x7FE00001), Tag(0x7FE00002), Tag(0x7FE00003)}
ELIGIBLE = "Eligible"
INSPECT_ONLY = "Inspect only"
REVIEW = "Review required"
UNREADABLE = "Unreadable"
VERIFIED = "Verified"
FAILED = "Failed"
MAX_UPLOAD_FILES = 400
MAX_UPLOAD_BYTES = 100 * 1024 * 1024


class PreflightError(ValueError):
    """A user-facing preflight failure without identifiers or raw decoder messages."""


@dataclass(frozen=True)
class Record:
    label: str
    relative_path: Path
    modality: str = ""
    sop_class_uid: str = ""
    sop_class: str = ""
    syntax_uid: str = ""
    syntax: str = ""
    compression: str = "Unknown"
    lossy_history: str = "Unknown"
    dimensions: str = ""
    status: str = UNREADABLE
    detail: str = ""
    sop_instance_uid: str = ""


@dataclass(frozen=True)
class Scan:
    source: Path
    records: tuple[Record, ...]
    inaccessible_folders: int = 0


@dataclass(frozen=True)
class PixelMetrics:
    equal: bool
    changed_pixels: int
    mean_absolute_error: float
    max_absolute_error: int


@dataclass(frozen=True)
class Result:
    record: Record
    status: str
    detail: str
    metrics: PixelMetrics | None = None
    metadata_equal: bool | None = None
    input_bytes: int | None = None
    output_bytes: int | None = None
    elapsed_seconds: float = 0
    output: Path | None = None
    source_hash: str = ""
    output_hash: str = ""


@dataclass(frozen=True)
class Run:
    folder: Path
    results: tuple[Result, ...]
    report_saved: bool


def _valid_uid(value: object) -> bool:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        return bool(value) and UID(str(value)).is_valid


def _compression(syntax: str) -> str:
    if not _valid_uid(syntax):
        return "Unknown"
    uid = UID(syntax)
    if not uid.is_transfer_syntax:
        return "Unknown"
    if uid.is_deflated:
        return "Deflated dataset"
    if not uid.is_compressed:
        return "Native"
    return "Lossless compression" if uid in LOSSLESS_COMPRESSED else "Compressed (lossy or other)"


def _vector(ds: Dataset, keyword: str, length: int) -> tuple[float, ...]:
    values = tuple(float(value) for value in ds.get(keyword, []))
    if len(values) != length or not all(map(math.isfinite, values)):
        raise ValueError(keyword)
    return values


def _geometry_issue(ds: Dataset) -> str:
    try:
        _vector(ds, "ImagePositionPatient", 3)
        orientation = _vector(ds, "ImageOrientationPatient", 6)
        spacing = _vector(ds, "PixelSpacing", 2)
        row, column = np.asarray(orientation).reshape(2, 3)
        if min(spacing) <= 0 or not np.allclose(
            [row @ row, column @ column, row @ column], [1, 1, 0], atol=1e-4, rtol=0
        ):
            return "Invalid pixel spacing or image orientation."
    except (ValueError, TypeError, OverflowError):
        return "Missing or invalid patient-space geometry."
    if ds.Modality == "CT":
        try:
            slope, intercept = float(ds.RescaleSlope), float(ds.RescaleIntercept)
        except (AttributeError, ValueError, TypeError, OverflowError):
            return "Missing or invalid CT rescale values."
        if not (slope and math.isfinite(slope) and math.isfinite(intercept)):
            return "Invalid CT rescale values."
    return ""


def _eligibility(ds: Dataset, syntax: str, sop_class: str) -> tuple[str, str]:
    if _compression(syntax) == "Unknown" or not _valid_uid(sop_class):
        return REVIEW, "Missing or unrecognized transfer syntax, or invalid SOP Class UID."
    if syntax not in SOURCE_SYNTAXES:
        return INSPECT_ONLY, "Conversion requires JPEG Lossless Process 14 (.57 or .70)."
    if sop_class not in IMAGE_CLASSES:
        return INSPECT_ONLY, "Conversion supports classic CT, MR and PET image storage."
    if getattr(ds, "Modality", "") != IMAGE_CLASSES[sop_class]:
        return REVIEW, "The modality does not match the SOP Class."
    history = str(ds.get("LossyImageCompression", ""))
    if history == "01":
        return REVIEW, "The dataset records prior lossy compression."
    if history not in ("", "00"):
        return REVIEW, "Unrecognized lossy compression history."
    uid_keywords = ("SOPInstanceUID", "StudyInstanceUID", "SeriesInstanceUID", "FrameOfReferenceUID")
    if any(not _valid_uid(ds.get(keyword)) for keyword in uid_keywords):
        return REVIEW, "Missing or invalid instance, study, series or frame of reference UID."
    if ds.file_meta.get("MediaStorageSOPClassUID") != ds.SOPClassUID or (
        ds.file_meta.get("MediaStorageSOPInstanceUID") != ds.SOPInstanceUID
    ):
        return REVIEW, "File meta and dataset SOP identifiers differ."
    try:
        if int(ds.get("NumberOfFrames", 1)) != 1 or int(ds.SamplesPerPixel) != 1:
            return INSPECT_ONLY, "Conversion is limited to single-frame, single-sample images."
        if ds.PhotometricInterpretation not in ("MONOCHROME1", "MONOCHROME2"):
            return INSPECT_ONLY, "Conversion is limited to MONOCHROME1 and MONOCHROME2."
        if not (0 < int(ds.Rows) <= 65535 and 0 < int(ds.Columns) <= 65535):
            return REVIEW, "Invalid image dimensions."
        allocated, stored = int(ds.BitsAllocated), int(ds.BitsStored)
        if (
            allocated not in (8, 16)
            or not 2 <= stored <= allocated
            or int(ds.HighBit) != stored - 1
            or int(ds.PixelRepresentation) not in (0, 1)
        ):
            return REVIEW, "Unsupported or inconsistent pixel bit depth or representation."
        if int(ds.Rows) * int(ds.Columns) > 32_000_000:
            return REVIEW, "Image exceeds the 32 megapixel conversion limit."
    except (AttributeError, TypeError, ValueError, OverflowError):
        return REVIEW, "Missing or invalid pixel attributes."
    issue = _geometry_issue(ds)
    return (REVIEW, issue) if issue else (ELIGIBLE, "Header meets the conversion checks.")


def _is_redirect(path: Path) -> bool:
    info = path.lstat()
    return path.is_symlink() or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _inspect(path: Path, record: Record) -> Record:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            ds = pydicom.dcmread(path, stop_before_pixels=True)
            syntax = str(ds.file_meta.get("TransferSyntaxUID", ""))
            sop = str(ds.get("SOPClassUID", ""))
            status, detail = _eligibility(ds, syntax, sop)
            history = {"01": "Yes", "00": "No"}.get(str(ds.get("LossyImageCompression", "")), "Unknown")
            rows, cols = ds.get("Rows"), ds.get("Columns")
            return replace(
                record,
                modality=str(ds.get("Modality", "")),
                sop_class_uid=sop if _valid_uid(sop) else "",
                sop_class=UID(sop).name if _valid_uid(sop) else "",
                syntax_uid=syntax if _valid_uid(syntax) else "",
                syntax=UID(syntax).name if _valid_uid(syntax) else "",
                compression=_compression(syntax),
                lossy_history=history,
                dimensions=f"{rows} × {cols}" if isinstance(rows, int) and isinstance(cols, int) else "",
                status=status,
                detail=detail,
                sop_instance_uid=str(ds.get("SOPInstanceUID", "")),
            )
    except InvalidDicomError:
        return replace(record, detail="No DICOM Part 10 header. Review if the file was expected to be DICOM.")
    except Exception:
        return replace(record, detail="The DICOM header could not be read.")


def scan_folder(source: str | Path) -> Scan:
    if isinstance(source, str) and not source.strip():
        raise PreflightError("Enter a source folder.")
    source = Path(source).expanduser().resolve()
    if not source.is_dir():
        raise PreflightError("The source folder is not accessible.")

    records = []
    directory_errors = []

    def include_folder(parent: Path, name: str) -> bool:
        try:
            return not _is_redirect(parent / name)
        except OSError as exc:
            directory_errors.append(exc)
            return False

    for directory, folders, files in os.walk(source, onerror=directory_errors.append):
        root = Path(directory)
        folders[:] = sorted(name for name in folders if include_folder(root, name))
        for name in sorted(files):
            path = root / name
            record = Record(f"Instance {len(records) + 1:04d}", path.relative_to(source))
            try:
                if _is_redirect(path) or not stat.S_ISREG(path.lstat().st_mode):
                    records.append(replace(record, detail="Linked or non-regular file excluded from scanning."))
                    continue
            except OSError:
                records.append(replace(record, detail="The file could not be accessed."))
                continue
            records.append(_inspect(path, record))

    duplicates = Counter(record.sop_instance_uid for record in records if record.sop_instance_uid)
    return Scan(
        source,
        tuple(
            replace(record, status=REVIEW, detail="Duplicate SOP Instance UID in this scan.")
            if duplicates[record.sop_instance_uid] > 1 and record.status == ELIGIBLE
            else record
            for record in records
        ),
        len(directory_errors),
    )


def decoder_status() -> dict[str, bool]:
    return {str(syntax): "pylibjpeg" in get_decoder(syntax).available_plugins for syntax in SOURCE_SYNTAXES}


def _safe_source(source: Path, relative: Path) -> Path:
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise PreflightError("Invalid input path.")
    path = source / relative
    for ancestor in (path, *path.parents):
        if ancestor == source:
            break
        if _is_redirect(ancestor):
            raise PreflightError("A source file or folder became a link.")
    if not path.is_file() or not path.resolve().is_relative_to(source):
        raise PreflightError("A source file is no longer accessible inside the scanned folder.")
    return path


def output_folder(source: Path, destination: str | Path) -> Path:
    if isinstance(destination, str) and not destination.strip():
        raise PreflightError("Enter an output folder.")
    destination = Path(destination).expanduser().resolve()
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise PreflightError("Source and output folders must be separate and cannot contain one another.")
    if destination.exists() and not destination.is_dir():
        raise PreflightError("The output path points to a file.")
    return destination


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def compare_pixels(before: np.ndarray, after: np.ndarray) -> PixelMetrics:
    if before.shape != after.shape or before.dtype != after.dtype:
        raise PreflightError("Decoded pixel shape or dtype changed.")
    delta = np.abs(before.astype(np.int32) - after.astype(np.int32))
    count = int(np.count_nonzero(delta))
    return PixelMetrics(count == 0, count, float(delta.mean()), int(delta.max()))


def _metadata_matches(ds: Dataset, snapshot: Dataset) -> bool:
    return (
        set(ds.keys()) - ENCODING_ELEMENTS == set(snapshot.keys())
        and all(ds[tag] == snapshot[tag] for tag in snapshot.keys())
    )


def _check_jpeg_header(ds: Dataset, syntax: str) -> None:
    """Check the SOF3 and first SOS segments before decoding a monochrome frame."""
    offsets = None
    if "ExtendedOffsetTable" in ds and "ExtendedOffsetTableLengths" in ds:
        offsets = (ds.ExtendedOffsetTable, ds.ExtendedOffsetTableLengths)
    frame = get_frame(ds.PixelData, 0, extended_offsets=offsets, number_of_frames=1)
    if not frame.startswith(b"\xff\xd8") or not frame.removesuffix(b"\x00").endswith(b"\xff\xd9"):
        raise PreflightError("The frame is missing JPEG start or end markers.")

    found_sof3 = False
    cursor = 2
    while cursor + 3 < len(frame) and frame[cursor] == 0xFF:
        while cursor < len(frame) and frame[cursor] == 0xFF:
            cursor += 1  # Skip marker prefix and optional fill bytes.
        if cursor + 2 >= len(frame):
            break
        marker = frame[cursor]
        start = cursor + 1
        length = int.from_bytes(frame[start:start + 2], "big")
        cursor = start + length
        if length < 2 or cursor > len(frame):
            break
        data = frame[start + 2:cursor]
        if marker == 0xC3:
            found_sof3 = (
                len(data) == 9
                and data[0] == ds.BitsStored
                and int.from_bytes(data[1:3], "big") == ds.Rows
                and int.from_bytes(data[3:5], "big") == ds.Columns
                and data[5] == 1
            )
        elif marker == 0xDA:
            predictors = (1,) if syntax == JPEGLosslessSV1 else range(1, 8)
            if (
                found_sof3 and len(data) == 6 and data[0] == 1
                and data[3] in predictors and data[4:] == b"\0\0"
            ):
                return
            break
    raise PreflightError("The JPEG frame does not match the declared lossless process or pixel attributes.")


def _convert(source: Path, record: Record, run_folder: Path) -> Result:
    started = time.monotonic()
    stage: Path | None = None
    result = Result(record, FAILED, "Conversion failed.")
    try:
        path = _safe_source(source, record.relative_path)
        result = replace(result, input_bytes=path.stat().st_size)
        source_hash = _sha256(path)
        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)
            ds = pydicom.dcmread(path)
            syntax = str(ds.file_meta.get("TransferSyntaxUID", ""))
            status, detail = _eligibility(ds, syntax, str(ds.get("SOPClassUID", "")))
            if status != ELIGIBLE:
                raise PreflightError(detail)
            if (syntax, str(ds.SOPInstanceUID)) != (record.syntax_uid, record.sop_instance_uid):
                raise PreflightError("Source identifiers or encoding changed since scanning. Rescan the folder.")
            validate_file_meta(ds.file_meta)
            if PIXEL_DATA not in ds or not ds[PIXEL_DATA].is_undefined_length:
                raise PreflightError("Compressed Pixel Data is absent or is not encapsulated.")
            if not decoder_status()[syntax]:
                raise PreflightError("The pylibjpeg JPEG Lossless decoder is unavailable.")
            _check_jpeg_header(ds, syntax)
            snapshot = Dataset({
                element.tag: deepcopy(element) for element in ds if element.tag not in ENCODING_ELEMENTS
            })
            before = pixel_array(ds, raw=True, decoding_plugin="pylibjpeg")
            if before.shape != (int(ds.Rows), int(ds.Columns)):
                raise PreflightError("Decoded pixels do not match the declared image dimensions.")
            ds.decompress(as_rgb=False, generate_instance_uid=False, decoding_plugin="pylibjpeg")
            for tag in ENCODING_ELEMENTS - {PIXEL_DATA}:
                if tag in ds:
                    del ds[tag]
            ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
            with tempfile.NamedTemporaryFile(dir=run_folder, prefix=".verify-", suffix=".tmp", delete=False) as tmp:
                stage = Path(tmp.name)
                pydicom.dcmwrite(tmp, ds, enforce_file_format=True)

            reopened = pydicom.dcmread(stage)
            validate_file_meta(reopened.file_meta)
            if (
                reopened.file_meta.TransferSyntaxUID != ExplicitVRLittleEndian
                or reopened.original_encoding != (False, True)
                or reopened[PIXEL_DATA].is_undefined_length
                or reopened.file_meta.MediaStorageSOPClassUID != snapshot.SOPClassUID
                or reopened.file_meta.MediaStorageSOPInstanceUID != snapshot.SOPInstanceUID
            ):
                raise PreflightError("The reopened output has inconsistent encoding or file meta.")
            metrics = compare_pixels(before, pixel_array(reopened, raw=True))
            metadata_equal = _metadata_matches(reopened, snapshot)
        result = replace(result, metrics=metrics, metadata_equal=metadata_equal)
        if not metrics.equal or not metadata_equal:
            raise PreflightError("Output pixels or dataset attributes differ from the source.")
        if _sha256(path) != source_hash or _safe_source(source, record.relative_path) != path:
            raise PreflightError("The source changed during conversion. Rescan before retrying.")

        output = run_folder / "dicom" / record.relative_path
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists() or output.is_symlink():
            raise PreflightError("The output already exists.")
        output_bytes = stage.stat().st_size
        output_hash = _sha256(stage)
        stage.rename(output)
        result = replace(
            result,
            status=VERIFIED,
            detail="Pixels and dataset attributes match.",
            output_bytes=output_bytes,
            output=output,
            source_hash=source_hash,
            output_hash=output_hash,
        )
    except PreflightError as exc:
        result = replace(result, detail=str(exc))
    except UserWarning:
        result = replace(result, detail="A DICOM reader or decoder warning requires review.")
    except (OSError, InvalidDicomError):
        result = replace(result, detail="A source, staging or output file could not be accessed.")
    except Exception:
        result = replace(result, detail="The file could not be decoded, rewritten or verified.")
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)
    return replace(result, elapsed_seconds=time.monotonic() - started)


def convert_selected(
    scan: Scan,
    selected: Iterable[str],
    destination: str | Path,
    progress: Callable[[int, int], None] | None = None,
) -> Run:
    destination = output_folder(scan.source, destination)
    selected = set(selected)
    records = {record.label: record for record in scan.records}
    if not selected or any(label not in records or records[label].status != ELIGIBLE for label in selected):
        raise PreflightError("Select eligible instances from the current scan.")
    updated = scan_folder(scan.source)
    refreshed = {record.relative_path: record for record in updated.records}
    try:
        destination.mkdir(parents=True, exist_ok=True)
        run_folder = Path(tempfile.mkdtemp(prefix="preflight-", dir=destination))
    except OSError as exc:
        raise PreflightError("The output folder could not be created.") from exc

    results = []
    for index, record in enumerate((r for r in scan.records if r.label in selected), start=1):
        current = refreshed.get(record.relative_path)
        if current is None or current.status != ELIGIBLE or (
            current.syntax_uid, current.sop_instance_uid
        ) != (record.syntax_uid, record.sop_instance_uid):
            result = Result(record, FAILED, "Source is missing or no longer matches the scan. Rescan before retrying.")
        else:
            result = _convert(scan.source, record, run_folder)
        results.append(result)
        if progress is not None:
            progress(index, len(selected))
    try:
        with (run_folder / "verification.csv").open("x", encoding="utf-8", newline="") as stream:
            stream.write(verification_csv(results))
    except OSError:
        return Run(run_folder, tuple(results), report_saved=False)
    return Run(run_folder, tuple(results), report_saved=True)


def verification_csv(results: Iterable[Result]) -> str:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow([
        "instance", "sop_class_uid", "source_transfer_syntax_uid", "output_transfer_syntax_uid",
        "status", "detail", "pixel_equal", "metadata_equal", "changed_pixels",
        "mean_absolute_error", "max_absolute_error", "input_bytes", "output_bytes", "elapsed_seconds",
        "decoder", "pydicom_version",
    ])
    for result in results:
        record, metrics = result.record, result.metrics
        writer.writerow([
            record.label,
            record.sop_class_uid,
            record.syntax_uid,
            str(ExplicitVRLittleEndian) if result.status == VERIFIED else "",
            result.status,
            result.detail,
            metrics.equal if metrics else "",
            result.metadata_equal,
            metrics.changed_pixels if metrics else "",
            metrics.mean_absolute_error if metrics else "",
            metrics.max_absolute_error if metrics else "",
            result.input_bytes,
            result.output_bytes,
            f"{result.elapsed_seconds:.3f}",
            "pylibjpeg",
            pydicom.__version__,
        ])
    return stream.getvalue()


def viewer_pixels(scan: Scan, result: Result) -> tuple[np.ndarray, np.ndarray, str]:
    if result.status != VERIFIED or result.output is None:
        raise PreflightError("Select a verified output.")
    try:
        original = _safe_source(scan.source, result.record.relative_path)
        if _sha256(original) != result.source_hash or _sha256(result.output) != result.output_hash:
            raise PreflightError("The input or output changed after verification.")
        ds = pydicom.dcmread(original)
        before = pixel_array(ds, raw=True, decoding_plugin="pylibjpeg")
        after = pixel_array(result.output, raw=True)
        return before, after, str(ds.PhotometricInterpretation)
    except PreflightError:
        raise
    except Exception as exc:
        raise PreflightError("The verified images could not be reopened.") from exc


def stage_uploads(files: Iterable[tuple[str, bytes]], folder: Path) -> Path:
    """Write uploaded files into a new flat folder under numbered, filesystem-safe names."""
    files = list(files)
    if not files:
        raise PreflightError("Select one or more files to upload.")
    if len(files) > MAX_UPLOAD_FILES:
        raise PreflightError(f"Upload at most {MAX_UPLOAD_FILES} files at a time.")
    if sum(len(data) for _, data in files) > MAX_UPLOAD_BYTES:
        raise PreflightError(f"The upload is too large. The limit is {MAX_UPLOAD_BYTES // 2**20} MB in total.")
    folder.mkdir(parents=True)
    for index, (name, data) in enumerate(files, start=1):
        base = Path(name.replace("\\", "/")).name
        base = re.sub(r"[^A-Za-z0-9._-]", "_", base)[:100]
        if base in ("", ".", ".."):
            base = "upload"
        (folder / f"{index:04d}_{base}").write_bytes(data)
    return folder


def outputs_zip(results: Iterable[Result], destination: Path) -> Path:
    """Write verified outputs to a ZIP on disk, refusing any file that changed after verification."""
    try:
        with zipfile.ZipFile(destination, "x", zipfile.ZIP_DEFLATED) as archive:
            for result in results:
                if result.status != VERIFIED or result.output is None:
                    continue
                data = result.output.read_bytes()
                if hashlib.sha256(data).hexdigest() != result.output_hash:
                    raise PreflightError("A converted file changed after verification.")
                archive.writestr(result.record.relative_path.as_posix(), data)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return destination
