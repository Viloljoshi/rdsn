"""dicom_send: C-STORE SCU + C-ECHO, with a fake pynetdicom AE (no real network)."""

from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from radiantshield_cli import dicom_send

_CT = "1.2.840.10008.5.1.4.1.1.2"


def make_ds():
    ds = Dataset()
    ds.SOPClassUID = _CT
    ds.SOPInstanceUID = generate_uid()
    fm = FileMetaDataset()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta = fm
    return ds


class _Status:
    def __init__(self, code):
        self.Status = code


class FakeAssoc:
    def __init__(self, *, established=True, store_status=0x0000, echo_status=0x0000):
        self.is_established = established
        self._store_status = store_status
        self._echo_status = echo_status
        self.stored = []
        self.released = False

    def send_c_store(self, ds):
        self.stored.append(ds)
        return None if self._store_status is None else _Status(self._store_status)

    def send_c_echo(self):
        return _Status(self._echo_status)

    def release(self):
        self.released = True


class FakeAE:
    # Controller knobs set per-test before calling into dicom_send.
    established = True
    store_status = 0x0000
    echo_status = 0x0000
    last_assoc = None

    def __init__(self, ae_title=None):
        self.ae_title = ae_title
        self.network_timeout = None
        self.requested = []

    def add_requested_context(self, *args, **kwargs):
        self.requested.append(args)

    def associate(self, host, port, ae_title=None):
        FakeAE.last_assoc = FakeAssoc(
            established=FakeAE.established,
            store_status=FakeAE.store_status,
            echo_status=FakeAE.echo_status,
        )
        return FakeAE.last_assoc


def _patch_ae(monkeypatch, **knobs):
    for k, v in knobs.items():
        setattr(FakeAE, k, v)
    monkeypatch.setattr(dicom_send, "AE", FakeAE)
    # c_echo pre-checks TCP reachability; default it to "port open" so the
    # association logic is what's under test (the no-TCP path has its own test).
    monkeypatch.setattr(dicom_send, "tcp_reachable", lambda *a, **k: True)


# ── _read ────────────────────────────────────────────────────────────────────

def test_read_passes_through_dataset():
    ds = make_ds()
    assert dicom_send._read(ds) is ds


# ── send_datasets ─────────────────────────────────────────────────────────────

def test_send_all_success(monkeypatch):
    _patch_ae(monkeypatch, established=True, store_status=0x0000)
    res = dicom_send.send_datasets(
        [make_ds(), make_ds()], host="h", port=1, called_ae="SCP", calling_ae="EDGE"
    )
    assert res.ok and res.files_sent == 2 and res.files_total == 2
    assert FakeAE.last_assoc.released is True


def test_send_stops_on_store_failure(monkeypatch):
    _patch_ae(monkeypatch, established=True, store_status=0xA700)  # out of resources
    res = dicom_send.send_datasets(
        [make_ds(), make_ds()], host="h", port=1, called_ae="SCP", calling_ae="EDGE"
    )
    assert not res.ok
    assert res.files_sent == 0
    assert "A700" in (res.error or "")
    assert FakeAE.last_assoc.released is True  # still releases


def test_send_association_not_established(monkeypatch):
    _patch_ae(monkeypatch, established=False)
    res = dicom_send.send_datasets(
        [make_ds()], host="h", port=1, called_ae="SCP", calling_ae="EDGE"
    )
    assert not res.ok and res.files_sent == 0
    assert "associate" in (res.error or "").lower()


def test_send_empty_list(monkeypatch):
    _patch_ae(monkeypatch)
    res = dicom_send.send_datasets([], host="h", port=1, called_ae="SCP", calling_ae="EDGE")
    assert not res.ok and res.files_total == 0


def test_send_skips_unparseable_bytes(monkeypatch):
    _patch_ae(monkeypatch, established=True, store_status=0x0000)
    res = dicom_send.send_datasets(
        [make_ds(), b"not-a-dicom"], host="h", port=1, called_ae="SCP", calling_ae="EDGE"
    )
    # the junk is dropped during parse; the one real dataset is sent
    assert res.files_total == 1 and res.files_sent == 1 and res.ok


def test_send_null_status_is_failure(monkeypatch):
    _patch_ae(monkeypatch, established=True, store_status=None)  # connection lost
    res = dicom_send.send_datasets(
        [make_ds()], host="h", port=1, called_ae="SCP", calling_ae="EDGE"
    )
    assert not res.ok and "no status" in (res.error or "").lower()


# ── c_echo ────────────────────────────────────────────────────────────────────

def test_c_echo_success(monkeypatch):
    _patch_ae(monkeypatch, established=True, echo_status=0x0000)
    ok, detail = dicom_send.c_echo(host="h", port=1, called_ae="SCP", calling_ae="EDGE")
    assert ok and "SCP@h:1" in detail


def test_c_echo_non_zero_status(monkeypatch):
    _patch_ae(monkeypatch, established=True, echo_status=0x0122)
    ok, _ = dicom_send.c_echo(host="h", port=1, called_ae="SCP", calling_ae="EDGE")
    assert not ok


def test_c_echo_not_established(monkeypatch):
    # TCP connects (port open) but the DICOM association is rejected.
    _patch_ae(monkeypatch, established=False)
    ok, detail = dicom_send.c_echo(host="h", port=1, called_ae="SCP", calling_ae="EDGE")
    assert not ok and "could not associate" in detail.lower()


def test_c_echo_unreachable_fails_fast(monkeypatch):
    # No TCP connect → fast fail, no DICOM association attempted.
    monkeypatch.setattr(dicom_send, "tcp_reachable", lambda *a, **k: False)
    ok, detail = dicom_send.c_echo(host="h", port=1, called_ae="SCP", calling_ae="EDGE")
    assert not ok and "unreachable" in detail.lower()
