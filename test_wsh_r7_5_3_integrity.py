"""Focused tests for R7.5.3.3 independent response-body integrity audit."""
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
import wsh_r7_5_3 as audit_module


def write_meta(folder, name, captured_at, body_name, body, status="CAPTURED", full_hash=None, full_len=None, saved_len=None):
    digest = full_hash if full_hash is not None else hashlib.sha256(body).hexdigest()
    payload = {
        "captured_at": captured_at,
        "table_diagnostic": {"network_response_diagnostics": {"request_count": 1, "requests": [{
            "url": "https://www.ccilindia.com/?p_p_resource_id=gsecTable", "http_status": 200,
            "body_capture_status": status, "body_sha256": digest,
            "body_length_bytes": full_len if full_len is not None else len(body),
            "body_saved_length_bytes": saved_len if saved_len is not None else len(body),
            "body_saved_path": "/runner/evidence/" + body_name,
        }]}}
    }
    (folder / name).write_text(json.dumps(payload), encoding="utf-8")


class IntegrityAuditTests(unittest.TestCase):
    def test_complete_body_hash_recomputed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); body = b"ccil-response"
            (root / "gsec.response.raw").write_bytes(body)
            write_meta(root, "ccil_gsec_1.meta.json", "2026-11-11T10:00:00+00:00", "gsec.response.raw", body)
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]["requests"][0]
            self.assertEqual(result["body_integrity_status"], "PASS")

    def test_tampered_body_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); body = b"original"
            (root / "gsec.response.raw").write_bytes(b"tampered")
            write_meta(root, "ccil_gsec_1.meta.json", "2026-11-11T10:00:00+00:00", "gsec.response.raw", body)
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]["requests"][0]
            self.assertEqual(result["body_integrity_status"], "FAIL")

    def test_truncated_body_is_prefix_verified_not_full_hash_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); prefix = b"prefix"
            (root / "gsec.response.raw").write_bytes(prefix)
            write_meta(root, "ccil_gsec_1.meta.json", "2026-11-11T10:00:00+00:00", "gsec.response.raw", prefix,
                       status="TRUNCATED_5_MIB", full_hash="f" * 64, full_len=999, saved_len=len(prefix))
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]["requests"][0]
            self.assertEqual(result["body_integrity_status"], "TRUNCATED_PREFIX_LENGTH_MATCH")
            self.assertFalse(result["prefix_hash_independently_verifiable"])
            self.assertFalse(result["full_body_hash_independently_verifiable"])

    def test_latest_timestamp_selected_not_file_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            older = {"captured_at": "2026-11-10T10:00:00+00:00", "table_diagnostic": {}}
            newer = {"captured_at": "2026-11-11T10:00:00+00:00", "table_diagnostic": {}}
            (root / "ccil_gsec_z.meta.json").write_text(json.dumps(newer), encoding="utf-8")
            (root / "ccil_gsec_a.meta.json").write_text(json.dumps(older), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["metadata_file"], "ccil_gsec_z.meta.json")

    def test_duplicate_latest_timestamp_is_ambiguous(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("ccil_gsec_a.meta.json", "ccil_gsec_b.meta.json"):
                (root / name).write_text(json.dumps({"captured_at": "2026-11-11T10:00:00+00:00"}), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "AMBIGUOUS_LATEST_TIMESTAMP")

    def test_zip_body_resolved_by_unique_basename(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); body = b"zip-body"
            meta = {"captured_at": "2026-11-11T10:00:00+00:00", "table_diagnostic": {"network_response_diagnostics": {"requests": [{
                "url": "https://www.ccilindia.com/?p_p_resource_id=gsecTable",
            "body_capture_status": "CAPTURED", "body_sha256": hashlib.sha256(body).hexdigest(),
                "body_length_bytes": len(body), "body_saved_length_bytes": len(body),
                "body_saved_path": "C:/runner/evidence/gsec.response.raw"}]}}}
            archive = root / "evidence.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("evidence/ccil_gsec_1.meta.json", json.dumps(meta))
                z.writestr("evidence/gsec.response.raw", body)
            result = audit_module.audit(archive)["results"]["CCIL_GSEC"]["requests"][0]
            self.assertEqual(result["body_integrity_status"], "PASS")


    def test_truncated_body_without_saved_length_is_present_not_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); prefix = b"prefix"
            (root / "gsec.response.raw").write_bytes(prefix)
            write_meta(root, "ccil_gsec_1.meta.json", "2026-11-11T10:00:00+00:00", "gsec.response.raw", prefix,
                       status="TRUNCATED_5_MIB", full_hash="f" * 64, full_len=999, saved_len=len(prefix))
            meta_path = root / "ccil_gsec_1.meta.json"
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
            del payload["table_diagnostic"]["network_response_diagnostics"]["requests"][0]["body_saved_length_bytes"]
            meta_path.write_text(json.dumps(payload), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]["requests"][0]
            self.assertEqual(result["body_integrity_status"], "TRUNCATED_PREFIX_PRESENT")
            self.assertFalse(result["full_body_hash_independently_verifiable"])
            self.assertFalse(result["prefix_hash_independently_verifiable"])

    def test_zip_archive_is_closed_after_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); body = b"zip-body"
            meta = {"captured_at": "2026-11-11T10:00:00+00:00", "table_diagnostic": {"network_response_diagnostics": {"requests": [{
                "url": "https://www.ccilindia.com/?p_p_resource_id=gsecTable",
            "body_capture_status": "CAPTURED", "body_sha256": hashlib.sha256(body).hexdigest(),
                "body_length_bytes": len(body), "body_saved_length_bytes": len(body),
                "body_saved_path": "C:/runner/evidence/gsec.response.raw"}]}}}
            archive_path = root / "evidence.zip"
            with zipfile.ZipFile(archive_path, "w") as z:
                z.writestr("evidence/ccil_gsec_1.meta.json", json.dumps(meta))
                z.writestr("evidence/gsec.response.raw", body)
            original = audit_module.zipfile.ZipFile
            opened = []
            class TrackingZipFile(original):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs); opened.append(self)
            audit_module.zipfile.ZipFile = TrackingZipFile
            try:
                result = audit_module.audit(archive_path)
            finally:
                audit_module.zipfile.ZipFile = original
            self.assertEqual(result["results"]["CCIL_GSEC"]["requests"][0]["body_integrity_status"], "PASS")
            self.assertEqual(len(opened), 1)
            self.assertIsNone(opened[0].fp)


    def test_malformed_table_diagnostic_does_not_abort_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": ["invalid"]
            }
            (root / "ccil_gsec_1.meta.json").write_text(json.dumps(payload), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "MALFORMED_TABLE_DIAGNOSTIC")

    def test_malformed_page_state_diagnostic_does_not_abort_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {"page_state_diagnostics": ["invalid"]}
            }
            (root / "ccil_gsec_1.meta.json").write_text(json.dumps(payload), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "MALFORMED_PAGE_STATE_DIAGNOSTICS")

    def test_malformed_network_diagnostic_does_not_abort_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {"network_response_diagnostics": ["invalid"]}
            }
            (root / "ccil_gsec_1.meta.json").write_text(json.dumps(payload), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "MALFORMED_NETWORK_RESPONSE_DIAGNOSTICS")

    def test_malformed_requests_collection_does_not_abort_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {
                    "network_response_diagnostics": {"requests": {"invalid": "collection"}}
                }
            }
            (root / "ccil_gsec_1.meta.json").write_text(json.dumps(payload), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "MALFORMED_REQUESTS_COLLECTION")
            self.assertEqual(result["requests"], [])

    def test_malformed_request_entries_are_counted_and_valid_entries_continue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body = b"valid-response"
            (root / "gsec.response.raw").write_bytes(body)
            write_meta(
                root, "ccil_gsec_1.meta.json",
                "2026-11-11T10:00:00+00:00",
                "gsec.response.raw", body
            )
            meta_path = root / "ccil_gsec_1.meta.json"
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
            requests = payload["table_diagnostic"]["network_response_diagnostics"]["requests"]
            requests.insert(0, None)
            meta_path.write_text(json.dumps(payload), encoding="utf-8")

            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "NETWORK_EVIDENCE_CAPTURED")
            self.assertEqual(result["malformed_request_entry_count"], 1)
            self.assertEqual(len(result["requests"]), 1)
            self.assertEqual(result["requests"][0]["body_integrity_status"], "PASS")

    def test_all_malformed_request_entries_get_malformed_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {
                    "network_response_diagnostics": {
                        "request_count": 2,
                        "requests": [None, "invalid"]
                    }
                }
            }
            (root / "ccil_gsec_1.meta.json").write_text(json.dumps(payload), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "MALFORMED_REQUEST_ENTRIES")
            self.assertEqual(result["malformed_request_entry_count"], 2)
            self.assertEqual(result["requests"], [])

    def test_malformed_performance_resources_get_explicit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {
                    "page_state_diagnostics": {
                        "performance_resources": {"invalid": "collection"}
                    }
                }
            }
            (root / "ccil_gsec_1.meta.json").write_text(json.dumps(payload), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "MALFORMED_PERFORMANCE_RESOURCES")


    def test_directory_exact_path_precedes_duplicate_basename(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "target").mkdir()
            (root / "other").mkdir()
            exact_body = b"exact-body"
            (root / "target" / "gsec.response.raw").write_bytes(exact_body)
            (root / "other" / "gsec.response.raw").write_bytes(b"other-body")
            meta = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {"network_response_diagnostics": {"requests": [{
                    "url": "https://www.ccilindia.com/?p_p_resource_id=gsecTable",
                    "http_status": 200,
                    "body_capture_status": "CAPTURED",
                    "body_sha256": hashlib.sha256(exact_body).hexdigest(),
                    "body_length_bytes": len(exact_body),
                    "body_saved_length_bytes": len(exact_body),
                    "body_saved_path": "target/gsec.response.raw",
                }]}}
            }
            (root / "ccil_gsec_1.meta.json").write_text(json.dumps(meta), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]["requests"][0]
            self.assertEqual(result["body_integrity_status"], "PASS")

    def test_zip_exact_member_precedes_duplicate_basename(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exact_body = b"exact-zip-body"
            meta = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {"network_response_diagnostics": {"requests": [{
                    "url": "https://www.ccilindia.com/?p_p_resource_id=gsecTable",
                    "http_status": 200,
                    "body_capture_status": "CAPTURED",
                    "body_sha256": hashlib.sha256(exact_body).hexdigest(),
                    "body_length_bytes": len(exact_body),
                    "body_saved_length_bytes": len(exact_body),
                    "body_saved_path": "evidence/target/gsec.response.raw",
                }]}}
            }
            archive = root / "evidence.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("evidence/ccil_gsec_1.meta.json", json.dumps(meta))
                z.writestr("evidence/target/gsec.response.raw", exact_body)
                z.writestr("evidence/other/gsec.response.raw", b"other-body")
            result = audit_module.audit(archive)["results"]["CCIL_GSEC"]["requests"][0]
            self.assertEqual(result["body_integrity_status"], "PASS")

    def test_zip_windows_relative_path_normalizes_backslashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "windows_path.zip"
            expected = b"windows-relative-body"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("evidence/target/gsec.response.raw", expected)

            items, read_body, close = audit_module._read_metadata(archive)
            try:
                status, body = read_body(r"evidence\target\gsec.response.raw")
                self.assertEqual(status, "READ")
                self.assertEqual(body, expected)
            finally:
                close()

    def test_zip_relative_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "traversal.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("target/gsec.response.raw", b"must-not-be-read")

            items, read_body, close = audit_module._read_metadata(archive)
            try:
                status, body = read_body("../target/gsec.response.raw")
                self.assertEqual(status, "MISSING_FILE")
                self.assertIsNone(body)
            finally:
                close()

    def test_invalid_timestamp_candidate_blocks_latest_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ccil_gsec_valid.meta.json").write_text(json.dumps({
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {}
            }), encoding="utf-8")
            (root / "ccil_gsec_unknown.meta.json").write_text(json.dumps({
                "captured_at": "not-a-valid-timestamp",
                "table_diagnostic": {}
            }), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "UNRESOLVED_METADATA_TIMESTAMP")
            self.assertEqual(result["invalid_timestamp_files"], ["ccil_gsec_unknown.meta.json"])

    def test_empty_request_dictionary_is_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {"network_response_diagnostics": {
                    "requests": [{}]
                }}
            }
            (root / "ccil_gsec_1.meta.json").write_text(json.dumps(payload), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "MALFORMED_REQUEST_ENTRIES")
            self.assertEqual(result["malformed_request_entry_count"], 1)
            self.assertEqual(result["requests"], [])

    def test_request_with_url_but_no_diagnostic_is_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {
                "captured_at": "2026-11-11T10:00:00+00:00",
                "table_diagnostic": {"network_response_diagnostics": {
                    "requests": [{
                        "url": "https://www.ccilindia.com/?p_p_resource_id=gsecTable"
                    }]
                }}
            }
            (root / "ccil_gsec_1.meta.json").write_text(json.dumps(payload), encoding="utf-8")
            result = audit_module.audit(root)["results"]["CCIL_GSEC"]
            self.assertEqual(result["status"], "MALFORMED_REQUEST_ENTRIES")
            self.assertEqual(result["malformed_request_entry_count"], 1)
            self.assertEqual(result["requests"], [])

if __name__ == "__main__":
    unittest.main(verbosity=2)
