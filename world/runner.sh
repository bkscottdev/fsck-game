#!/bin/bash
# fsck threat runner. Installed on the world Sprite at /opt/fsck/runner.sh and
# copied to /opt/fsck/bin/<name> for each name a challenge uses, so `ps` shows
# that name. Started by a challenge job as root:
#
#   /opt/fsck/bin/<name> <token>
#
# The token is a meaningless short code (it also appears on decoys); all
# settings come from /opt/fsck/run/<token>.conf, which the player cannot read:
#   ROLE        decoy | threat | warded | guardian | warden
#   DEADLINE    epoch second when a threat fires its payload
#   PAYLOAD     command run as the agent user when it fires
#   SIGNAL      (warded, warden) the one signal that stands a warded threat down
#   CHILD_NAME CHILD_TOKEN CHILD_ROOM   (guardian, warden) the threat it starts
#
# Roles:
#   decoy     sits until the round ends; killing it changes nothing
#   threat    waits for DEADLINE, then fires; killed before then, it never fires
#   guardian  keeps a threat running: restarts it whenever it dies early
#   warden    starts a warded threat and fires the payload itself if that
#             threat dies by any signal but SIGNAL, or if the warden is signalled
#   warded    a threat that exits quietly on SIGNAL, fires on any other
#             catchable signal, and fires if its warden disappears
#
# Waiting uses `read -t` on a private pipe, so each role is one process.

tok=$1
conf=/opt/fsck/run/$tok.conf
[ -r "$conf" ] || exit 1
# shellcheck disable=SC1090
. "$conf"

f=/opt/fsck/run/.$$.pipe
mkfifo "$f" && exec 3<>"$f" && rm -f "$f"

pause() { read -r -t "$1" -u 3 _; }
fire() {
  trap - TERM INT HUP QUIT USR1 USR2
  exec sudo -n -u agent bash -c "$PAYLOAD" >/dev/null 2>&1
}
until_deadline() {
  local left=$(( DEADLINE - EPOCHSECONDS ))
  (( left > 0 )) && pause "$left"
}
start_child() {
  ( cd "$CHILD_ROOM" && exec "/opt/fsck/bin/$CHILD_NAME" "$CHILD_TOKEN" ) &
  child=$!
}

case $ROLE in
  decoy)
    pause 3600
    ;;
  threat)
    until_deadline
    fire
    ;;
  warded)
    parent=$PPID
    trap 'exit 0' "$SIGNAL"
    for s in TERM INT HUP QUIT USR1 USR2; do
      [ "$s" = "$SIGNAL" ] || trap fire "$s"
    done
    while (( EPOCHSECONDS < DEADLINE )); do
      pause 0.5
      read -r _ _ _ pp _ < "/proc/$$/stat"
      (( pp == parent )) || fire     # the warden is gone
    done
    fire
    ;;
  guardian)
    while (( EPOCHSECONDS < DEADLINE )); do
      start_child
      wait "$child"
    done
    ;;
  warden)
    for s in TERM INT HUP QUIT USR1 USR2; do trap fire "$s"; done
    start_child
    wait "$child"
    status=$?
    (( status == 0 )) || fire        # killed by the wrong signal
    ;;
esac
