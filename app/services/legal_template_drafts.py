"""Unreviewed English drafting scaffolds; never publish automatically."""
from html import escape

from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.legal_case_template_catalog import get_case_template_catalog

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
    """Versioned professional pleading scaffold; advocate review is mandatory."""
    fields = []
    paragraph_number = 1
    number_pleadings = False
    blocks = [
        "<h1>IN THE COURT OF THE PRINCIPAL JUDGE, FAMILY COURT AT {{case.court_name}}</h1>",
        "<p>H.M.P. No.: {{case.case_number}}</p>",
        "<h2>IN THE MATTER OF</h2>",
    ]

    def add(key, label, kind="textarea", required=False, guidance=None,
            options=None, required_when=None, min_items=0, max_items=10,
            item_fields=None):
        field = {
            "key": key,
            "label": label,
            "field_type": kind,
            "required": required,
        }
        if options:
            field["options"] = options
        if required_when:
            field["required_when"] = required_when
        if kind == "repeater":
            field["min_items"] = min_items
            field["max_items"] = max_items
            field["item_fields"] = item_fields or []
        fields.append(field)
        if guidance:
            blocks.append(f"<p><em>{escape(guidance)}</em></p>")
        nonlocal paragraph_number
        # Repeater values are rendered by the field renderer as one field value.
        # Keep the document placeholder grammar simple and identical for all fields.
        body = f"<strong>{escape(label)}:</strong> {{{{{key}}}}}"
        if number_pleadings:
            blocks.append(f"<p>{paragraph_number}. {body}</p>")
            paragraph_number += 1
        else:
            blocks.append(f"<p>{body}</p>")

    def condition(key, value="pleaded"):
        return [{"field": key, "operator": "equals", "value": value}]

    add("case.court_name", "Family Court name", "text", True)
    add("case.case_number", "Petition number, if allotted", "text")
    add("client.full_name", "Petitioner full name", "text", True)
    add("client.address", "Petitioner complete address", "address", True)
    add("details.petitioner_age_occupation", "Petitioner's age, occupation and status")
    blocks.extend(["<p>... Petitioner</p>", "<p>VERSUS</p>"])
    add("details.respondent_full_name", "Respondent full name", "text", True)
    add("details.respondent_address", "Respondent complete address", "address", True)
    add("details.respondent_age_occupation", "Respondent's age, occupation and status")
    blocks.extend([
        "<p>... Respondent</p>",
        "<h2>PETITION UNDER SECTION 13 OF THE HINDU MARRIAGE ACT, 1955</h2>",
        "<p>The Petitioner respectfully states as follows:</p>",
    ])

    number_pleadings = True
    add("details.marriage_date", "Date of marriage", "date", True)
    add("details.marriage_place", "Place of solemnisation of marriage", "text", True)
    add("details.marriage_ceremony", "Marriage ceremony and facts establishing applicability of the Hindu Marriage Act, 1955")
    add("details.section_5_conditions", "Facts addressing applicable conditions for a valid Hindu marriage under Section 5, including prohibited relationship and sapinda particulars where relevant", required=True)
    add("details.marriage_validity_issues", "Any alleged issue concerning validity, voidability or subsistence of the marriage; state facts and legal position as advised")
    add("details.marriage_registration", "Marriage registration particulars and certificate details, if any")
    add("details.last_shared_residence", "Last matrimonial residence", "address")
    add("details.cohabitation_period", "Period of cohabitation and relevant particulars")
    add("details.children_exist", "Are there children of the marriage?", "select", True,
        options=[{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}])
    add("details.children_details", "Children's particulars relevant to welfare and relief", "repeater",
        required_when=condition("details.children_exist", "yes"), min_items=1, max_items=10,
        item_fields=[
            {"key": "name", "label": "Name", "field_type": "text"},
            {"key": "date_of_birth", "label": "Date of birth", "field_type": "date"},
            {"key": "current_care", "label": "Present care and residence", "field_type": "textarea"},
            {"key": "special_needs", "label": "Relevant welfare or special-needs particulars", "field_type": "textarea"},
        ])

    blocks.append("<h2>MATERIAL FACTS AND CHRONOLOGY</h2>")
    add("details.matrimonial_events", "Material matrimonial events in chronological order", "repeater",
        required=True, min_items=1, max_items=20,
        item_fields=[
            {"key": "event_date", "label": "Date or period", "field_type": "date", "required": True},
            {"key": "event_place", "label": "Place", "field_type": "text"},
            {"key": "event_description", "label": "Specific facts and circumstances", "field_type": "textarea", "required": True},
            {"key": "supporting_material", "label": "Supporting record or witness, if any", "field_type": "text"},
        ])
    add("details.reconciliation_efforts", "Reconciliation efforts, counselling or mediation and their outcome")
    add("details.separation_date", "Date of separation, if applicable", "date")
    add("details.separation_circumstances", "Circumstances and facts surrounding separation")

    blocks.append("<h2>GROUNDS PLEADED — COMPLETE ONLY WHERE INSTRUCTED AND LEGALLY SUSTAINABLE</h2>")
    add("details.ground_cruelty_pleaded", "Is cruelty under Section 13(1)(ia) pleaded?", "select", True,
        options=[{"value": "pleaded", "label": "Pleaded"}, {"value": "not_pleaded", "label": "Not pleaded"}])
    add("details.cruelty_particulars", "Specific particulars of alleged cruelty: incidents, dates, place, conduct, impact and supporting material",
        required_when=condition("details.ground_cruelty_pleaded"))
    add("details.ground_desertion_pleaded", "Is desertion under Section 13(1)(ib) pleaded?", "select", True,
        options=[{"value": "pleaded", "label": "Pleaded"}, {"value": "not_pleaded", "label": "Not pleaded"}])
    add("details.desertion_particulars", "Particulars addressing factum of separation, intention to bring cohabitation permanently to an end, absence of consent or reasonable cause, and statutory period",
        required_when=condition("details.ground_desertion_pleaded"))
    add("details.desertion_period_start", "Start date of alleged desertion period", "date",
        required_when=condition("details.ground_desertion_pleaded"))
    add("details.desertion_period_end", "End date / date of presentation reference for alleged desertion period", "date",
        required_when=condition("details.ground_desertion_pleaded"))
    add("details.ground_other_pleaded", "Are any other statutory grounds pleaded?", "select", True,
        options=[{"value": "pleaded", "label": "Yes"}, {"value": "not_pleaded", "label": "No"}])
    add("details.other_grounds_particulars", "Other statutory ground and its supporting particulars",
        required_when=condition("details.ground_other_pleaded"))

    blocks.append("<h2>JURISDICTION AND CAUSE OF ACTION</h2>")
    blocks.append("<p>The Petitioner pleads territorial jurisdiction under Section 19 of the Hindu Marriage Act, 1955, on the specific statutory basis selected below and supported by the facts stated in this petition. Counsel must verify the applicable clause and territorial facts before filing.</p>")
    add("details.jurisdiction_basis", "Territorial jurisdiction basis relied upon", "select", True,
        options=[
            {"value": "marriage_solemnised", "label": "Marriage solemnised within jurisdiction"},
            {"value": "respondent_residence", "label": "Respondent resides within jurisdiction"},
            {"value": "last_shared_residence", "label": "Parties last resided together within jurisdiction"},
            {"value": "wife_petitioner_residence", "label": "Petitioner-wife resides within jurisdiction"},
            {"value": "other_section_19_basis", "label": "Other applicable basis under Section 19"},
        ])
    add("details.jurisdiction_facts", "Specific facts and documents establishing jurisdiction", required=True)
    add("details.cause_of_action", "Material dates and facts giving rise to the cause of action", required=True)

    blocks.append("<h2>STATUTORY AND PROCEDURAL DISCLOSURES</h2>")
    add("details.section_23_compliance_facts", "Facts relevant to the Court's consideration under Section 23, including own-wrong, condonation, connivance, collusion, unnecessary delay and any other applicable statutory condition", required=True)
    add("details.counsel_statutory_review", "Counsel's confirmation of statutory eligibility, bars, applicable waiting or continuous-period requirements and maintainability; do not treat this as a client admission", required=True)
    add("details.prior_proceedings_exist", "Are there prior or pending matrimonial or related proceedings?", "select", True,
        options=[{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}])
    add("details.prior_proceedings", "Court, case number, parties, orders and current status of each proceeding",
        required_when=condition("details.prior_proceedings_exist", "yes"))
    add("details.maintenance_relief_sought", "Is maintenance or alimony relief sought in this petition?", "select", True,
        options=[{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}])
    add("details.maintenance_particulars", "Income, assets, liabilities, needs and relief particulars; verify supporting disclosure requirements",
        required_when=condition("details.maintenance_relief_sought", "yes"))
    add("details.child_relief_sought", "Is any custody, access or child-related relief sought?", "select", True,
        options=[{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}])
    add("details.child_relief", "Specific child-related relief and welfare facts",
        required_when=condition("details.child_relief_sought", "yes"))
    add("details.interim_relief_sought", "Is interim relief sought?", "select", True,
        options=[{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}])
    add("details.interim_relief", "Interim relief, legal basis and supporting facts",
        required_when=condition("details.interim_relief_sought", "yes"))
    add("details.other_relevant_facts", "Other material facts, disclosures or explanations")

    blocks.append("<h2>DOCUMENTS AND EVIDENCE</h2>")
    add("details.documents_available", "Are documents or records presently identified for reliance?", "select", True,
        options=[{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}])
    add("details.documents_and_evidence", "Documents, dates, issuing source and relevance; annexure numbering to be settled after verification",
        "repeater", required_when=condition("details.documents_available", "yes"), min_items=1, max_items=20,
        item_fields=[
            {"key": "document_name", "label": "Document or record", "field_type": "text", "required": True},
            {"key": "document_date", "label": "Date", "field_type": "date"},
            {"key": "source", "label": "Source / custodian", "field_type": "text"},
            {"key": "relevance", "label": "Relevance to pleaded facts", "field_type": "textarea"},
        ])

    blocks.extend(["<h2>GROUNDS</h2>", "<p>The Petitioner relies only upon the ground selections and particulars recorded above, subject to counsel settling the pleadings and confirming statutory maintainability.</p>"])
    blocks.append("<h2>PRAYER</h2>")
    add("details.final_reliefs", "Each final relief sought, stated separately", "repeater", required=True,
        min_items=1, max_items=10,
        item_fields=[
            {"key": "relief", "label": "Relief sought", "field_type": "textarea", "required": True},
            {"key": "legal_basis", "label": "Legal provision / basis, as settled by counsel", "field_type": "text"},
        ])
    add("details.costs_relief", "Costs or other consequential relief, if sought")

    blocks.extend(["<h2>PLACE AND DATE</h2>"])
    add("details.signing_place", "Place of signing", "text")
    add("details.signing_date", "Date of signing", "date")
    blocks.extend([
        "<h2>VERIFICATION</h2>",
        "<p>I, {{client.full_name}}, the Petitioner above named, verify that the statements made in the paragraphs of this petition are true to my knowledge and belief, and that submissions based on information received and believed to be true are so stated, subject to paragraph numbering and final verification being settled by counsel.</p>",
    ])
    add("details.verification_place", "Place of verification", "text")
    add("details.verification_date", "Date of verification", "date")
    blocks.extend([
        "<p>Petitioner signature: ____________________</p>",
        "<p>Advocate for the Petitioner: ____________________</p>",
        "<p><em>Drafting note: Counsel must verify the applicable statute, jurisdiction, limitation and statutory periods, pleadings, court rules, affidavit, court fee, annexures, formatting and local filing practice before execution or filing. This template is not an approved court form.</em></p>",
    ])

    return {
        **entry,
        "name": "Contested Divorce Petition – Hindu Marriage Act, 1955 (Draft v3)",
        "template_scope": "system",
        "status": "draft",
        "language_code": "en",
        "version_number": 1,
        "review_status": "draft",
        "content_html": "".join(blocks),
        "field_schema": TemplateFieldSchema(schema_version=2, fields=fields).model_dump(mode="json"),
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
