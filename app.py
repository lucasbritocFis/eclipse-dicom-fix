"""Streamlit workspace for DICOM inspection and verified conversion."""

import os
from collections import Counter
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import streamlit as st
from pydicom import dcmread
from pydicom.pixels import pixel_array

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

ROOT = Path(__file__).resolve().parent
DEMO_SOURCE = ROOT / "examples" / "demo"
LOCAL_MODE = os.environ.get("DICOM_PREFLIGHT_LOCAL") == "1" and st.get_option("server.address") in (
    "127.0.0.1", "::1", "localhost",
)

st.set_page_config(page_title="DICOM Check", page_icon=":material/frame_inspect:", layout="wide")
stylesheet = (ROOT / ".streamlit" / "workspace.css").read_text(encoding="utf-8")
st.html(f"<style>{stylesheet}</style>")


def clear_scan():
    for key in ("scan", "run", "selection", "viewer_instance", "inspected_instance"):
        st.session_state.pop(key, None)


@st.cache_data(show_spinner=False)
def codec_status():
    return decoder_status()


@st.cache_data(show_spinner=False)
def demo_scan():
    return scan_folder(DEMO_SOURCE)


@st.cache_data(show_spinner=False)
def demo_image(relative_path):
    ds = dcmread(DEMO_SOURCE / relative_path)
    return pixel_array(ds, raw=True, decoding_plugin="pylibjpeg"), str(ds.PhotometricInterpretation)


def scan_controls():
    field, action = st.columns([4, 1], vertical_alignment="bottom")
    source = field.text_input(
        "Source folder", key="source_path", on_change=clear_scan, placeholder="Enter a local folder path",
        help="The path must be on the computer running Streamlit.",
    ).strip()
    if action.button("Scan folder", key="scan_button", type="primary", width="stretch", disabled=not source):
        clear_scan()
        with st.spinner("Reading DICOM headers…"):
            try:
                st.session_state.scan = scan_folder(source)
            except (PreflightError, OSError, RuntimeError) as exc:
                st.error(str(exc) if isinstance(exc, PreflightError) else "The source path could not be resolved.")
    return st.session_state.get("scan")


def show_inventory(scan):
    records = scan.records
    for column, label, count in zip(
        st.columns(4),
        ("Scanned", "DICOM files", "Eligible", "Review or unreadable"),
        (
            len(records),
            sum(r.status != UNREADABLE for r in records),
            sum(r.status == ELIGIBLE for r in records),
            sum(r.status in (REVIEW, UNREADABLE) for r in records),
        ),
    ):
        column.metric(label, count, border=True)
    if scan.inaccessible_folders:
        st.warning(f"{scan.inaccessible_folders} folder(s) could not be read. The inventory may be incomplete.")
    if not records:
        st.info("The selected folder contains no regular files to inspect.")
        return

    left, right = st.columns(2)
    status = left.selectbox("Status", ["All statuses", *sorted({r.status for r in records})])
    modality = right.selectbox("Modality", ["All modalities", *sorted({r.modality for r in records if r.modality})])
    selected = {
        r.label: r for r in records
        if status in ("All statuses", r.status) and modality in ("All modalities", r.modality)
    }
    if not selected:
        st.info("No files match these filters.")
        return
    st.dataframe(
        [
            {
                "Instance": r.label, "Modality": r.modality or "—", "SOP Class": r.sop_class or "—",
                "Transfer syntax": r.syntax or "—", "Compression": r.compression,
                "Lossy history": r.lossy_history, "Status": r.status,
            }
            for r in selected.values()
        ],
        hide_index=True,
        width="stretch",
    )
    record = selected[st.selectbox("Instance details", list(selected), key="inspected_instance")]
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
    counts = Counter(r.syntax for r in records if r.syntax)
    if counts:
        with st.expander("Transfer syntax distribution"):
            st.dataframe(
                [{"Transfer syntax": name, "Instances": count} for name, count in counts.most_common()],
                hide_index=True,
                width="stretch",
            )


def show_encoding(label, name, detail):
    st.html(
        '<dl class="encoding-row">'
        f"<dt>{escape(label)}</dt><dd>{escape(name)}<code>{escape(detail)}</code></dd>"
        "</dl>"
    )


def show_conversion(scan, codecs):
    st.subheader("Conversion")
    eligible = [r.label for r in scan.records if r.status == ELIGIBLE and codecs.get(r.syntax_uid)]
    valid_output = True
    if LOCAL_MODE:
        destination = st.text_input("Output folder", key="output_path", placeholder="Choose a folder outside the source tree")
        try:
            output_folder(scan.source, destination)
        except (PreflightError, OSError, RuntimeError) as exc:
            valid_output = False
            if destination.strip():
                st.warning(str(exc) if isinstance(exc, PreflightError) else "The output path could not be resolved.")
        selected = st.multiselect("Instances to convert", eligible, key="selection")
        st.caption("The output contains the selected instances.")
    else:
        if "demo_workspace" not in st.session_state:
            st.session_state.demo_workspace = TemporaryDirectory(prefix="dicom-preflight-demo-")
        destination = st.session_state.demo_workspace.name
        selected = eligible
        record = scan.records[0] if scan.records else None
        if record:
            show_encoding("SOURCE ENCODING", f"JPEG Lossless (.{record.syntax_uid.rsplit('.', 1)[-1]})", record.syntax_uid)

    show_encoding("TARGET ENCODING", "Explicit VR Little Endian", "1.2.840.10008.1.2.1 · Uncompressed")
    if not eligible:
        st.info("There are no eligible instances with an available decoder.")
    if st.button(
        "Convert & verify", key="convert_button", type="primary", width="stretch",
        disabled=not (selected and valid_output),
    ):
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
        show_report(st.session_state.run)
    else:
        st.caption("Verification checks stored pixels and DICOM metadata.")


