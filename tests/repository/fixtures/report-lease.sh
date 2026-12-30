#!/bin/sh
# The owner still runs while its reporter starts. Observe the actual lock,
# independently of any diagnostics the owner chooses to print.
case "$4" in
    */operation_report.py)
        flock --exclusive --nonblock "$HUB_CHECKOUT_ROOT" true
        printf '%s\n' "$?" >> "$XDG_DATA_HOME/report-observer/lock-status"
        ;;
esac
exec "$FIXTURE_PYTHON" "$@"
