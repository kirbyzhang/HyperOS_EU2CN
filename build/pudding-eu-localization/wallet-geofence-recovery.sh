#!/system/bin/sh
# Reconnect the stock Qualcomm location client after the observed NPA failure.
# No card, fence, permission, package-enabled state or location setting is edited.

geo_now() { date +%s; }
geo_boot() { cat /proc/sys/kernel/random/boot_id; }
geo_uptime() { cut -d . -f 1 /proc/uptime; }
geo_pid_start() { awk '{print $22}' "/proc/$1/stat" 2>/dev/null; }
geo_put() { printf '%s\n' "$2" > "$STATE/$1.new" && mv -f "$STATE/$1.new" "$STATE/$1"; }
geo_read() {
  read_value=
  if [ -r "$STATE/$1" ]; then IFS= read -r read_value < "$STATE/$1" || :; fi
}
geo_status() {
  geo_read status
  [ "$read_value" = "$1" ] || geo_put status "$1"
}
geo_log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$STATE/recovery.log"; }

geo_selected() {
  [ -f "$MODULE/markers/Wallet" ] && [ -f "$MODULE/system/product/app/MITSMClient/MITSMClient.apk" ] || return 1
  [ ! -e "$MODULE/disable" ] && [ ! -e "$MODULE/remove" ] || return 1
  [ -r "$MODULE/EU2CN_Config.ini" ] || return 1
  value=
  # Builtins only: the unchanged-history path must not fork tools every poll.
  while IFS= read -r config_line || [ -n "$config_line" ]; do
    case "$config_line" in *=*) ;; *) continue ;; esac
    config_key=${config_line%%=*}
    config_key=${config_key#"${config_key%%[![:space:]]*}"}
    config_key=${config_key%"${config_key##*[![:space:]]}"}
    [ "$config_key" = Wallet ] || continue
    value=${config_line#*=}
    value=${value#"${value%%[![:space:]]*}"}
    value=${value%"${value##*[![:space:]]}"}
  done < "$MODULE/EU2CN_Config.ini"
  case "$value" in true|TRUE|True|yes|YES|Yes|1|on|ON|On) return 0 ;; *) return 1 ;; esac
}

geo_latest() {
  # Pick the newest matching record, so a subsequent unrelated fault does
  # not hide an NPA failure in the same polling interval. The stock history
  # is newest first. Absence of a match does not erase the last valid marker.
  latest=
  history_has_records=false
  [ -r "${GEO_HISTORY_FILE:-/data/vendor/ramdump/mcrash_history}" ] || return 1
  while IFS= read -r history_line || [ -n "$history_line" ]; do
    case "$history_line" in
      _20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9]-[0-9][0-9]-[0-9][0-9]' '*)
        history_has_records=true
        latest=$history_line
        if geo_relevant; then return 0; fi ;;
    esac
  done < "${GEO_HISTORY_FILE:-/data/vendor/ramdump/mcrash_history}"
  latest=
  if [ "$history_has_records" = true ]; then latest=no_matching_npa_crash; fi
}

geo_record() {
  # Hash only when consuming an event. Keep the v1 token for safe rollback;
  # crash_record is the v2 authoritative marker and is committed last.
  token=$(printf '%s' "$latest" | sha256sum | cut -d ' ' -f 1)
  [ -n "$token" ] && geo_put crash_token "$token" && geo_put crash_record "$latest"
}

geo_relevant() {
  # The observed ADSP fatal was resolved in the actual firmware to NPA client
  # allocation failure. Other generic subsystem faults do not justify TERM.
  # This signature can also occur in other DSP firmware; it alone is not an
  # exclusive processor identifier, unlike the MiSight incident evidence.
  case "${latest#* }" in npa_remote_qdi_drv.c:377:|npa_remote_qdi_drv.c:377:.) return 0 ;; *) return 1 ;; esac
}

geo_adsp_ready() {
  # Discover by name rather than assuming a stable remoteproc index.
  for adsp_node in "${GEO_REMOTEPROC_ROOT:-/sys/class/remoteproc}"/remoteproc*; do
    adsp_name=
    if [ -r "$adsp_node/name" ]; then IFS= read -r adsp_name < "$adsp_node/name" || :; fi
    case "$adsp_name" in
      *.remoteproc-adsp)
        adsp_state=
        if [ -r "$adsp_node/state" ]; then IFS= read -r adsp_state < "$adsp_node/state" || :; fi
        [ "$adsp_state" = running ]
        return ;;
    esac
  done
  return 1
}

geo_epoch() {
  stamp=$(printf '%s' "$1" | cut -c 2-20)
  day=${stamp%_*}
  clock=$(printf '%s' "${stamp#*_}" | tr '-' ':')
  date -d "$day $clock" +%s 2>/dev/null
}

