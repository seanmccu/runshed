#!/bin/bash
# The example container's command: runshed setup, then runshed serve in the foreground.
# setup does nothing when the template for the current pins is there, and builds it after an image update. When it
# fails (sbx signed out, say), serve starts anyway and says why Linux jobs can't run, rather than the container
# starting over and over.
# docker stop's SIGTERM goes to serve, which clears its heartbeat and deletes its VMs. Then sbx's daemon is stopped
# too: otherwise it's killed with the container, and its PID file and state, kept in the volume, can make the next
# start's daemon fail to answer in time (it reads a PID that the new container may have given to another process).
set -u
serve=
stopping=
# shellcheck disable=SC2317  # the trap below calls it
forward() {
    stopping=1
    if [ -n "$serve" ]; then
        kill -TERM "$serve" 2>/dev/null
    fi
}
trap forward TERM INT

if ! runshed setup; then
    echo "runshed-start: runshed setup failed (above), so Linux jobs go to GitHub's runners until it's fixed;" \
        "serving anyway" >&2
fi
status=0
if [ -z "$stopping" ]; then
    runshed serve &
    serve=$!
    # wait returns when a signal arrives: wait again until serve itself has exited, for its exit status
    while kill -0 "$serve" 2>/dev/null; do
        wait "$serve"
        status=$?
    done
fi
sbx daemon stop >/dev/null 2>&1 || true
exit "$status"
