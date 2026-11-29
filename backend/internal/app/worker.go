package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"strconv"
	"strings"
	"time"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	oteltrace "go.opentelemetry.io/otel/trace"

	"github.com/tu-hm/code-viz/backend/internal/domain"
	"github.com/tu-hm/code-viz/backend/internal/gen/api"
	"github.com/tu-hm/code-viz/backend/internal/gen/trace"
	"github.com/tu-hm/code-viz/backend/internal/ports"
	"github.com/tu-hm/code-viz/backend/internal/tracecore"
)

const (
	idlePoll       = 200 * time.Millisecond
	idleBackoff    = time.Second
	backoffAfter   = 10
	leaseCheck     = time.Second
	drainTimeout   = 25 * time.Second
	jobDeadline    = 30 * time.Second
	wallTime       = 15 * time.Second
	leaseTime      = 45 * time.Second
	cleanupTimeout = 10 * time.Second
	memory         = 256 << 20
)

type Worker struct {
	Name     string
	Queue    ports.JobQueue
	Adapters ports.Adapters
	Sandbox  ports.Sandbox
	Blobs    ports.BlobStore
	Validate func(line []byte) error
	Now      func() time.Time
	After    func(time.Duration) <-chan time.Time
	Metrics  *WorkerMetrics
}

type chore struct {
	name  string
	every time.Duration
	do    func(ctx context.Context, now time.Time) error
	last  time.Time
}

func (w *Worker) Run(ctx context.Context) {
	jobs, cancelJobs := context.WithCancel(context.WithoutCancel(ctx))
	defer cancelJobs()
	stopDrain := context.AfterFunc(ctx, func() {
		select {
		case <-w.After(drainTimeout):
			cancelJobs()
		case <-jobs.Done():
		}
	})
	defer stopDrain()

	chores := []chore{
		{name: "rescue expired leases", every: 10 * time.Second, do: func(ctx context.Context, now time.Time) error {
			_, err := w.Queue.Rescue(ctx, now)
			return err
		}},
		{name: "sweep sandboxes", every: time.Minute, do: w.Sandbox.Sweep},
		{name: "clean up finished jobs", every: time.Hour, do: func(ctx context.Context, now time.Time) error {
			_, err := w.Queue.Cleanup(ctx, now)
			return err
		}},
	}
	empty := 0
	for ctx.Err() == nil {
		now := w.Now()
		for i := range chores {
			c := &chores[i]
			if now.Sub(c.last) < c.every {
				continue
			}
			c.last = now
			if err := c.do(ctx, now); err != nil && ctx.Err() == nil {
				slog.ErrorContext(ctx, "chore failed", "chore", c.name, "err", err)
			}
		}

		start := w.Now()
		job, err := w.Queue.Claim(jobs, w.Name, now)
		w.Metrics.claim.Observe(w.Now().Sub(start).Seconds())
		if err == nil {
			empty = 0
			w.run(jobs, job, now)
			continue
		}
		if !errors.Is(err, domain.ErrNoJob) && jobs.Err() == nil {
			slog.ErrorContext(ctx, "claim job", "err", err)
		}
		empty++
		select {
		case <-ctx.Done():
		case <-w.After(idleDelay(empty)):
		}
	}
}

func idleDelay(empty int) time.Duration {
	d := idlePoll
	if empty >= backoffAfter {
		d = idleBackoff
	}
	return d*4/5 + rand.N(d*2/5) //nolint:gosec // poll jitter, not a secret
}

func (w *Worker) run(ctx context.Context, job ports.Job, claimed time.Time) {
	l := job.Lease
	ctx = propagation.TraceContext{}.Extract(ctx, propagation.MapCarrier{"traceparent": job.TraceParent})
	ctx, span := tracer.Start(ctx, "job", oteltrace.WithSpanKind(oteltrace.SpanKindConsumer), oteltrace.WithAttributes(
		attribute.String("trace_id", l.TraceID),
		attribute.String("language", job.Language),
		attribute.Int("attempt", job.Attempt),
	))
	defer span.End()

	err := w.attempt(ctx, job, claimed)
	if err != nil {
		span.SetStatus(codes.Error, err.Error())
	}
	switch {
	case err == nil:
	case errors.Is(err, domain.ErrLeaseLost):
		slog.WarnContext(ctx, "job stopped, lease lost", "trace_id", l.TraceID, "err", err)
		w.Metrics.jobs.WithLabelValues(job.Language, "lease_lost", "").Inc()
	case errors.Is(err, tracecore.ErrMalformed):
		slog.ErrorContext(ctx, "tracer output is malformed", "trace_id", l.TraceID, "language", job.Language, "err", err)
		w.fail(ctx, job)
	case errors.Is(err, domain.ErrInfra) || ctx.Err() != nil:
		slog.WarnContext(ctx, "job requeued", "trace_id", l.TraceID, "attempt", job.Attempt, "err", err)
		w.requeue(ctx, job)
	default:
		slog.ErrorContext(ctx, "job failed", "trace_id", l.TraceID, "err", err)
		w.fail(ctx, job)
	}
}

