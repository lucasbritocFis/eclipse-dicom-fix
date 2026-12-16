"""Streamlit interface for DICOM inspection and verified conversion."""

import os
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import streamlit as st
from pydicom import dcmread
from pydicom.pixels import pixel_array

from eclipse_dicom_fix import (
    ELIGIBLE,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_FILES,
    UNREADABLE,
    VERIFIED,
    PreflightError,
    convert_selected,
    decoder_status,
    output_folder,
    outputs_zip,
    scan_folder,
    stage_uploads,
    verification_csv,
    viewer_pixels,
)

ROOT = Path(__file__).resolve().parent
DEMO_SOURCE = ROOT / "examples" / "demo"
PROJECT_URL = "https://github.com/lucasbritocFis/eclipse-dicom-fix"
ISSUE_URL = "https://github.com/lucasbritocFis/eclipse-dicom-fix/issues/new?template=import-failure.yml"
SHORT_SYNTAX = {
    "1.2.840.10008.1.2": "Implicit VR Little Endian",
    "1.2.840.10008.1.2.1": "Explicit VR Little Endian",
    "1.2.840.10008.1.2.1.99": "Deflated Explicit VR Little Endian",
    "1.2.840.10008.1.2.2": "Explicit VR Big Endian",
    "1.2.840.10008.1.2.4.50": "JPEG Baseline (lossy)",
    "1.2.840.10008.1.2.4.51": "JPEG Extended (lossy)",
    "1.2.840.10008.1.2.4.57": "JPEG Lossless (.57)",
    "1.2.840.10008.1.2.4.70": "JPEG Lossless SV1 (.70)",
    "1.2.840.10008.1.2.4.80": "JPEG-LS Lossless (.80)",
    "1.2.840.10008.1.2.4.81": "JPEG-LS Near-Lossless (.81)",
    "1.2.840.10008.1.2.4.90": "JPEG 2000 Lossless (.90)",
    "1.2.840.10008.1.2.4.91": "JPEG 2000 (.91)",
    "1.2.840.10008.1.2.4.201": "HTJ2K Lossless (.201)",
    "1.2.840.10008.1.2.4.202": "HTJ2K Lossless RPCL (.202)",
    "1.2.840.10008.1.2.4.203": "HTJ2K (.203)",
    "1.2.840.10008.1.2.5": "RLE Lossless",
}
LOCAL_MODE = os.environ.get("DICOM_PREFLIGHT_LOCAL") == "1" and st.get_option("server.address") in (
    "127.0.0.1", "::1", "localhost",
)

st.set_page_config(page_title="DICOM Check", page_icon=":material/frame_inspect:", layout="wide")
stylesheet = (ROOT / ".streamlit" / "workspace.css").read_text(encoding="utf-8")
st.html(f"<style>{stylesheet}</style>")


def clear_scan():
    for key in ("scan", "run", "selection", "choose_files", "viewer_instance", "inspected_instance"):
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
    pixels = pixel_array(ds, raw=True, decoding_plugin="pylibjpeg")
    return grayscale(pixels, int(pixels.min()), int(pixels.max()), str(ds.PhotometricInterpretation))


def scan_controls():
    with st.container(key="scan_panel"):
        st.subheader("Open a DICOM folder")
        st.caption("Choose the folder with your original files. DICOM Check saves converted copies in a separate folder.")
        field, action = st.columns([4, 1], vertical_alignment="bottom")
        source = field.text_input(
            "Source folder", key="source_path", on_change=clear_scan, placeholder="Paste a folder path",
        ).strip()
        if action.button("Scan folder", key="scan_button", type="primary", width="stretch", disabled=not source):
            clear_scan()
            with st.spinner("Reading DICOM headers…"):
                try:
                    st.session_state.scan = scan_folder(source)
                except (PreflightError, OSError, RuntimeError) as exc:
                    st.error(str(exc) if isinstance(exc, PreflightError) else "The source path could not be resolved.")
    return st.session_state.get("scan")


def short_syntax(record):
    return SHORT_SYNTAX.get(record.syntax_uid, record.syntax) or "—"


def upload_name(record):
    """Return the uploaded file name without the numbered staging prefix."""
    return record.relative_path.name.split("_", 1)[-1]


def display_name(record):
    return upload_name(record) if "upload_scan" in st.session_state else record.relative_path.name


def conversion_label(record):
    return f"{short_syntax(record)} → Explicit VR Little Endian"


def external(url, text):
    return f'<a href="{escape(url)}" target="_blank" rel="noopener">{escape(text)}</a>'


