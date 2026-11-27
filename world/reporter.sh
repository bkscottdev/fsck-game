#!/usr/bin/env bash
# fsck world reporter. Installed on the world Sprite at /opt/fsck/reporter.sh.
#
#   bash /opt/fsck/reporter.sh <room-path> <vault-dir> <vault-file>...
#
# Prints one line of JSON describing the room, the processes, the machine's
# meters and the vault. Never fails because part of the world is broken: a
# section it cannot read is null, and a field it cannot read is null.
#
# The room listing uses only bash built-ins (globs and tests), so a room still
# renders when ls, stat or other tools have been deleted. Permissions and
# owners need stat; fingerprints need sha256sum; disk needs df.
#
# Run as root (sudo) so every process's working directory is readable.

export LC_ALL=C
shopt -s nullglob dotglob

SCHEMA=1
ENTRY_CAP=${FSCK_ENTRY_CAP:-500}
FS=$'\x1f'   # field separator inside tool output
RS=$'\x1e'   # record separator inside tool output

room=${1:-/}
vault_dir=${2:-}
shift 2 2>/dev/null
vault_files=("$@")

have() { command -v "$1" >/dev/null 2>&1; }

# JSON string escape. Sets REPLY, avoids a subshell per value.
jstr() {
  local s=$1
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\n'/\\n}
  s=${s//$'\t'/\\t}
  s=${s//$'\r'/\\r}
  s=${s//[[:cntrl:]]/?}
  REPLY="\"$s\""
}

# Number or null.
jnum() { if [[ $1 =~ ^-?[0-9]+(\.[0-9]+)?$ ]]; then REPLY=$1; else REPLY=null; fi; }

# stat output for a list of paths, keyed by path: perms|uid|gid|user|group|size
declare -A ST=()
stat_paths() {
  have stat || return 1
  local rec perms uid gid user group size path
  while IFS= read -r -d "$RS" rec; do
    IFS="$FS" read -r perms uid gid user group size path <<<"$rec"
    ST[$path]="$perms$FS$uid$FS$gid$FS$user$FS$group$FS$size"
  done < <(stat -L --printf "%A$FS%u$FS%g$FS%U$FS%G$FS%s$FS%n$RS" -- "$@" 2>/dev/null)
  return 0
}

# Appends the permission/owner fields for one path to the JSON object in OBJ.
stat_fields() {
  local path=$1 perms uid gid user group size
  if [[ -n ${ST[$path]+x} ]]; then
    IFS="$FS" read -r perms uid gid user group size <<<"${ST[$path]}"
    jstr "${perms:1}"; OBJ+=",\"perms\":$REPLY"
    jstr "$user";  OBJ+=",\"owner\":$REPLY"
    jstr "$group"; OBJ+=",\"group\":$REPLY"
    jnum "$uid";   OBJ+=",\"uid\":$REPLY"
    jnum "$gid";   OBJ+=",\"gid\":$REPLY"
    jnum "$size";  OBJ+=",\"size\":$REPLY"
  else
    OBJ+=',"perms":null,"owner":null,"group":null,"uid":null,"gid":null,"size":null'
  fi
}

# ---------------------------------------------------------------- entries

entries=null
truncated=false
room_exists=false
if [[ -d $room && -r $room && -x $room ]]; then
  room_exists=true
  base=${room%/}
  paths=("$base"/*)
  if (( ${#paths[@]} > ENTRY_CAP )); then
    paths=("${paths[@]:0:ENTRY_CAP}")
    truncated=true
  fi
  (( ${#paths[@]} )) && stat_paths "${paths[@]}"
  entries="["
  sep=""
  for path in "${paths[@]}"; do
    name=${path##*/}
    if [[ -d $path ]]; then type=dir
    elif [[ -f $path ]]; then type=file
    else type=other
    fi
    link=false; [[ -L $path ]] && link=true
    exe=false; [[ $type == file && -x $path ]] && exe=true
    hidden=false; [[ $name == .* ]] && hidden=true
    jstr "$name"
    OBJ="{\"name\":$REPLY,\"type\":\"$type\",\"link\":$link,\"exec\":$exe,\"hidden\":$hidden"
    stat_fields "$path"
    entries+="$sep$OBJ}"
    sep=","
  done
  entries+="]"
fi

# ---------------------------------------------------------------- processes

# Notes from the world Sprite (see .scratch/sprites-api-notes.md):
# - Root lacks CAP_SYS_PTRACE, so it can read the working directory only of
#   processes owned by root. Others report cwd null. Threat processes run as
#   root for this reason; only their final write drops to the agent user.
# - Processes started by `sprite exec` are killed when that exec ends, so
#   threats are started by a long-running Sprites service instead. Exec
#   sessions and services both start outside PID 1's tree (parent 0).
#   Each process reports "tree": the command name of the top process of its
#   tree. "tini" = the world's own processes, "fsck-launcher" = threats and
#   decoys, anything else = the engine's exec plumbing (hidden on screen).
procs=null
if [[ -r /proc/1/stat ]]; then
  declare -A CWD=() PPIDS=() STATE=() COMM=() UIDS=() ARGS=()
  if have find; then
    while IFS="$FS" read -r -d "$RS" p target; do
      p=${p#/proc/}
      [[ -n $target ]] && CWD[${p%/cwd}]=$target
    done < <(find /proc/[0-9]*/cwd -maxdepth 0 -printf "%p$FS%l$RS" 2>/dev/null)
  fi
  pids=()
  for dir in /proc/[0-9]*; do
    pid=${dir#/proc/}
    read -r statline 2>/dev/null < "$dir/stat" || continue
    rest=${statline##*) }                          # fields after "(comm) "
    read -r state ppid _ <<<"$rest"
    read -r comm 2>/dev/null < "$dir/comm" || comm=""
    uid=""
    while read -r key value _; do
      [[ $key == Uid: ]] && { uid=$value; break; }
    done 2>/dev/null < "$dir/status"
    args=""
    if mapfile -d '' -t argv 2>/dev/null < "$dir/cmdline"; then args="${argv[*]}"; fi
    pids+=("$pid"); PPIDS[$pid]=$ppid; STATE[$pid]=$state; COMM[$pid]=$comm; UIDS[$pid]=$uid; ARGS[$pid]=$args
  done

  procs="["
  sep=""
  for pid in "${pids[@]}"; do
    # Skip this reporter, its sudo, and anything it started.
    (( pid == $$ || pid == PPID || PPIDS[$pid] == $$ )) && continue
    # Walk up to the top of the tree (the ancestor whose parent is 0).
    a=$pid; hops=0
    while (( hops < 64 )); do
      next=${PPIDS[$a]:-0}
      (( next == 0 )) || [[ -z ${PPIDS[$next]+x} ]] && break
      a=$next; ((hops++))
    done
    tree=${COMM[$a]}
    jstr "${COMM[$pid]}"; OBJ="{\"pid\":$pid,\"ppid\":${PPIDS[$pid]:-null},\"comm\":$REPLY"
    jstr "${STATE[$pid]}"; OBJ+=",\"state\":$REPLY"
    jnum "${UIDS[$pid]}"; OBJ+=",\"uid\":$REPLY"
    if [[ -n ${CWD[$pid]+x} ]]; then jstr "${CWD[$pid]}"; OBJ+=",\"cwd\":$REPLY"; else OBJ+=',"cwd":null'; fi
    jstr "$tree"; OBJ+=",\"tree\":$REPLY"
    jstr "${ARGS[$pid]}"; OBJ+=",\"args\":$REPLY}"
    procs+="$sep$OBJ"
    sep=","
  done
  procs+="]"
fi

# ---------------------------------------------------------------- meters

disk=null; load=null; mem=null
if have df; then
  { read -r _; read -r _ _ _ _ pct _; } < <(df -P / 2>/dev/null)
  jnum "${pct%\%}"; disk=$REPLY
fi
if read -r l1 _ 2>/dev/null < /proc/loadavg; then jnum "$l1"; load=$REPLY; fi
total=""; avail=""
while read -r key value _; do
  case $key in MemTotal:) total=$value ;; MemAvailable:) avail=$value ;; esac
done 2>/dev/null < /proc/meminfo
if [[ $total =~ ^[0-9]+$ && $avail =~ ^[0-9]+$ ]] && (( total > 0 )); then
  mem=$(( (total - avail) * 100 / total ))
fi
meters="{\"disk_pct\":$disk,\"load1\":$load,\"mem_pct\":$mem}"

# ---------------------------------------------------------------- vault

vault=null
if [[ -n $vault_dir ]]; then
  declare -A SHA=()
  vpaths=()
  for f in "${vault_files[@]}"; do vpaths+=("$vault_dir/$f"); done
  sha_ok=false
  if have sha256sum; then
    sha_ok=true
    while read -r hash path; do
      SHA[$path]=$hash
    done < <(sha256sum -- "${vpaths[@]}" 2>/dev/null)
  fi
  ST=()
  stat_paths "${vpaths[@]}"
  jstr "$vault_dir"
  vault="{\"path\":$REPLY,\"fingerprints\":$sha_ok,\"files\":["
  sep=""
  for f in "${vault_files[@]}"; do
    path="$vault_dir/$f"
    exists=false; [[ -e $path ]] && exists=true
    jstr "$f"; OBJ="{\"name\":$REPLY,\"exists\":$exists"
    if [[ -n ${SHA[$path]+x} ]]; then OBJ+=",\"sha256\":\"${SHA[$path]}\""; else OBJ+=',"sha256":null'; fi
    stat_fields "$path"
    vault+="$sep$OBJ}"
    sep=","
  done
  vault+="]}"
fi

# ---------------------------------------------------------------- output

jstr "$room"
printf '{"schema":%d,"time":%d,"cwd":%s,"cwd_exists":%s,"truncated":%s,"entries":%s,"procs":%s,"meters":%s,"vault":%s}\n' \
  "$SCHEMA" "${EPOCHSECONDS:-0}" "$REPLY" "$room_exists" "$truncated" "$entries" "$procs" "$meters" "$vault"
