"""Tests for deterministic HIPAA X12 270/271 & 837P validation and SMART on FHIR checks."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient

from src.schema import ClinicalDiagnosis, InsuranceCoverage, PatientDemographics, ProviderInfo, ReferralV1
from src.smart_fhir import SMARTConfigValidator, default_smart_configuration
from src.x12_validator import X12Exporter, X12Validator
from web.server import REFERRAL_CACHE, app


def _sample_referral(npi: str = "1234567893", icd: str = "E11.9") -> ReferralV1:
    return ReferralV1(
        referral_id="REF-TEST-001",
        source_file="test.png",
        referral_date="2026-03-04",
        requested_service_date="2026-03-10",
        service_requested="Endocrinology Consult",
        patient=PatientDemographics(first_name="Jane", last_name="Doe", dob="1980-05-14", gender="female"),
        insurance=InsuranceCoverage(payer_name="Aetna", member_id="MEM998877"),
        referring_provider=ProviderInfo(name="Dr. Alex Smith", npi=npi, clinic_name="Metro Clinic"),
        diagnoses=[ClinicalDiagnosis(code=icd, description="Type 2 diabetes mellitus", is_primary=True)],
    )


def test_x12_export_and_validate_roundtrip():
    ref = _sample_referral()
    edi_837 = X12Exporter.to_x12_837p(ref, charge_amount="225.50", cpt_code="99214")
    res_837 = X12Validator.validate(edi_837)
    assert res_837.is_valid, f"Expected valid 837P, got errors: {res_837.errors}"
    assert res_837.transaction_type == "837"
    assert res_837.summary["claim_total"] == "225.50"
    assert res_837.summary["diagnosis_codes"] == ["E11.9"]

    edi_270 = X12Exporter.to_x12_270(ref)
    res_270 = X12Validator.validate(edi_270)
    assert res_270.is_valid, f"Expected valid 270, got errors: {res_270.errors}"
    assert res_270.transaction_type == "270"
    print("[PASS] test_x12_export_and_validate_roundtrip")


def test_x12_271_eligibility_and_aaa_rejection():
    valid_271 = (
        "ISA*00*          *00*          *ZZ*PAYER          *ZZ*PROVIDER       *260304*0900*^*00501*000000009*0*T*:~"
        "GS*HB*PAYER*PROVIDER*20260304*0900*9*X*005010X279A1~"
        "ST*271*0009*005010X279A1~"
        "BHT*0022*11*REF1*20260304*0901~"
        "HL*1**20*1~"
        "NM1*PR*2*AETNA*****PI*PAY01~"
        "HL*2*1*21*1~"
        "NM1*1P*1*SMITH*****XX*1234567893~"
        "HL*3*2*22*0~"
        "NM1*IL*1*DOE*JANE****MI*MEM998877~"
        "EB*1**30~"
        "DTP*291*RD8*20260101-20261231~"
        "SE*11*0009~"
        "GE*1*9~"
        "IEA*1*000000009~"
    )
    res = X12Validator.validate(valid_271)
    assert res.is_valid, res.errors
    assert res.summary["eligibility_benefits"][0]["label"] == "Active Coverage"

    rejected_271 = valid_271.replace("EB*1**30~", "AAA*N**72*C~").replace("SE*11*0009~", "SE*11*0009~")
    res_rej = X12Validator.validate(rejected_271)
    assert res_rej.is_valid
    assert res_rej.summary["aaa_rejections"] == ["72"]
    print("[PASS] test_x12_271_eligibility_and_aaa_rejection")


def test_x12_837_catches_real_clearinghouse_errors():
    base_837 = X12Exporter.to_x12_837p(_sample_referral(), charge_amount="150.00")

    # 1. Tampered NPI check digit
    bad_npi = base_837.replace("1234567893", "1234567890")
    assert any("Invalid NPI" in e for e in X12Validator.validate(bad_npi).errors)

    # 2. Financial imbalance (CLM02 != sum of SV1 lines)
    bad_total = base_837.replace("*150.00***11:B:1", "*200.00***11:B:1")
    assert any("CLM02 charge mismatch" in e for e in X12Validator.validate(bad_total).errors)

    # 3. Missing diagnosis pointer slot (pointer 2 when only 1 HI code exists)
    bad_ptr = base_837.replace("*UN*1***1~", "*UN*1***2~")
    assert any("diagnosis pointer" in e for e in X12Validator.validate(bad_ptr).errors)

    # 4. Bad ICD-10 diagnosis
    bad_icd = base_837.replace("HI*ABK:E11.9~", "HI*ABK:99999~")
    assert any("Invalid ICD-10" in e for e in X12Validator.validate(bad_icd).errors)

    # 5. SE01 segment count off-by-one & control mismatch
    bad_se = base_837.replace("SE*17*0001~", "SE*99*0001~").replace("IEA*1*000000001~", "IEA*1*000000999~")
    errs = X12Validator.validate(bad_se).errors
    assert any("SE01 segment count mismatch" in e for e in errs)
    assert any("ISA13 control" in e for e in errs)

    # 6. Service date before DOB
    bad_dob = base_837.replace("DMG*D8*19800514*F~", "DMG*D8*20300101*F~")
    assert any("Chronology failure" in e for e in X12Validator.validate(bad_dob).errors)
    print("[PASS] test_x12_837_catches_real_clearinghouse_errors")


def test_smart_fhir_validation():
    good = default_smart_configuration("https://ehr.example.org")
    assert SMARTConfigValidator.validate(good)["is_valid"] is True

    bad = dict(good)
    bad["authorization_endpoint"] = "http://insecure.example.org/auth"
    bad["code_challenge_methods_supported"] = ["plain"]
    res = SMARTConfigValidator.validate(bad)
    assert res["is_valid"] is False
    assert any("HTTPS" in e for e in res["errors"])
    assert any("S256" in e for e in res["errors"])
    print("[PASS] test_smart_fhir_validation")


def test_x12_and_smart_rest_endpoints():
    client = TestClient(app)

    # Valid X12 endpoint
    edi = X12Exporter.to_x12_837p(_sample_referral())
    r = client.post("/api/x12/validate", json={"payload": edi})
    assert r.status_code == 200 and r.json()["is_valid"] is True

    # Export X12 from loaded queue referral
    first_id = next(iter(REFERRAL_CACHE.keys()))
    r837 = client.get(f"/api/referrals/{first_id}/x12?tx=837")
    assert r837.status_code == 200 and r837.json()["transaction_type"] == "837"
    r270 = client.get(f"/api/referrals/{first_id}/x12?tx=270")
    assert r270.status_code == 200 and r270.json()["transaction_type"] == "270"

    # SMART discovery & validator endpoints
    smart_meta = client.get("/.well-known/smart-configuration")
    assert smart_meta.status_code == 200
    v = client.post("/api/fhir/smart/validate", json=smart_meta.json())
    assert v.status_code == 200 and v.json()["is_valid"] is True
    print("[PASS] test_x12_and_smart_rest_endpoints")


if __name__ == "__main__":
    test_x12_export_and_validate_roundtrip()
    test_x12_271_eligibility_and_aaa_rejection()
    test_x12_837_catches_real_clearinghouse_errors()
    test_smart_fhir_validation()
    test_x12_and_smart_rest_endpoints()
    print("\nALL X12 & SMART-ON-FHIR TESTS PASSED!")
