package domain

import (
	"encoding/hex"
	"fmt"
	"io"
)

func NewVisualizationID(r io.Reader) (string, error) {
	return newID("viz_", r)
}

func NewTraceID(r io.Reader) (string, error) {
	return newID("trc_", r)
}

func newID(prefix string, r io.Reader) (string, error) {
	b := make([]byte, 16)
	if _, err := io.ReadFull(r, b); err != nil {
		return "", fmt.Errorf("read %s id: %w", prefix, err)
	}
	return prefix + hex.EncodeToString(b), nil
}
