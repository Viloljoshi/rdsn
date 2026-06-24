"""dicom_recv.StoreSCP: per-association disk-spill + flush-on-release.

Tests drive the event handlers directly (no real network bind), since the
spill/flush logic is the part with behaviour worth covering.

Callback signature: on_release(paths: list[Path], tmp_dir: Path, source_ae: str | None)
"""

import io
import types
from pathlib import Path

import pydicom
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

from radiantshield_cli.dicom_recv import StoreSCP


def _ds() -> Dataset:
    """Minimal valid DICOM dataset with file_meta so save_as works."""
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = CTImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.Modality = "CT"
    return ds


def _assoc(ae_title="REMOTE_PACS"):
    return types.SimpleNamespace(requestor=types.SimpleNamespace(ae_title=ae_title))


def _store_event(ds, assoc):
    return types.SimpleNamespace(dataset=ds, file_meta=ds.file_meta, assoc=assoc)


def _released_event(assoc):
    return types.SimpleNamespace(assoc=assoc)


def test_spills_to_disk_and_flushes_on_release():
    received = []
    scp = StoreSCP(port=0, ae_title="EDGE",
                   on_release=lambda paths, tmp_dir, ae: received.append((paths, tmp_dir, ae)))
    assoc = _assoc("HOROS")

    scp._handle_store(_store_event(_ds(), assoc))
    scp._handle_store(_store_event(_ds(), assoc))
    assert received == []  # nothing delivered until release

    scp._handle_released(_released_event(assoc))
    assert len(received) == 1
    paths, tmp_dir, source_ae = received[0]
    assert len(paths) == 2
    assert source_ae == "HOROS"
    # Files are real .dcm paths on disk
    assert all(p.exists() for p in paths)
    assert all(p.suffix == ".dcm" for p in paths)
    # Each file is a readable DICOM
    for p in paths:
        ds = pydicom.dcmread(str(p), stop_before_pixels=True)
        assert str(ds.Modality) == "CT"
    # Cleanup
    import shutil; shutil.rmtree(tmp_dir, ignore_errors=True)


def test_store_returns_success_status():
    scp = StoreSCP(port=0, ae_title="EDGE", on_release=lambda *a: None)
    assert scp._handle_store(_store_event(_ds(), _assoc())) == 0x0000


def test_release_with_no_stores_does_not_call_back():
    calls = []
    scp = StoreSCP(port=0, ae_title="EDGE", on_release=lambda *a: calls.append(a))
    scp._handle_released(_released_event(_assoc()))
    assert calls == []


def test_separate_associations_are_isolated():
    received = []
    scp = StoreSCP(port=0, ae_title="EDGE",
                   on_release=lambda paths, tmp_dir, ae: received.append(len(paths)))
    a1, a2 = _assoc("A"), _assoc("B")
    scp._handle_store(_store_event(_ds(), a1))
    scp._handle_store(_store_event(_ds(), a2))
    scp._handle_store(_store_event(_ds(), a2))
    scp._handle_released(_released_event(a1))
    scp._handle_released(_released_event(a2))
    assert received == [1, 2]


def test_bytes_ae_title_is_decoded():
    received = []
    scp = StoreSCP(port=0, ae_title="EDGE",
                   on_release=lambda paths, tmp_dir, ae: received.append(ae))
    assoc = _assoc(b"BYTESAE ")
    scp._handle_store(_store_event(_ds(), assoc))
    scp._handle_released(_released_event(assoc))
    assert received == ["BYTESAE"]


def test_callback_exception_is_swallowed():
    def boom(paths, tmp_dir, ae):
        raise RuntimeError("downstream relay failed")

    scp = StoreSCP(port=0, ae_title="EDGE", on_release=boom)
    assoc = _assoc()
    scp._handle_store(_store_event(_ds(), assoc))
    # must not raise — agent stays alive even if one relay fails
    scp._handle_released(_released_event(assoc))