func (w *Worker) attempt(ctx context.Context, job ports.Job, claimed time.Time) error {
	m, ok := w.Adapters.Manifest(job.Language)
	if !ok || !m.Enabled {
		return fmt.Errorf("language %q is not enabled on this worker: %w", job.Language, domain.ErrInfra)
	}
	rec := tracecore.NewRecorder(tracecore.Config{
		ID:       job.Lease.TraceID,
		Source:   trace.Source{File: m.SourceFile, LineCount: lineCount(job.Source)},
		Options:  job.Options,
		Limits:   tracecore.DefaultLimits,
		Validate: w.Validate,
	})

	ctx, cancel := context.WithCancelCause(ctx)
	watched := make(chan struct{})
	go func() {
		defer close(watched)
		w.watch(ctx, cancel, job.Lease, rec)
	}()
	err := w.trace(ctx, job, m, rec, claimed)
	if cause := context.Cause(ctx); err != nil && errors.Is(cause, domain.ErrLeaseLost) {
		err = fmt.Errorf("%w: %w", cause, err)
	}
	cancel(nil)
	<-watched
	return err
}

func (w *Worker) watch(ctx context.Context, cancel context.CancelCauseFunc, l ports.Lease, rec *tracecore.Recorder) {
	written := 0
	for {
		select {
		case <-ctx.Done():
			return
		case <-w.After(leaseCheck):
		}
		var err error
		if n := rec.StepCount(); n != written {
			err = w.Queue.Progress(ctx, l, n, w.Now())
			if err == nil {
				written = n
			}
		} else {
			err = w.Queue.CheckLease(ctx, l)
		}
		if errors.Is(err, domain.ErrLeaseLost) {
			cancel(err)
			return
		}
		if err != nil && ctx.Err() == nil {
			slog.WarnContext(ctx, "check lease", "trace_id", l.TraceID, "err", err)
		}
	}
}

func (w *Worker) trace(ctx context.Context, job ports.Job, m domain.Manifest, rec *tracecore.Recorder, claimed time.Time) error {
	l := job.Lease
	ctx, cancelLease := context.WithDeadline(ctx, claimed.Add(leaseTime))
	defer cancelLease()
	boxCtx, cancelBox := context.WithDeadline(ctx, claimed.Add(jobDeadline))
	defer cancelBox()

	startCtx, end := w.stage(boxCtx, job, "sandbox")
	box, err := w.Sandbox.Start(startCtx, ports.SandboxSpec{
		JobID:  l.TraceID,
		Image:  m.Image,
		Files:  map[string][]byte{m.SourceFile: []byte(job.Source), "stdin": []byte(job.Stdin)},
		Memory: memory,
	})
	end()
	if err != nil {
		return fmt.Errorf("start sandbox: %w", err)
	}
	defer func() {
		ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), cleanupTimeout)
		defer cancel()
		if err := box.Close(ctx); err != nil {
			slog.ErrorContext(ctx, "close sandbox", "trace_id", l.TraceID, "err", err)
		}
	}()
	runCtx, cancelRun := context.WithTimeout(boxCtx, wallTime)
	defer cancelRun()

	var build json.RawMessage
	if m.Build != nil {
		if err := w.Queue.Building(ctx, l, w.Now()); err != nil {
			return fmt.Errorf("mark building: %w: %w", domain.ErrInfra, err)
		}
		buildCtx, end := w.stage(runCtx, job, "build")
		b, kind, err := Build(buildCtx, box, m, job.Options)
		end()
		if err != nil {
			return err
		}
		if build, err = json.Marshal(b); err != nil {
			return fmt.Errorf("encode build: %w", err)
		}
		if !b.Ok {
			if err := w.Queue.Fail(ctx, l, kind, build, w.Now()); err != nil {
				return fmt.Errorf("fail build: %w: %w", domain.ErrInfra, err)
			}
			w.Metrics.jobs.WithLabelValues(job.Language, "failed", string(kind)).Inc()
			slog.InfoContext(ctx, "job failed its build", "trace_id", l.TraceID, "failure_kind", kind)
			return nil
		}
	}

	if err := w.Queue.Tracing(ctx, l, w.Now()); err != nil {
		return fmt.Errorf("mark tracing: %w: %w", domain.ErrInfra, err)
	}
	env, err := TraceEnv(m, job.Options)
	if err != nil {
		return err
	}
	traceCtx, end := w.stage(runCtx, job, "trace")
	exit, err := box.Run(traceCtx, ports.Command{
		Args:   m.TraceCmd,
		Env:    env,
		Stdout: rec.Stdout(),
		Stderr: rec.Stderr(),
		Wire:   rec.Wire(),
	})
	res, err := rec.Finish(tracecore.Outcome{
		Code:        exit.Code,
		Signal:      exit.Signal,
		TimedOut:    exit.Limit == ports.LimitTime,
		OutOfMemory: exit.Limit == ports.LimitMemory,
	}, err)
	end()
	if err != nil {
		return fmt.Errorf("run trace: %w", err)
	}

	storeCtx, end := w.stage(ctx, job, "store")
	defer end()
	chunks, err := res.Chunks()
	if err != nil {
		return fmt.Errorf("chunk trace: %w", err)
	}
	stored := make([]ports.Chunk, len(chunks))
	for i, c := range chunks {
		if err := w.Blobs.Put(storeCtx, domain.ChunkKey(domain.NewPrefix, l.TraceID, c.Index), "application/json", c.Gzip); err != nil {
			return fmt.Errorf("upload chunk %d: %w", c.Index, err)
		}
		stored[i] = ports.Chunk{Index: c.Index, FromStep: c.FromStep, ToStep: c.ToStep, SizeBytes: len(c.Gzip), SHA256: c.SHA256}
	}
	var tail *ports.Tail
	if res.Tail != nil {
		gz, sum, err := res.TailGzip()
		if err != nil {
			return fmt.Errorf("gzip tail: %w", err)
		}
		if err := w.Blobs.Put(storeCtx, domain.TailKey(domain.NewPrefix, l.TraceID), "text/plain; charset=utf-8", gz); err != nil {
			return fmt.Errorf("upload tail: %w", err)
		}
		tail = &ports.Tail{SizeBytes: len(gz), SHA256: sum}
	}
	header, err := json.Marshal(res.Header)
	if err != nil {
		return fmt.Errorf("encode header: %w", err)
	}
	exitKind := res.Header.Summary.Exit.Kind
	err = w.Queue.Complete(storeCtx, l, ports.CompletedTrace{
		Header:        header,
		Chunks:        stored,
		Tail:          tail,
		ExitKind:      exitKind,
		StoragePrefix: domain.NewPrefix,
		Build:         build,
	}, w.Now())
	if err != nil {
		return fmt.Errorf("complete: %w: %w", domain.ErrInfra, err)
	}
	w.Metrics.jobs.WithLabelValues(job.Language, "completed", string(exitKind)).Inc()
	slog.InfoContext(ctx, "job completed", "trace_id", l.TraceID, "exit_kind", exitKind, "steps", len(res.Steps))
	return nil
}

