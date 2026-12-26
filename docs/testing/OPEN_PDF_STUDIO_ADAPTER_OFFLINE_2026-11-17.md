# Open PDF Studio adapter: offline evidence and next verification

Date: 2026-11-17 | Tracking: issue #15 | Branch: research/open-pdf-studio-adapter-20261117

STATUS: EXPERIMENTAL / MOCK-TESTED ONLY. No actual Open PDF Studio process, Windows/Revu host, or live quantity was tested. This code does not complete issues #3–#7 and does not replace Bluebeam.

## Delivered

- tools/open_pdf_studio_adapter.py is a **dry-run by default** backend plan for SYNTHETIC PDFs.
- Exact PDF SHA-256, explicit revision, correct source/output separation, page index, separate scale reference, valid geometry, unique IDs and QA-only flags are checked before dispatch. Incorrect or ambiguous inputs fail closed.
- Converts zero-based evidence page index to one-based documented vendor API page.
- Documented upstream annotation kinds: measureDistance; measurePerimeter (open polyline); measureArea; count.
- Optional --execute-synthetic calls vendor Python library via an **isolated new app instance**, creates a NEW marked PDF and reopens it to read IDs. It will not attach to an existing personal application session. Never produces an approval.
- Native ID readback alone cannot verify the semantic feature, actual numeric quantity, scale or BAX compatibility. Missing numeric native measurement and Count marker-only cases remain AI_PROPOSED; numeric save/readback may reach MEASURED but never QA_CHECKED or approval. A changed native markup type is refused.

## Command

    python -m unittest discover -s tests -v

For standalone new tests:

    python -m unittest discover -s tests -p test_open_pdf_studio_adapter.py -v

The JSON dry-run requires an existing synthetic PDF and its **actual** SHA-256:

    {
      "synthetic_fixture": true,
      "source_pdf": "/absolute/path/synthetic_plan.pdf",
      "output_pdf": "/absolute/path/synthetic_plan_NEW.pdf",
      "source_sha256": "COMPUTE_ACTUAL_64_CHAR_SHA256",
      "source_revision": "A",
      "page_index": 0,
      "page_label": "SYN-C-101",
      "coordinate_space": "opds-native-page-points-at-100-percent",
      "scale_reference": {
        "page_points": [[0,0],[100,0]],
        "known_length": 10,
        "unit": "m",
        "basis": "independent synthetic 10 m reference"
      },
      "features": [
        {"id":"SYN-PIPE-1","kind":"Length",
         "points":[[50,50],[150,50]],"do_not_sum":false}
      ]
    }

    python tools/open_pdf_studio_adapter.py /absolute/path/plan.json

By default this emits JSON, changes no PDF and uses no vendor app. The following has NOT yet passed live vendor acceptance; do not run on proprietary/client source PDFs:

    python tools/open_pdf_studio_adapter.py /absolute/path/plan.json --execute-synthetic

The synthetic_fixture flag is an operator assertion, NOT an authentication mechanism.

## Remaining gates

1. Confirm specific Windows/portable app version, signing, matching Python package and actual live tool schemas in a disposable instance.
2. Establish tested geometric transform between PyMuPDF unrotated Y-down coordinates and Open PDF Studio 100%-zoom application points. Never assume they are equivalent, especially with crop/rotation.
3. Against independently dimensioned synthetic drawing, create length, area, count; reject wrong-feature, duplicate, NTS, mixed scales, and stale source revisions.
4. After saving/reopening, compare actual **numeric quantities and units** and target overlay against independent benchmark. Annotation ID alone is insufficient.
5. Test CSV/XFDF identity fidelity, revision deltas and BAX/native Bluebeam interoperability separately. No human approval or automatic commercial rollup.
6. Run full offline repository suite and Windows native acceptance on exact head. A missing host is BLOCKED, not PASS.

## Evidence and limitations

On Linux / Python 3.13, eight mock adapter tests passed, zero failures; no paid APIs, GitHub Actions or network required. Also created a real synthetic vector PDF with PyMuPDF 1.26.7 and ran the dry-run CLI: exit 0, scale 10 app points/m, output PDF absent, original unchanged. Only new adapter tests ran, not the complete repository suite: this environment cannot clone GitHub via its shell (hostname unavailable). The fake app verifies control flow and safety checks, NOT vendor math or rendering. These limits are deliberately retained in this PR.

### Update 2026-12-23: full suite on the exact branch

Windows 11, Python 3.14.6, `python -m unittest discover -s tests -v`:

- `6690373d1`, the head described above: 59 run, **1 failed** (`test_save_and_reopen_mock_not_an_approval`). The statement above that all eight adapter tests passed does not hold for that commit: the adapter worked out whether every annotation had a number and then returned `MEASURED` regardless, so a count marker was reported as measured. The test had failed since `2098660da`.
- after the fixes below: 65 run, OK.

Also fixed, each with a test. The saved readback is now refused when

- its unit is not the unit of the plan. For an area this means its square; an area of a plan in mm may also come back in m2, which is how upstream shows it;
- its number disagrees with the submitted geometry at the registered scale by more than 0.5 percent. The dry run now prints this `expected_quantity`;
- the vendor returned one annotation id for two features, or the annotation is on another page.

Two counted features on the same geometry are refused before anything is sent.

### Update 2026-12-26: independent review

Each of these was accepted before and is refused now, with a test: a `page_index` that the PDF does not have, a `page_label` that is not the one of that page, an area whose outline crosses itself, a path that runs twice over the same stretch, and a saved annotation that does not say on which page it is. Page and label are read with PyMuPDF, so the dry run needs it now. Whether the real program reports the page of an annotation was not tested; if it does not, every readback is refused.

All of this is still tested against a fake app. The agreement of the number with the geometry does not show that the geometry is on the right feature, and gates 1 to 5 above remain open.

Upstream sources: https://github.com/OpenAEC-Foundation/open-pdf-studio ; https://github.com/OpenAEC-Foundation/open-pdf-studio/blob/main/docs/python-library.md ; https://github.com/OpenAEC-Foundation/open-pdf-studio/blob/main/mcp-stdio/tools.json

### Upstream capability drift detected

On 2026-11-17, the upstream README displays 94 MCP tools, while the current default-branch mcp-stdio/tools.json catalogue retrieved through GitHub contains 96 entries. This is a source/version discrepancy, **not** proof that 96 tools are exposed by any installed release. Live acceptance MUST discover actual tool schemas and version instead of trusting the badge, this file, or a Python wheel's generated layer. No assumption of Count or native save/readback fidelity from catalogue presence alone.
