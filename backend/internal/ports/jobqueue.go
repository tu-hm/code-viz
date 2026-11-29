package ports

import (
	"context"
	"database/sql"
	"encoding/json"
	"time"

	"github.com/tu-hm/code-viz/backend/internal/gen/api"
	"github.com/tu-hm/code-viz/backend/internal/gen/trace"
)

type JobQueue interface {
	Enqueue(ctx context.Context, tx *sql.Tx, traceID, traceParent string, signedIn bool, now time.Time) error
	Cancel(ctx context.Context, tx *sql.Tx, traceID string, now time.Time) error

	Claim(ctx context.Context, worker string, now time.Time) (Job, error)
	CheckLease(ctx context.Context, l Lease) error
	Building(ctx context.Context, l Lease, now time.Time) error
	Tracing(ctx context.Context, l Lease, now time.Time) error
	Progress(ctx context.Context, l Lease, steps int, now time.Time) error
	Complete(ctx context.Context, l Lease, t CompletedTrace, now time.Time) error
	Fail(ctx context.Context, l Lease, kind api.FailureKind, build json.RawMessage, now time.Time) error
	Requeue(ctx context.Context, l Lease, now time.Time) error

	Rescue(ctx context.Context, now time.Time) (int, error)
	Cleanup(ctx context.Context, now time.Time) (int, error)
}

type Lease struct {
	JobID   uint64
	TraceID string
	Worker  string
}

type Job struct {
	Lease       Lease
	Attempt     int
	Language    string
	Source      string
	Stdin       string
	Options     trace.Options
	TraceParent string
}

type CompletedTrace struct {
	Header        json.RawMessage
	Chunks        []Chunk
	Tail          *Tail
	ExitKind      trace.ExitKind
	StoragePrefix string
	Build         json.RawMessage
}

type Tail struct {
	SizeBytes int    `json:"sizeBytes"`
	SHA256    string `json:"sha256"`
}

type Chunk struct {
	Index     int    `json:"index"`
	FromStep  int    `json:"fromStep"`
	ToStep    int    `json:"toStep"`
	SizeBytes int    `json:"sizeBytes"`
	SHA256    string `json:"sha256"`
}