func (w *Worker) stage(ctx context.Context, job ports.Job, name string) (context.Context, func()) {
	ctx, span := tracer.Start(ctx, name)
	start := w.Now()
	return ctx, func() {
		w.Metrics.stage.WithLabelValues(job.Language, name).Observe(w.Now().Sub(start).Seconds())
		span.End()
	}
}

func (w *Worker) requeue(ctx context.Context, job ports.Job) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), cleanupTimeout)
	defer cancel()
	if err := w.Queue.Requeue(ctx, job.Lease, w.Now()); err != nil {
		slog.ErrorContext(ctx, "requeue job", "trace_id", job.Lease.TraceID, "err", err)
		return
	}
	w.Metrics.jobs.WithLabelValues(job.Language, "infra_error", "").Inc()
}

func (w *Worker) fail(ctx context.Context, job ports.Job) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), cleanupTimeout)
	defer cancel()
	if err := w.Queue.Fail(ctx, job.Lease, api.FailureKindInternalError, nil, w.Now()); err != nil {
		slog.ErrorContext(ctx, "fail job", "trace_id", job.Lease.TraceID, "err", err)
		return
	}
	w.Metrics.jobs.WithLabelValues(job.Language, "failed", string(api.FailureKindInternalError)).Inc()
}

func TraceEnv(m domain.Manifest, opts trace.Options) ([]string, error) {
	env := []string{"VIZ_MAX_STEPS=" + strconv.Itoa(opts.MaxSteps)}
	if len(opts.StartAtLines) > 0 {
		lines := make([]string, len(opts.StartAtLines))
		for i, line := range opts.StartAtLines {
			lines[i] = strconv.Itoa(line)
		}
		env = append(env, "VIZ_START_AT_LINES="+strings.Join(lines, ","))
	}
	if len(opts.CaptureRanges) > 0 {
		ranges, err := json.Marshal(opts.CaptureRanges)
		if err != nil {
			return nil, fmt.Errorf("encode captureRanges: %w", err)
		}
		env = append(env, "VIZ_CAPTURE_RANGES="+string(ranges))
	}
	return append(env, m.TraceEnv...), nil
}

func lineCount(src string) int {
	n := strings.Count(src, "\n")
	if src != "" && !strings.HasSuffix(src, "\n") {
		n++
	}
	return n
}
