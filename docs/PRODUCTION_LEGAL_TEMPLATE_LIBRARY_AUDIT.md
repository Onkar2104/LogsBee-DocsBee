# Production legal-template library audit

**Source:** user-provided 298-template export, schema version 1 (25 December 2026).  
**Scope:** the 30 production records previously selected for the five case types below.  
**Status:** audit only. No existing template record, ID, key, version, content, or publication state is changed by this document.

## Inventory

| Case type | Kind | Template | Template ID | Existing key |
|---|---|---|---|---|
| Divorce petition | Primary | Divorce Petition Draft | bcf93949-8ce3-42d2-a72f-70430cdad63d | family-matrimonial-law:divorce-petition-draft:primary |
| Divorce petition | Supporting | Affidavit | 22a5be1a-4564-4b99-9548-5ec9ec803e78 | family-matrimonial-law:divorce-petition-draft:supporting:affidavit |
| Divorce petition | Supporting | Evidence List | e73544e0-8bf7-493e-b377-333683e68c23 | family-matrimonial-law:divorce-petition-draft:supporting:evidence-list |
| Divorce petition | Supporting | Legal Notice | 576948da-ae11-49f6-b71b-31587b58035c | family-matrimonial-law:divorce-petition-draft:supporting:legal-notice |
| Divorce petition | Supporting | Supporting Application | 53f5ece8-fd87-42d8-9895-c005d4f1d9bf | family-matrimonial-law:divorce-petition-draft:supporting:supporting-application |
| Divorce petition | Supporting | Written Statement | 20a9bc7d-2d4a-4f27-b3ce-f0941df6dcdd | family-matrimonial-law:divorce-petition-draft:supporting:written-statement |
| Cheque dishonour | Primary | Cheque Dishonour Notice | 4af45507-6700-46b0-be3a-4a8ce90a12b7 | banking-finance:cheque-dishonour-notice:primary |
| Cheque dishonour | Supporting | Affidavit | 9dd6f7be-55d4-4ab5-8be2-e79825e37299 | banking-finance:cheque-dishonour-notice:supporting:affidavit |
| Cheque dishonour | Supporting | Evidence List | d9ce08c6-b4b6-4a12-aa5a-e23ff47a69e1 | banking-finance:cheque-dishonour-notice:supporting:evidence-list |
| Cheque dishonour | Supporting | Legal Notice | 32d70382-bfeb-4869-aa0f-4b17f549dbb2 | banking-finance:cheque-dishonour-notice:supporting:legal-notice |
| Cheque dishonour | Supporting | Supporting Application | 9bd95052-8d6f-4515-8911-51a1aae1f3e4 | banking-finance:cheque-dishonour-notice:supporting:supporting-application |
| Cheque dishonour | Supporting | Written Statement | a2861946-d4b6-4be4-b737-60b1cb54cd7d | banking-finance:cheque-dishonour-notice:supporting:written-statement |
| Accident petition | Primary | Accident-Related Petition | ffe7b321-df7e-4b99-a6f2-f6d596aa2450 | motor-accident-claims:accident-related-petition:primary |
| Accident petition | Supporting | Affidavit | b7a4a3d6-25e8-4bf8-a041-e1a4733bdafa | motor-accident-claims:accident-related-petition:supporting:affidavit |
| Accident petition | Supporting | Evidence List | 4f9dd6eb-3f78-4c24-b8dd-e0406306210b | motor-accident-claims:accident-related-petition:supporting:evidence-list |
| Accident petition | Supporting | Legal Notice | b99cffcc-cd2c-48fc-8753-0d77e95a1daf | motor-accident-claims:accident-related-petition:supporting:legal-notice |
| Accident petition | Supporting | Supporting Application | 1c0f8135-629e-4369-8a2b-07e617c915e0 | motor-accident-claims:accident-related-petition:supporting:supporting-application |
| Accident petition | Supporting | Written Statement | dd58a060-fd4c-4942-b2e3-c256ac680686 | motor-accident-claims:accident-related-petition:supporting:written-statement |
| Cybercrime complaint | Primary | Cybercrime Complaint | 92bb2c7c-27f1-433a-8e66-4950bab22d8d | cybercrime:cybercrime-complaint:primary |
| Cybercrime complaint | Supporting | Affidavit | 2f4d41cf-1b67-4fa5-aa53-7ce9482dc52d | cybercrime:cybercrime-complaint:supporting:affidavit |
| Cybercrime complaint | Supporting | Evidence List | 82087bb1-0ee6-4479-a927-54b64f9ce452 | cybercrime:cybercrime-complaint:supporting:evidence-list |
| Cybercrime complaint | Supporting | Legal Notice | 3115ffc1-e0df-4192-9481-8e1ecb63a51a | cybercrime:cybercrime-complaint:supporting:legal-notice |
| Cybercrime complaint | Supporting | Supporting Application | 5c50194f-cb0b-4b65-9c9c-b5c30225b5e5 | cybercrime:cybercrime-complaint:supporting:supporting-application |
| Cybercrime complaint | Supporting | Written Statement | 8f163e23-c3e0-45ce-8542-5ff9a3e4fcf2 | cybercrime:cybercrime-complaint:supporting:written-statement |
| Cyber incident representation | Primary | Cyber Incident Representation | f3c96d0d-6db4-4431-b4be-3743d85809a1 | cybercrime:cyber-incident-representation:primary |
| Cyber incident representation | Supporting | Affidavit | 8a79fe3c-c668-48c5-81a7-0418e2b30529 | cybercrime:cyber-incident-representation:supporting:affidavit |
| Cyber incident representation | Supporting | Evidence List | 2a5b5062-fba7-4cf4-ae47-729774e09e9f | cybercrime:cyber-incident-representation:supporting:evidence-list |
| Cyber incident representation | Supporting | Legal Notice | b20ccb20-6dfe-4cb1-ad95-50e5069e4a14 | cybercrime:cyber-incident-representation:supporting:legal-notice |
| Cyber incident representation | Supporting | Supporting Application | 57faf031-afc5-4fbd-85ab-6de15b0c72e7 | cybercrime:cyber-incident-representation:supporting:supporting-application |
| Cyber incident representation | Supporting | Written Statement | 6e932892-86ac-4d8c-b177-ba6360dce1b3 | cybercrime:cyber-incident-representation:supporting:written-statement |

