#!/usr/bin/env python3
"""Generate sample RFP PDFs for HealthCore rfp_intake pipeline tests.

Creates 4 PDFs under rfp-requests/healthcore/ matching the BRIEFING spec:

  1. healthcore-request-1.pdf — RFP formal: Meridian Manufacturing (Austin, TX)
  2. healthcore-request-2.pdf — RFP informal: Thames Valley University (UK)
  3. healthcore-request-3.pdf — Inválido: pitch de proveedor EHR (debe rechazar)
  4. healthcore-request-4.pdf — Con PHI: incluye datos de paciente (caso crítico)
"""

import os
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, PageBreak,
    Frame, PageTemplate, BaseDocTemplate
)

OUT_DIR = Path(__file__).resolve().parents[1] / "rfp-requests" / "healthcore"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def _build_pdf(path, title_text, subtitle_text=None, sections=None):
    """Generic PDF builder using reportlab."""
    doc = SimpleDocTemplate(
        str(path),
        pagesize=letter,
        topMargin=0.75 * inch,
        bottomMargin=0.75 * inch,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "RFP_Title", parent=styles["Title"],
        spaceAfter=12, fontSize=16, alignment=TA_CENTER
    )
    subtitle_style = ParagraphStyle(
        "RFP_Subtitle", parent=styles["Normal"],
        spaceAfter=16, fontSize=10, alignment=TA_CENTER,
        fontName="Helvetica-Oblique"
    )
    heading_style = ParagraphStyle(
        "RFP_Heading", parent=styles["Heading2"],
        spaceBefore=12, spaceAfter=6, fontSize=12
    )
    body_style = ParagraphStyle(
        "RFP_Body", parent=styles["Normal"],
        spaceAfter=6, fontSize=10, leading=14
    )

    story = []
    story.append(Paragraph(title_text, title_style))
    if subtitle_text:
        story.append(Paragraph(subtitle_text, subtitle_style))
    if sections:
        for title, body in sections:
            story.append(Paragraph(title, heading_style))
            story.append(Paragraph(body.replace("\n", "<br/>"), body_style))
    doc.build(story)
    print(f"Created: {path}")


def make_formal_rfp():
    """healthcore-request-1.pdf — RFP formal: Meridian Manufacturing."""
    _build_pdf(
        OUT_DIR / "healthcore-request-1.pdf",
        "Request for Proposal",
        "HealthCore Occupational Health & Wellness Program",
        sections=[
            ("1. Organization Overview",
             "Meridian Manufacturing Inc.<br/>"
             "3401 Industrial Boulevard<br/>"
             "Austin, TX 78701<br/>"
             "United States<br/><br/>"
             "Industry: Aerospace components manufacturing<br/>"
             "Established: 1998<br/>"
             "Number of employees: 800<br/>"
             "Primary contact: David Chen, VP of Human Resources<br/>"
             "Email: d.chen@meridian-mfg.com"),
            ("2. Program Request",
             "Meridian Manufacturing seeks a comprehensive occupational health and "
             "on-site wellness program for its 800 employees across its Austin facility. "
             "The program should include:<br/><br/>"
             "- On-site nurse practitioner services 3 days per week<br/>"
             "- Annual health screenings and biometric assessments<br/>"
             "- Ergonomic assessments and workplace injury prevention<br/>"
             "- Mental health first aid and stress management workshops<br/>"
             "- Vaccination programs (seasonal flu, tetanus, hepatitis B)<br/>"
             "- Health risk assessments with quarterly reporting<br/><br/>"
             "Meridian currently has no on-site occupational health provider and relies "
             "on external occupational health clinics, resulting in an average of 4.2 "
             "days of lost productivity per employee per year due to preventable health issues."),
            ("3. Term and Budget",
             "Contract term: 12 months with option to renew for two additional 12-month periods.<br/>"
             "Estimated annual budget: $180,000 - $240,000 USD.<br/>"
             "Anticipated start date: April 1, 2027.<br/>"
             "Proposal deadline: February 15, 2027."),
            ("4. Service Requirements",
             "- All clinical staff must be licensed in the state of Texas.<br/>"
             "- Provider must maintain HIPAA-compliant records.<br/>"
             "- Monthly utilization reports and quarterly outcome summaries.<br/>"
             "- 24/7 telemedicine coverage for urgent occupational health concerns.<br/>"
             "- Business Associate Agreement (BAA) required.<br/>"
             "- Liability insurance minimum $2M per occurrence."),
            ("5. Evaluation Criteria",
             "1. Experience with manufacturing occupational health programs (30%)<br/>"
             "2. Proposed staffing model and coverage plan (25%)<br/>"
             "3. Cost competitiveness (20%)<br/>"
             "4. Quality metrics and reporting capabilities (15%)<br/>"
             "5. References and track record (10%)"),
        ]
    )


