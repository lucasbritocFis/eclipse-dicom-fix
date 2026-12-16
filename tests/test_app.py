from pathlib import Path

from pydicom.uid import JPEGLosslessSV1
import streamlit as st
from streamlit.testing.v1 import AppTest


def test_streamlit_scan_convert_view_and_clear(tmp_path, make_dicom, monkeypatch):
    monkeypatch.setenv("DICOM_PREFLIGHT_LOCAL", "1")
    get_option = st.get_option
    monkeypatch.setattr(st, "get_option", lambda key: "127.0.0.1" if key == "server.address" else get_option(key))
    source = tmp_path / "source"
    make_dicom(source / "slice", JPEGLosslessSV1, PhotometricInterpretation="MONOCHROME1")
    make_dicom(source / "second", JPEGLosslessSV1)
    destination = tmp_path / "converted"
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    assert not app.exception
    assert app.button(key="scan_button").disabled

    app.text_input(key="source_path").set_value(str(source)).run()
    app.button(key="scan_button").click().run()
    assert not app.exception
    assert any("2 scanned" in caption.value for caption in app.caption)
    assert app.button(key="convert_button").disabled

    app.text_input(key="output_path").set_value(str(destination)).run()
    assert not app.button(key="convert_button").disabled
    app.checkbox(key="choose_files").check().run()
    assert app.button(key="convert_button").disabled
    app.multiselect(key="selection").set_value(["Instance 0002"]).run()
    assert not destination.exists()
    app.button(key="convert_button").click().run()
    assert not app.exception
    assert "No pixels changed" in app.success[0].value
    assert any("Changed pixels: 0" in item.value for item in app.markdown)
    assert len(app.get("image") or app.get("imgs")) == 2
    assert any("pixels differ" in str(item.proto) for item in app.get("html"))
    assert len(app.get("download_button")) == 1
    assert len(list(destination.glob("*/verification.csv"))) == 1
    assert sorted(path.name for path in destination.glob("*/dicom/*")) == ["slice"]

    app.run()
    assert len(list(destination.glob("*/verification.csv"))) == 1
    app.text_input(key="source_path").set_value(str(tmp_path / "other")).run()
    assert not app.exception
    assert "scan" not in app.session_state
    assert "run" not in app.session_state
    assert all(b.label != "Convert & verify" for b in app.button)


def test_hosted_demo_converts_without_exposing_folders(monkeypatch):
    monkeypatch.delenv("DICOM_PREFLIGHT_LOCAL", raising=False)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    assert not app.exception and not app.warning and not app.text_input
    assert "run" not in app.session_state
    assert len(app.get("image") or app.get("imgs")) == 1
    assert app.button(key="convert_button").disabled is False

    app.button(key="convert_button").click().run()
    assert not app.exception
    assert "No pixels changed" in app.success[0].value
    assert any("Changed pixels: 0" in item.value for item in app.markdown)
    assert len(app.get("image") or app.get("imgs")) == 2
    assert any("pixels differ" in str(item.proto) for item in app.get("html"))
    assert len(app.get("download_button")) == 2

    next(button for button in app.button if button.label == "Start over").click().run()
    assert not app.exception
    assert "run" not in app.session_state
    assert len(app.get("image") or app.get("imgs")) == 1


def test_hosted_upload_requires_consent_then_converts_and_resets(tmp_path, make_dicom, monkeypatch):
    monkeypatch.delenv("DICOM_PREFLIGHT_LOCAL", raising=False)
    make_dicom(tmp_path / "one", JPEGLosslessSV1)
    make_dicom(tmp_path / "two", JPEGLosslessSV1)
    make_dicom(tmp_path / "native")
    files = [(name, (tmp_path / name).read_bytes(), "application/dicom") for name in ("one", "two", "native")]

    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    assert not app.exception
    assert app.file_uploader[0].disabled
    assert app.button(key="upload_button").disabled

    app.checkbox(key="upload_consent").check().run()
    assert not app.file_uploader[0].disabled
    app.file_uploader[0].set_value(files).run()
    app.button(key="upload_button").click().run()
    assert not app.exception
    assert any("3 scanned" in caption.value for caption in app.caption)
    workspace = Path(app.session_state.upload_workspace.name)
    assert workspace.is_dir()
    table = app.dataframe[0].value
    assert list(table["File"]) == ["one", "two", "native"]
    assert list(table["Transfer syntax"]) == [
        "JPEG Lossless SV1 (.70)", "JPEG Lossless SV1 (.70)", "Explicit VR Little Endian",
    ]

    app.button(key="upload_convert").click().run()
    assert not app.exception
    assert "All 2 files passed" in app.success[0].value
    assert any("one" in option for option in app.selectbox(key="viewer_instance").options)
    assert len(list(workspace.glob("output/*/dicom-check.zip"))) == 1
    assert "run_zip" not in app.session_state or isinstance(app.session_state.run_zip, Path)
    assert len(app.get("image") or app.get("imgs")) == 2
    assert any("pixels differ" in str(item.proto) for item in app.get("html"))
    labels = [button.label for button in app.get("download_button")]
    assert labels == ["Download converted files (ZIP)", "Download report (CSV)"]

    next(button for button in app.button if button.label == "Start over").click().run()
    assert not app.exception
    assert "upload_scan" not in app.session_state and "run" not in app.session_state
    assert not workspace.exists()
    assert app.button(key="convert_button").label == "Try the demo CT"
