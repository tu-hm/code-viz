package ports

import "context"

type Events interface {
	Wait(ctx context.Context, traceID string, since int64) error
}
