package ports

import "github.com/tu-hm/code-viz/backend/internal/domain"

type Adapters interface {
	Manifest(id string) (domain.Manifest, bool)
	Manifests() []domain.Manifest
}
