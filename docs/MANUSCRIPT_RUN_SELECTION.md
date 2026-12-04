# Manuscript run selection

The 4 December 2026 publication audit matched the records in these archives
against the current Flow manuscript, its adopted figure assets and the source
tables used for its results. The audit compared logical run identifiers and
case/round membership as well as numerical values and original-file hashes.

- Internal regression: 3 backbones, 4 configurations, 73 cases and rounds 1, 2
  and 3, giving 2,628 logical runs and 219 runs per backbone/configuration.
- Qwen3.5-35B-A3B No skill uses the formal 153/219-success rerun; the earlier
  155/219 cohort is not the reported cohort.
- ChatCFD uses the final September 25-27 three-round set of 219 selected
  attempts. Fifty excluded attempts are retained separately. Figures 2(b) and
  3(b) use this set, rather than the early 33-case comparison.
- The adopted physical workflows are 2DZP r13 at t=29144, the 3D bump r4 at
  t=49400, and BFSTMR through its adopted t=71000 decision. Original and
  checkpoint-replayed BFSTMR records are identified separately.
- The 21 current figure assets matched the adopted manuscript version; all
  14 tables retained the adopted data values. The ranked-token and solver-call
  curves were also checked numerically against the records in these archives.

Start with internal_runs.csv, chatcfd_selected_runs.csv and physical_runs.csv
in evidence-core. Use chatcfd_attempts.csv and the replacement mappings to
distinguish selected from excluded attempts. The full inspection instructions
are in evidence-core/REVIEWER_GUIDE.md.
