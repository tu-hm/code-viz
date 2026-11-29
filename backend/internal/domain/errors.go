package domain

import (
	"errors"
	"fmt"
	"time"
)

var ErrInfra = errors.New("infrastructure error")

var ErrNoJob = errors.New("no job to claim")

var ErrLeaseLost = errors.New("lease lost")

var ErrInvalidRequest = errors.New("invalid request")

var ErrPayloadTooLarge = errors.New("payload too large")

var ErrUnsupportedLanguage = errors.New("unsupported language")

var ErrQuotaExceeded = errors.New("daily quota exceeded")

var ErrCapacity = errors.New("over capacity")

var ErrNotFound = errors.New("not found")

var ErrExpired = errors.New("expired")

var ErrTokenExpired = errors.New("token expired")

var ErrTokenInvalid = errors.New("token invalid")

type RetryError struct {
	Err   error
	After time.Duration
}

func (e *RetryError) Error() string {
	return fmt.Sprintf("%v, retry after %v", e.Err, e.After)
}

func (e *RetryError) Unwrap() error {
	return e.Err
}
