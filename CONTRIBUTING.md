# Contributing

For this early open-source project:
1. Describe the exact runner/version, bug, expected behavior and minimal reproducible example. Remove secrets, private paths and proprietary assets.
2. For an importer, supply synthetic cases and confirm against a separately sanitized real report. Verify test keys, status mapping, durations, malformed/empty/duplicate behavior.
3. Add focused tests and run `python -m unittest discover -s tests -v`. Run the CLI demo in README. Do not hide regressions by weakening the gate.
4. Keep the project offline, dependency-light, and never execute report data. Network/telemetry/third-party assets require separate justified review.
5. Do not claim testing a game or real adopter if only synthetic data was used. No fabricated statistics.

Project license: MIT (LICENSE).
