package ports

import (
	"context"
	"io"
	"time"
)

type Sandbox interface {
	Start(ctx context.Context, spec SandboxSpec) (Box, error)
	Sweep(ctx context.Context, now time.Time) error
}

type SandboxSpec struct {
	JobID  string
	Image  string
	Files  map[string][]byte
	Memory int64
}

type Box interface {
	Run(ctx context.Context, cmd Command) (Exit, error)
	Close(ctx context.Context) error
}

type Command struct {
	Args   []string
	Env    []string
	Stdout io.Writer
	Stderr io.Writer
	Wire   io.Writer
}

type Limit string

const (
	LimitTime   Limit = "time"
	LimitMemory Limit = "memory"
)

type Exit struct {
	Code   int
	Signal int
	Limit  Limit
}
