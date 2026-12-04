OMARCHY_PATH ?= /usr/share/omarchy
VERSION := $(shell jq -r .version manifest.json)
# Prefer Qt 6: Arch's qt5-declarative also ships a /usr/bin/qmllint that cannot
# parse the shell's Qt 6 imports.
QML_LINT ?= $(shell command -v /usr/lib/qt6/bin/qmllint 2>/dev/null || command -v qmllint)

.PHONY: check validate lint tag release

check: validate lint
validate:
	omarchy plugin validate .
lint:
	"$(QML_LINT)" -I "$(OMARCHY_PATH)/shell" *.qml
tag:
	@test -z "$$(git status --porcelain)" || (echo "working tree is not clean"; exit 1)
	@grep -q "^## \[$(VERSION)\]" CHANGELOG.md || (echo "CHANGELOG.md has no entry for $(VERSION)"; exit 1)
	git tag -a "v$(VERSION)" -m "v$(VERSION)"
	@echo "Tagged v$(VERSION)"
release: check tag