def show_inventory(scan, file_names=False):
    records = scan.records
    readable = sum(record.status != UNREADABLE for record in records)
    candidates = sum(record.status == ELIGIBLE for record in records)
    st.caption(f"{len(records)} scanned · {readable} readable DICOM · {candidates} conversion candidates")
    if scan.inaccessible_folders:
        st.warning(f"{scan.inaccessible_folders} folder(s) could not be read. The scan may be incomplete.")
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
                "Instance": r.label, **({"File": upload_name(r)} if file_names else {}),
                "Modality": r.modality or "—", "SOP Class": r.sop_class or "—",
                "Transfer syntax": short_syntax(r), "Compression": r.compression,
                "Lossy history": r.lossy_history, "Status": r.status,
            }
            for r in selected.values()
        ],
        hide_index=True,
        width="stretch",
    )
    record = selected[st.selectbox("Instance details", list(selected), key="inspected_instance")]
    st.caption(f"{record.status} · {record.detail}")
    show_file_details(record)


def show_file_details(record):
    st.dataframe(
        [
            {"Attribute": "Modality", "Value": record.modality or "—"},
            {"Attribute": "SOP Class", "Value": record.sop_class or "—"},
            {"Attribute": "SOP Class UID", "Value": record.sop_class_uid or "—"},
            {"Attribute": "Source transfer syntax", "Value": record.syntax or "—"},
            {"Attribute": "Source Transfer Syntax UID", "Value": record.syntax_uid or "—"},
            {"Attribute": "Compression", "Value": record.compression},
            {"Attribute": "Lossy history", "Value": record.lossy_history},
            {"Attribute": "Image dimensions", "Value": record.dimensions or "—"},
        ],
        hide_index=True,
        width="stretch",
    )


def run_conversion(scan, selected, destination):
    st.session_state.pop("run", None)
    st.session_state.pop("run_zip", None)
    st.session_state.pop("viewer_instance", None)
    progress = st.progress(0, text="Checking source files…")

    def advance(done, total):
        progress.progress(done / total, text=f"Processed {done} of {total} files")

    try:
        st.session_state.run = convert_selected(scan, selected, destination, advance)
    except (PreflightError, OSError, RuntimeError) as exc:
        st.error(str(exc) if isinstance(exc, PreflightError) else "Conversion could not be started.")
    finally:
        progress.empty()


def show_local_conversion(scan, codecs):
    if scan.inaccessible_folders:
        st.warning(f"{scan.inaccessible_folders} folder(s) could not be read. The scan may be incomplete.")
    eligible = [r.label for r in scan.records if r.status == ELIGIBLE and codecs.get(r.syntax_uid)]
    if not eligible:
        st.info("No files are ready to convert. Open File details to see how each file was classified.")
        return

    with st.container(key="convert_panel"):
        st.subheader("Convert eligible files")
        st.caption(f"{len(eligible)} ready to convert · Output format: Explicit VR Little Endian")
        selected = eligible
        if len(eligible) > 1 and st.checkbox("Choose specific files", key="choose_files"):
            selected = st.multiselect("Files to convert", eligible, key="selection")
        destination = st.text_input("Save copies to", key="output_path", placeholder="Enter a different folder path")
        valid_output = False
        if destination.strip():
            try:
                output_folder(scan.source, destination)
                valid_output = True
            except (PreflightError, OSError, RuntimeError) as exc:
                st.warning(str(exc) if isinstance(exc, PreflightError) else "The output path could not be resolved.")
        if st.button(
            "Convert & verify", key="convert_button", type="primary", disabled=not (selected and valid_output),
        ):
            run_conversion(scan, selected, destination)