def show_report(run):
    verified = sum(r.status == VERIFIED for r in run.results)
    if verified and verified == len(run.results):
        st.success(f"{verified} verified · Pixels and metadata match")
    else:
        st.warning(f"{verified} verified · {len(run.results) - verified} failed")
    if LOCAL_MODE:
        st.text(str(run.folder))
        st.dataframe(
            [{"Instance": r.record.label, "Status": r.status, "Verification": r.detail} for r in run.results],
            hide_index=True,
            width="stretch",
        )
    elif not verified:
        for result in run.results:
            st.caption(result.detail)
    if not run.report_saved:
        st.warning("The report could not be written to the output folder. Download a copy below.")
    st.download_button(
        "Download verification CSV", verification_csv(run.results),
        file_name="verification.csv", mime="text/csv", on_click="ignore", width="stretch",
    )
    if not LOCAL_MODE:
        for result in run.results:
            if result.output:
                st.download_button(
                    "Download converted DICOM", result.output.read_bytes(),
                    file_name=result.output.name, mime="application/dicom", on_click="ignore", width="stretch",
                )


def display_grayscale(array, low, high, photometric):
    scaled = ((array.astype(np.float32) - low) * (255 / max(high - low, 1))).astype(np.uint8)
    return 255 - scaled if photometric == "MONOCHROME1" else scaled


def enlarge_small_image(image, edge):
    scale = max(1, edge // max(image.shape[:2]))
    if scale > 1:
        return np.repeat(np.repeat(image, scale, axis=0), scale, axis=1)
    return image


def show_image_panel(scan, codecs):
    st.subheader("Image review")
    run = st.session_state.get("run")
    verified = {r.record.label: r for r in run.results if r.status == VERIFIED} if run else {}
    if verified:
        if len(verified) > 1:
            label = st.selectbox("Verified instance", list(verified), key="viewer_instance")
        else:
            label = next(iter(verified))
        show_comparison(scan, verified[label])
    elif not LOCAL_MODE and scan.records and codecs.get(scan.records[0].syntax_uid):
        record = scan.records[0]
        try:
            image, photometric = demo_image(record.relative_path)
        except Exception:
            st.warning("The synthetic source image could not be decoded.")
            return
        with st.container(key="source_preview"):
            st.image(
                enlarge_small_image(display_grayscale(image, int(image.min()), int(image.max()), photometric), 384),
                width=384,
            )
        st.caption(f"Original · Synthetic CT · {record.dimensions}")
    else:
        st.info("Verified instances appear here after conversion.")


def show_comparison(scan, result):
    try:
        before, after, photometric = viewer_pixels(scan, result)
    except PreflightError as exc:
        st.warning(str(exc))
        return

    low, high = min(int(before.min()), int(after.min())), max(int(before.max()), int(after.max()))
    difference = np.abs(before.astype(np.int32) - after.astype(np.int32))
    peak = int(difference.max())
    relative = difference.astype(np.float32) / max(peak, 1)
    heatmap = np.stack((255 * relative, 145 * relative, 48 * relative), axis=-1).astype(np.uint8)
    with st.container(key="comparison"):
        for column, heading, image in zip(
            st.columns(3), ("Original", "Converted", "Difference"),
            (display_grayscale(before, low, high, photometric), display_grayscale(after, low, high, photometric), heatmap),
        ):
            with column:
                st.markdown(f"**{heading}**")
                st.image(enlarge_small_image(image, 256), width="stretch")
    st.caption(f"{result.record.label} · Shared grayscale range {low} to {high} · Black indicates zero difference.")
    metrics = result.metrics
    for column, heading, value in zip(
        st.columns(3), ("Changed pixels", "Mean absolute error", "Maximum absolute error"),
        (metrics.changed_pixels, f"{metrics.mean_absolute_error:.3g}", metrics.max_absolute_error),
    ):
        column.metric(heading, value, border=True)


mode_label = "Local workspace" if LOCAL_MODE else "Synthetic demo"
st.html(f"""
<header class="workbench-masthead">
    <div>
        <h1>DICOM Check</h1>
        <p>JPEG Lossless conversion and pixel verification</p>
    </div>
    <small class="workbench-mode">{mode_label}</small>
</header>
""")

codecs = codec_status()
if not all(codecs.values()):
    unavailable = ", ".join(f".{uid.rsplit('.', 1)[-1]}" for uid, ready in codecs.items() if not ready)
    st.warning(f"JPEG Lossless decoder unavailable for {unavailable}. Install pylibjpeg and pylibjpeg-libjpeg.")

scan = scan_controls() if LOCAL_MODE else demo_scan()
workspace, inventory = st.tabs(["Workspace", "Inventory"])
with workspace:
    if scan is None:
        st.info("Scan a local DICOM folder to begin. Supported inputs include single-frame JPEG Lossless CT, MR and PET.")
    else:
        with st.container(key="workbench_columns"):
            images, conversion = st.columns([1.55, 1], gap="medium")
        with conversion, st.container(key="conversion_panel"):
            show_conversion(scan, codecs)
        with images, st.container(key="image_panel"):
            show_image_panel(scan, codecs)
with inventory:
    if scan is None:
        st.info("Scan a folder to inspect its DICOM headers.")
    else:
        show_inventory(scan)

st.caption("Research prototype · Eclipse import untested")
