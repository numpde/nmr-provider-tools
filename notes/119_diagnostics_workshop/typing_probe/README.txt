Static diagnostic API feasibility experiment
==========================================

This is a design probe, NOT a production content library, reporter, policy engine
or maintained provider qualification lane. contract.pyi contains interface stubs;
no diagnostic constructor or renderer is implemented by this experiment.

This probe covers the earlier schema/message API. It does not qualify the later
Python 3.14 t-string and exception interfaces in ../../120_diagnostic_call_sites.html.

Evidence
--------

Pinned checker: Microsoft Pyright 1.1.414 (npm package, lifecycle scripts disabled).
Strict checking targets Python 3.11. The checkout toolchain package-lock.json pins
registry integrity. The dependency install's npm audit reported zero known
vulnerabilities at the time of this run; this is not a software security proof.
The checker ran offline, source mounted read-only, in the existing Node image:
sha256:e67514e5d0f6c46656005e1b693b2ec9d52e80b641307de684d4a015ba7a4eaf
The local Docker engine was rootless; container UID0 mapped to the checkout owner.
No global host tool was installed and provider image dependencies were unchanged.

verification.json proves all fifteen EXPECT lines in cases/rejected.py were rejected
and no other file produced a diagnostic. pyright-result.json contains each exact
diagnostic. Accepted cases include one typed fact family and reporter call plus
an exhaustive category match. The simple ZIP helper, non-generic InputReadError,
InspectionIssue and heterogeneous issue tuple also pass. SourceReference carries
upload/member identity without JobScope; provider admission is outside this probe.
Only MessageTemplate remains generic while binding typed facts; normalized content
and reporting do not propagate type parameters. Rejections include missing/wrong fact values,
nonliteral and f-string templates, wrong fact binding, raw string/dictionary/error
at the reporter, raw text in a record, missing category handling, raw named
string/number/exception fields, an arbitrary wrapped object and a source scalar
without its source identity.

cases/remaining_checks.py deliberately documents what typing does NOT reject:
bool as int, unknown placeholders, attribute traversal, conversion flags and
format specifications. template-result.json shows a small separate stdlib AST
probe finding the four invalid declarations while accepting the valid template.
This is not a general alias-resolving source checker. Equivalent template-shape
validation can live in the real template constructor and run during schema
import/qualification instead of maintaining a custom AST checker.

Category Annotated metadata is not proof of truthful classification. Per-node
scope checks, actual sink routing, foreign stream capture, queueing, runtime
schema admission and API/log delivery are NOT exercised here. Runtime exact
scalar checks are still needed if accepting bool as int would change meaning.

Reproduction
------------

Install the pinned npm package with npm ci --ignore-scripts using toolchain as
the prefix, in an isolated container with only this directory writable. Then
mount this directory read-only as /work, set the working directory to /work,
disable network and invoke the package CLI:

  node /work/toolchain/node_modules/pyright/index.js --project pyrightconfig.json --outputjson

Save stdout as pyright-result.json in this directory. Exit1 is expected because
the negative examples are intentionally invalid. Then run:

  node /work/verify_results.js

That verifier must exit0 and report fifteen rejections, rather than merely accepting
any nonzero checker exit. Run check_templates.py with Python -B in a container;
it verifies its exact AST_EXPECT lines and must exit0. No examples execute as
scientific/provider code. Installed node_modules and npm caches are ignored local
workshop tools; package metadata and verification artifacts remain reviewable.

Primary references
------------------

https://github.com/microsoft/pyright/releases/tag/1.1.414
https://github.com/microsoft/pyright/blob/main/docs/configuration.md
https://docs.python.org/3.11/library/typing.html#typing.LiteralString
