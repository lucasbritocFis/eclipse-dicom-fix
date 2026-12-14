from struct import pack

import numpy as np
import pydicom
import pytest
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.encaps import encapsulate
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, JPEGLossless, generate_uid


def lossless_jpeg(pixels, precision, predictor):
    """Write a one-component SOF3 stream (T.81 Annex H), independent of the decoder."""
    def marker(code, payload):
        return b"\xff" + bytes([code]) + pack(">H", len(payload) + 2) + payload

    height, width = pixels.shape
    mask = (1 << precision) - 1
    samples = pixels.astype(int) & mask
    bits = []
    for row in range(height):
        for column in range(width):
            if row == column == 0:
                predicted = 1 << (precision - 1)
            elif row == 0 or predictor == 1 and column > 0:
                predicted = samples[row, column - 1]
            else:
                predicted = samples[row - 1, column]
            delta = int(samples[row, column] - predicted)
            # Lossless JPEG uses the difference modulo 2**16 at 16-bit precision.
            if precision == 16:
                delta = ((delta + 32768) % 65536) - 32768
            category = abs(delta).bit_length()
            bits.append(f"{category:05b}")  # DC table assigns 5-bit codes to categories 0–16.
            if 0 < category < 16:
                extra = delta if delta >= 0 else delta + (1 << category) - 1
                bits.append(f"{extra:0{category}b}")
    encoded = "".join(bits)
    encoded += "1" * (-len(encoded) % 8)
    entropy = bytes(int(encoded[i:i + 8], 2) for i in range(0, len(encoded), 8)).replace(b"\xff", b"\xff\x00")
    counts = bytes([0, 0, 0, 0, 17] + [0] * 11)
    return b"".join((
        b"\xff\xd8",  # SOI
        marker(0xC3, pack(">BHHBBBB", precision, height, width, 1, 1, 0x11, 0)),
        marker(0xC4, b"\x00" + counts + bytes(range(17))),
        marker(0xDA, bytes([1, 1, 0, predictor, 0, 0])),
        entropy,
        b"\xff\xd9",  # EOI
    ))


@pytest.fixture
def make_dicom():
    def make(path, syntax=ExplicitVRLittleEndian, *, signed=True, stored=12, allocated=16, shape=(8, 12), **attributes):
        offset = 1 << (stored - 1)
        samples = np.resize(np.array([0, offset - 1, offset, 2 * offset - 1, 5, 9]), shape)
        dtype = np.dtype(f"<{'i' if signed else 'u'}{allocated // 8}")
        samples = (samples - offset if signed else samples).astype(dtype)
        ds = Dataset()
        ds.file_meta = FileMetaDataset()
        ds.file_meta.TransferSyntaxUID = syntax
        ds.SOPClassUID = CTImageStorage
        ds.SOPInstanceUID = generate_uid()
        ds.StudyInstanceUID = generate_uid()
        ds.SeriesInstanceUID = generate_uid()
        ds.FrameOfReferenceUID = generate_uid()
        ds.Modality = "CT"
        ds.PatientID = "SYNTHETIC"
        ds.PatientName = "Synthetic^Verification"
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.Rows, ds.Columns = samples.shape
        ds.BitsAllocated, ds.BitsStored = allocated, stored
        ds.HighBit, ds.PixelRepresentation = stored - 1, int(signed)
        ds.PixelSpacing = ["0.8", "0.7"]
        ds.ImageOrientationPatient = [1, 0, 0, 0, 0, 1]
        ds.ImagePositionPatient = [0, -3, 0]
        ds.SliceThickness = "2.5"
        ds.RescaleSlope = "1.25"
        ds.RescaleIntercept = "-1024"
        reference = Dataset()
        reference.ReferencedSOPClassUID = CTImageStorage
        reference.ReferencedSOPInstanceUID = generate_uid()
        ds.SourceImageSequence = [reference]
        if syntax.is_compressed:
            frame = lossless_jpeg(samples, stored, predictor=2 if syntax == JPEGLossless else 1)
            ds.PixelData = encapsulate([frame])
            ds["PixelData"].is_undefined_length = True
        else:
            ds.PixelData = samples.tobytes()
        for key, value in attributes.items():
            if value is None:
                delattr(ds, key)
            else:
                setattr(ds, key, value)
        path.parent.mkdir(parents=True, exist_ok=True)
        pydicom.dcmwrite(path, ds, enforce_file_format=True)
        return samples
    return make
