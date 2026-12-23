#!/usr/bin/env python3
"""Smoke test para el pipeline RFP Intake via API REST.

Sube los 4 PDFs de muestra, espera a que se procesen y verifica:
  - RFP formal (Meridian) → analisis_completo, USD, budget detectado
  - RFP informal (Thames Valley) → analisis_completo, UK, GBP
  - EHR pitch (inválido) → descartado
  - PHI contaminated → analisis_completo, phi-detected flag

Uso:
    python3 scripts/smoke_test_rfp.py [--host HOST] [--port PORT] [--wait SECS]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = PROJECT_ROOT / "rfp-requests" / "healthcore"

# ─── Sample PDFs and expected results ─────────────────────────────────────────

SAMPLE_CASES = [
    {
        "file": "healthcore-request-1.pdf",
        "label": "RFP Formal (Meridian Manufacturing)",
        "expected_status": "analisis_completo",
        "checks": {
            "client_name": "Meridian Manufacturing",
            "client_country": "US",
            "budget_low": 180000,
            "budget_high": 240000,
        },
        "expect_compliance_flags": 0,
        "expect_departments": 3,
    },
    {
        "file": "healthcore-request-2.pdf",
        "label": "RFP Informal (Thames Valley University)",
        "expected_status": "analisis_completo",
        "checks": {
            "client_name_like": "Thames Valley",
            "client_country": "UK",
        },
        "expect_compliance_flags": 0,
        "expect_departments": 3,
    },
    {
        "file": "healthcore-request-3.pdf",
        "label": "EHR Pitch (Inválido)",
        "expected_status": "descartado",
        "checks": {},
        "expect_compliance_flags": 0,
        "expect_departments": 0,
    },
    {
        "file": "healthcore-request-4.pdf",
        "label": "RFP con PHI (Pinnacle Logistics)",
        "expected_status": "analisis_completo",
        "checks": {
            "client_name_like": "Pinnacle",
        },
        "expect_compliance_flags": 1,
        "expect_departments": 3,
        "expect_phi_flag": True,
    },
]

# ─── HTTP helpers ─────────────────────────────────────────────────────────────


def _url(base: str, path: str) -> str:
    return f"{base.rstrip('/')}{path}"


def _req(url: str, data: bytes | None = None, method: str = "GET") -> dict:
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/pdf")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        print(f"  HTTP {e.code}: {body[:300]}")
        return {"error": body}
    except Exception as e:
        return {"error": str(e)}


def _upload(base: str, file_path: Path) -> dict:
    """Upload a PDF file using multipart/form-data."""
    import http.client
    import mimetypes

    boundary = "----SmokeTestBoundary" + hex(int(time.time() * 1e6))

    # Build multipart body
    body_parts = []
    body_parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
        f"Content-Type: application/pdf\r\n\r\n"
    )
    body_parts.append(bytearray(body_parts.pop(0).encode("utf-8")))
    body_parts.append(file_path.read_bytes())
    body_parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    if isinstance(body_parts[0], str):
        body = body_parts[0].encode("utf-8") + b"".join(body_parts[1:])
    else:
        body = b"".join(body_parts)

    url = _url(base, "/rfp/upload")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            resp_body = resp.read().decode("utf-8")
            return json.loads(resp_body)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        print(f"  Upload HTTP {e.code}: {err_body[:300]}")
        return {"error": err_body}
    except Exception as e:
        return {"error": str(e)}


def _wait_for_result(base: str, ticket_id: str, max_wait: int = 60) -> dict:
    """Poll GET /rfp/tickets/{id} until status is final."""
    url = _url(base, f"/rfp/tickets/{ticket_id}")
    waited = 0
    while waited < max_wait:
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                status = data.get("ticket", {}).get("status", "")
                if status in ("analisis_completo", "descartado"):
                    return data
        except Exception:
            pass
        time.sleep(2)
        waited += 2
    return {"ticket": {"status": "timeout", "ticket_id": ticket_id}}


# ─── Runner ───────────────────────────────────────────────────────────────────


def run_smoke(base: str, wait: int = 90) -> int:
    """Run all smoke test cases, return exit code."""
    passed = 0
    failed = 0

    print("=" * 60)
    print("🔥 Smoke Test: RFP Intake Pipeline")
    print(f"   Base URL: {base}")
    print("=" * 60)

    for case in SAMPLE_CASES:
        file_path = SAMPLE_DIR / case["file"]
        label = case["label"]
        print(f"\n─── {label} ({case['file']}) ───")

        if not file_path.exists():
            print(f"  ❌ File not found: {file_path}")
            failed += 1
            continue

        # Upload
        print(f"  Uploading...", end=" ", flush=True)
        upload = _upload(base, file_path)

        if "error" in upload:
            print(f"FAIL: {upload['error'][:100]}")
            failed += 1
            continue

        ticket_id = upload.get("ticket_id", "")
        print(f"ticket_id={ticket_id}")

        # Wait for processing
        print(f"  Waiting...", end=" ", flush=True)
        result = _wait_for_result(base, ticket_id, max_wait=wait)
        ticket = result.get("ticket", {})
        status = ticket.get("status", "unknown")

        # Checks
        errors = []

        # 1. Status check
        expected = case["expected_status"]
        if status != expected:
            errors.append(f"status: esperado={expected}, obtenido={status}")
        else:
            print(f"✓ status={status}")

        # 2. Department sections
        sections = result.get("department_sections", [])
        expected_depts = case["expect_departments"]
        if len(sections) != expected_depts:
            errors.append(
                f"departments: esperado={expected_depts}, obtenido={len(sections)}"
            )
        else:
            print(f"✓ departments={len(sections)}")

        # 3. Compliance flags
        flags = result.get("compliance_flags", [])
        expected_flags = case["expect_compliance_flags"]
        if len(flags) != expected_flags:
            errors.append(
                f"compliance_flags: esperado={expected_flags}, obtenido={len(flags)}"
            )
        else:
            print(f"✓ compliance_flags={len(flags)}")

        # 4. PHI flag check
        if case.get("expect_phi_flag"):
            has_phi = any(
                f.get("flag_type") == "phi-detected" for f in flags
            )
            if has_phi:
                print(f"✓ phi-detected flag presente")
            else:
                errors.append("phi-detected: flag no encontrado")

        # 5. Metadata checks
        meta = result.get("metadata", {})
        for check_key, expected_val in case["checks"].items():
            if check_key.endswith("_like"):
                # Substring match
                actual_key = check_key.replace("_like", "")
                actual = meta.get(actual_key, "")
                if expected_val.lower() not in (actual or "").lower():
                    errors.append(
                        f"{actual_key}: esperado contener '{expected_val}', "
                        f"obtenido='{actual}'"
                    )
                else:
                    print(f"✓ {actual_key} contiene '{expected_val}'")
            elif check_key == "budget_low":
                actual_low = meta.get("budget_range_low")
                if actual_low != expected_val:
                    errors.append(
                        f"budget_range_low: esperado={expected_val}, "
                        f"obtenido={actual_low}"
                    )
                else:
                    print(f"✓ budget_range_low={actual_low}")
            elif check_key == "budget_high":
                actual_high = meta.get("budget_range_high")
                if actual_high != expected_val:
                    errors.append(
                        f"budget_range_high: esperado={expected_val}, "
                        f"obtenido={actual_high}"
                    )
                else:
                    print(f"✓ budget_range_high={actual_high}")
            else:
                actual = meta.get(check_key, "")
                if actual != expected_val:
                    errors.append(
                        f"{check_key}: esperado='{expected_val}', "
                        f"obtenido='{actual}'"
                    )
                else:
                    print(f"✓ {check_key}='{actual}'")

        if errors:
            print(f"  ❌ FAILED ({len(errors)} errores):")
            for e in errors:
                print(f"     • {e}")
            failed += 1
        else:
            print(f"  ✅ PASSED")
            passed += 1

    # Summary
    summary_url = _url(base, "/rfp/tickets")
    tickets_data = _req(summary_url)
    tickets = tickets_data if isinstance(tickets_data, list) else tickets_data.get("tickets", tickets_data.get("data", []))
    print(f"\n{'=' * 60}")
    print(f"📊 Resumen:  {passed} passed, {failed} failed  |  "
          f"{len(tickets)} tickets en DB")
    print(f"{'=' * 60}")

    return 0 if failed == 0 else 1


def main():
    parser = argparse.ArgumentParser(description="Smoke test para RFP Intake API")
    parser.add_argument("--host", default="localhost", help="API host")
    parser.add_argument("--port", type=int, default=8777, help="API port")
    parser.add_argument("--wait", type=int, default=90, help="Max wait seconds per ticket")
    args = parser.parse_args()

    base = f"http://{args.host}:{args.port}"
    sys.exit(run_smoke(base, wait=args.wait))


if __name__ == "__main__":
    main()