geo_identity() {
  pid=$1
  [ "$(tr -d '\000' < "/proc/$pid/cmdline" 2>/dev/null)" = com.qualcomm.location ] || return 1
  uid=$(awk '/^Uid:/ {print $2}' "/proc/$pid/status" 2>/dev/null)
  [ "$uid" = "$TARGET_UID" ] || return 1
  geo_pid_start "$pid"
}

geo_target() {
  TARGET_UID=$(pm list packages -U com.qualcomm.location 2>/dev/null | awk '$1 == "package:com.qualcomm.location" {sub(/^uid:/, "", $2); print $2}')
  case "$TARGET_UID" in ''|*[!0-9]*) return 1 ;; esac
  # Shared UIDs are intentional for some stock apps; only this exact process
  # name and package UID may be signalled. Never kill a UID or a process group.
  found=
  for candidate in $(pidof com.qualcomm.location 2>/dev/null); do
    case "$candidate" in ''|*[!0-9]*) continue ;; esac
    token=$(geo_identity "$candidate") || continue
    [ -n "$token" ] || continue
    [ -z "$found" ] || return 1
    found="$candidate $token"
  done
  [ -n "$found" ] || return 1
  printf '%s\n' "$found"
}

geo_ready() {
  geo_adsp_ready || return 1
  [ "$(getprop sys.boot_completed)" = 1 ] || return 1
  gnss=$(getprop init.svc.gnss_service)
  [ -z "$gnss" ] || [ "$gnss" = running ] || return 1
  modem=$(getprop vendor.peripheral.modem.state)
  [ -z "$modem" ] || [ "$modem" = ONLINE ] || return 1
}

geo_signal() {
  # Recheck the start token immediately before signalling to reject PID reuse.
  [ "$(geo_identity "$1")" = "$2" ] && kill -TERM "$1"
}

geo_wait_replacement() {
  old_pid=$1
  count=0
  while [ "$count" -lt 45 ]; do
    sleep 1
    next=$(geo_target) || next=
    set -- $next
    if [ -n "${1:-}" ] && [ "$1" != "$old_pid" ]; then
      printf '%s\n' "$1"
      return 0
    fi
    count=$((count + 1))
  done
  return 1
}

geo_unlock() {
  [ "$(cat "$STATE/recover.lock/pid" 2>/dev/null)" = "$$" ] || return 0
  rm -f "$STATE/recover.lock/pid" "$STATE/recover.lock/boot" "$STATE/recover.lock/start"
  rmdir "$STATE/recover.lock" 2>/dev/null
}

geo_lock_stale() {
  lock_boot=$(cat "$1/boot" 2>/dev/null)
  if [ -n "$lock_boot" ] && [ "$lock_boot" != "$(geo_boot)" ]; then return 0; fi
  owner=$(cat "$1/pid" 2>/dev/null)
  lock_start=$(cat "$1/start" 2>/dev/null)
  case "$owner" in ''|*[!0-9]*) owner=0 ;; esac
  if [ "$owner" -gt 1 ]; then
    live_start=$(geo_pid_start "$owner")
    if [ -n "$live_start" ]; then
      [ -n "$lock_start" ] && [ "$live_start" != "$lock_start" ]
      return
    fi
  fi
  # Allow an owner time to publish its PID/start token, and reclaim incomplete
  # locks left by an interrupted process only after that grace period.
  changed=$(stat -c %Y "$1" 2>/dev/null) || return 1
  [ "$(geo_now)" -ge "$((changed + 5))" ]
}

geo_recover() {
  geo_selected && geo_ready || return 1
  # mkdir is an atomic lock, shared by manual and automatic recovery.
  if ! mkdir "$STATE/recover.lock" 2>/dev/null; then
    geo_lock_stale "$STATE/recover.lock" || { geo_status busy; return 1; }
    rm -f "$STATE/recover.lock/pid" "$STATE/recover.lock/boot" "$STATE/recover.lock/start"
    rmdir "$STATE/recover.lock" 2>/dev/null || return 1
    mkdir "$STATE/recover.lock" 2>/dev/null || return 1
  fi
  printf '%s\n' "$$" > "$STATE/recover.lock/pid"
  geo_boot > "$STATE/recover.lock/boot"
  geo_pid_start "$$" > "$STATE/recover.lock/start"
  target=$(geo_target) || target=
  set -- $target
  if [ -z "${1:-}" ] || [ -z "${2:-}" ]; then
    geo_status backend_missing_or_ambiguous
    geo_unlock
    return 1
  fi
  # geo_target ran in command substitution; obtain the expected UID in this
  # shell too, before the final identity check inside geo_signal.
  TARGET_UID=$(pm list packages -U com.qualcomm.location 2>/dev/null | awk '$1 == "package:com.qualcomm.location" {sub(/^uid:/, "", $2); print $2}')
  old_pid=$1
  geo_put last_attempt "$(geo_now)"
  geo_status reconnecting
  geo_log "reason=$REASON old_pid=$old_pid action=TERM_exact_stock_process"
  if ! geo_signal "$1" "$2"; then
    geo_status identity_changed_or_signal_failed
    geo_unlock
    return 1
  fi
  if new_pid=$(geo_wait_replacement "$old_pid"); then
    geo_status session_restarted_pending_fence_verification
    geo_log "reason=$REASON new_pid=$new_pid result=session_restarted"
    geo_unlock
    return 0
  fi
  geo_status restart_not_confirmed
  geo_log "reason=$REASON result=no_replacement_within_45s"
  geo_unlock
  return 1
}

