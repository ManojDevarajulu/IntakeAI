"""Deterministic HIPAA X12 5010 EDI Validator & Exporter (270/271 Eligibility & 837P Claim).

Parses X12 envelopes and segments dynamically using ISA-declared delimiters,
verifies control numbers, segment counts, NPI Luhn check digits, ICD-10-CM codes,
Decimal claim-to-line financial totals, diagnosis pointers, and patient chronology.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from src.clinical_verifier import ClinicalVerifier
from src.schema import ReferralV1

_VALID_GS_FUNC = {"270": "HS", "271": "HB", "837": "HC"}
_NPI_ENTITY_CODES = {"85", "82", "77", "PR", "1P", "P3"}
_ELIGIBILITY_BENEFIT_STATUS = {
    "1": "Active Coverage",
    "2": "Active - Full Risk Capitation",
    "3": "Active - Services Capitated",
    "4": "Active - Services Capitated to Primary Care Physician",
    "5": "Active - Pending Investigation",
    "6": "Inactive",
    "7": "Inactive - Pending Eligibility Update",
    "8": "Inactive - Pending Investigation",
    "B": "Co-Payment",
    "C": "Deductible",
}


@dataclass
class X12ValidationResult:
    """Structured deterministic validation report for an X12 transaction."""

    is_valid: bool
    transaction_type: Optional[str] = None
    implementation_guide: Optional[str] = None
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    summary: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_valid": self.is_valid,
            "transaction_type": self.transaction_type,
            "implementation_guide": self.implementation_guide,
            "errors": self.errors,
            "warnings": self.warnings,
            "summary": self.summary,
        }


def _parse_x12_date(raw: str) -> Optional[date]:
    cleaned = raw.strip()
    if not re.fullmatch(r"\d{8}", cleaned):
        return None
    try:
        return datetime.strptime(cleaned, "%Y%m%d").date()
    except ValueError:
        return None


def _safe_decimal(raw: str) -> Optional[Decimal]:
    try:
        return Decimal(raw.strip())
    except (InvalidOperation, ValueError):
        return None


def _tokenize_segments(payload: str) -> Tuple[List[List[str]], str, str, List[str]]:
    """Extract ISA delimiters and split payload into tokenized segments."""
    text = payload.strip()
    if not text.startswith("ISA") or len(text) < 106:
        return [], "*", ":", ["Missing or truncated 106-character ISA interchange header"]

    elem_sep = text[3]
    comp_sep = text[104]
    seg_term = text[105]

    # Strip optional newlines right after segment terminator
    if seg_term in ("\r", "\n"):
        raw_segments = [s.strip() for s in re.split(r"[\r\n]+", text) if s.strip()]
    else:
        raw_segments = [
            s.replace("\r", "").replace("\n", "").strip()
            for s in text.split(seg_term)
            if s.replace("\r", "").replace("\n", "").strip()
        ]

    segments = [seg.split(elem_sep) for seg in raw_segments]
    return segments, elem_sep, comp_sep, []


class X12Validator:
    """Validates HIPAA X12 270, 271, and 837P payloads deterministically."""

    @classmethod
    def validate(cls, payload: str) -> X12ValidationResult:
        errors: List[str] = []
        warnings: List[str] = []

        if not payload or not payload.strip():
            return X12ValidationResult(is_valid=False, errors=["Empty X12 payload"])

        segments, _elem_sep, comp_sep, parse_errors = _tokenize_segments(payload)
        if parse_errors:
            return X12ValidationResult(is_valid=False, errors=parse_errors)

        tags = [seg[0] for seg in segments]
        if tags[0] != "ISA" or tags[-1] != "IEA":
            errors.append("Interchange must begin with ISA and terminate with IEA")

        # Validate envelope counts and control number matching
        isa = segments[0]
        iea = next((s for s in reversed(segments) if s[0] == "IEA"), None)
        gs = next((s for s in segments if s[0] == "GS"), None)
        ge = next((s for s in reversed(segments) if s[0] == "GE"), None)
        st = next((s for s in segments if s[0] == "ST"), None)
        se = next((s for s in reversed(segments) if s[0] == "SE"), None)

        if len(isa) < 17:
            errors.append(f"ISA header must have 16 elements (got {len(isa) - 1})")
        if not gs or not ge:
            errors.append("Missing GS/GE functional group envelope")
        if not st or not se:
            errors.append("Missing ST/SE transaction set envelope")
        if errors:
            return X12ValidationResult(is_valid=False, errors=errors)

        assert iea is not None and gs is not None and ge is not None and st is not None and se is not None

        tx_type = st[1].strip() if len(st) > 1 else None
        impl_guide = st[3].strip() if len(st) > 3 else None

        isa_ctrl = isa[13].strip() if len(isa) > 13 else ""
        iea_ctrl = iea[2].strip() if len(iea) > 2 else ""
        if isa_ctrl != iea_ctrl:
            errors.append(f"ISA13 control '{isa_ctrl}' does not match IEA02 '{iea_ctrl}'")

        gs_ctrl = gs[6].strip() if len(gs) > 6 else ""
        ge_ctrl = ge[2].strip() if len(ge) > 2 else ""
        if gs_ctrl != ge_ctrl:
            errors.append(f"GS06 control '{gs_ctrl}' does not match GE02 '{ge_ctrl}'")

        st_ctrl = st[2].strip() if len(st) > 2 else ""
        se_ctrl = se[2].strip() if len(se) > 2 else ""
        if st_ctrl != se_ctrl:
            errors.append(f"ST02 control '{st_ctrl}' does not match SE02 '{se_ctrl}'")

        # SE01 must equal exact count of segments from ST to SE inclusive
        st_idx = segments.index(st)
        se_idx = len(segments) - 1 - segments[::-1].index(se)
        actual_tx_segments = se_idx - st_idx + 1
        declared_se_count = se[1].strip() if len(se) > 1 else ""
        if not declared_se_count.isdigit() or int(declared_se_count) != actual_tx_segments:
            errors.append(
                f"SE01 segment count mismatch: declared '{declared_se_count}', actual {actual_tx_segments}"
            )

        if tx_type not in _VALID_GS_FUNC:
            errors.append(f"Unsupported X12 transaction set '{tx_type}' (supported: 270, 271, 837)")
            return X12ValidationResult(
                is_valid=False, transaction_type=tx_type, implementation_guide=impl_guide, errors=errors
            )

        expected_gs = _VALID_GS_FUNC[tx_type]
        actual_gs = gs[1].strip() if len(gs) > 1 else ""
        if actual_gs != expected_gs:
            errors.append(
                f"GS01 functional ID '{actual_gs}' invalid for ST*{tx_type} (expected '{expected_gs}')"
            )

        # Validate NPIs on all NM1 segments carrying XX qualifier
        npi_checked: List[Dict[str, Any]] = []
        patient_dob: Optional[date] = None
        for seg in segments:
            if seg[0] == "NM1" and len(seg) > 9 and seg[8].strip() == "XX":
                npi_val = seg[9].strip()
                ok, msg = ClinicalVerifier.validate_npi(npi_val)
                npi_checked.append({"entity": seg[1].strip(), "npi": npi_val, "valid": ok})
                if not ok:
                    errors.append(f"Invalid NPI in NM1*{seg[1].strip()} ({npi_val}): {msg}")
            elif seg[0] == "DMG" and len(seg) > 2:
                parsed_dob = _parse_x12_date(seg[2])
                if parsed_dob is None:
                    errors.append(f"Invalid DMG02 patient birth date '{seg[2]}' (expected CCYYMMDD)")
                else:
                    patient_dob = parsed_dob

        summary: Dict[str, Any] = {
            "segment_count": len(segments),
            "npis_checked": npi_checked,
        }

        if tx_type in ("270", "271"):
            cls._validate_eligibility(segments, tx_type, errors, warnings, summary)
        elif tx_type == "837":
            cls._validate_claim_837(segments, comp_sep, patient_dob, errors, warnings, summary)

        return X12ValidationResult(
            is_valid=len(errors) == 0,
            transaction_type=tx_type,
            implementation_guide=impl_guide,
            errors=errors,
            warnings=warnings,
            summary=summary,
        )

    @classmethod
    def _validate_eligibility(
        cls,
        segments: List[List[str]],
        tx_type: str,
        errors: List[str],
        warnings: List[str],
        summary: Dict[str, Any],
    ) -> None:
        has_bht = any(s[0] == "BHT" and len(s) > 2 for s in segments)
        if not has_bht:
            errors.append(f"Missing BHT beginning of hierarchical transaction segment for {tx_type}")

        hl_levels = [s[3].strip() for s in segments if s[0] == "HL" and len(s) > 3]
        for required_hl in ("20", "21"):
            if required_hl not in hl_levels:
                errors.append(f"Missing required HL level '{required_hl}' in {tx_type} hierarchy")

        benefits: List[Dict[str, str]] = []
        aaa_rejections: List[str] = []
        for seg in segments:
            if seg[0] == "DTP" and len(seg) > 3:
                fmt = seg[2].strip()
                val = seg[3].strip()
                if fmt == "D8" and _parse_x12_date(val) is None:
                    errors.append(f"Invalid DTP D8 date '{val}' for qualifier '{seg[1]}'")
                elif fmt == "RD8":
                    parts = val.split("-")
                    if len(parts) != 2 or _parse_x12_date(parts[0]) is None or _parse_x12_date(parts[1]) is None:
                        errors.append(f"Invalid DTP RD8 date range '{val}'")
            elif seg[0] == "EB" and len(seg) > 1:
                code = seg[1].strip()
                benefits.append(
                    {
                        "code": code,
                        "label": _ELIGIBILITY_BENEFIT_STATUS.get(code, f"EB_{code}"),
                        "service_type": seg[3].strip() if len(seg) > 3 else "",
                    }
                )
            elif seg[0] == "AAA" and len(seg) > 3:
                valid_flag = seg[1].strip()
                reason_code = seg[3].strip()
                if valid_flag == "N":
                    aaa_rejections.append(reason_code)

        if tx_type == "270" and not any(s[0] == "EQ" for s in segments):
            errors.append("270 Eligibility Inquiry requires at least one EQ eligibility request segment")
        if tx_type == "271" and not benefits and not aaa_rejections:
            warnings.append("271 Eligibility Response contains neither EB benefit info nor AAA rejection codes")
        if aaa_rejections:
            warnings.append(f"271 contains payer AAA rejection code(s): {', '.join(aaa_rejections)}")

        summary["eligibility_benefits"] = benefits
        summary["aaa_rejections"] = aaa_rejections

    @classmethod
    def _validate_claim_837(
        cls,
        segments: List[List[str]],
        comp_sep: str,
        patient_dob: Optional[date],
        errors: List[str],
        warnings: List[str],
        summary: Dict[str, Any],
    ) -> None:
        clms = [s for s in segments if s[0] == "CLM"]
        if not clms:
            errors.append("837 claim missing required CLM claim header segment")
            return

        billing_npis = [
            s for s in segments if s[0] == "NM1" and len(s) > 9 and s[1].strip() == "85" and s[8].strip() == "XX"
        ]
        if not billing_npis:
            errors.append("837 claim missing Billing Provider NM1*85 with XX NPI")

        # Validate ICD-10-CM diagnosis codes in HI segments
        dx_codes: List[str] = []
        for seg in segments:
            if seg[0] == "HI":
                for elem in seg[1:]:
                    if not elem.strip():
                        continue
                    parts = elem.split(comp_sep)
                    qual = parts[0].strip() if parts else ""
                    code = parts[1].strip() if len(parts) > 1 else ""
                    if qual in ("ABK", "ABF", "BK", "BF") and code:
                        ok, msg, _ = ClinicalVerifier.validate_icd10(code)
                        dx_codes.append(code)
                        if not ok:
                            errors.append(f"Invalid ICD-10 diagnosis in HI ({code}): {msg}")
        if not dx_codes:
            errors.append("837 claim requires at least one HI diagnosis code (ABK/ABF)")

        # Collect service line charges (SV1), pointers, and service dates per claim
        clm_total_raw = clms[0][2].strip() if len(clms[0]) > 2 else ""
        clm_total = _safe_decimal(clm_total_raw)
        if clm_total is None or clm_total <= 0:
            errors.append(f"Invalid CLM02 total claim charge '{clm_total_raw}'")

        sv1_lines = [s for s in segments if s[0] == "SV1"]
        if not sv1_lines:
            errors.append("837 claim requires at least one SV1 professional service line")

        line_sum = Decimal("0")
        for idx, sv1 in enumerate(sv1_lines, start=1):
            proc_comp = sv1[1].strip() if len(sv1) > 1 else ""
            charge_raw = sv1[2].strip() if len(sv1) > 2 else ""
            charge = _safe_decimal(charge_raw)
            if charge is None or charge < 0:
                errors.append(f"SV1 line {idx} has invalid charge '{charge_raw}'")
            else:
                line_sum += charge

            if ":" in proc_comp or comp_sep in proc_comp:
                sep = comp_sep if comp_sep in proc_comp else ":"
                p_parts = proc_comp.split(sep)
                if len(p_parts) < 2 or not re.fullmatch(r"[A-Z0-9]{5}", p_parts[1].strip(), re.I):
                    errors.append(f"SV1 line {idx} has invalid procedure code '{proc_comp}'")

            # SV107 diagnosis code pointer cross-check (e.g., 1 or 1:2)
            if len(sv1) > 7 and sv1[7].strip():
                ptr_sep = comp_sep if comp_sep in sv1[7] else ":"
                for ptr in sv1[7].strip().split(ptr_sep):
                    if not ptr.isdigit() or not (1 <= int(ptr) <= len(dx_codes)):
                        errors.append(
                            f"SV1 line {idx} diagnosis pointer '{ptr}' references missing HI slot (only {len(dx_codes)} present)"
                        )
            else:
                errors.append(f"SV1 line {idx} missing SV107 diagnosis code pointer")

        if clm_total is not None and sv1_lines and clm_total != line_sum:
            errors.append(
                f"CLM02 charge mismatch: claim header {clm_total} != sum of SV1 lines {line_sum}"
            )

        # Service date chronology checks
        service_dates: List[date] = []
        for seg in segments:
            if seg[0] == "DTP" and len(seg) > 3 and seg[1].strip() == "472":
                svc_dt = _parse_x12_date(seg[3])
                if svc_dt is None:
                    errors.append(f"Invalid DTP*472 service date '{seg[3]}'")
                else:
                    service_dates.append(svc_dt)
                    if patient_dob and svc_dt < patient_dob:
                        errors.append(
                            f"Chronology failure: DTP*472 service date {svc_dt} precedes patient DOB {patient_dob}"
                        )
                    if svc_dt > date.today():
                        errors.append(f"Service date {svc_dt} cannot be in the future")

        summary["claim_id"] = clms[0][1].strip() if len(clms[0]) > 1 else ""
        summary["claim_total"] = str(clm_total) if clm_total is not None else clm_total_raw
        summary["line_count"] = len(sv1_lines)
        summary["diagnosis_codes"] = dx_codes


class X12Exporter:
    """Exports ReferralV1 records to compliant HIPAA X12 270 or 837P payloads."""

    @staticmethod
    def _x12_date(iso_date: str) -> str:
        return iso_date.replace("-", "")[:8]

    @classmethod
    def to_x12_270(cls, referral: ReferralV1) -> str:
        """Build a deterministic HIPAA 5010 270 Eligibility Inquiry for a referral."""
        payer_name = (referral.insurance.payer_name if referral.insurance else "PAYER UNKNOWN").upper()
        member_id = referral.insurance.member_id if referral.insurance else "UNKNOWN"
        svc_date = cls._x12_date(referral.requested_service_date or referral.referral_date)
        dob = cls._x12_date(referral.patient.dob)
        gender = {"male": "M", "female": "F"}.get(referral.patient.gender.lower(), "U")
        prov_name = referral.referring_provider.name.replace("Dr.", "").strip().upper() or "PROVIDER"
        tx_segments = [
            "ST*270*0001*005010X279A1",
            f"BHT*0022*13*{referral.referral_id}*{cls._x12_date(referral.referral_date)}*0900",
            "HL*1**20*1",
            f"NM1*PR*2*{payer_name}*****PI*PAYER001",
            "HL*2*1*21*1",
            f"NM1*1P*1*{prov_name}*****XX*{referral.referring_provider.npi}",
            "HL*3*2*22*0",
            f"NM1*IL*1*{referral.patient.last_name.upper()}*{referral.patient.first_name.upper()}****MI*{member_id}",
            f"DMG*D8*{dob}*{gender}",
            f"DTP*291*D8*{svc_date}",
            "EQ*30",
        ]
        tx_segments.append(f"SE*{len(tx_segments) + 1}*0001")

        envelope = [
            "ISA*00*          *00*          *ZZ*INTAKEAI       *ZZ*CLEARINGHOUSE  *260304*0900*^*00501*000000001*0*T*:",
            "GS*HS*INTAKEAI*CLEARINGHOUSE*20260304*0900*1*X*005010X279A1",
            *tx_segments,
            "GE*1*1",
            "IEA*1*000000001",
        ]
        return "~\n".join(envelope) + "~"

    @classmethod
    def to_x12_837p(cls, referral: ReferralV1, charge_amount: str = "150.00", cpt_code: str = "99213") -> str:
        """Build a deterministic HIPAA 5010 837P Professional Claim for an approved referral."""
        payer_name = (referral.insurance.payer_name if referral.insurance else "PAYER UNKNOWN").upper()
        member_id = referral.insurance.member_id if referral.insurance else "UNKNOWN"
        svc_date = cls._x12_date(referral.requested_service_date or referral.referral_date)
        dob = cls._x12_date(referral.patient.dob)
        gender = {"male": "M", "female": "F"}.get(referral.patient.gender.lower(), "U")
        prov_name = referral.referring_provider.name.replace("Dr.", "").strip().upper() or "PROVIDER"
        clinic = (referral.referring_provider.clinic_name or prov_name).upper()
        primary_dx = referral.primary_diagnosis.code if referral.primary_diagnosis else "Z00.00"
        other_dxs = [f"ABF:{d.code}" for d in referral.diagnoses[1:4]]
        hi_seg = "*".join(["HI", f"ABK:{primary_dx}", *other_dxs])

        tx_segments = [
            "ST*837*0001*005010X222A1",
            f"BHT*0019*00*{referral.referral_id}*{cls._x12_date(referral.referral_date)}*0900*CH",
            "NM1*41*2*INTAKE AI SUBMITTER*****46*INTAKE01",
            "NM1*40*2*CLEARINGHOUSE*****46*CLEAR01",
            "HL*1**20*1",
            f"NM1*85*2*{clinic}*****XX*{referral.referring_provider.npi}",
            "HL*2*1*22*0",
            "SBR*P*18*******CI",
            f"NM1*IL*1*{referral.patient.last_name.upper()}*{referral.patient.first_name.upper()}****MI*{member_id}",
            f"DMG*D8*{dob}*{gender}",
            f"NM1*PR*2*{payer_name}*****PI*PAYER001",
            f"CLM*{referral.referral_id}*{charge_amount}***11:B:1*Y*A*Y*Y",
            hi_seg,
            "LX*1",
            f"SV1*HC:{cpt_code}*{charge_amount}*UN*1***1",
            f"DTP*472*D8*{svc_date}",
        ]
        tx_segments.append(f"SE*{len(tx_segments) + 1}*0001")

        envelope = [
            "ISA*00*          *00*          *ZZ*INTAKEAI       *ZZ*CLEARINGHOUSE  *260304*0900*^*00501*000000001*0*T*:",
            "GS*HC*INTAKEAI*CLEARINGHOUSE*20260304*0900*1*X*005010X222A1",
            *tx_segments,
            "GE*1*1",
            "IEA*1*000000001",
        ]
        return "~\n".join(envelope) + "~"
