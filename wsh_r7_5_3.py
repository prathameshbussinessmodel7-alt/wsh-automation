"""WSH R7.5.3 CCIL network-response evidence audit (integrity review patch).

Audits metadata and independently verifies saved response bodies where the full
body is present. It never infers publication, market closure, or data absence.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

VERSION = "WSH_R7.5.3.3"
MARKETS = {
    "ccil_money_market": "Money Market",
    "ccil_gsec": "Gsec",
    "ccil_forex": "Forex",
    "ccil_derivatives": "Derivatives",
}


def _parse_timestamp(meta):
    value = meta.get("captured_at") if isinstance(meta, dict) else None
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.timestamp()
    except (ValueError, OverflowError):
        return None


def _read_metadata(source):
    """Return metadata, a body reader, and a cleanup callback for directory or ZIP input."""
    path = Path(source)
    items = []
    if path.is_dir():
        root = path.resolve()
        for file in path.rglob("*.meta.json"):
            try:
                meta = json.loads(file.read_text(encoding="utf-8"))
            except Exception as exc:
                meta = {"metadata_read_error": f"{type(exc).__name__}: {exc}"}
            items.append({"name": file.name, "meta": meta, "source_path": str(file)})

        def read_body(saved_path):
            if not isinstance(saved_path, str) or not saved_path.strip():
                return "MISSING_PATH", None
            candidate = Path(saved_path)
            # Resolve an exact path first. Basename fallback is used only
            # when the exact path is absent and exactly one contained match exists.
            exact = candidate if candidate.is_absolute() else root / candidate
            try:
                resolved = exact.resolve(strict=True)
                if resolved != root and root in resolved.parents and resolved.is_file():
                    return "READ", resolved.read_bytes()
            except (OSError, RuntimeError):
                pass

            if candidate.name:
                matches = []
                for match in path.rglob(candidate.name):
                    try:
                        resolved = match.resolve(strict=True)
                        if resolved != root and root in resolved.parents and resolved.is_file():
                            matches.append(resolved)
                    except (OSError, RuntimeError):
                        continue
                if len(matches) == 1:
                    return "READ", matches[0].read_bytes()
                if len(matches) > 1:
                    return "AMBIGUOUS_PATH", None
            return "MISSING_FILE", None

    elif zipfile.is_zipfile(path):
        archive = zipfile.ZipFile(path)
        try:
            names = archive.namelist()
            items = []
            for name in names:
                if name.endswith(".meta.json"):
                    try:
                        meta = json.loads(archive.read(name).decode("utf-8"))
                    except Exception as exc:
                        meta = {"metadata_read_error": f"{type(exc).__name__}: {exc}"}
                    items.append({"name": PurePosixPath(name).name, "archive_name": name, "meta": meta})

            def read_body(saved_path):
                if not isinstance(saved_path, str) or not saved_path.strip():
                    return "MISSING_PATH", None
                normalized = saved_path.replace("\\", "/")
                # Host-absolute collector paths are resolved by unique basename.
                # Relative archive paths must be safe and are checked exactly first.
                is_host_absolute = (
                    PurePosixPath(normalized).is_absolute()
                    or (len(normalized) >= 3 and normalized[1:3] == ":/")
                )
                if not is_host_absolute:
                    exact = normalized
                    while exact.startswith("./"):
                        exact = exact[2:]
                    parts = PurePosixPath(exact).parts
                    if ".." in parts:
                        return "MISSING_FILE", None
                    if exact in names and exact and not exact.endswith("/"):
                        try:
                            return "READ", archive.read(exact)
                        except Exception:
                            return "READ_ERROR", None

                basename = PurePosixPath(normalized).name
                if not basename:
                    return "MISSING_FILE", None
                matches = [
                    n for n in names
                    if PurePosixPath(n).name == basename and not n.endswith("/")
                ]
                if len(matches) == 0:
                    return "MISSING_FILE", None
                if len(matches) > 1:
                    return "AMBIGUOUS_PATH", None
                try:
                    return "READ", archive.read(matches[0])
                except Exception:
                    return "READ_ERROR", None
        except Exception:
            archive.close()
            raise

        return items, read_body, archive.close
    else:
        raise ValueError(f"Input is neither a directory nor a ZIP package: {source}")

    return items, read_body, (lambda: None)


def _select_metadata(candidates):
    """Select newest timestamped record; do not trust filesystem/ZIP order."""
    valid = []
    invalid = []
    for item in candidates:
        stamp = _parse_timestamp(item["meta"])
        if stamp is None:
            invalid.append(item["name"])
        else:
            valid.append((stamp, item))
    if not valid:
        return None, {"selection_status": "NO_VALID_CAPTURE_TIMESTAMP", "invalid_timestamp_files": invalid}
    if invalid:
        return None, {
            "selection_status": "UNRESOLVED_METADATA_TIMESTAMP",
            "invalid_timestamp_files": sorted(invalid),
        }
    valid.sort(key=lambda pair: (pair[0], pair[1]["name"]))
    latest_stamp = valid[-1][0]
    tied = [item["name"] for stamp, item in valid if stamp == latest_stamp]
    if len(tied) > 1:
        return None, {"selection_status": "AMBIGUOUS_LATEST_TIMESTAMP", "tied_files": sorted(tied), "invalid_timestamp_files": invalid}
    return valid[-1][1], {"selection_status": "LATEST_VALID_CAPTURE_TIMESTAMP", "invalid_timestamp_files": invalid}


def _verify_body(request, read_body):
    status = request.get("body_capture_status") or "NOT_RECORDED"
    expected_hash = request.get("body_sha256")
    expected_full = request.get("body_length_bytes")
    expected_saved = request.get("body_saved_length_bytes")
    saved_path = request.get("body_saved_path")
    if status not in {"CAPTURED", "TRUNCATED_5_MIB"}:
        return {"body_integrity_status": status, "body_file_status": "NOT_EXPECTED_OR_NOT_CAPTURED"}
    file_status, raw = read_body(saved_path)
    if file_status != "READ":
        return {"body_integrity_status": "UNVERIFIED", "body_file_status": file_status}
    actual_hash = hashlib.sha256(raw).hexdigest()
    result = {
        "body_file_status": "PRESENT",
        "body_saved_length_actual": len(raw),
        "body_saved_sha256": actual_hash,
        "body_saved_length_matches_metadata": expected_saved is None or len(raw) == expected_saved,
    }
    if status == "TRUNCATED_5_MIB":
        if expected_saved is not None and len(raw) != expected_saved:
            result["body_integrity_status"] = "SAVED_LENGTH_MISMATCH"
        elif expected_saved is None:
            result["body_integrity_status"] = "TRUNCATED_PREFIX_PRESENT"
        else:
            result["body_integrity_status"] = "TRUNCATED_PREFIX_LENGTH_MATCH"
        result["full_body_hash_independently_verifiable"] = False
        result["prefix_hash_independently_verifiable"] = False
        result["recorded_full_body_length"] = expected_full
        result["recorded_full_body_sha256"] = expected_hash
        return result
    result["body_integrity_status"] = "PASS" if actual_hash == expected_hash and (expected_full is None or len(raw) == expected_full) and (expected_saved is None or len(raw) == expected_saved) else "FAIL"
    result["recorded_full_body_sha256"] = expected_hash
    result["recorded_full_body_length"] = expected_full
    return result


def audit(source):
    metadata, read_body, close_source = _read_metadata(source)
    try:
        results = {}
        for key, market in MARKETS.items():
            candidates = [item for item in metadata if key in item["name"]]
            if not candidates:
                results[key.upper()] = {"market": market, "status": "NOT_FOUND"}
                continue
            selected, selection = _select_metadata(candidates)
            if selected is None:
                results[key.upper()] = {"market": market, "status": selection["selection_status"], **selection}
                continue
            meta = selected["meta"]
            table = meta.get("table_diagnostic", {}) if isinstance(meta, dict) else {}
            if not isinstance(table, dict):
                results[key.upper()] = {
                    "market": market, "metadata_file": selected["name"],
                    "status": "MALFORMED_TABLE_DIAGNOSTIC", **selection,
                }
                continue

            network = table.get("network_response_diagnostics")
            if network is None:
                page_state = table.get("page_state_diagnostics")
                if page_state is not None and not isinstance(page_state, dict):
                    results[key.upper()] = {
                        "market": market, "metadata_file": selected["name"],
                        "status": "MALFORMED_PAGE_STATE_DIAGNOSTICS", **selection,
                    }
                    continue

                resources = page_state.get("performance_resources", []) if isinstance(page_state, dict) else []
                if resources is None:
                    resources = []
                if not isinstance(resources, list):
                    results[key.upper()] = {
                        "market": market, "metadata_file": selected["name"],
                        "status": "MALFORMED_PERFORMANCE_RESOURCES", **selection,
                    }
                    continue

                results[key.upper()] = {
                    "market": market, "metadata_file": selected["name"],
                    "status": "LEGACY_NO_HTTP_RESPONSE_CAPTURE",
                    "target_resource_url_observed": any(f"p_p_resource_id={_resource_id(market)}" in u for u in resources if isinstance(u, str)),
                    "http_status": None, "response_body_status": "NOT_CAPTURED", **selection,
                }
                continue

            if not isinstance(network, dict):
                results[key.upper()] = {
                    "market": market, "metadata_file": selected["name"],
                    "status": "MALFORMED_NETWORK_RESPONSE_DIAGNOSTICS", **selection,
                }
                continue

            requests_value = network.get("requests", [])
            if not isinstance(requests_value, list):
                results[key.upper()] = {
                    "market": market, "metadata_file": selected["name"],
                    "status": "MALFORMED_REQUESTS_COLLECTION",
                    "request_count": network.get("request_count"),
                    "malformed_request_entry_count": None,
                    "requests": [], **selection,
                }
                continue

            audited_requests = []
            malformed_request_count = 0
            for request in requests_value:
                if not isinstance(request, dict):
                    malformed_request_count += 1
                    continue

                request_url = request.get("url")
                has_identity = isinstance(request_url, str) and bool(request_url.strip())
                diagnostic_fields = (
                    "http_status", "body_capture_status", "loading_finished",
                    "loading_failure", "network_verdict",
                )
                has_diagnostic = any(
                    request.get(field) is not None
                    and request.get(field) != ""
                    for field in diagnostic_fields
                )
                if not has_identity or not has_diagnostic:
                    malformed_request_count += 1
                    continue

                item = {k: request.get(k) for k in (
                    "url", "method", "http_status", "status_text", "mime_type", "protocol",
                    "remote_ip_address", "encoded_data_length", "loading_finished", "loading_failure",
                    "network_verdict", "body_capture_status", "body_length_bytes", "body_sha256",
                    "body_saved_path", "body_saved_length_bytes", "body_capture_error")}
                item.update(_verify_body(request, read_body))
                audited_requests.append(item)

            results[key.upper()] = {
                "market": market, "metadata_file": selected["name"],
                "status": (
                    "NETWORK_EVIDENCE_CAPTURED" if audited_requests
                    else "MALFORMED_REQUEST_ENTRIES" if malformed_request_count
                    else "NO_MATCHING_REQUEST_OBSERVED"
                ),
                "request_count": network.get("request_count", len(requests_value)),
                "malformed_event_count": network.get("malformed_event_count", "NOT_RECORDED"),
                "malformed_request_entry_count": malformed_request_count,
                "requests": audited_requests,
                "log_capture_error": network.get("log_capture_error"), **selection,
            }
        observed = [v for v in results.values() if v.get("status") == "NETWORK_EVIDENCE_CAPTURED"]
        body_failures = sum(1 for v in results.values() for r in v.get("requests", []) if r.get("body_integrity_status") == "FAIL")
        return {
            "validator_version": VERSION, "input": str(source), "ccil_market_count": len(MARKETS),
            "network_response_capture_markets": len(observed), "body_integrity_failures": body_failures,
            "results": results,
            "policy": {
                "empty_does_not_mean_market_closed": True,
                "resource_url_does_not_prove_http_success": True,
                "http_2xx_does_not_prove_valid_market_data": True,
                "no_request_observed_does_not_prove_source_unavailable": True,
                "truncated_body_hash_not_claimed_as_full_body_verification": True,
            },
            "overall_status": "DIAGNOSTIC_ONLY",
        }
    finally:
        close_source()

def _resource_id(market):
    return {"Money Market": "moneyMarketTable", "Gsec": "gsecTable", "Forex": "forexTable", "Derivatives": "derivativeTable"}[market]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", help="Live output directory or evidence ZIP")
    parser.add_argument("--output", help="Optional JSON audit output path")
    args = parser.parse_args()
    result = audit(args.input)
    rendered = json.dumps(result, indent=2, ensure_ascii=False)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)

if __name__ == "__main__":
    main()
