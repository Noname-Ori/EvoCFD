# CLI release validation

The 3 December 2026 validation used Windows, Python 3.12.7, Pydantic 2.8.2, and PyYAML 6.0.3. The installed wheel initialized its own workspace, registered 92 tools and the 39 + 25 skill baseline, performed static verification, executed two skill tools, and saved a workflow trace. In Ubuntu on WSL, OpenCFD OpenFOAM v2406 passed `checkMesh` on the 144-cell cavity and ran `icoFoam` to `t=0.1` with a normal `End`.

The runtime members of this first-release wheel are byte-identical to that verified CLI wheel. The first-release candidate changes the surrounding documentation and packaging only. The historical full research suite and live model availability are outside the scope of these smoke tests.

On 4 December the reader walkthrough exercised `execute-case` on a writable copy of the bundled complete case and `run-workflow --no-agent` on the bundled reference. Both runs reached `t=0.1` with OpenFOAM v2406 in WSL. The static check passed with the complete case. A copy with `system/fvSolution` renamed returned a fatal `missing_file` finding. The two registries listed 39 and 25 entries from a fresh workspace.
