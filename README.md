# DICOM Check

[![tests](https://github.com/lucasbritocFis/eclipse-dicom-fix/actions/workflows/tests.yml/badge.svg)](https://github.com/lucasbritocFis/eclipse-dicom-fix/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**[Try it in your browser →](https://dicom-lossless-check.streamlit.app/)** Use the synthetic CT demo or your own anonymized files.
Had a series that your planning system would not import? **[Report the case](https://github.com/lucasbritocFis/eclipse-dicom-fix/issues/new?template=import-failure.yml)** to shape what DICOM Check supports next.

![DICOM Check finds a JPEG Lossless transfer syntax, converts the image to uncompressed DICOM and verifies that all 16,384 pixels are unchanged](docs/demo.gif)

DICOM Check helps medical physicists investigate DICOM image import failures in radiotherapy workflows, including those that use Eclipse TPS. It inspects how image data is encoded and can create a verified, uncompressed copy of an eligible JPEG Lossless image.

## The problem it addresses

When a CT series opens in a DICOM viewer and fails to import into a treatment planning system, one attribute to check is the **Transfer Syntax UID**. It describes how the DICOM data is encoded. DICOM Check reports the source encoding and SOP Class, assesses conversion eligibility, and reopens the converted copy to check stored pixel values and DICOM metadata, including geometry. The source files are preserved. [DICOM PS3.5](https://dicom.nema.org/medical/dicom/current/output/html/part05.html)

**Verified example.** In the bundled synthetic CT slice, all **16,384 stored pixels** matched exactly after converting JPEG Lossless `.70` to Explicit VR Little Endian. Dataset metadata matched the verification checks, and the tool generated a CSV report.

**Scope.** v0.1 is a research prototype for investigating encoding-related failures. Corrupt files, incomplete series and DICOM-RT conversion are outside its scope. At this stage, the tool is intended for nonclinical evaluation. Eclipse TPS import remains untested.

## Online demo

Try it at **https://dicom-lossless-check.streamlit.app/**. The hosted app opens with a synthetic CT image encoded as JPEG Lossless .70. Select **Try the synthetic CT demo** to see the original, the converted image, and the difference map. Download the converted DICOM and CSV report from the result, or open **File details** to inspect the source encoding.

To check your own images online, confirm that they are anonymized, upload up to 400 DICOM files (100 MB in total, 50 MB per file), and select **Check files**. The table shows each file's name, encoding, status and reason. Select **Convert & verify** to convert the eligible files, then download them as a ZIP with the CSV report. Uploads are written to a temporary folder on the server under numbered names and removed when you select **Start over** or the session ends. Hosted mode never reads other server paths. **Do not upload identifiable patient data to the hosted app.** Run DICOM Check locally for those files.

For Streamlit Community Cloud, use `app.py` as the entry point and select Python 3.12. The app reads `requirements.txt` on startup. To deploy privately, use the visibility settings in Streamlit Community Cloud before inviting viewers.

## Run on Windows

Install 64-bit Python 3.11 or 3.12, then double-click `run_windows.bat` from the repository. The launcher creates `.venv`, installs the dependencies, and starts Streamlit on the local computer.

To run from a terminal on macOS or Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
DICOM_PREFLIGHT_LOCAL=1 .venv/bin/python -m streamlit run app.py --server.address 127.0.0.1
```

Open the address printed by Streamlit. The local address is `http://127.0.0.1:8501`. Use Ctrl+C in the terminal to stop it. Local folder scanning requires both the local mode variable and a loopback listener. The source and output paths are on the machine running Streamlit.

## Workflow

1. Enter a **Source folder** and select **Scan folder**. The inventory reads DICOM Part 10 headers recursively, including files without extensions. Links and filesystem junctions inside the source tree are excluded.
2. Open **File details** to check modality, the SOP Class, the Transfer Syntax UID, compression, lossy history, and the reason for an instance's status. Files without a Part 10 header are flagged for review.
3. Under **Save copies to**, enter a separate output folder and click **Convert & verify**. Use **Choose specific files** to convert a subset of the eligible instances. Each run creates a new `preflight-…` folder. Verified copies appear under `dicom/`, retaining their source-relative names and directories.
4. Compare the original, converted image, and absolute difference map in **Conversion result**. Both grayscale images use the same display range. Black in the difference map means zero change. **Pixel measurements** shows error metrics calculated from stored integer values before any display scaling.
5. Download **verification.csv** or find it in the run folder. It records per-instance results, technical UIDs, pixel and metadata checks, error metrics, sizes, and elapsed time. The CSV omits source paths, filenames, patient identifiers, and instance UIDs.

## Conversion scope

| Input transfer syntax | Transfer Syntax UID | v0.1 |
| --- | --- | --- |
| JPEG Lossless, Process 14 | `1.2.840.10008.1.2.4.57` | Convert and verify |
| JPEG Lossless, Process 14, Selection Value 1 | `1.2.840.10008.1.2.4.70` | Convert and verify |
| Other encodings | Varies | Inspect |

The output is **Explicit VR Little Endian** (`1.2.840.10008.1.2.1`). Conversion covers classic CT, MR and PET Image Storage with one frame, one sample per pixel, MONOCHROME1 or MONOCHROME2, and 8- or 16-bit allocated integer pixels. Images over 32 megapixels, color, enhanced/multiframe, Secondary Capture, and radiotherapy objects are outside the conversion scope. Missing or inconsistent geometry, inconsistent instance identifiers, or recorded lossy compression blocks conversion. An absent lossy history field appears as **Unknown**.

The converter checks the JPEG stream against the declared lossless process, dimensions, and precision. It decodes with pylibjpeg, stages the re-encoded file, then reopens it and compares pixel shape, dtype and values. It compares dataset elements, including nested sequences, except Pixel Data and encapsulation offset/length fields. It checks the output transfer syntax and its file-meta SOP identifiers separately. The source file is opened read-only and its SHA-256 is checked before publishing each verified copy. Parse and decoder warnings require review. Failed instances have no published DICOM output. Successfully verified instances in the same run remain available.

Converted DICOM files retain the source metadata, including identifiers and the SOP Instance UID. Keep the source, output, and CSV within your organization's authorized storage. The local launcher binds to loopback and Streamlit usage statistics are disabled. A technical verification result does not establish DICOM conformance or downstream import behavior.

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Use the active virtual environment, or replace `python` with its Python executable. Tests generate real monochrome JPEG Lossless codestreams from known synthetic arrays. Process 14 (.57) uses predictor 2 and SV1 (.70) uses predictor 1. End-to-end tests cover synthetic classic CT, MR, and PET, signed 12-bit and unsigned 16-bit stored values, metadata preservation, blocked conversions, and the Streamlit workflow. See [the test plan](tests/test_plan.md) for the test boundaries.

Validated with Python 3.12 on Linux using pydicom 3.0.2, NumPy 2.5.5, pylibjpeg 2.1.0, pylibjpeg-libjpeg 2.5.0, and Streamlit 1.68.0. GitHub Actions runs the test suite on Linux and Windows for every change. The Windows launcher and clinical system imports have not been tested.

## Troubleshooting

- **Decoder unavailable.** Install `requirements.txt` into the same virtual environment used to run Streamlit, then restart the app.
- **No conversion candidates.** Check **File details** for each instance's status and reason. A supported transfer syntax is only one part of eligibility.
- **Conversion failed.** The report lists the affected instances. Check the source with a DICOM reader, rescan if it changed, and check that the output folder is writable.

Distributed under the [MIT License](LICENSE).