def make_informal_rfp():
    """healthcore-request-2.pdf — RFP informal: Thames Valley University."""
    _build_pdf(
        OUT_DIR / "healthcore-request-2.pdf",
        "Proposal Request - Referral Network Partnership",
        "Email correspondence attached",
        sections=[
            ("Email Subject: Partnership inquiry - student health services",
             "From: Prof. Emily Watson, Director of Student Wellbeing<br/>"
             "To: HealthCore Partnerships<br/>"
             "Date: 10 December 2026<br/><br/>"
             "Dear HealthCore team,<br/><br/>"
             "I am writing on behalf of Thames Valley University, based in Reading, "
             "Berkshire, UK. We are exploring a referral network partnership with a "
             "satellite clinic to support our student population of approximately "
             "5,000 students.<br/><br/>"
             "We are particularly interested in:<br/>"
             "- A dedicated student health clinic (satellite model) near our Reading campus<br/>"
             "- Mental health counselling services (initial assessments and short-term therapy)<br/>"
             "- Sexual health screening and contraception services<br/>"
             "- Vaccination programs (MMR, meningitis, HPV)<br/>"
             "- Health education workshops tailored to young adults<br/><br/>"
             "We are a university with students from diverse backgrounds, including "
             "approximately 15% international students. We would need the provider "
             "to have experience with young adult mental health and be registered with "
             "the Care Quality Commission (CQC).<br/><br/>"
             "Could you please provide:<br/>"
             "1. A proposed service model with indicative pricing<br/>"
             "2. Examples of similar partnerships you have established<br/>"
             "3. Your CQC registration details and latest inspection rating<br/>"
             "4. Data processing agreement compliant with UK GDPR<br/><br/>"
             "We look forward to hearing from you.<br/><br/>"
             "Best regards,<br/>"
             "Prof. Emily Watson"),
            ("Key Requirements",
             "- CQC registered provider<br/>"
             "- UK GDPR compliant Data Processing Agreement (DPA) required<br/>"
             "- Pricing in GBP<br/>"
             "- Satellite clinic within 2 miles of Reading RG1 postcode area<br/>"
             "- Services covered: primary care, mental health, sexual health, vaccinations<br/>"
             "- Contract type: referral network partnership (not direct employment)<br/>"
             "- Estimated annual value: to be negotiated (student health premium ~GBP 80-120/student)"),
        ]
    )


