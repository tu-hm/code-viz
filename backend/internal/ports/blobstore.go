package ports

import (
	"context"
	"time"
)

type BlobStore interface {
	Put(ctx context.Context, key, contentType string, gz []byte) error
	Sign(ctx context.Context, key string, ttl time.Duration) (string, error)
	Copy(ctx context.Context, from, to string) error
	Delete(ctx context.Context, keys []string) error
}
