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


def build_primary_draft(entry: dict) -> dict:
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
