"""Unreviewed English drafting scaffolds; never publish automatically."""
from html import escape

from app.schemas.legal_template_fields import TemplateFieldSchema
from app.resources.legal_templates.v1.legal_case_template_catalog import get_case_template_catalog

# Each section is a stable case-specific field, not a generated legal assertion.
SECTIONS = {
    "lottery-prize-disputes": [("scheme", "Lottery or prize scheme"), ("claim_reference", "Ticket or claim reference"), ("claim_history", "Claim history")],
    "family-matrimonial-law": [("relationship", "Relationship particulars"), ("family_history", "Relevant family circumstances")],
    "property-land-disputes": [("property_description", "Property description"), ("ownership_history", "Ownership and possession history")],
    "criminal-law": [("incident_reference", "Incident or proceeding reference"), ("incident_history", "Incident and procedural history")],
    "banking-finance": [("transaction_reference", "Transaction or facility reference"), ("financial_history", "Financial dispute history")],
    "consumer-protection": [("product_service", "Product or service"), ("purchase_history", "Purchase and complaint history")],
    "employment-labour-law": [("employer", "Employer particulars"), ("employment_history", "Employment and dispute history")],
    "business-corporate-law": [("business_details", "Business particulars"), ("agreement_details", "Agreement or transaction details")],
    "cybercrime": [("platform", "Platform or communication channel"), ("incident_history", "Digital incident history")],
    "motor-accident-claims": [("accident_date", "Accident date"), ("accident_location", "Accident location"), ("accident_history", "Accident and loss particulars")],
    "taxation": [("notice_reference", "Notice or assessment reference"), ("tax_issues", "Tax issues and response")],
    "constitutional-law": [("challenged_action", "Challenged action or omission"), ("public_authority", "Public authority particulars")],
    "education-law": [("institution", "Institution particulars"), ("academic_reference", "Course or academic reference")],
    "environmental-law": [("site_location", "Site location"), ("environmental_impact", "Observed environmental impact")],
    "intellectual-property": [("work_or_mark", "Work or mark particulars"), ("rights_history", "Rights and alleged infringement particulars")],
    "immigration": [("application_reference", "Application or decision reference"), ("application_history", "Application and decision history")],
}

SPECIFIC = {
    "divorce-petition-draft": [("marriage_date", "Marriage date", "date"), ("marriage_location", "Marriage location", "text"), ("respondent_name", "Respondent name", "text"), ("respondent_address", "Respondent address", "address"), ("matrimonial_facts", "Matrimonial facts and grounds stated by client", "textarea")],
    "maintenance-application": [("respondent_name", "Respondent name", "text"), ("financial_circumstances", "Income, needs and expenses", "textarea"), ("maintenance_requested", "Maintenance requested", "decimal")],
    "child-custody-petition": [("child_particulars", "Child particulars", "textarea"), ("custody_arrangements", "Existing custody arrangements", "textarea"), ("welfare_facts", "Child welfare facts", "textarea")],
    "bail-application-draft": [("fir_reference", "FIR or case reference", "text"), ("custody_status", "Custody status", "text"), ("bail_grounds", "Grounds stated by applicant", "textarea")],
    "cheque-dishonour-notice": [("cheque_reference", "Cheque particulars", "text"), ("cheque_amount", "Cheque amount", "decimal"), ("dishonour_date", "Dishonour date", "date")],
    "affidavit": [("deponent_facts", "Facts to be affirmed", "textarea")],
}


