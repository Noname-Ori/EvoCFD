# Base Remove Missing Sampled Include Macro V1

## Purpose
Remove one optional local sampling include when runtime evidence proves that its sampled registry objects are unavailable.

## Typical Symptoms
- `failed lookup of sampled.<name> (objectRegistry functionObjectObjects)`
- Repeated `Could not locate subRegion "sampled.<name>"`
- `surfaceFieldValue` or `fieldAverage` consumers fail after a sampled-surface producer was removed or never created

## Diagnostic Checklist
- Require a parsed `function_object_sampled_object_missing` signature.
- Confirm `system/controlDict` has a `functions` block.
- Confirm that block contains the exact local directive `#include "sampling"`.
- Treat the sampling chain as optional post-processing unless the task explicitly requests sampled outputs.

## Allowed Modification Scope
- Remove only the exact `sampling` include inside `functions`.
- Preserve `abort`, solver monitoring, and every unrelated function object or include.
- Leave included files on disk; disabling their entry point is sufficient and reversible.

## Forbidden Actions
- Do not clear the entire `functions` block.
- Do not delete sampling files, STL assets, or unrelated function objects.
- Do not invent placeholder sampled surfaces.
- Do not apply when sampled outputs are an explicit primary task requirement.

## MCP Tool Guidance
1. Call `remove_dictionary_include` for `system/controlDict`, block `functions`, include `sampling`.
2. Call `validate_case_static`.
3. Re-run the solver and require progress beyond the sampled-object lookup failure.

## Validation Requirements
- Exactly one include directive is removed.
- Static validation succeeds.
- The solver reaches `End` or exposes a later independent failure.

## Evidence And Limits
This macro repairs an orphaned optional post-processing chain. It does not repair requested sampling geometry. A missing passive-scalar field warning from a separate include is independent and must not broaden this repair automatically.
