"""Streamlit interface for the local workspace and hosted synthetic demo."""

import os
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import streamlit as st

from eclipse_dicom_fix import (
    ELIGIBLE,
    REVIEW,
    UNREADABLE,
    VERIFIED,
    PreflightError,
    convert_selected,
    decoder_status,
    output_folder,
    scan_folder,
    verification_csv,
    viewer_pixels,
)

st.set_page_config(page_title="DICOM Preflight", page_icon=":material/monitor_heart:", layout="wide")
LOCAL_MODE = os.environ.get("DICOM_PREFLIGHT_LOCAL") == "1" and st.get_option("server.address") in (
    "127.0.0.1", "::1", "localhost",
)
DEMO_SOURCE = Path(__file__).resolve().parent / "examples" / "demo"

st.html("""
<style>
    .block-container { max-width: 1360px; padding-top: 3.8rem; padding-bottom: 3rem; }
    .preflight-header {
        padding: clamp(1.25rem, 3vw, 2.4rem);
        margin-bottom: 1.3rem;
        border: 1px solid #2A4363;
        border-radius: 16px;
        background: radial-gradient(ellipse at 91% 10%, #1C4370, transparent 58%), #101F35;
    }
    .preflight-header h1 {
        padding: 0; margin: 0 0 .45rem; letter-spacing: -.04em;
        font-size: clamp(2rem, 5vw, 3.05rem);
    }
    .preflight-header p { color: #BECEE5; margin: 0; max-width: 60ch; }
    .preflight-header small { display: block; color: #A6BBDA; margin-top: .8rem; }
    [data-testid="stMetric"] {
        background: #101D31; border-color: #263954; border-radius: 12px;
    }
    [data-testid="stSidebar"] { border-right: 1px solid #263954; }
    [data-testid="stImage"] img { border: 1px solid #263954; border-radius: 8px; }
</style>
<section class="preflight-header" aria-label="DICOM Preflight">
    <h1>DICOM Preflight</h1>
    <p>Inspect transfer syntaxes, convert JPEG Lossless images, and verify the pixels before downstream use.</p>
    <small>v0.1 · Research prototype · Clinical validation pending</small>
</section>
""")


def clear_scan():
    for key in ("scan", "run", "selection", "viewer_instance", "inspected_instance"):
        st.session_state.pop(key, None)


@st.cache_data(show_spinner=False)
def codec_status():
    return decoder_status()


def inspection_rows(records):
    return [
        {
            "Instance": r.label,
            "Modality": r.modality or "—",
            "SOP Class": r.sop_class or "—",
            "Transfer Syntax": r.syntax or "—",
            "Compression": r.compression,
            "Lossy history": r.lossy_history,
            "Status": r.status,
        }
        for r in records
    ]


def show_inventory(scan):
    st.subheader("Folder inventory")
    records = scan.records
    for column, label, value in zip(
        st.columns(4),
        ("Files scanned", "Readable DICOM", "Conversion candidates", "Review or unreadable"),
        (
            len(records),
            sum(r.status != UNREADABLE for r in records),
            sum(r.status == ELIGIBLE for r in records),
            sum(r.status in (REVIEW, UNREADABLE) for r in records),
        ),
    ):
        column.metric(label, value, border=True)
    if scan.inaccessible_folders:
        st.warning(f"{scan.inaccessible_folders} folder(s) could not be read. The inventory may be incomplete.")
    if not records:
        st.info("The selected folder contains no regular files to inspect.")
        return
    counts = Counter(r.syntax for r in records if r.syntax)
    if counts:
        st.subheader("Transfer syntax distribution")
        st.dataframe(
            [{"Transfer Syntax": name, "Instances": count} for name, count in counts.most_common()],
            hide_index=True,
            width="stretch",
        )


