# Third-party notices

The bundled Noto Sans SC font is distributed under the SIL Open Font License 1.1. Its copyright notice, license and upstream provenance are included with the font. [License](backend/assets/fonts/OFL.txt) · [Provenance](backend/assets/fonts/README.md)

Python and JavaScript dependencies are installed separately from their package registries. Their declarations and locks are in [pyproject.toml](pyproject.toml), [requirements.lock](requirements.lock), [deploy/ocr-runtime.lock](deploy/ocr-runtime.lock), and [apps/web/package-lock.json](apps/web/package-lock.json). Each dependency retains its upstream license. Container builds also consume separately licensed base images and services. The MinIO image build copies the upstream license into the resulting image.