def show_demo_start(scan, codecs):
    eligible = [record for record in scan.records if record.status == ELIGIBLE and codecs.get(record.syntax_uid)]
    with st.container(key="demo_intro"):
        actions, preview = st.columns([1.25, 1], vertical_alignment="center", gap="large")
        with actions:
            st.html("""
<div class="dc-hero">
    <span class="dc-eyebrow">DICOM import troubleshooting for radiotherapy</span>
    <h1>Why won't this scan import into the planning system?</h1>
    <p>See how every image is encoded. Convert JPEG Lossless to uncompressed DICOM,
    then prove that no pixel and no metadata changed.</p>
</div>
""")
            with st.container(horizontal=True, gap="small", key="hero_actions"):
                start = st.button("Try the demo CT", key="convert_button", type="primary", disabled=not eligible)
                st.html('<a class="dc-secondary" href="#check-your-own-files">Check your own files</a>')
            if start:
                if "demo_workspace" not in st.session_state:
                    st.session_state.demo_workspace = TemporaryDirectory(prefix="dicom-preflight-demo-")
                run_conversion(scan, [record.label for record in eligible], st.session_state.demo_workspace.name)
                if "run" in st.session_state:
                    st.rerun()
        with preview, st.container(key="demo_sample"):
            if eligible:
                record = eligible[0]
                try:
                    st.image(enlarge(demo_image(record.relative_path)), width="stretch",
                             alt="Synthetic CT slice used by the demo")
                except (OSError, RuntimeError, ValueError):
                    st.caption("The sample image could not be previewed.")
                st.html(f"""
<div class="dc-sample-meta">
    <span>Synthetic CT · no patient data</span>
    <span class="dc-pill dc-pill-amber">{escape(short_syntax(record))}</span>
</div>
""")
            else:
                st.warning("The sample is unavailable. Check that the JPEG Lossless decoder is installed.")
    st.html("""
<section id="how" class="dc-steps">
    <div class="dc-step"><b>1 · Inspect</b><strong>Read the transfer syntax</strong>
        <span>Modality, SOP class, compression and lossy history for every file.</span></div>
    <div class="dc-step"><b>2 · Convert</b><strong>Write uncompressed DICOM</strong>
        <span>Explicit VR Little Endian. The original file is never modified.</span></div>
    <div class="dc-step"><b>3 · Verify</b><strong>Compare every pixel</strong>
        <span>Reopen the copy and check pixels, metadata and geometry.</span></div>
</section>
""")


def reset_hosted():
    for key in ("run", "upload_scan", "run_zip"):
        st.session_state.pop(key, None)
    workspace = st.session_state.pop("upload_workspace", None)
    if workspace is not None:
        workspace.cleanup()
    st.session_state.uploader_round = st.session_state.get("uploader_round", 0) + 1


def show_upload_start():
    with st.container(key="upload_panel"):
        st.subheader("Check your own files")
        st.caption(
            f"Upload up to {MAX_UPLOAD_FILES} DICOM files ({MAX_UPLOAD_BYTES // 2**20} MB in total), such as the slices of one series. "
            "They are processed in a temporary folder on this server and removed when you select "
            "Start over or your session ends. For identifiable data, run DICOM Check locally."
        )
        consent = st.checkbox(
            "These files are anonymized and contain no patient-identifiable information.", key="upload_consent",
        )
        files = st.file_uploader(
            "DICOM files", accept_multiple_files=True, disabled=not consent, max_upload_size=50,
            key=f"uploader_{st.session_state.get('uploader_round', 0)}",
        )
        if st.button("Check files", key="upload_button", type="primary", disabled=not (consent and files)):
            workspace = TemporaryDirectory(prefix="dicom-check-upload-")
            try:
                with st.spinner("Reading DICOM headers…"):
                    source = stage_uploads(((f.name, f.getvalue()) for f in files), Path(workspace.name) / "source")
                    scan = scan_folder(source)
            except (PreflightError, OSError) as exc:
                workspace.cleanup()
                st.error(str(exc) if isinstance(exc, PreflightError) else "The uploaded files could not be saved.")
                return
            st.session_state.upload_workspace = workspace
            st.session_state.upload_scan = scan
            st.rerun()


def show_upload_inventory(scan, codecs):
    eligible = [r.label for r in scan.records if r.status == ELIGIBLE and codecs.get(r.syntax_uid)]
    with st.container(key="upload_panel"):
        st.subheader("Your files")
        if eligible:
            st.caption(f"{len(eligible)} ready to convert · Output format: Explicit VR Little Endian")
            if st.button(f"Convert & verify {len(eligible)} file(s)", key="upload_convert", type="primary"):
                run_conversion(scan, eligible, Path(st.session_state.upload_workspace.name) / "output")
                if "run" in st.session_state:
                    st.rerun()
        else:
            st.info("None of these files can be converted. The table shows each file's encoding and the reason.")
        show_inventory(scan, file_names=True)
        st.button("Start over", key="upload_reset", on_click=reset_hosted)


