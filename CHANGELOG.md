# Speedy OSCam Build 0.1.3

- Fix dashboard startup, navigation and language selection by loading configuration backup assets from the static route.
- Support signed update baselines 0.1.1 and 0.1.2 in the native update controller.
- Pin both release metadata requests to the requested tag and bind readiness to the launched backend process.
- Journal staged publications before directory exchange and preserve legacy control-directory state on rollback.

# Speedy OSCam Build - Changelog

## Unreleased

- Independent standalone installation.
- Protected runtime and process management.
- Read-only Recovery Center.
- Independent repository configuration.
- Original Speedy branding.
- Central application version management.

## 0.1.2

- Integrate automatic Git source updates into build preparation.
- Use supervised Git operations for source fetch, fast-forward
  updates and workspace identity verification.
- Protect source update and workspace preparation with coordinated
  checkout locking.
- Improve runtime admission and recovery handling during build
  preparation.
- Extend regression coverage for automatic source updates.

## 0.1.1

- Fixed GitHub tag reference URL validation.
- Accept both exact GitHub ref and refs URLs.
- Preserve strict release identity and signature checks.
- Added 29 regression and security tests.

## 0.1.0

- Development baseline.
- Initial standalone Build Station.
