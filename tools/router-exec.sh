#!/usr/bin/env bash
# Run a shell command (or a script file) on the ONE641 through
#   ssh -l admin one641ssh 'show expert system command "..."'
# WITHOUT ever sending a long CLI line.
#
# Why: /bin/exec_linux_cmd (OneOS-pCPE 6.16.3) copies the command into a fixed
# buffer with sprintf. A ~25 KB line aborts it (SIGABRT, "*** buffer overflow
# detected ***") and OneOS then REBOOTS THE ROUTER (seen 2026-12-03 11:46, core
# dump in /media/user/pub/BSA/dump). The real limit is unknown, so every line sent
# is kept under MAX_LINE bytes and anything longer is refused locally.
#
#   router-exec.sh -c 'uptime; free -m'     short command (refused if too long)
#   router-exec.sh -f script.sh             any size: uploaded in small chunks, then run
#
# Env: ROUTER (default one641ssh), ROUTER_USER (default admin),
#      MAX_LINE (default 900), MAX_FILE (default 65536 bytes)
set -euo pipefail

ROUTER=${ROUTER:-one641ssh}
ROUTER_USER=${ROUTER_USER:-admin}
MAX_LINE=${MAX_LINE:-900}
MAX_FILE=${MAX_FILE:-65536}
CHUNK=${CHUNK:-500}      # base64 characters per uploaded piece

die() { echo "router-exec: $*" >&2; exit 2; }

# Build the CLI line for one command and refuse it if it is too long.
cli_line() {
    local b64
    b64=$(printf '%s' "$1" | base64 -w0)
    local line="show expert system command \"echo $b64 | base64 -d | sh\""
    (( ${#line} <= MAX_LINE )) || die "command line would be ${#line} bytes (limit $MAX_LINE); use -f for long scripts"
    printf '%s' "$line"
}

run() {
    local line
    line=$(cli_line "$1") || exit 2
    ssh -o ConnectTimeout=20 -l "$ROUTER_USER" "$ROUTER" "$line"
}

usage() { sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }

case "${1:-}" in
-c)
    [[ $# -eq 2 ]] || usage
    run "$2"
    ;;
-f)
    [[ $# -eq 2 && -f $2 ]] || usage
    size=$(wc -c < "$2")
    (( size <= MAX_FILE )) || die "file is $size bytes (limit $MAX_FILE)"
    tmp=/tmp/rexec.$$
    data=$(base64 -w0 < "$2")
    # Validate every line first, so nothing is sent if any would be too long.
    run_check() { cli_line "$1" > /dev/null; }
    run_check "printf %s $(printf 'x%.0s' $(seq 1 $CHUNK)) >> $tmp.b64"
    run "rm -f $tmp.b64"
    for ((i = 0; i < ${#data}; i += CHUNK)); do
        run "printf %s ${data:i:CHUNK} >> $tmp.b64"
    done
    run "base64 -d $tmp.b64 > $tmp.sh && sh $tmp.sh; rc=\$?; rm -f $tmp.b64 $tmp.sh; exit \$rc"
    ;;
*)
    usage
    ;;
esac