def show_results(scan, run):
    verified = {r.record.label: r for r in run.results if r.status == VERIFIED}
    failures = [r for r in run.results if r.status != VERIFIED]

    with st.container(key="result_panel"):
        if len(verified) == 1:
            only = next(iter(verified.values())).record
            subtitle = f"{display_name(only)} · {conversion_label(only)}"
        else:
            subtitle = f"{len(run.results)} file(s) · Output: Explicit VR Little Endian (uncompressed)"
        with st.container(key="result_head"):
            title, status = st.columns([3, 2], vertical_alignment="center")
            title.html(f'<div class="dc-head"><h2>Conversion result</h2><p>{escape(subtitle)}</p></div>')
            with status:
                if not failures and verified:
                    st.success(
                        "No pixels changed. DICOM metadata was preserved."
                        if len(verified) == 1 else f"All {len(verified)} files passed pixel and metadata verification.",
                        icon=":material/check_circle:",
                    )
                elif failures:
                    st.warning(f"{len(verified)} verified · {len(failures)} failed")
        if failures:
            with st.expander("Why files failed", expanded=not verified):
                for result in failures:
                    st.write(f"{result.record.label} · {result.detail}")

        if verified:
            uploaded = "upload_scan" in st.session_state
            label = (
                st.selectbox(
                    "Image to compare", list(verified), key="viewer_instance",
                    format_func=lambda item: f"{item} · {upload_name(verified[item].record)}" if uploaded else item,
                )
                if len(verified) > 1 else next(iter(verified))
            )
            result = verified[label]
            if len(verified) > 1:
                st.caption(f"{display_name(result.record)} · {conversion_label(result.record)}")
            show_comparison(scan, result)

        if LOCAL_MODE:
            st.caption(f"Output folder: {run.folder}")
        if not run.report_saved:
            st.warning("The report could not be written to the output folder. Download a copy below.")

        with st.container(horizontal=True, gap="small"):
            if not LOCAL_MODE and len(verified) > 1:
                if "run_zip" not in st.session_state:
                    try:
                        st.session_state.run_zip = outputs_zip(run.results, run.folder / "dicom-check.zip")
                    except (PreflightError, OSError):
                        st.session_state.run_zip = None
                if st.session_state.run_zip:
                    zip_path = st.session_state.run_zip
                    st.download_button(
                        "Download converted files (ZIP)", lambda: zip_path.read_bytes(), file_name="dicom-check.zip",
                        mime="application/zip", type="primary", on_click="ignore",
                    )
                else:
                    st.warning("The converted files could not be packaged. Start over and try again.")
            elif not LOCAL_MODE and verified and result.output:
                st.download_button(
                    "Download DICOM", result.output.read_bytes(), file_name=result.output.name,
                    mime="application/dicom", type="primary", on_click="ignore",
                )
            st.download_button(
                "Download report (CSV)", verification_csv(run.results),
                file_name="verification.csv", mime="text/csv", on_click="ignore",
            )
            if not LOCAL_MODE:
                st.button("Start over", on_click=reset_hosted)


def grayscale(array, low, high, photometric):
    scaled = ((array.astype(np.float32) - low) * (255 / max(high - low, 1))).astype(np.uint8)
    return 255 - scaled if photometric == "MONOCHROME1" else scaled


