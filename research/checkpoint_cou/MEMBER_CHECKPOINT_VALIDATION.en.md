English version of [MEMBER_CHECKPOINT_VALIDATION.md](MEMBER_CHECKPOINT_VALIDATION.md). The Chinese original is authoritative if they differ.

# Local verification record

2026-10-30, baseline `350fa9910d541f7d9f7cbb364be4f10c1eff4dbb`.
Only the design and this record were added; no runtime code was modified, and there are no test or performance results for a member prototype.

| Check | Result |
| --- | --- |
| Initial git status --short | Empty |
| Search for AGENTS.md in the repository and ancestors | None found |
| SDK | PATH 8.0.133; explicit path `/usr/local/share/dotnet/dotnet` is 10.0.403 |
| Existing recovery test project, single-node no-restore build | Succeeded, 0 warnings, 0 errors |
| CheckpointSharedObjectMutationTests / ObjectLogScanTests | Test cases not executed: the sandbox denied the bind of vstest's local communication port; this is not a test pass |
| git diff --check | Passed (the new documents were checked separately as text) |
| Three-group measurement: unmodified Garnet / shared results / member old values | Not run |

Build command (executed):

```sh
/usr/local/share/dotnet/dotnet build libs/storage/Tsavorite/cs/test/test.recovery/Tsavorite.test.recovery.csproj --no-restore --verbosity quiet -m:1 -p:UseSharedCompilation=false -nodeReuse:false
```

Test attempt (executed, exit 1):

```sh
/usr/local/share/dotnet/dotnet test libs/storage/Tsavorite/cs/test/test.recovery/Tsavorite.test.recovery.csproj --no-restore --filter 'FullyQualifiedName~CheckpointSharedObjectMutationTests|FullyQualifiedName~ObjectLogScanTests' --verbosity quiet -m:1 -p:UseSharedCompilation=false -nodeReuse:false
```

Failure location: `Microsoft.VisualStudio.TestPlatform.CommunicationUtilities.SocketServer.Start`,
`System.Net.Sockets.SocketException (13): Permission denied`.
This is the sandbox blocking the test framework's local inter-process communication; it is not a connection to a remote server, and not a test case failure.
"Do not connect to servers" should not be stretched to forbid vstest's local communication. This time it was not rerun with elevated permissions.
The ordinary multi-node attempt also hit an MSBuild NamedPipeServerStream permission error and was cancelled; the single-node build solved that build problem,
but did not solve the vstest communication restriction.

The existing workload script was not run: it connects to a local server, deletes the work directory, and overwrites fixed file names.
No historical CSV was updated, and no historical measurement was mislabeled as this experiment.

Later progress: a standalone console prototype of the auxiliary protocol was added; see
[`member_protocol/README.md`](member_protocol/README.md). The record above is the earlier Garnet check
and does not include the validation results of the standalone prototype. The standalone prototype has been run; it does not use vstest or local communication ports;
it does not constitute a real Garnet/CPR recovery test.
