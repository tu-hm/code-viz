package ports

import (
	"context"
	"encoding/json"
	"time"

	"github.com/tu-hm/code-viz/backend/internal/domain"
	"github.com/tu-hm/code-viz/backend/internal/gen/api"
	"github.com/tu-hm/code-viz/backend/internal/gen/trace"
)

type MetaStore interface {
	Create(ctx context.Context, v NewVisualization, now time.Time) (Visualization, error)
	Visualization(ctx context.Context, id string) (Visualization, error)
	Detach(ctx context.Context, id, subject string, now time.Time) error
	Share(ctx context.Context, sh NewShare, now time.Time) (ShareLink, error)
	Unshare(ctx context.Context, id, subject string) error
	DeleteExpired(ctx context.Context, now time.Time) ([]ExpiredTrace, error)
}

type NewVisualization struct {
	ID             string
	TraceID        string
	Subject        string
	SignedIn       bool
	IdempotencyKey string
	Language       string
	CacheKey       [32]byte
	Source         string
	Stdin          string
	Options        trace.Options
	TraceParent    string
}

type NewShare struct {
	ID      string
	From    string
	TraceID string
	Subject string
}

type ShareLink struct {
	ID        string
	ExpiresAt time.Time
}

type Visualization struct {
	ID            string
	TraceID       string
	Subject       string
	Shared        bool
	ShareID       string
	Detached      bool
	CreatedAt     time.Time
	ExpiresAt     time.Time
	Language      string
	Status        domain.TraceStatus
	Version       int64
	ProgressSteps int
	Build         json.RawMessage
	FailureStage  api.FailureStage
	FailureKind   api.FailureKind
	Header        json.RawMessage
	Chunks        []Chunk
	Tail          *Tail
	StoragePrefix string
}

type ExpiredTrace struct {
	ID   string
	Keys []string
}
