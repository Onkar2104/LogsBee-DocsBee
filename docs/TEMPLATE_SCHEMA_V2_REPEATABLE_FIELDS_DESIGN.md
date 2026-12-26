# Template schema v2 and repeatable-field implementation design

**Status:** staged implementation. Phase 1 adds versioned conditional requirements and multi-select values. Repeatable groups remain a design-only follow-up and are not accepted by the runtime schema yet.

## Why this is required

The current backend supports schema version 1 and scalar fields only. It has a useful one-row-per-`field_key` case-detail store whose `value_json` can already hold JSON, but request validation, field validation, rendering, missing-field detection, and the React input component currently assume scalar values.

The existing schema has a transient `required_when` parameter in `validate_values` and `render_template`; it is not stored with a template version or exposed as a schema contract. A field cannot currently declare when it is visible or conditionally required.

The divorce drafting prototype proposes party-specific keys such as `petitioner.full_name` and field types such as `repeater`, `multiselect`, and `currency_or_text`. Those keys/types are not valid in the current backend. For backward compatibility and data ownership:
- Continue using `client.*` only for values sourced from the selected client profile.
- Continue using `case.*` only for values sourced from the selected case record.
- Use `details.*` for all case-specific facts, including party-role-specific values such as `details.petitioner_full_name` and `details.respondent_full_name`.
- Do not map the respondent to `client.full_name`; only the selected client/petitioner may use that profile field when the role is explicitly confirmed.

## Schema version 2: staged rollout

**Phase 1 runtime scope:** scalar fields, conditional required rules, and bounded multi-select values. The backend currently rejects repeater definitions. This avoids accepting array-of-object values before safe block rendering, nested item validation, and both case-creation UIs are ready.

**Phase 2 proposal:** repeatable groups and their safe block grammar, as specified below. The example and renderer contract in that phase are not implemented yet.

### Phase 1 runtime contract

Keep schema version 1 valid and unchanged. Version 2 is opt-in for new template versions only. Reject unknown properties and operators. Keep keys globally unique, including nested item keys within their repeater.

Example (illustrative contract, not an implemented API payload):

```json
{
  "schema_version": 2,
  "fields": [
    {
      "key": "details.children_exist",
      "label": "Are there children of the marriage?",
      "field_type": "boolean",
      "required": true
    },
    {
      "key": "details.children",
      "label": "Children",
      "field_type": "repeater",
      "required": false,
      "visible_when": [
        {"field": "details.children_exist", "operator": "equals", "value": true}
      ],
      "min_items": 1,
      "max_items": 20,
      "item_fields": [
        {"key": "name", "label": "Full name", "field_type": "text", "required": true},
        {"key": "date_of_birth", "label": "Date of birth", "field_type": "date", "required": true},
        {"key": "present_residence", "label": "Present residence", "field_type": "address", "required": false}
      ]
    }
  ]
}
```

Phase 1 contract rules:
1. Add a small fixed operator set: `equals`, `not_equals`, `is_empty`, and `is_not_empty`. Do not support arbitrary expressions, scripts, or client-provided rule code.
2. Conditions reference only declared top-level scalar fields. Disallow self-reference, cycles, unknown fields, sensitive condition sources, and unsupported value types.
3. A hidden field is not required and is not rendered. A conditionally required field is validated only while visible.
4. Repeaters have explicit minimum and maximum row counts, a hard global row/field limit, unique nested keys, and per-row validation. No unbounded arrays or arbitrary objects.
5. Nested item values are stored as a JSON array under the parent `details.*` key using the existing `CaseTemplateDetail.value_json` column. Keep the existing one-row-per-parent-key uniqueness.
6. Multi-select values are bounded arrays of allowed option values. Decimal/currency inputs use the existing decimal validation and must not use binary floating-point accounting.
7. Preserve schema v1 serialization exactly for old templates. A schema v2 version must not silently downgrade to v1 or be passed through a v1-only consumer.

### Phase 2 repeatable-field rendering proposal

