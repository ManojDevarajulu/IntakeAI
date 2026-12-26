# Intake AI — Referral Validation & Clinician Review Workbench

**Clinical Referral Extraction · Deterministic NPI/ICD-10 Checks · X12 270/271 & 837P EDI Validator · SMART on FHIR OAuth2 · HL7 FHIR R4 Export**

Intake AI extracts structured fields from scanned medical referrals and faxes (PDF or image), validates identifiers and clearinghouse claims deterministically (`NPI`, `ICD-10-CM`, `X12 270/271` eligibility & `837P` claims, `SMART on FHIR` OAuth2/PKCE), routes doubtful records to a human reviewer, and exports approved referrals as HL7 FHIR R4 bundles or X12 5010 transactions.

> [!NOTE]
> Benchmarks below run on synthetic clinical cohorts and pre-rendered fax images with no real PHI. Using this project does not confer HIPAA compliance.

![Intake AI clinician review terminal with bounding-box overlay](docs/intake_terminal_preview.png)

---

## How it works

1. **Extract:** Runs local OCR out of the box (native Windows OCR or Tesseract in Docker) with zero API keys, or optional multimodal LLMs (`Gemini 2.5 Flash`, `GPT-4o`, or local `Ollama` via `.env`).
2. **Validate (`src/clinical_verifier.py`):** Every extracted referral is checked deterministically — even if an OCR engine or LLM misreads a field:
   - **CMS 10-digit NPI:** ISO/IEC 7812 Luhn check-digit verification (`80840` prefix).
   - **ICD-10-CM syntax & active registry checks.**
   - **Chronology:** Enforces `DOB < Referral Date <= Service Date`.
3. **Route (`src/calibrated_router.py`):** Records with valid invariants and high confidence auto-clear; invariant failures or noisy extractions go to the review queue with bounding-box highlights so a reviewer can correct fields before export.
4. **Export & Claims/Eligibility Validation (`src/fhir_exporter.py`, `src/x12_validator.py`, `src/smart_fhir.py`):**
   - **HL7 FHIR R4:** Builds transaction bundles (`Patient`, `Practitioner`, `Coverage`, `Condition`, `ServiceRequest`).
   - **HIPAA X12 5010 EDI (`270/271` & `837P`):** Validates `ISA/GS/ST/SE/GE/IEA` control numbers and segment counts, `NM1` NPI Luhn digits, `HI` ICD-10-CM codes, exact `Decimal` claim-to-line totals (`CLM02 == sum(SV102)`), diagnosis pointer bounds (`SV107`), `EB`/`AAA` eligibility segments, and `DMG`/`DTP*472` chronology; exports any referral to compliant `270` or `837P`.
   - **SMART on FHIR OAuth2:** Exposes `/.well-known/smart-configuration` and validates HTTPS endpoints, PKCE `S256`, and SMART scopes.

---

## Synthetic cohort benchmark

Evaluated across `20` synthetic clinical referral cohorts comparing unvalidated regex extraction against Intake AI's rule + threshold router (`GET /api/benchmark` or `tests/test_phase3_pipeline.py`):

| Cohort | Unchecked regex baseline | Intake AI | Rule enforced |
|---|---:|---:|---|
| Clean referrals (pass-through) | 100.0% | 100.0% | Valid clean referrals auto-accepted |
| Tampered NPI | 0.0% caught | 100.0% caught | Luhn check-digit failure |
| Invalid ICD-10 | 0.0% caught | 100.0% caught | Active code check |
| Future DOB / bad order dates | 0.0% caught | 100.0% caught | Chronology invariant |
| Heavy fax noise / blur | 0.0% flagged | 100.0% flagged | Confidence threshold (`>= 0.88`) |

**Known limits:** Synthetic referrals are cleaner and more uniform than real hospital faxes. Real-world layout variation, handwriting, and multi-page unstructured attachments still rely on the reviewer queue.

---

## Run locally

### Python (offline native OCR, no API keys needed)

```bash
git clone https://github.com/ManojDevarajulu/IntakeAI.git
cd IntakeAI
pip install -r requirements.txt
python run.py
```

Open `http://127.0.0.1:8001/` in your browser. Copy `.env.example` to `.env` if you want to plug in Gemini, OpenAI, or Ollama (`llava`).

### Docker (Tesseract OCR)

```bash
docker compose up --build
```

---

## Tests & API

Run the test files directly:

```bash
python tests/test_clinical_verifier.py
python tests/test_schema_integrity.py
python tests/test_synth_generator.py
python tests/test_phase3_pipeline.py
python tests/test_web_service.py
python tests/test_x12_and_smart.py
```

Main endpoints (`web/server.py`):
- `POST /api/intake/upload` — upload PDF/image referral and run extraction + checks
- `GET /api/referrals` & `GET /api/referrals/{id}` — fetch queue records, fields, and bounding boxes
- `PUT /api/referrals/{id}/field` — edit an extracted field and re-run validation
- `POST /api/review/approve` — approve reviewed referral
- `GET /api/referrals/{id}/fhir` — export HL7 FHIR R4 bundle
- `GET /api/referrals/{id}/x12?tx=837` (or `270`) — export & validate HIPAA X12 837P claim or 270 eligibility check
- `POST /api/x12/validate` — deterministically validate any X12 270, 271, or 837P EDI payload
- `GET /.well-known/smart-configuration` & `POST /api/fhir/smart/validate` — SMART on FHIR v2 OAuth2/PKCE discovery & check
- `GET /api/benchmark` & `GET /api/health`

## Built on

FastAPI, Pydantic v2, Uvicorn, Pillow, NumPy, React, Tailwind CSS, and Lucide. Synthetic data only; contains no real patient records. MIT License — see [LICENSE](LICENSE).