geo_check() {
  geo_selected || { geo_status disabled; return 0; }
  boot=${GEO_BOOT_ID:-$(geo_boot)}
  [ -n "$boot" ] || return 1
  # An unreadable or temporarily truncated file must not erase the last valid
  # marker; otherwise its reappearance can replay an old current-boot crash.
  if ! geo_latest || [ -z "$latest" ]; then geo_status waiting_for_crash_history; return 0; fi
  geo_read boot_id; old_boot=$read_value
  geo_read crash_record; old_record=$read_value
  if [ "$boot" != "$old_boot" ] || [ -z "$old_record" ]; then
    # A full boot already reinitializes the stock session. Do not replay old
    # crash history on first installation or every subsequent phone boot.
    # Also migrates v1 state once, preserving its last_attempt/cooldown.
    geo_record && geo_put boot_id "$boot" || return 1
    geo_status watching_new_crashes
    geo_log 'baseline=current_history; no_session_restart'
    return 0
  fi
  if [ "$latest" = "$old_record" ]; then
    geo_read status
    [ "$read_value" != waiting_for_crash_history ] || geo_status watching_new_crashes
    return 0
  fi
  if ! geo_relevant; then
    geo_status ignored_unrelated_subsystem_crash
    return 0
  fi
  when=$(geo_epoch "$latest") || { geo_status invalid_crash_time; return 1; }
  now=$(geo_now)
  uptime=$(geo_uptime)
  if [ "$when" -lt "$((now - uptime))" ]; then
    geo_record || return 1
    geo_status ignored_history_before_current_boot
    return 0
  fi
  # Let the remote subsystem settle, coalescing duplicate crash records.
  if [ "$when" -gt "$((now - 20))" ]; then geo_status waiting_for_subsystem; return 0; fi
  geo_read last_attempt; last=$read_value
  case "$last" in ''|*[!0-9]*) last=0 ;; esac
  if [ "$now" -lt "$((last + 300))" ]; then geo_status cooldown; return 0; fi
  geo_ready || { geo_status waiting_for_backend; return 0; }
  # Consume before recovery: a failed attempt must not cause a restart loop.
  geo_record || return 1
  REASON=new_npa_allocation_crash
  geo_recover
}

geo_watch() {
  if ! mkdir "$STATE/watch.lock" 2>/dev/null; then
    geo_lock_stale "$STATE/watch.lock" || return 0
    rm -f "$STATE/watch.lock/pid" "$STATE/watch.lock/boot" "$STATE/watch.lock/start"
    rmdir "$STATE/watch.lock" 2>/dev/null || return 1
    mkdir "$STATE/watch.lock" 2>/dev/null || return 1
  fi
  printf '%s\n' "$$" > "$STATE/watch.lock/pid"
  geo_boot > "$STATE/watch.lock/boot"
  geo_pid_start "$$" > "$STATE/watch.lock/start"
  trap 'geo_unlock; rm -f "$STATE/watch.lock/pid" "$STATE/watch.lock/boot" "$STATE/watch.lock/start"; rmdir "$STATE/watch.lock" 2>/dev/null' EXIT
  trap 'exit 0' HUP INT TERM
  while geo_selected; do
    geo_check
    sleep 30
  done
  geo_status disabled
}

geo_main() {
  action=${1:-check}
  MODULE=${2:-/data/adb/modules/HyperOS_EU2CN}
  STATE="${3:-/data/adb}/HyperOS_EU2CN-wallet-geofence"
  umask 077
  mkdir -p "$STATE" || return 1
  # A running process cannot cross a phone boot. Cache once for the watcher;
  # standalone checks still acquire a fresh boot ID on each invocation.
  GEO_BOOT_ID=$(geo_boot) || return 1
  case "$action" in
    check) geo_check ;;
    watch) geo_watch ;;
    recover) REASON=manual_recovery; geo_recover ;;
    *) return 2 ;;
  esac
}

if [ "${EU2CN_GEO_LIBRARY_ONLY:-0}" != 1 ]; then geo_main "$@"; fi
