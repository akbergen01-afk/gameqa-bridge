# Changelog

## 0.1.1
Independent pre-release review of v0.1 found four false-pass paths: ignored NUnit suite/run failures; mismatched JUnit aggregates; contradictory NUnit Passed with failure marker; and unknown JUnit result wrapper. v0.1.1 conservatively rejects these with input exit 2, validates explicit result placement and aggregate counters, bounds XML nesting to 128 levels and treats a known failed/error case becoming skipped as regression. Added exact unit/CLI repros and valid nested skipped-suite cases. No grant application or external adoption is implied.

## 0.1.0
Initial privately tested MVP. Superseded; hold from release.