## Source audit findings

- The 30 selected records comprise five primary and 25 supporting templates, with six records per case type.
- Primary content is a short heading-and-placeholder skeleton (approximately 20–29 whitespace-separated tokens in the export), not a complete legal pleading or notice.
- The supporting templates repeat the same generic Affidavit, Evidence List, Legal Notice, Supporting Application, and Written Statement structures across unrelated case types. They are not case-specific legal drafts in their current form.
- Export metadata shows `review_status: draft` while also showing `reviewed: true` and an approval-style `review_notes`. These are not equivalent to a published, legally validated version. No legal approval is inferred from those fields.
- Preserve every existing `template_id` and `template_key`. Any content replacement must be a new version through the existing review and publication workflow, never an in-place production overwrite.

## Backend implementation findings

- The template API already validates placeholder-to-field-schema parity. Every placeholder must have one declared field and every declared field must be used.
- Automatic identification is implemented in `legal_template_analysis.py` with Gemini output compiled through exact source anchors. The compiler preserves source HTML and rejects ambiguous or unsafe insertions.
- The current `TemplateFieldSchema` supports scalar fields only: text, textarea, date, integer, decimal, select, boolean, and address. It does not model repeatable groups or per-field visibility conditions.
- Value validation has an internal `required_when` argument, but conditional rules are not persisted as part of the template schema contract.
- Case-detail persistence is keyed by one `field_key` per case; a repeatable-field design therefore needs explicit value-shape, validation, rendering, persistence, and UI decisions rather than simply adding a new field type.
- Existing content analysis does not replace legal review. The draft-generation workflow must keep statutory/legal drafting validation separate from technical field extraction.

## Work sequence

1. Map all 30 records to the existing IDs, keys, versions, content and field definitions.
2. Finalize a safe schema extension for conditional and repeatable fields, including backward compatibility for schema version 1.
3. Prepare case-specific legal content and field maps; validate each legal route against current Indian law and applicable forum rules.
4. Add automated tests for extraction, conditional requirements, repeaters, placeholder parity, rendering, persistence and legacy templates.
5. Create new draft versions on the feature branch. Do not submit for publication until an advocate has reviewed the content and field behavior.
