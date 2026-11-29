#!/bin/sh
set -eu
root=/sys/fs/cgroup
mkdir -p "$root/init" "$root/viz"
for pid in $(cat "$root/cgroup.procs"); do
	echo "$pid" >"$root/init/cgroup.procs" 2>/dev/null || true
done
echo "+cpu +memory +pids" >"$root/cgroup.subtree_control"
echo "+cpu +memory +pids" >"$root/viz/cgroup.subtree_control"
exec "$@"
