package domain

import "fmt"

const (
	NewPrefix    = "t7"
	SharedPrefix = "t90"
)

func ChunkKey(prefix, traceID string, i int) string {
	return fmt.Sprintf("%s/%s/chunk-%04d.json.gz", prefix, traceID, i)
}

func TailKey(prefix, traceID string) string {
	return fmt.Sprintf("%s/%s/tail.txt.gz", prefix, traceID)
}

func TraceKeys(prefix, traceID string, chunks int, tail bool) []string {
	keys := make([]string, chunks, chunks+1)
	for i := range keys {
		keys[i] = ChunkKey(prefix, traceID, i)
	}
	if tail {
		keys = append(keys, TailKey(prefix, traceID))
	}
	return keys
}
