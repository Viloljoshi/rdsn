# Sample DICOM Files for Demo

This document explains how to obtain public-domain DICOM test files for the demo.
All files listed here are **free of patient-identifiable information (PHI)**.

---

## Option A — dcm4che Test Files (Recommended)

The dcm4che project ships a small set of DICOM test files alongside each release.
These are synthetic files generated for protocol testing — they contain a `PatientName`
tag with a placeholder value (`Test^Patient^Name`) so the PHI-diff "money shot" is
clearly visible during the demo.

### Download

```bash
# Replace VERSION with the latest dcm4che release tag, e.g. 5.33.1
VERSION=5.33.1

curl -L -o dcm4che-${VERSION}-bin.zip \
  https://github.com/dcm4che/dcm4che/releases/download/${VERSION}/dcm4che-${VERSION}-bin.zip

unzip dcm4che-${VERSION}-bin.zip "dcm4che-${VERSION}/etc/testdata/*" -d .
```

The test DICOM files land in `dcm4che-${VERSION}/etc/testdata/`.

### Verify — PatientName is present

```bash
dcmdump dcm4che-${VERSION}/etc/testdata/test.dcm | grep -i PatientName
```

Expected output (contains a placeholder name — not real PHI):

```
(0010,0010) LO [Test^Patient^Name]          # PatientName
```

This tag will be **absent** from the anonymised file downloaded from the dashboard,
which is the "money shot" for the PACS audience segment.

---

## Option B — Orthanc Built-in Test Instance

If you have Docker available, Orthanc ships a tiny synthetic DICOM instance that
can be used without any download:

```bash
# Pull and start Orthanc (creates a temporary container)
docker run --rm -p 8042:8042 -p 4242:4242 jodogne/orthanc

# In another terminal — download the built-in test instance
curl http://localhost:8042/instances \
  | jq -r '.[0]' \
  | xargs -I{} curl -o sample.dcm http://localhost:8042/instances/{}/file
```

---

## Option C — TCIA Public Dataset (CT/MR modalities)

For a more compelling demo with real CT or MR images (all de-identified by TCIA):

1. Visit https://www.cancerimagingarchive.net/collections/
2. Download the **RIDER Breast MRI** or **LIDC-IDRI** collection
3. Extract one `.dcm` file from the archive

These files are de-identified by TCIA but may retain some demographic tags set to
`ANONYMOUS`. Verify with `dcmdump | grep -i patient` before using.

---

## Verification Checklist

Before the demo, run the following against whichever file you choose:

```bash
# 1. File is a valid DICOM Part 10 file
dcmdump sample.dcm | head -5
# Expected: starts with (0002,0000) FileMetaInformationGroupLength

# 2. PatientName tag is present (required for the PHI-diff money shot)
dcmdump sample.dcm | grep -i PatientName
# Expected: shows a name value (placeholder or real)

# 3. File size is within the DICOM_MAX_FILE_MB limit (default 500 MB)
du -sh sample.dcm
```

---

## dcm4che CLI install (for storescu)

`storescu` is part of the dcm4che toolkit and is used to simulate a PACS C-STORE.

```bash
# macOS (Homebrew)
brew install dcm4che

# Linux — download the binary zip (see Option A above) and add to PATH
export PATH="$PATH:$(pwd)/dcm4che-${VERSION}/bin"

# Verify
storescu --version
```