def _build_divorce_petition_draft(entry: dict) -> dict:
    """Frozen expected payload for the structured, unreviewed divorce draft."""
    fields = []
    blocks = [
        "<h1>IN THE COURT OF THE PRINCIPAL JUDGE, FAMILY COURT AT {{case.court_name}}</h1>",
        "<p>Petition number: {{case.case_number}}</p>",
        "<h2>IN THE MATTER OF</h2>",
    ]

    def add(key, label, kind="textarea", required=False, guidance=None):
        fields.append({"key": key, "label": label, "field_type": kind, "required": required})
        if guidance:
            blocks.append(f"<p>{escape(guidance)}</p>")
        blocks.append(f"<p>{{{{{key}}}}}</p>")

    add("case.court_name", "Family Court name", "text", True)
    add("case.case_number", "Petition or case number", "text")
    add("client.full_name", "Petitioner full name", "text", True)
    add("client.address", "Petitioner address", "address", True)
    add("details.petitioner_age_occupation", "Petitioner age and occupation")
    blocks.extend(["<p>... Petitioner</p>", "<p>VERSUS</p>"])
    add("details.respondent_full_name", "Respondent full name", "text", True)
    add("details.respondent_address", "Respondent address", "address", True)
    add("details.respondent_age_occupation", "Respondent age and occupation")
    blocks.extend([
        "<p>... Respondent</p>",
        "<h2>PETITION</h2>",
        "<p>Petition seeking dissolution of marriage under Section 13(1)(ia) and/or Section 13(1)(ib) of the Hindu Marriage Act, 1955, only to the extent the pleaded facts and legally available grounds are confirmed by counsel.</p>",
    ])
    add("details.marriage_date", "Date of marriage", "date", True)
    add("details.marriage_place", "Place of marriage", "text", True)
    add("details.marriage_ceremony", "Marriage ceremony and applicable personal-law particulars")
    add("details.marriage_registration", "Marriage registration particulars")
    add("details.last_shared_residence", "Last shared matrimonial residence", "address")
    add("details.cohabitation_period", "Period and particulars of cohabitation")
    add("details.children_details", "Children, if any, and relevant particulars")
    add("details.matrimonial_chronology", "Chronological matrimonial facts", "textarea", True,
        "Set out material events in date order. Include only facts supported by instructions and available records.")
    add("details.reconciliation_efforts", "Reconciliation efforts and outcome")
    add("details.separation_date", "Date of separation, if applicable", "date")
    add("details.separation_circumstances", "Circumstances of separation")
    add("details.cruelty_particulars", "Particulars relied upon for cruelty, if pleaded",
        guidance="Do not infer a ground. Record specific incidents, dates and supporting material only where instructed.")
    add("details.desertion_particulars", "Particulars relied upon for desertion, if pleaded",
        guidance="Record relevant facts and dates only where instructed and legally maintainable.")
    add("details.other_grounds", "Other grounds expressly instructed and legally reviewed")
    add("details.jurisdiction_facts", "Facts establishing territorial and subject-matter jurisdiction", "textarea", True)
    add("details.cause_of_action", "Cause-of-action facts and relevant dates", "textarea", True)
    add("details.prior_proceedings", "Prior or pending matrimonial and related proceedings")
    add("details.maintenance_claims", "Maintenance, alimony and financial claims, if any")
    add("details.child_relief", "Custody, access and child-related relief, if any")
    add("details.interim_relief", "Interim relief sought, if any")
    add("details.other_relevant_facts", "Other material facts and disclosures")
    add("details.documents_and_evidence", "Documents and evidence relied upon",
        guidance="List only documents actually available or identified; assign annexure numbers after review.")
    blocks.append("<h2>GROUNDS</h2>")
    add("details.grounds_of_petition", "Grounds of petition as settled by counsel", "textarea", True)
    blocks.append("<h2>PRAYER</h2>")
    add("details.final_reliefs", "Final reliefs expressly sought", "textarea", True,
        "State each relief separately and consistently with the pleaded facts and applicable law.")
    add("details.costs_relief", "Costs or other consequential relief, if sought")
    blocks.append("<h2>PLACE AND DATE</h2>")
    add("details.signing_place", "Place of signing", "text")
    add("details.signing_date", "Date of signing", "date")
    blocks.extend([
        "<h2>VERIFICATION</h2>",
        "<p>I, {{client.full_name}}, the Petitioner above named, state that the contents of this petition are true to my knowledge and belief, subject to paragraph-wise verification wording to be finalized by counsel.</p>",
    ])
    add("details.verification_place", "Place of verification", "text")
    add("details.verification_date", "Date of verification", "date")
    blocks.extend([
        "<p>Petitioner signature: ____________________</p>",
        "<p>Advocate for the Petitioner: ____________________</p>",
        "<p>[Verification, affidavit, court-fee, filing, formatting and annexure requirements must be completed under applicable Family Court rules and local practice after advocate review.]</p>",
    ])
    return {
        **entry,
        "name": "Contested Divorce Petition Draft – Hindu Marriage Act, 1955",
        "template_scope": "system",
        "status": "draft",
        "language_code": "en",
        "version_number": 1,
        "review_status": "draft",
        "content_html": "".join(blocks),
        "field_schema": TemplateFieldSchema(fields=fields).model_dump(mode="json"),
    }


def build_primary_draft(entry: dict) -> dict:
    if entry["document_type"] == "divorce-petition-draft":
        return _build_divorce_petition_draft(entry)

    fields = []
    blocks = [f'<h1>{escape(entry["case_type_label"])}</h1>']

    def add(key, label, kind="textarea", required=False):
        fields.append({"key": key, "label": label, "field_type": kind, "required": required})
        blocks.append(f"<h2>{escape(label)}</h2><p>{{{{{key}}}}}</p>")

    add("client.full_name", "Client name", "text", True)
    add("client.address", "Client address", "address")
    add("details.addressee", "Court, authority or recipient", "text")
    add("case.case_number", "Case reference", "text")
    for key, label in SECTIONS[entry["legal_category"]]:
        add("details." + key, label, "date" if key == "accident_date" else "textarea")
    for key, label, kind in SPECIFIC.get(entry["document_type"], []):
        add("details." + key, label, kind)
    add("details.material_facts", "Material facts", required=True)
    add("details.requested_action", "Relief, purpose or requested action")
    add("details.supporting_records", "Supporting records")
    add("details.signing_place", "Place", "text")
    add("details.signing_date", "Date", "date")
    blocks.append("<p>Signature: __________________</p>")
    return {
        **entry,
        "name": entry["case_type_label"],
        "template_scope": "system",
        "status": "draft",
        "language_code": "en",
        "version_number": 1,
        "review_status": "draft",
        "content_html": "".join(blocks),
        "field_schema": TemplateFieldSchema(fields=fields).model_dump(mode="json"),
    }


def get_primary_drafts() -> list[dict]:
    return [build_primary_draft(entry) for entry in get_case_template_catalog()]