def enlarge(image):
    scale = max(1, 256 // max(image.shape[:2]))
    return np.repeat(np.repeat(image, scale, axis=0), scale, axis=1) if scale > 1 else image


def show_comparison(scan, result):
    try:
        before, after, photometric = viewer_pixels(scan, result)
    except PreflightError as exc:
        st.warning(str(exc))
        return

    low, high = min(int(before.min()), int(after.min())), max(int(before.max()), int(after.max()))
    difference = np.abs(before.astype(np.int32) - after.astype(np.int32))
    relative = difference.astype(np.float32) / max(int(difference.max()), 1)
    heatmap = np.stack((255 * relative, 145 * relative, 48 * relative), axis=-1).astype(np.uint8)
    metrics = result.metrics
    rows, cols = before.shape[:2]
    with st.container(key="comparison"):
        for column, label, image in zip(
            st.columns(3, gap="small"), ("Original", "Converted", "Difference"),
            (grayscale(before, low, high, photometric), grayscale(after, low, high, photometric), heatmap),
        ):
            with column:
                st.html(f'<span class="dc-fig-label">{label}</span>')
                if label == "Difference" and metrics.changed_pixels == 0:
                    st.html(f"""
<div class="dc-zero" style="aspect-ratio: {cols} / {rows}">
    <strong>0</strong><span>pixels differ</span>
</div>
""")
                else:
                    st.image(enlarge(image), width="stretch", alt=f"{label} image")
    if metrics.changed_pixels:
        st.caption("Brighter pixels in the difference image changed more. Black means zero change.")

    def size(value):
        return f"{value / 1024:.1f}" if value is not None else "—"

    changed_class = "dc-ok" if metrics.changed_pixels == 0 else "dc-bad"
    st.html(f"""
<div class="dc-tiles">
    <div class="dc-tile"><span>Pixels compared</span><strong>{before.size:,}</strong></div>
    <div class="dc-tile"><span>Changed</span><strong class="{changed_class}">{metrics.changed_pixels:,}</strong></div>
    <div class="dc-tile"><span>Max difference</span><strong>{metrics.max_absolute_error}</strong></div>
    <div class="dc-tile"><span>File size</span><strong>{size(result.input_bytes)} → {size(result.output_bytes)} KB</strong></div>
</div>
<div class="dc-table-wrap">
<table class="dc-table">
    <thead><tr><th scope="col" style="width: 26%">Check</th><th scope="col" style="width: 54%">Detail</th>
        <th scope="col" style="width: 20%">Result</th></tr></thead>
    <tbody>
        <tr><th scope="row">Pixel values</th><td class="dc-detail">Stored integers decoded again from the written copy</td>
            <td class="dc-ok">Match</td></tr>
        <tr><th scope="row">Metadata</th><td class="dc-detail">Every attribute except the encoding fields</td>
            <td class="dc-ok">Match</td></tr>
        <tr><th scope="row">Geometry</th><td class="dc-detail">Position, orientation, pixel spacing, rescale</td>
            <td class="dc-ok">Match</td></tr>
        <tr><th scope="row">Source file</th><td class="dc-detail">SHA-256 before and after conversion</td>
            <td class="dc-ok">Unchanged</td></tr>
    </tbody>
</table>
</div>
""")
    with st.expander("Pixel measurements"):
        st.caption(f"{result.record.label} · Shared grayscale range {low} to {high}")
        st.write(f"Changed pixels: {metrics.changed_pixels}")
        st.write(f"Mean absolute error: {metrics.mean_absolute_error:.3g}")
        st.write(f"Maximum absolute error: {metrics.max_absolute_error}")


on_start = not LOCAL_MODE and "run" not in st.session_state and "upload_scan" not in st.session_state
nav = ['<a href="#how">How it works</a>', '<a href="#check-your-own-files">Your files</a>'] if on_start else []
nav.append(external(PROJECT_URL, "GitHub"))
mode_label = "Local processing" if LOCAL_MODE else "Online · Anonymized data only"
st.html(f"""
<header class="dc-masthead">
    <div class="dc-brand">
        <span class="dc-logo" aria-hidden="true"></span>
        <strong>DICOM Check</strong>
        <span class="dc-pill">Research prototype</span>
        <span class="dc-mode">{mode_label}</span>
    </div>
    <nav>{"".join(nav)}</nav>
</header>
""")

codecs = codec_status()
if not all(codecs.values()):
    unavailable = ", ".join(f".{uid.rsplit('.', 1)[-1]}" for uid, ready in codecs.items() if not ready)
    st.warning(f"JPEG Lossless decoder unavailable for {unavailable}. Install pylibjpeg and pylibjpeg-libjpeg.")

if LOCAL_MODE:
    scan = scan_controls()
    if scan is not None:
        show_local_conversion(scan, codecs)
        if "run" in st.session_state:
            show_results(scan, st.session_state.run)
        with st.expander("File details"):
            show_inventory(scan)
else:
    upload_scan = st.session_state.get("upload_scan")
    scan = upload_scan or demo_scan()
    if "run" in st.session_state:
        show_results(scan, st.session_state.run)
    elif upload_scan is not None:
        show_upload_inventory(upload_scan, codecs)
    else:
        show_demo_start(scan, codecs)
    if upload_scan is None and scan.records:
        with st.expander("Demo file details"):
            show_file_details(scan.records[0])
            st.caption("Output format: Explicit VR Little Endian (1.2.840.10008.1.2.1)")
    if upload_scan is None and "run" not in st.session_state:
        show_upload_start()

local_link = "" if LOCAL_MODE else external(f"{PROJECT_URL}#run-on-windows", "Run it on your computer")
st.html(f"""
<footer class="dc-footer">
    <span>By {external("https://github.com/lucasbritocFis", "Lucas Brito")} · MIT license ·
        Research prototype, not validated for clinical use · Eclipse TPS import untested</span>
    <span class="dc-footer-links">{local_link}{external(PROJECT_URL, "GitHub")}
        {external(ISSUE_URL, "Report an import failure")}</span>
</footer>
""")