def show_inspector(scan):
    st.subheader("Inspect instances")
    if not scan.records:
        st.info("Scan a folder with files to inspect their DICOM headers.")
        return
    left, right = st.columns(2)
    statuses = sorted({r.status for r in scan.records})
    modalities = sorted({r.modality for r in scan.records if r.modality})
    status = left.selectbox("Status", ["All statuses", *statuses])
    modality = right.selectbox("Modality", ["All modalities", *modalities])
    records = {
        r.label: r for r in scan.records
        if status in ("All statuses", r.status) and modality in ("All modalities", r.modality)
    }
    if not records:
        st.info("No files match these filters.")
        return
    st.dataframe(inspection_rows(records.values()), hide_index=True, width="stretch")
    label = st.selectbox("Instance details", list(records), key="inspected_instance")
    record = records[label]
    st.caption(f"{record.status} · {record.detail}")
    st.dataframe(
        [
            {"Attribute": "SOP Class UID", "Value": record.sop_class_uid or "—"},
            {"Attribute": "Transfer Syntax UID", "Value": record.syntax_uid or "—"},
            {"Attribute": "Image dimensions", "Value": record.dimensions or "—"},
        ],
        hide_index=True,
        width="stretch",
    )


def show_conversion(scan, codecs):
    st.subheader("Convert & verify")
    st.caption("Output encoding: Explicit VR Little Endian (1.2.840.10008.1.2.1). Each run creates a new folder.")
    eligible = [r.label for r in scan.records if r.status == ELIGIBLE and codecs.get(r.syntax_uid)]
    valid_output = True
    if LOCAL_MODE:
        st.caption("Choose individual instances. The output may contain only part of a study or series.")
        destination = st.text_input("Output folder", key="output_path", placeholder="Choose a folder outside the source tree")
        try:
            output_folder(scan.source, destination)
        except (PreflightError, OSError, RuntimeError) as exc:
            valid_output = False
            if destination.strip():
                st.warning(str(exc) if isinstance(exc, PreflightError) else "The output path could not be resolved.")
    else:
        if "demo_workspace" not in st.session_state:
            st.session_state.demo_workspace = TemporaryDirectory(prefix="dicom-preflight-demo-")
        destination = st.session_state.demo_workspace.name
    selected = st.multiselect("Instances to convert", eligible, default=[] if LOCAL_MODE else eligible, key="selection")
    if not eligible:
        st.info("There are no eligible instances with an available decoder in this inventory.")
    if st.button("Convert & verify", key="convert_button", type="primary", disabled=not (selected and valid_output)):
        st.session_state.pop("run", None)
        st.session_state.pop("viewer_instance", None)
        progress = st.progress(0, text="Rechecking source files…")

        def advance(done, total):
            progress.progress(done / total, text=f"Processed {done} of {total}")

        try:
            st.session_state.run = convert_selected(scan, selected, destination, advance)
        except (PreflightError, OSError, RuntimeError) as exc:
            st.error(str(exc) if isinstance(exc, PreflightError) else "Conversion could not be started.")
        finally:
            progress.empty()

    if "run" in st.session_state:
        run = st.session_state.run
        verified = sum(r.status == VERIFIED for r in run.results)
        st.write(f"**{verified} verified · {len(run.results) - verified} failed**")
        if LOCAL_MODE:
            st.text(str(run.folder))
        st.dataframe(
            [{"Instance": r.record.label, "Status": r.status, "Verification": r.detail} for r in run.results],
            hide_index=True,
            width="stretch",
        )
        if not run.report_saved:
            st.warning("The report could not be written to the output folder. Download a copy below.")
        st.download_button(
            "Download verification CSV", verification_csv(run.results),
            file_name="verification.csv", mime="text/csv", on_click="ignore",
        )
        if not LOCAL_MODE:
            for result in run.results:
                if result.output:
                    st.download_button(
                        "Download converted DICOM", result.output.read_bytes(),
                        file_name=result.output.name, mime="application/dicom", on_click="ignore",
                    )