def make_invalid_document():
    """healthcore-request-3.pdf — Inválido: vendor pitch, not an RFP."""
    _build_pdf(
        OUT_DIR / "healthcore-request-3.pdf",
        "NextGen EHR Platform - Product Brochure",
        None,
        sections=[
            ("About NextGen Health Technologies",
             "NextGen Health Technologies is a leading provider of electronic health "
             "record (EHR) solutions for ambulatory care networks. Our cloud-native "
             "platform serves over 500 clinics across North America and Europe.<br/><br/>"
             "We are reaching out to HealthCore to introduce our latest EHR platform, "
             "which we believe would be an excellent fit for your 12-clinic network."),
            ("Our Solution",
             "Key features of the NextGen EHR Platform:<br/><br/>"
             "- Cloud-native, HIPAA-compliant architecture<br/>"
             "- Interoperability via FHIR R4 APIs<br/>"
             "- AI-assisted clinical documentation<br/>"
             "- Integrated scheduling and billing modules<br/>"
             "- Multi-language support (English/Spanish)<br/>"
             "- UK GDPR compliant data residency options<br/>"
             "- 99.9% uptime SLA<br/><br/>"
             "We would like to schedule a demo at your earliest convenience.<br/>"
             "Contact: Sarah Mitchell, Enterprise Sales<br/>"
             "sarah.mitchell@nextgen-ehr.com"),
            ("Pricing",
             "Subscription-based pricing starting at $15,000/month for a network of your size.<br/>"
             "Implementation fee: $75,000 (estimated 4-month deployment).<br/>"
             "Contact us for a customized quote."),
        ]
    )


def make_phi_contaminated():
    """healthcore-request-4.pdf — Con PHI: incluye datos de paciente (caso crítico)."""
    _build_pdf(
        OUT_DIR / "healthcore-request-4.pdf",
        "Request for Occupational Health Services",
        "Pinnacle Logistics Ltd.",
        sections=[
            ("1. Company Information",
             "Pinnacle Logistics Ltd.<br/>"
             "4500 Warehouse District<br/>"
             "Dallas, TX 75201<br/>"
             "United States<br/><br/>"
             "Contact: Maria Gonzalez, HR Director<br/>"
             "Employees: 1,200<br/>"
             "Industry: Logistics and warehousing"),
            ("2. Required Services",
             "We are requesting proposals for a comprehensive occupational health "
             "program for our warehouse and driver workforce."),
            ("3. Clinical Records (ATTACHED - CONFIDENTIAL)",
             "As background, we have attached summary clinical records of three "
             "recent workplace injury cases to illustrate the types of cases our "
             "occupational health provider would need to manage:<br/><br/>"
             "CASE A: John Michael Torres (DOB: 14/03/1985, SSN: XXX-XX-4521)<br/>"
             "Diagnosis: Acute lumbar strain (ICD-10: S39.012)<br/>"
             "Date of injury: 15 November 2026<br/>"
             "Treatment: Referred to orthopedics, prescribed ibuprofen 600mg TID<br/>"
             "Status: Returned to light duty on 10 December 2026<br/><br/>"
             "CASE B: Sarah Elizabeth Chen (DOB: 22/07/1990, SSN: XXX-XX-7893)<br/>"
             "Diagnosis: Right carpal tunnel syndrome (ICD-10: G56.01)<br/>"
             "Date of diagnosis: 28 September 2026<br/>"
             "Treatment: Wrist splint, ergonomic assessment pending<br/>"
             "Status: Modified duty, awaiting surgical consultation<br/><br/>"
             "CASE C: Robert James Wilson (DOB: 05/11/1978, MRN: HC-784-3321)<br/>"
             "Diagnosis: Work-related asthma exacerbation (ICD-10: J45.909)<br/>"
             "Date of incident: 2 December 2026<br/>"
             "Treatment: Albuterol inhaler, pulmonology referral<br/>"
             "Status: Under investigation by OSHA"),
            ("4. Budget and Timeline",
             "Estimated annual budget: $250,000 - $350,000 USD.<br/>"
             "Target start date: March 1, 2027.<br/>"
             "BAA required. HIPAA compliance mandatory."),
        ]
    )


if __name__ == "__main__":
    make_formal_rfp()
    make_informal_rfp()
    make_invalid_document()
    make_phi_contaminated()
    print("\nAll sample PDFs generated.")
    for p in sorted(OUT_DIR.iterdir()):
        print(f"  {p.name}  ({p.stat().st_size} bytes)")