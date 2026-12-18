#!/bin/bash
# The example container's command: runshed setup, then runshed serve in the foreground.
# setup does nothing when the template for the current pins is there, and builds it after an image update. When it
# fails (sbx signed out, say), serve starts anyway and says why Linux jobs can't run, rather than the container
# starting over and over.
set -u
if ! runshed setup; then
    echo "runshed-start: runshed setup failed (above), so Linux jobs go to GitHub's runners until it's fixed;" \
        "serving anyway" >&2
fi
exec runshed serve
