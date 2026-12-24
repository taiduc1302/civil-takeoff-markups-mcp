"""Local source SHA/revision/page readback, never an approval test."""
import contextlib
import hashlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from validate_evidence_register import validate
from verify_source_register import main, verify_pdf_source


class SourceRegisterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pdf = Path(self.tmp.name) / "synthetic.pdf"
        doc = fitz.open()
        doc.new_page(width=400, height=300)
        doc.set_page_labels([{"startpage": 0, "prefix": "SYN-C-", "style": "D", "firstpagenum": 101}])
        doc.save(self.pdf)
        doc.close()
        self.hash = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        self.row = {"source_sha256": self.hash, "source_revision": "A", "page_index": 0, "page_label": "SYN-C-101"}
        self.register = {"schema_version": 1, "markups": [self.row]}

    def test_identical_bytes_page_and_revision_match_without_approval(self):
        r = verify_pdf_source(self.register, self.pdf, "A")
        self.assertTrue(r["source_match"])
        self.assertEqual(r["matched"][0]["page_label"], "SYN-C-101")
        self.assertEqual(r["matched"][0]["rotation"], 0)
        self.assertFalse(r["commercial_handoff_approved"])
        self.assertFalse(r["reviewer_authenticated"])
        self.assertFalse(r["scale_verified"])

    def test_revised_bytes_block_old_markup(self):
        self.pdf.write_bytes(self.pdf.read_bytes() + b"\n% synthetic revision B")
        r = verify_pdf_source(self.register, self.pdf, "A")
        self.assertFalse(r["source_match"])
        self.assertIn("SHA-256", " ".join(r["unresolved"]))

    def test_mismatched_revision_block(self):
        r = verify_pdf_source(self.register, self.pdf, "B")
        self.assertFalse(r["source_match"])
        self.assertIn("revision", " ".join(r["unresolved"]))

    def test_wrong_page_label_and_page_index_block(self):
        self.row["page_label"] = "SYN-C-999"
        self.assertIn("page label", " ".join(verify_pdf_source(self.register, self.pdf, "A")["unresolved"]))
        for index in (99, -1):  # -1 would be the last page
            self.row["page_index"] = index
            self.assertIn("page index", " ".join(verify_pdf_source(self.register, self.pdf, "A")["unresolved"]))

    def test_rotated_page_reports_real_metadata_no_target_qa(self):
        doc = fitz.open(self.pdf)
        doc[0].set_rotation(90)
        doc.save(self.pdf.with_name("rotated.pdf"))
        doc.close()
        rotated = self.pdf.with_name("rotated.pdf")
        self.row["source_sha256"] = hashlib.sha256(rotated.read_bytes()).hexdigest()
        r = verify_pdf_source(self.register, rotated, "A")
        self.assertEqual(r["matched"][0]["rotation"], 90)
        self.assertFalse(r["feature_targeting_verified"])

    def test_malformed_or_missing_source_fails(self):
        with self.assertRaises(ValueError):
            verify_pdf_source({"schema_version": 3, "markups": []}, self.pdf, "A")
        with self.assertRaises(ValueError):
            verify_pdf_source(self.register, self.pdf.with_name("missing.pdf"), "A")
        with self.assertRaises(ValueError):
            verify_pdf_source(self.register, self.pdf, "")

    def full_row(self, **changes):
        """A row the v1 structural validator accepts, so the CLI reaches the source check."""
        row = dict(self.row, markup_id="SYN-001", plan_id="S-M1", status="AI_PROPOSED",
                   measurement_type="Length", unit="m", scale_resolved=False, scale_verified=False)
        row.update(changes)
        return row

    def run_cli(self, register, pdf=None, revision="A"):
        path = Path(self.tmp.name) / "register.json"
        path.write_text(register if isinstance(register, str) else json.dumps(register), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([str(path), str(pdf or self.pdf), revision])
        return code, out.getvalue()

    def test_cli_accepts_matching_source_and_flags_stale_revision(self):
        good = {"schema_version": 1, "markups": [self.full_row()]}
        self.assertEqual(self.run_cli(good)[0], 0)
        self.assertEqual(self.run_cli(good, revision="B")[0], 1)

    def test_version_2_register_is_judged_by_its_own_rules(self):
        root = Path(__file__).resolve().parents[1]
        example = json.loads((root / "examples/markup_register_synthetic.json").read_text(encoding="utf-8"))
        code, text = self.run_cli(example, root / "examples/synthetic_sheet.pdf")
        report = json.loads(text)
        self.assertEqual((code, report["source_match"], len(report["evidence_gaps"])), (1, True, 1))  # the CHECK of S-M1
        example["markups"].pop(0)
        self.assertEqual(self.run_cli(example, root / "examples/synthetic_sheet.pdf")[0], 0)
        self.assertEqual(self.run_cli(example)[0], 1)  # another PDF
        example["markups"][0]["status"] = "APPROVED"
        self.assertEqual(self.run_cli(example, root / "examples/synthetic_sheet.pdf")[0], 2)

    def test_empty_register_proves_nothing(self):
        empty = {"schema_version": 1, "markups": []}
        r = verify_pdf_source(empty, self.pdf, "A")
        self.assertFalse(r["source_match"])
        self.assertIn("no markup rows", " ".join(r["unresolved"]))
        self.assertEqual(self.run_cli(empty)[0], 1)

    def test_page_boxes_share_one_frame_and_equal_the_stored_values(self):
        """Off-centre crop on a page whose MediaBox does not start at 0,0."""
        doc = fitz.open(self.pdf)
        page = doc[0]
        page.set_mediabox(fitz.Rect(50, 70, 450, 370))
        doc.xref_set_key(page.xref, "CropBox", "[60 130 410 360]")
        cropped = self.pdf.with_name("cropped.pdf")
        doc.save(cropped)
        doc.close()
        with fitz.open(cropped) as saved:
            stored = {key: [float(v) for v in re.findall(r"-?[0-9.]+", saved.xref_get_key(saved[0].xref, key)[1])]
                      for key in ("MediaBox", "CropBox")}
        self.row["source_sha256"] = hashlib.sha256(cropped.read_bytes()).hexdigest()
        match = verify_pdf_source(self.register, cropped, "A")["matched"][0]
        self.assertEqual(match["cropbox"], stored["CropBox"])
        self.assertEqual(match["mediabox"], stored["MediaBox"])

    def test_page_without_crop_box_reports_the_media_box(self):
        doc = fitz.open(self.pdf)
        doc[0].set_mediabox(fitz.Rect(50, 70, 450, 370))
        moved = self.pdf.with_name("moved.pdf")
        doc.save(moved)
        doc.close()
        self.row["source_sha256"] = hashlib.sha256(moved.read_bytes()).hexdigest()
        match = verify_pdf_source(self.register, moved, "A")["matched"][0]
        self.assertEqual(match["cropbox"], match["mediabox"])

    def test_image_renamed_to_pdf_is_refused_without_a_traceback(self):
        with fitz.open(self.pdf) as doc:
            doc[0].get_pixmap().save(self.pdf.with_name("sheet.png"))
        fake = self.pdf.with_name("fake.pdf")
        fake.write_bytes(self.pdf.with_name("sheet.png").read_bytes())
        self.row.update(source_sha256=hashlib.sha256(fake.read_bytes()).hexdigest(), page_label="1")
        with self.assertRaisesRegex(ValueError, "not a PDF"):
            verify_pdf_source(self.register, fake, "A")
        self.assertEqual(self.run_cli({"schema_version": 1, "markups": [self.full_row()]}, fake)[0], 2)

    def test_password_protected_source_is_refused(self):
        locked = self.pdf.with_name("locked.pdf")
        with fitz.open(self.pdf) as doc:
            doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="synthetic", owner_pw="synthetic-owner")
        self.row["source_sha256"] = hashlib.sha256(locked.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "encrypted"):
            verify_pdf_source(self.register, locked, "A")
        code, text = self.run_cli({"schema_version": 1, "markups": [self.full_row()]}, locked)
        self.assertEqual(code, 2)
        self.assertIn("encrypted", text)

    def test_key_given_twice_is_refused(self):
        """JSON keeps the last of two equal keys, so a file could carry a second, unseen revision."""
        text = json.dumps({"schema_version": 1, "markups": [self.full_row(source_revision="B")]})
        self.assertEqual(self.run_cli(text)[0], 1)
        code, out = self.run_cli(text.replace('"source_revision": "B"', '"source_revision": "B", "source_revision": "A"'))
        self.assertEqual(code, 2)
        self.assertIn("given twice", out)

    def test_missing_page_label_is_reported_as_a_fallback(self):
        doc = fitz.open()
        doc.new_page(width=400, height=300)
        plain = self.pdf.with_name("plain.pdf")
        doc.save(plain)
        doc.close()
        self.assertEqual(verify_pdf_source(self.register, self.pdf, "A")["matched"][0]["page_label_source"], "pdf")
        self.row.update(source_sha256=hashlib.sha256(plain.read_bytes()).hexdigest(), page_label="1")
        match = verify_pdf_source(self.register, plain, "A")["matched"][0]
        self.assertEqual(match["page_label_source"], "page_number_fallback")

    def test_hash_letter_case_neither_blocks_a_match_nor_hides_a_duplicate(self):
        upper = self.full_row(source_sha256=self.hash.upper())
        self.assertTrue(verify_pdf_source({"schema_version": 1, "markups": [upper]}, self.pdf, "A")["source_match"])
        errors, _ = validate({"schema_version": 1, "markups": [self.full_row(), upper]})
        self.assertTrue(any("duplicate" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
