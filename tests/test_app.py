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
    destination = tmp_path / "converted"
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    assert not app.exception
    assert app.button(key="scan_button").disabled

    app.text_input(key="source_path").set_value(str(source)).run()
    app.button(key="scan_button").click().run()
    assert not app.exception
    assert [metric.value for metric in app.metric][:4] == ["1", "1", "1", "0"]
    assert app.button(key="convert_button").disabled

    app.text_input(key="output_path").set_value(str(destination))
    app.multiselect(key="selection").set_value(["Instance 0001"]).run()
    assert not app.button(key="convert_button").disabled
    assert not destination.exists()
    app.button(key="convert_button").click().run()
    assert not app.exception
    assert [metric.value for metric in app.tabs[0].metric] == ["0", "0", "0"]
    assert len(app.get("image") or app.get("imgs")) == 3
    assert len(app.get("download_button")) == 1
    assert len(list(destination.glob("*/verification.csv"))) == 1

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
    assert [metric.value for metric in app.tabs[0].metric] == ["0", "0", "0"]
    assert len(app.get("image") or app.get("imgs")) == 3
    assert len(app.get("download_button")) == 2
