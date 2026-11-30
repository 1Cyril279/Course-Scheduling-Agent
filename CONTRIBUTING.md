# Contributing

Install dependencies with `make install` and run `make check` before opening a pull request. For API changes, run `make contract` and include the generated OpenAPI and TypeScript changes. For workbench or import changes, run the relevant browser tests and include a short description of the results.

Use the fixtures under `examples/` or a small synthetic reproduction. Keep credentials, real school records, local databases and generated reports out of issues and pull requests.

When reporting a scheduling issue, include the active rule, the affected resources and the expected result. If a solver run is relevant, include its status and any independent validation findings.
