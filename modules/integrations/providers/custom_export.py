"""
modules/integrations/providers/custom_export.py
-----------------------------------------------
A generic outbound export: send assessment results to any HTTPS endpoint.

ServiceNow is one preset of this; this provider is the "any site" case the
teacher configures - endpoint URL, method, headers, auth, payload format (JSON or
CSV) and a field mapping. It reuses the integration framework the ServiceNow
provider uses (URL validation, sanitized errors, the same sync-record and retry
machinery in the service layer), so there is one export path, not two.

Import is the same endpoint read back: `fetch_results` GETs the URL and returns
rows, which the service maps onto results by student email or external id.
"""
import base64
import csv
import os
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

from modules.integrations.base import (
    BaseIntegrationProvider,
    STATUS_CONNECTED,
    STATUS_ERROR,
    IntegrationAuthError,
    IntegrationNetworkError,
    IntegrationValidationError,
    validate_external_url,
)

DEFAULT_MAPPING = {
    "student_email": "student_email",
    "student_name": "student_name",
    "score": "score",
    "total_marks": "total_marks",
    "percentage": "percentage",
    "pass_fail_status": "pass_fail_status",
    "exam_id": "exam_id",
    "exam_title": "exam_title",
    "submission_timestamp": "submission_timestamp",
}


