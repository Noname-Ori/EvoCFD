## Purpose
When OpenFOAM files use local include, includeEtc ./..., or macro references, treat referenced local files and same-file macro definitions as part of the effective file content before editing.

## Typical Symptoms
- a visible caller file looks incomplete but includes local files
- patching caller creates duplicate entries
- values are stored in 0/include or system/include
- dictionary uses internalField or turbulence macros

## Diagnostic Checklist
1. Read the caller file.
2. Inspect include and macro graphs when available.
3. Open the included owner file before editing.
4. Patch the owner file when it owns the failing entry.
5. Validate after editing.

## Relevant Files
- 0/*
- 0/include/*
- system/*
- system/include/*
- constant/*

## Allowed Modification Scope
May patch case-local included files or macro owners when evidence shows they own the target entry. Do not edit external OpenFOAM installation files.

## Forbidden Actions
- Do not duplicate an entry in the caller if an included file already owns it.
- Do not modify includeEtc files outside the case root.
- Do not remove include structure just to simplify the file.

## MCP Tool Guidance
- Use read_openfoam_file to see expanded context when available.
- Use inspect_openfoam_dict to get macro_graph and include evidence.
- Patch the included file or exact dictionary block that owns the entry.

## Repair/Setup Plan Requirements
- Preserve include structure unless it is itself invalid.
- Mention the owner file in the repair diagnosis.

## Validation Requirements
- validate_case_static should pass and no duplicate dictionary entries should be introduced.

## Evidence And Limits
This skill addresses programmatic file coupling only. It does not solve physical coupling between fields, turbulence models, thermodynamics, or regions.