def show_viewer(scan):
    st.subheader("Pixel verification")
    run = st.session_state.get("run")
    verified = {r.record.label: r for r in run.results if r.status == VERIFIED} if run else {}
    if not verified:
        st.info("Convert an eligible instance to compare the original, output and pixel differences.")
        return
    label = st.selectbox("Verified instance", list(verified), key="viewer_instance")
    result = verified[label]
    try:
        before, after, photometric = viewer_pixels(scan, result)
    except PreflightError as exc:
        st.warning(str(exc))
        return

    low, high = min(int(before.min()), int(after.min())), max(int(before.max()), int(after.max()))

    def display(array):
        scaled = ((array.astype(np.float32) - low) * (255 / max(high - low, 1))).astype(np.uint8)
        return 255 - scaled if photometric == "MONOCHROME1" else scaled

    difference = np.abs(before.astype(np.int32) - after.astype(np.int32))
    peak = int(difference.max())
    relative = difference.astype(np.float32) / max(peak, 1)
    heatmap = np.stack((255 * relative, 145 * relative, 48 * relative), axis=-1).astype(np.uint8)
    scale = max(1, 256 // max(before.shape))
    for column, heading, image in zip(
        st.columns(3), ("Original", "Converted", "Absolute difference"),
        (display(before), display(after), heatmap),
    ):
        with column:
            st.markdown(f"**{heading}**")
            if scale > 1:
                image = np.repeat(np.repeat(image, scale, axis=0), scale, axis=1)
            st.image(image, width="stretch")
    st.caption(
        f"Shared grayscale range: {low} to {high} stored units. "
        "Black in the difference map indicates zero change."
    )
    metrics = result.metrics
    for column, heading, value in zip(
        st.columns(3), ("Changed pixels", "Mean absolute error", "Maximum absolute error"),
        (metrics.changed_pixels, f"{metrics.mean_absolute_error:.3g}", metrics.max_absolute_error),
    ):
        column.metric(heading, value, border=True)


with st.sidebar:
    st.header("Workspace")
    if LOCAL_MODE:
        source = st.text_input(
            "Source folder", key="source_path", on_change=clear_scan, placeholder="Enter a local folder path",
            help="The path must be on the computer running Streamlit.",
        ).strip()
        scan_clicked = st.button(
            "Scan folder", key="scan_button", type="primary", width="stretch", disabled=not source,
        )
    else:
        source = DEMO_SOURCE
        scan_clicked = st.button("Load synthetic demo", key="demo_button", type="primary", width="stretch")
        st.caption("This hosted workspace uses a bundled synthetic CT image.")
    st.divider()
    st.subheader("JPEG Lossless decoder")
    codecs = codec_status()
    for syntax, ready in codecs.items():
        st.caption(f"Process 14 (.{syntax.rsplit('.', 1)[-1]}) · {'Available' if ready else 'Unavailable'}")
    if not all(codecs.values()):
        st.warning("Install pylibjpeg and pylibjpeg-libjpeg, then restart the app.")
    st.divider()
    if LOCAL_MODE:
        st.caption("Files stay on the computer running Streamlit. Converted DICOMs retain source identifiers.")

if scan_clicked:
    clear_scan()
    with st.spinner("Reading DICOM headers…"):
        try:
            st.session_state.scan = scan_folder(source)
        except (PreflightError, OSError, RuntimeError) as exc:
            st.error(str(exc) if isinstance(exc, PreflightError) else "The source path could not be resolved.")

scan = st.session_state.get("scan")
overview, inspector, conversion, viewer = st.tabs(["Overview", "Inspector", "Convert & Verify", "Viewer"])
if scan is None:
    with overview:
        with st.container(border=True):
            if LOCAL_MODE:
                st.subheader("Scan a DICOM folder")
                st.write("Enter a source folder in the sidebar. The scan reads headers in that folder and its subfolders.")
            else:
                st.subheader("Try the synthetic CT example")
                st.write("Load the example from the sidebar, then open Convert & Verify to run the JPEG Lossless check.")
            st.caption("Supported conversion: classic, single-frame monochrome CT, MR and PET in JPEG Lossless .57 or .70.")
    for tab in (inspector, conversion, viewer):
        with tab:
            st.info("Scan a source folder to continue.")
else:
    with overview:
        show_inventory(scan)
    with inspector:
        show_inspector(scan)
    with conversion:
        show_conversion(scan, codecs)
    with viewer:
        show_viewer(scan)