class CustomExportProvider(BaseIntegrationProvider):
    name = "custom_export"
    display_name = "Custom export endpoint"
    description = ("Sends assessment results to any HTTPS endpoint - JSON or CSV, "
                   "your field names - and can read records back in from the same URL.")

    # ── mapping and formatting ────────────────────────────────────────────────
    def map_row(self, record: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
        mapping = config.get("field_mapping") or {}
        if not isinstance(mapping, dict) or not mapping:
            mapping = DEFAULT_MAPPING
        row = {}
        for source_field, target_field in mapping.items():
            if not target_field:
                continue
            row[str(target_field)] = record.get(source_field)
        # Anything the mapping did not mention is left out on purpose: an export
        # must send what the teacher mapped, not whatever the record holds.
        return row

    def format_body(self, rows: List[Dict[str, Any]], config: Dict[str, Any]) -> tuple:
        fmt = (config.get("payload_format") or "json").lower()
        if fmt == "csv":
            buffer = io.StringIO()
            if rows:
                writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                for row in rows:
                    writer.writerow(row)
            return buffer.getvalue(), "text/csv"
        return json.dumps({"records": rows}), "application/json"

    def _headers(self, config: Dict[str, Any]) -> Dict[str, str]:
        headers = {str(k): str(v) for k, v in (config.get("headers") or {}).items()}
        auth_type = (config.get("auth_type") or "none").lower()
        credentials = config.get("credentials") or {}
        if auth_type == "bearer" and credentials.get("token"):
            headers["Authorization"] = f"Bearer {credentials['token']}"
        elif auth_type == "basic":
            raw = f"{credentials.get('username', '')}:{credentials.get('password', '')}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        elif auth_type == "api_key" and credentials.get("key"):
            headers[credentials.get("header") or "X-API-Key"] = str(credentials["key"])
        return headers

    def _request(self, config: Dict[str, Any], method: str, body: str = None,
                 content_type: str = None, dry_run: bool = False) -> Dict[str, Any]:
        url = config.get("base_url") or config.get("endpoint_url")
        if not url or not validate_external_url(url):
            raise IntegrationValidationError("The endpoint URL must be a valid https:// address.")
        # A teacher supplies this URL, so it is an outbound request from our
        # server: https only, and plain http only for the test harness.
        testing = os.environ.get("TESTING") == "1" or os.environ.get("ENVIRONMENT") == "testing"
        if urllib.parse.urlparse(url).scheme != "https" and not testing:
            raise IntegrationValidationError("The endpoint must use https://.")
        headers = self._headers(config)
        if content_type:
            headers["Content-Type"] = content_type
        if dry_run:
            # The receiving site can ignore anything carrying this header.
            headers["X-ExamProctor-Dry-Run"] = "true"
        request = urllib.request.Request(
            url, data=body.encode() if body else None, headers=headers, method=method
        )
        timeout = float(config.get("timeout_seconds", 10.0))
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode(errors="replace")
                return {"status": response.status, "body": raw}
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise IntegrationAuthError(f"The endpoint refused the credentials (HTTP {exc.code}).")
            raise IntegrationValidationError(f"The endpoint answered HTTP {exc.code}.")
        except urllib.error.URLError as exc:
            raise IntegrationNetworkError(f"Could not reach the endpoint: {exc.reason}")
        except Exception as exc:  # socket timeout and anything else
            raise IntegrationNetworkError(f"The endpoint request failed: {exc}")

    # ── the framework's two verbs ─────────────────────────────────────────────
    def test_connection(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """Validate the URL, and when asked, send one sample row as a dry run."""
        url = config.get("base_url") or config.get("endpoint_url")
        if not url or not validate_external_url(url):
            return {"status": STATUS_ERROR, "message": "The endpoint URL must be a valid https:// address."}
        if not config.get("dry_run"):
            return {"status": STATUS_CONNECTED, "message": "Endpoint URL is valid.",
                    "details": {"endpoint": url, "method": (config.get("method") or "POST").upper()}}
        sample = self.map_row({
            "student_email": "candidate@example.com", "student_name": "Sample Candidate",
            "score": 7.5, "total_marks": 10.0, "percentage": 75.0, "pass_fail_status": "PASS",
            "exam_id": 0, "exam_title": "Dry run - no records were sent",
            "submission_timestamp": "2026-01-01T00:00:00Z",
        }, config)
        body, content_type = self.format_body([sample], config)
        started = time.time()
        result = self._request(config, (config.get("method") or "POST").upper(), body, content_type, dry_run=True)
        return {
            "status": STATUS_CONNECTED,
            "latency_ms": round((time.time() - started) * 1000, 1),
            "message": f"Dry run accepted (HTTP {result['status']}); one sample row was sent with X-ExamProctor-Dry-Run.",
            "details": {"endpoint": url, "sample": sample},
        }

    def sync_results(self, results_data: List[Dict[str, Any]], config: Dict[str, Any]) -> Dict[str, Any]:
        """Send results to the configured endpoint. Returns an external id per row."""
        rows = [self.map_row(record, config) for record in results_data]
        body, content_type = self.format_body(rows, config)
        result = self._request(config, (config.get("method") or "POST").upper(), body, content_type)
        external_ids = {}
        parsed = None
        try:
            parsed = json.loads(result["body"]) if result["body"].strip() else None
        except ValueError:
            parsed = None
        # The receiving site may answer with ids; when it does not, the record is
        # still confirmed by a 2xx, and the id says where it went.
        returned = {}
        if isinstance(parsed, dict):
            returned = parsed.get("external_ids") or parsed.get("ids") or {}
        for record in results_data:
            rid = str(record.get("result_id"))
            external_ids[rid] = str(returned.get(rid) or f"custom:{urllib.parse.urlparse(config.get('base_url', '')).netloc or 'endpoint'}/{rid}")
        return {"status": "success", "synced_count": len(rows), "failed_count": 0, "external_ids": external_ids}

    def fetch_results(self, config: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Read records back from the endpoint: a JSON list (or {"records": []}) or CSV."""
        result = self._request(config, "GET")
        body = result.get("body") or ""
        if not body.strip():
            return []
        fmt = (config.get("payload_format") or "json").lower()
        if fmt == "csv":
            return [dict(row) for row in csv.DictReader(io.StringIO(body))]
        try:
            parsed = json.loads(body)
        except ValueError:
            # A site that answers CSV to a GET is still readable.
            return [dict(row) for row in csv.DictReader(io.StringIO(body))]
        if isinstance(parsed, dict):
            parsed = parsed.get("records") or parsed.get("results") or parsed.get("data") or []
        return [row for row in parsed if isinstance(row, dict)]