A repeater needs explicit, bounded iteration in the template language. Do not serialize a Python/JSON list into a string and inject it as HTML.

Proposed safe block grammar:
- `{{#each details.children}}` begins a repeatable section.
- `{{item.name}}` references a declared nested item field inside that section.
- `{{/each}}` ends that section.
- Nested repeaters are not supported in the first release.
- The parser must build and validate a small AST; reject unmatched, nested, malformed, or undeclared blocks before saving.
- Render every item value as escaped text, preserve source markup, and omit the whole block when there are no rows and the repeater is optional.
- No dynamic tag names, attribute interpolation, arbitrary expressions, loops over user-supplied object keys, or AI-generated HTML.

The existing flat placeholder parity check must be extended to validate both scalar tokens and repeater block references. The existing source-preserving insertion compiler must not place fields inside a block it does not understand.

## Remaining backend and frontend work

- Repeater schema models: not yet implemented. Retain v1 and the current v2 condition/multi-select contract; add strict repeater item definitions only with phase 2.
- Preview request values: phase 1 accepts bounded scalar values and bounded arrays of strings for multi-select. Repeater arrays require a separate bounded recursive JSON value model in phase 2.
- Value validation: phase 1 evaluates required rules deterministically and validates multi-select values. Phase 2 must validate each repeater row and return stable path-specific errors such as `details.children[0].date_of_birth`.
- Missing-field analysis: count hidden fields as not applicable; treat empty optional repeaters correctly; report required row/item gaps accurately.
- Rendering: phase 1 renders multi-select labels as escaped text. Phase 2 must implement the safe AST/block grammar and escaped item values. Preserve all existing v1 rendering output.
- Persistence and mappings: use existing JSONB `value_json` for a parent repeater value; ensure profile/case auto-mapping remains scalar and cannot overwrite details.
- Case creation and supporting-document preparation: apply identical validation, conditional logic, and value semantics.
- Translation: preserve keys, conditions and nested item definitions; translate labels/help text only.
- Frontend: phase 1 updates the shared primary-case missing-details panel and supporting-document creator for conditional required markers and multi-select inputs. Phase 2 must add repeaters and path-level errors. Keep v1 scalar rendering unchanged.
- AI field detection: the model may suggest fields and repeaters, but the compiler must validate them against the source structure. Never accept an unverified repeater or condition from a model response as executable logic.

## Required test matrix

- v1 compatibility: all current 298 template schemas validate; old preview and render snapshots remain unchanged.
- v2 contract: valid schema, unknown property, duplicate key, invalid operator, unknown condition reference, condition cycle, sensitive condition source, invalid option, malformed repeater, row min/max, excessive nesting and size.
- Validation: hidden required field, visible required field, condition toggling, empty optional repeater, required repeater, invalid/missing nested item, malformed multi-select and decimal precision.
- Rendering: empty and multiple rows, repeated same fact, Unicode, HTML injection attempts, preserved table/list markup, unmatched block, nested block rejection and placeholder parity.
- Persistence: create/read/update/delete repeater JSON; tenant/client/case scoping; no duplicate parent rows; legacy scalar values unchanged.
- End-to-end: primary case wizard, supporting-document creator, preview, draft save, finalization, and subsequent edits.
- AI: static legal text is not turned into a field; role labels remain distinct; no generated facts; invalid plans do not persist.

## Rollout

1. Merge backend schema v2 and renderer only after unit and regression tests pass; do not migrate existing rows.
2. Update frontend in a coordinated feature branch and test against the backend branch.
3. Add v2 schema only to newly authored draft versions; do not alter existing published content.
4. Run the 30-template fixture suite and advocate review.
5. Submit reviewed versions through the existing submit/review/publish workflow. No direct DB edits or bypass of publication checks.

## Explicit non-goals for first release

- Arbitrary nested repeaters.
- User-authored expressions or scripts.
- Automatically determining legal truth, statutory applicability, jurisdiction, or whether a pleading is fit to file.
- Replacing client profile data with party-specific values.
- Auto-publication based on AI confidence or export metadata.
