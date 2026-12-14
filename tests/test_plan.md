# DICOM Preflight v0.1 test plan

Run `python -m pytest -q` from the repository root with `requirements-dev.txt` installed.

| Check | Expected result |
| --- | --- |
| Header inventory | Extensionless Part 10 files are recognized. Native images remain inspectable, and non-DICOM files are reported. |
| Genuine JPEG Lossless conversion | Synthetic classic CT, MR and PET in .57 and .70 open in Explicit VR Little Endian. Decoded pixels exactly match the generated arrays, including signed and unsigned values. |
| Metadata verification | SOP UIDs, geometry, rescale values and nested references survive. Deliberately changed geometry or pixels fail verification. |
| Source and output safety | Source bytes are unchanged. Overlapping destinations, links and stale selections are rejected. Repeated runs get distinct directories. |
| Failure isolation | Corrupt JPEG frames, shape/process mismatches, missing Pixel Data and missing decoder fail without publishing an output for that instance. Another selected instance can still pass. |
| UI and reporting | Streamlit scans and converts an eligible selection, shows three comparison images and offers the CSV. Changing the source clears previous results. Re-runs do not create new exports. |
| Clinical integration | Import testing requires separate access to an authorized nonclinical TPS environment. It is outside the automated suite. |

`conftest.py` generates test DICOM files and JPEG codestreams with T.81 lossless Huffman coding (SOF3). The synthetic pixels provide a known reference independent of the runtime decoder. The generated instances are minimal test fixtures. They do not establish IOD conformance or clinical suitability.
