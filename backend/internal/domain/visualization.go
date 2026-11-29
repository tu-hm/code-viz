package domain

import "time"

type TraceStatus string

const (
	TraceQueued    TraceStatus = "queued"
	TraceBuilding  TraceStatus = "building"
	TraceTracing   TraceStatus = "tracing"
	TraceCompleted TraceStatus = "completed"
	TraceFailed    TraceStatus = "failed"
	TraceCanceled  TraceStatus = "canceled"
)

func (s TraceStatus) Final() bool {
	return s == TraceCompleted || s == TraceFailed || s == TraceCanceled
}

const (
	Retention          = 7 * 24 * time.Hour
	SharedRetention    = 90 * 24 * time.Hour
	IdempotencyWindow  = 24 * time.Hour
	MaxActive          = 2
	CapacityRetryAfter = 5 * time.Second
)

func Rerun(status TraceStatus, failureKind string, expiresAt, now time.Time) bool {
	expired := now.After(expiresAt)
	switch status {
	case TraceCanceled:
		return true
	case TraceFailed:
		return failureKind == "internal_error" || failureKind == "sandbox_error" || expired
	case TraceCompleted:
		return expired
	}
	return false
}

func DailyQuota(signedIn bool) int {
	if signedIn {
		return 1000
	}
	return 100
}

func QuotaDay(now time.Time) time.Time {
	y, m, d := now.UTC().Date()
	return time.Date(y, m, d, 0, 0, 0, 0, time.UTC)
}

func QuotaRetryAfter(now time.Time) time.Duration {
	return QuotaDay(now).AddDate(0, 0, 1).Sub(now)
}
