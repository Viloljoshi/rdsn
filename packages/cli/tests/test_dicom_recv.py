"""dicom_recv.StoreSCP: per-association buffering + flush-on-release.

Tests drive the event handlers directly (no real network bind), since the
buffering/flush logic is the part with behaviour worth covering.
"""

import types

from pydicom.dataset import Dataset

from radiantshield_cli.dicom_recv import StoreSCP


def _ds():
    return Dataset()


def _assoc(ae_title="REMOTE_PACS"):
    # Mimics pynetdicom's event.assoc.requestor.ae_title
    return types.SimpleNamespace(requestor=types.SimpleNamespace(ae_title=ae_title))


def _store_event(ds, assoc):
    return types.SimpleNamespace(dataset=ds, file_meta=None, assoc=assoc)


def _released_event(assoc):
    return types.SimpleNamespace(assoc=assoc)


def test_buffers_per_association_then_flushes_on_release():
    received = []
    scp = StoreSCP(port=0, ae_title="EDGE", on_release=lambda ds, ae: received.append((ds, ae)))
    assoc = _assoc("HOROS")

    scp._handle_store(_store_event(_ds(), assoc))
    scp._handle_store(_store_event(_ds(), assoc))
    assert received == []  # nothing delivered until release

    scp._handle_released(_released_event(assoc))
    assert len(received) == 1
    datasets, source_ae = received[0]
    assert len(datasets) == 2
    assert source_ae == "HOROS"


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
    scp = StoreSCP(port=0, ae_title="EDGE", on_release=lambda ds, ae: received.append(len(ds)))
    a1, a2 = _assoc("A"), _assoc("B")
    scp._handle_store(_store_event(_ds(), a1))
    scp._handle_store(_store_event(_ds(), a2))
    scp._handle_store(_store_event(_ds(), a2))
    scp._handle_released(_released_event(a1))
    scp._handle_released(_released_event(a2))
    assert received == [1, 2]


def test_bytes_ae_title_is_decoded():
    received = []
    scp = StoreSCP(port=0, ae_title="EDGE", on_release=lambda ds, ae: received.append(ae))
    assoc = _assoc(b"BYTESAE ")
    scp._handle_store(_store_event(_ds(), assoc))
    scp._handle_released(_released_event(assoc))
    assert received == ["BYTESAE"]


def test_callback_exception_is_swallowed():
    def boom(ds, ae):
        raise RuntimeError("downstream relay failed")

    scp = StoreSCP(port=0, ae_title="EDGE", on_release=boom)
    assoc = _assoc()
    scp._handle_store(_store_event(_ds(), assoc))
    # must not raise — agent stays alive even if one relay fails
    scp._handle_released(_released_event(assoc))
