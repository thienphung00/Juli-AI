#!/usr/bin/env bash
# fasttrack/bin/testlock.sh [--full] [--max-s N] [--idle-s N] [--lock PATH] [--wait-s N]
#                           [--holder NAME] [--class targeted|prepush] -- <command...>
#
# The shared local test lock (GAP-test-lock-refuses-whole-suite). Every local pytest/vitest run
# goes through it: `fasttrack/bin/testlock.sh -- python -m pytest tests/unit/test_x.py`.
#
# - Takes the lock with `lockf -k` (default $JULI_WORK_DIR/_tools/pytest.lock, JULI_WORK_DIR
#   defaulting to ~/Juli-AI-v2/work as fasttrack/paths.py does). While waiting it prints who holds
#   it, from the holder note (<lock>.holder) the wrapper writes while it runs and removes on exit.
# - REFUSES (exit 2) a whole-suite pytest/vitest run unless --full: no file/node/dir target left
#   after removing options and option values (`-k expr`, `-p plugin`, `--deselect x`, ...), or only
#   a bare top-level test tree (tests, tests/unit, tests/integration, backend/tests). Seen
#   2026-12-29: an empty file list (bash 3.2 has no mapfile) started the whole suite under the lock.
# - Caps wall time FROM OUTSIDE by process group: --max-s (default 900). The command runs in its
#   own process group; a watchdog sends TERM to the group, waits JULI_TESTLOCK_GRACE_S (10 s),
#   then KILL; the wrapper exits 124 and the lock is free. pytest-timeout (SIGALRM) is not relied on.
# - Idle cap (GAP-prepush-hang): --idle-s N (whole seconds, default 0 = off). The command's stdout
#   and stderr pass through a relay that streams them live (stderr stays stderr); after N s with no
#   output at all it prints `testlock: HUNG: no output for N s` and the last ~20 output lines to
#   stderr, then TERM / grace / KILL to the group, exit 124. With the cap on, PYTHONUNBUFFERED=1 is
#   exported so a Python child's output is seen when written, not at its 8 KB buffer flush. A long
#   single test prints nothing while it runs: pick N above the longest healthy silent stretch.
# - Nested runs (lockf is not reentrant): the inner part exports JULI_TESTLOCK_HELD=<lock path>
#   and the command gets JULI_TESTLOCK_HELD_PG=<its process group>. A testlock started under it
#   on the same lock skips lockf (no holder note either) but still applies its own caps, only if
#   it is still in that process group, the holder pids (JULI_TESTLOCK_HELD_PIDS) are alive AND
#   the lock is busy (see held_by_this_tree); a stale marker (a daemon that left the group, a
#   holder that ended or was killed) takes the lock normally. When the command ends, any process
#   left in its group is TERMed (grace, then KILL) before the lock is released; if the holder is
#   killed instead, the watchdog ends the group at once (exactly what holds: held_by_this_tree).
#   A raw `lockf ... <same lock> ...` ancestor process (the old documented
#   `lockf -k -t 3600 <lock> bash fasttrack/bin/prepush.sh` form) is found by walking our
#   ancestors' argv with sysctl (macOS; works in the Claude sandbox, where ps is refused) and the
#   command runs under it with the caps, but WITHOUT the holder-loss reaping: testlock does not
#   know that lockf's pid, so killing the outer lockf frees the lock while the command's group
#   runs on. The reaping guarantee holds only when testlock takes the lock itself (prepush does
#   now); do not wrap testlock or prepush in a raw lockf. If it cannot be seen, the wait is bounded by --wait-s and the waiting
#   line says a raw lockf holds the lock.
# - Waiting (GAP-pytest-lock-no-timeout): a waiter queues a ticket in <lock>.queue/ and only the
#   head of the queue calls lockf; every wait line (each JULI_TESTLOCK_POLL_S, default 30 s) shows
#   "queue position P of T", the holder note, or the raw lockf that holds the lock (pid, elapsed,
#   command, read from the process table; a raw lockf whose argv the sandbox hides is shown as
#   unverified) and the raw lockf waiters. --class prepush (prepush.sh) yields to targeted runs
#   (the default class) for at most JULI_TESTLOCK_MAX_YIELD_S (900 s). After --wait-s (default
#   3600) it prints `testlock: GAVE UP waiting <N>s for <lock> (queue position P of T, holder H)`
#   and exits 75 (EX_TEMPFAIL; the command never started). INT/TERM/HUP/QUIT while waiting leave
#   the queue within a tick; after a wait, while the command runs, they end the command and free
#   the lock. A waiter killed with KILL leaves its lockf queued; when that lockf gets the lock the
#   inner part sees the waiter is gone and exits 75 without running the command. Raw lockf
#   callers cannot be refused from here (a raw lockf never runs this script); use testlock with
#   --holder <session> instead. --max-s/--idle-s/--wait-s are decimal (08 is 8), below 10^9.
# - Holder note: <lock>.holder, `pid= holder= class= started= cwd= cmd=`, while the lock is held;
#   the holder name is --holder, else JULI_TESTLOCK_HOLDER, else wt:<worktree directory name>.
#   A note whose pid is dead (an inner part killed with KILL) is ignored by the wait lines.
# - Otherwise the command's exit code passes through. stdin is /dev/null (the command is not in
#   the terminal's foreground group). bash 3.2 compatible: no mapfile, no associative arrays.
set -u

PROG="testlock"
usage() {
  echo "usage: fasttrack/bin/testlock.sh [--full] [--max-s N] [--idle-s N] [--lock PATH] [--wait-s N] [--holder NAME] [--class targeted|prepush] -- <command...>" >&2
  exit 2
}

# ---- inner mode: runs under lockf, holds the lock while the command runs ---------------------
if [ "${1:-}" = "--__inner" ]; then
  shift
  STARTED="$1" NOTE="$2" MAX_S="$3" IDLE_S="$4" HELD="$5"
  shift 5
  # The testlock that queued this lockf call must still be there (round 2, F2): a waiter killed
  # with KILL leaves its background lockf in the kernel queue (reparented to pid 1); when that
  # lockf gets the lock, nobody would watch the run. Check lockf's parent is still the waiter.
  if [ -n "${JULI_TESTLOCK_WAITER:-}" ] && ! perl -e '
    my ($lockf, $w) = @ARGV; my $buf = "\0" x 1024; my $len = pack("Q", 1024);
    if ($^O eq "darwin" && syscall(202, pack("i4", 1, 14, 1, $lockf), 4, $buf, $len, 0, 0) == 0
        && unpack("Q", $len) >= 564) { exit(unpack("i", substr($buf, 560, 4)) == $w ? 0 : 1); }
    exit((kill(0, $w) || $!{EPERM}) ? 0 : 1);' -- "${PPID}" "${JULI_TESTLOCK_WAITER}"; then
    echo "testlock: the waiting testlock (pid ${JULI_TESTLOCK_WAITER}) is gone; the command is not run" >&2
    if [ -n "${JULI_TESTLOCK_TICKET:-}" ]; then rm -f "${JULI_TESTLOCK_TICKET}"; fi
    case "${STARTED}" in */testlock.*/started) rm -rf "${STARTED%/started}" ;; esac
    exit 75
  fi
  unset JULI_TESTLOCK_WAITER
  echo "$$" >"${STARTED}"  # the outer part TERMs this pid on INT/TERM/HUP/QUIT (round 2, F1)
  # We hold the lock: leave the queue (the outer loop set these on the lockf call only).
  if [ -n "${JULI_TESTLOCK_TICKET:-}" ]; then rm -f "${JULI_TESTLOCK_TICKET}"; fi
  NOTE_HOLDER="${JULI_TESTLOCK_NOTE_HOLDER:--}" NOTE_CLASS="${JULI_TESTLOCK_NOTE_CLASS:--}"
  unset JULI_TESTLOCK_TICKET JULI_TESTLOCK_NOTE_HOLDER JULI_TESTLOCK_NOTE_CLASS
  export JULI_TESTLOCK_HELD="${HELD}"  # a nested testlock on this lock must not wait for us
  # The pids the lock depends on. Under lockf: lockf (our parent; it holds the lock) and us.
  # Nested (HELD or ancestor mode): the outer chain we inherited, then us. A nested run trusts
  # HELD only while every one is alive, and the watchdog ends the group when one is gone.
  if [ "${NOTE}" = "-" ]; then HOLDERS="${JULI_TESTLOCK_HELD_PIDS:-} $$"; else HOLDERS="${PPID} $$"; fi
  HOLDERS="${HOLDERS# }"
  export JULI_TESTLOCK_HELD_PIDS="${HOLDERS}"
  GRACE_S="${JULI_TESTLOCK_GRACE_S:-10}"
  FLAG="${STARTED}.timeout"
  [ "${NOTE}" = "-" ] || printf 'pid=%s holder=%s class=%s started=%s cwd=%s cmd=%s\n' "$$" "${NOTE_HOLDER}" \
    "${NOTE_CLASS}" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${PWD}" "$*" >"${NOTE}"
  CHILD=""
  WD=""
  RELAY=""
  # shellcheck disable=SC2329  # invoked by trap
  cleanup() {
    [ -n "${WD}" ] && kill "${WD}" 2>/dev/null
    [ "${NOTE}" = "-" ] || rm -f "${NOTE}"
  }
  trap cleanup EXIT
  # shellcheck disable=SC2329  # invoked by trap
  forward() { [ -n "${CHILD}" ] && kill -TERM -- "-${CHILD}" 2>/dev/null; }
  trap forward INT TERM HUP
  if [ "${IDLE_S}" -gt 0 ]; then
    # Idle cap: the command writes into two FIFOs; the relay streams them to our stdout/stderr,
    # keeps the last 20 lines, and on N s of silence prints HUNG + that tail and ends the group.
    export PYTHONUNBUFFERED=1
    OUTF="${STARTED}.out" ERRF="${STARTED}.err" PGF="${STARTED}.pg"
    mkfifo "${OUTF}" "${ERRF}" || exit 2
    perl -e '
      use strict; use warnings; use Time::HiRes qw(time);
      my ($out, $err, $pgf, $idle, $grace, $flag) = @ARGV;
      $| = 1;
      open(my $o, "<", $out) or die "testlock: relay: $!\n";
      open(my $e, "<", $err) or die "testlock: relay: $!\n";
      my %fh = (fileno($o) => [$o, \*STDOUT], fileno($e) => [$e, \*STDERR]);
      my @tail; my %part = (fileno($o) => "", fileno($e) => "");
      my $last = time; my $pg = 0; my $hung = 0;
      binmode STDOUT; binmode STDERR;
      while (%fh) {
        my $rin = ""; vec($rin, $_, 1) = 1 for keys %fh;
        my $n = select(my $rout = $rin, undef, undef, 0.2);
        if ($n > 0) {
          for my $fd (keys %fh) {
            next unless vec($rout, $fd, 1);
            my $r = sysread($fh{$fd}[0], my $buf, 65536);
            if (!$r) { delete $fh{$fd}; next; }
            syswrite($fh{$fd}[1], $buf);
            $last = time;
            my @l = split /\n/, $part{$fd} . $buf, -1;
            $part{$fd} = pop @l;
            push @tail, @l; splice(@tail, 0, @tail - 20) if @tail > 20;
          }
        }
        next if $hung;
        if (!$pg && open(my $p, "<", $pgf)) { $pg = <$p> + 0; close $p; }
        if ($idle > 0 && $pg && time - $last >= $idle) {
          $hung = 1;
          for my $fd (keys %part) { push @tail, $part{$fd} if length $part{$fd}; }
          splice(@tail, 0, @tail - 20) if @tail > 20;
          open(my $fl, ">", $flag); close $fl;
          print STDERR "\ntestlock: HUNG: no output for $idle s; last output lines:\n";
          print STDERR "testlock: | $_\n" for @tail;
          print STDERR "testlock: TERM to process group $pg\n";
          kill "TERM", -$pg;
          my $g = 0;
          while ($g < $grace && kill 0, -$pg) { select(undef, undef, undef, 0.2); $g += 0.2; }
          if (kill 0, -$pg) {
            print STDERR "testlock: still running after ${grace}s; KILL to process group $pg\n";
            kill "KILL", -$pg;
          }
          last;  # the group is gone; a stray holder of the FIFOs must not keep us here
        }
      }
    ' -- "${OUTF}" "${ERRF}" "${PGF}" "${IDLE_S}" "${GRACE_S}" "${FLAG}" </dev/null &
    RELAY=$!
    perl -e 'setpgrp(0, 0); $SIG{INT} = $SIG{QUIT} = "DEFAULT"; $ENV{JULI_TESTLOCK_HELD_PG} = $$; exec { $ARGV[0] } @ARGV or die "testlock: cannot run $ARGV[0]: $!\n"' \
      -- "$@" </dev/null >"${OUTF}" 2>"${ERRF}" &
    CHILD=$!
    echo "${CHILD}" >"${PGF}"
  else
    # The command leads its own process group (perl setpgrp), so the cap can kill all of it.
    perl -e 'setpgrp(0, 0); $SIG{INT} = $SIG{QUIT} = "DEFAULT"; $ENV{JULI_TESTLOCK_HELD_PG} = $$; exec { $ARGV[0] } @ARGV or die "testlock: cannot run $ARGV[0]: $!\n"' \
      -- "$@" </dev/null &
    CHILD=$!
  fi
  # Watchdog in its own process group: it outlives a kill of this session's group (a TaskStop,
  # a KILL). Besides the wall cap it watches the lock holders: if this inner part dies (our pid
  # is no longer its parent) or another pid in HOLDERS is gone (lockf TERMed or KILLed), the lock
  # is free or about to be, so it ends the command's group at once: TERM, grace, KILL.
  # shellcheck disable=SC2086  # HOLDERS is a space-separated pid list
  perl -e '
    use Time::HiRes qw(time);
    setpgrp(0, 0);
    my ($pg, $max, $grace, $flag, $inner, @holders) = @ARGV;
    sub alive { kill(0, $_[0]) || $!{EPERM} }
    sub holder_gone {
      return "the testlock inner part (pid $inner)" if getppid() != $inner;
      for my $h (@holders) { return "the lock holder pid $h" if $h != $inner && !alive($h); }
      return "";
    }
    # The child calls setpgrp itself, so its group may not exist yet when we start; until it
    # does, `kill 0, -$pg` fails and we would exit at once, leaving the run with no wall cap.
    select(undef, undef, undef, 0.01) while !kill(0, -$pg) && kill(0, $pg);
    my $t0 = time; my $why = "";
    while (time - $t0 < $max) {
      exit 0 unless kill 0, -$pg;
      $why = holder_gone();
      last if $why;
      select(undef, undef, undef, 0.05);
    }
    exit 0 unless kill 0, -$pg;
    open(my $fh, ">", $flag); close $fh;
    if ($why) {
      print STDERR "testlock: $why is gone, the lock is not held; TERM to process group $pg\n";
    } else {
      print STDERR "testlock: wall cap --max-s $max reached; TERM to process group $pg\n";
    }
    kill "TERM", -$pg;
    my $g0 = time;
    while (time - $g0 < $grace) { exit 0 unless kill 0, -$pg; select(undef, undef, undef, 0.05); }
    print STDERR "testlock: still running after ${grace}s; KILL to process group $pg\n";
    kill "KILL", -$pg;
  ' -- "${CHILD}" "${MAX_S}" "${GRACE_S}" "${FLAG}" "$$" ${HOLDERS} </dev/null >/dev/null &
  WD=$!
  RC=0
  while :; do
    wait "${CHILD}"
    RC=$?
    kill -0 "${CHILD}" 2>/dev/null || break  # wait returned for a trapped signal: wait again
  done
  # shellcheck disable=SC2329  # called below
  reap_group() {  # TERM, grace, KILL to processes left in the command's group (the leader ended)
    local t=0
    while [ "${t}" -lt 5 ] && kill -0 -- "-${CHILD}" 2>/dev/null; do sleep 0.2; t=$((t + 1)); done
    kill -0 -- "-${CHILD}" 2>/dev/null || return 0
    echo "testlock: processes left in the process group ${CHILD} after the command ended; TERM (the lock is released after they are gone)" >&2
    kill -TERM -- "-${CHILD}" 2>/dev/null
    t=0
    while [ "${t}" -lt $((GRACE_S * 5)) ] && kill -0 -- "-${CHILD}" 2>/dev/null; do sleep 0.2; t=$((t + 1)); done
    if kill -0 -- "-${CHILD}" 2>/dev/null; then
      echo "testlock: still running after ${GRACE_S}s; KILL to process group ${CHILD}" >&2
      kill -KILL -- "-${CHILD}" 2>/dev/null
      t=0
      while [ "${t}" -lt 10 ] && kill -0 -- "-${CHILD}" 2>/dev/null; do sleep 0.2; t=$((t + 1)); done
    fi
  }
  # A run cut by a cap: the relay / watchdog own the group kill (the watchdog wait below).
  # Otherwise nothing of the command may outlive the lock: a nested testlock that trusted
  # JULI_TESTLOCK_HELD_PG must never run on after the release.
  [ -e "${FLAG}" ] || reap_group
  if [ -n "${RELAY}" ]; then
    # Let the relay drain the output (or finish TERM/grace/KILL after a HUNG) before we exit.
    while :; do
      wait "${RELAY}"
      kill -0 "${RELAY}" 2>/dev/null || break
    done
  fi
  if [ -e "${FLAG}" ]; then
    # Let the watchdog finish the group (TERM, grace, KILL) before the lock is released.
    wait "${WD}" 2>/dev/null
    WD=""
    exit 124
  fi
  exit "${RC}"
fi

# ---- options ---------------------------------------------------------------------------------
FULL=0
MAX_S=900
IDLE_S=0
WAIT_S=3600
LOCK=""
HOLDER="${JULI_TESTLOCK_HOLDER:-}"
CLASS="${JULI_TESTLOCK_CLASS:-targeted}"
while [ $# -gt 0 ]; do
  case "$1" in
    --full) FULL=1; shift ;;
    --holder) [ $# -ge 2 ] || usage; HOLDER="$2"; shift 2 ;;
    --holder=*) HOLDER="${1#*=}"; shift ;;
    --class) [ $# -ge 2 ] || usage; CLASS="$2"; shift 2 ;;
    --class=*) CLASS="${1#*=}"; shift ;;
    --max-s) [ $# -ge 2 ] || usage; MAX_S="$2"; shift 2 ;;
    --max-s=*) MAX_S="${1#*=}"; shift ;;
    --idle-s) [ $# -ge 2 ] || usage; IDLE_S="$2"; shift 2 ;;
    --idle-s=*) IDLE_S="${1#*=}"; shift ;;
    --lock) [ $# -ge 2 ] || usage; LOCK="$2"; shift 2 ;;
    --lock=*) LOCK="${1#*=}"; shift ;;
    --wait-s) [ $# -ge 2 ] || usage; WAIT_S="$2"; shift 2 ;;
    --wait-s=*) WAIT_S="${1#*=}"; shift ;;
    -h|--help) usage ;;
    --) shift; break ;;
    -*) echo "${PROG}: unknown option $1" >&2; usage ;;
    *) break ;;
  esac
done
[ $# -gt 0 ] || usage
whole_s() {  # whole_s <option> <value>: print the value as a decimal (08 is 8, not octal)
  case "$2" in ''|*[!0-9]*) echo "${PROG}: $1 needs whole seconds" >&2; return 2 ;; esac
  if [ "${#2}" -gt 9 ]; then echo "${PROG}: $1 needs whole seconds below 10^9 (got $2)" >&2; return 2; fi
  echo "$((10#$2))"
}
MAX_S="$(whole_s --max-s "${MAX_S}")" || exit 2
IDLE_S="$(whole_s --idle-s "${IDLE_S}")" || exit 2
WAIT_S="$(whole_s --wait-s "${WAIT_S}")" || exit 2
case "${CLASS}" in targeted|prepush) ;; *) echo "${PROG}: --class is targeted or prepush" >&2; exit 2 ;; esac
HOLDER="$(printf '%s' "${HOLDER}" | tr -c 'A-Za-z0-9_.:@/+-' '_' | cut -c1-80)"  # one word in the note
if [ -z "${LOCK}" ]; then
  WORK="${JULI_WORK_DIR:-${HOME}/Juli-AI-v2/work}"
  LOCK="${WORK}/_tools/pytest.lock"
fi

# ---- whole-suite check -----------------------------------------------------------------------
CMD=("$@")
N=${#CMD[@]}
# Options that take a separate value (the value is not a file argument).
PYTEST_VAL_LONG=" --deselect --rootdir --timeout --ignore --ignore-glob --confcutdir --junitxml --junit-xml --basetemp --durations --durations-min --maxfail --tb --log-level --log-file --log-cli-level --log-format --cov --cov-report --cov-config --import-mode --override-ini --capture --dist --randomly-seed --config-file --show-capture --color --cache-show --numprocesses --max-worker-restart --timeout-method --report-log --strict-config-file "
PYTEST_VAL_SHORT="kmpcoWnr"
VITEST_VAL_LONG=" --testNamePattern --config --root --project --reporter --environment --dir --outputFile --pool --shard --mode --exclude --coverage.provider --maxWorkers --minWorkers --testTimeout --hookTimeout --retry --bail --sequence.seed --tags-filter "
VITEST_VAL_SHORT="tcr"

# Index of the first word after any env/VAR=x/perl/timeout prefixes.
i=0
while [ $i -lt "$N" ]; do
  w="${CMD[$i]}"
  b="${w##*/}"
  case "$w" in
    -*) ;;
    [A-Za-z_]*=*) i=$((i + 1)); continue ;;
  esac
  case "$b" in
    env)
      i=$((i + 1))
      while [ $i -lt "$N" ]; do
        case "${CMD[$i]}" in
          -u|-P|-S) i=$((i + 2)) ;;
          -*|[A-Za-z_]*=*) i=$((i + 1)) ;;
          *) break ;;
        esac
      done ;;
    perl)
      i=$((i + 1))
      while [ $i -lt "$N" ]; do
        case "${CMD[$i]}" in
          -e|-E) i=$((i + 2)) ;;
          --) i=$((i + 1)); break ;;
          -*) i=$((i + 1)) ;;
          *) break ;;
        esac
      done
      while [ $i -lt "$N" ]; do
        case "${CMD[$i]}" in --|[0-9]|[0-9]*[0-9]) i=$((i + 1)) ;; *) break ;; esac
      done ;;
    timeout|gtimeout|nice|nohup|caffeinate)
      i=$((i + 1))
      while [ $i -lt "$N" ]; do
        case "${CMD[$i]}" in
          -s|-k|-n|--signal|--kill-after) i=$((i + 2)) ;;
          -*) i=$((i + 1)) ;;
          *) break ;;
        esac
      done
      case "$b" in timeout|gtimeout) i=$((i + 1)) ;; esac ;;  # the duration
    *) break ;;
  esac
done

KIND=""
if [ $i -lt "$N" ]; then
  b="${CMD[$i]##*/}"
  case "$b" in
    pytest|py.test) KIND=pytest; i=$((i + 1)) ;;
    python|python[0-9]*)
      j=$((i + 1))
      while [ $j -lt "$N" ]; do
        case "${CMD[$j]}" in
          -m) [ "${CMD[$((j + 1))]:-}" = pytest ] && { KIND=pytest; i=$((j + 2)); }; break ;;
          -mpytest) KIND=pytest; i=$((j + 1)); break ;;
          -X|-W) j=$((j + 2)) ;;
          -*) j=$((j + 1)) ;;
          *) break ;;
        esac
      done ;;
    vitest) KIND=vitest; i=$((i + 1)) ;;
    npx|pnpm|yarn|bunx)
      j=$((i + 1))
      while [ $j -lt "$N" ]; do
        case "${CMD[$j]}" in
          -C|--dir|--filter|-F|--prefix|-p|--package) j=$((j + 2)) ;;
          -*|exec|dlx) j=$((j + 1)) ;;
          *) break ;;
        esac
      done
      [ "${CMD[$j]:-}" = vitest ] && { KIND=vitest; i=$((j + 1)); } ;;
  esac
fi

CWD_P="$(pwd -P)"
ROOT="$(git -C "${CWD_P}" rev-parse --show-toplevel 2>/dev/null || echo "${CWD_P}")"
ROOT="$(cd "${ROOT}" 2>/dev/null && pwd -P || echo "${ROOT}")"

repo_rel() {  # the target as a repo-relative path: absolute or cwd-relative, `.`/`..` folded
  local p="$1" seg out="" n k
  case "$p" in
    "${PWD}"|"${PWD}"/*) p="${CWD_P}${p#"${PWD}"}" ;;
    /*) ;;
    *) p="${CWD_P}/$p" ;;
  esac
  local parts=() stack=()
  IFS=/ read -r -a parts <<<"$p"
  for seg in ${parts[@]+"${parts[@]}"}; do
    case "$seg" in
      ""|.) ;;
      ..) n=${#stack[@]}; [ "$n" -gt 0 ] && unset "stack[$((n - 1))]" && stack=(${stack[@]+"${stack[@]}"}) ;;
      *) stack[${#stack[@]}]="$seg" ;;
    esac
  done
  k=0
  while [ "$k" -lt "${#stack[@]}" ]; do out="${out}/${stack[$k]}"; k=$((k + 1)); done
  [ -n "$out" ] || out="/"
  case "$out" in
    "${ROOT}") echo "." ;;
    "${ROOT}"/*) echo "${out#"${ROOT}"/}" ;;
    *) echo "$out" ;;
  esac
}

is_bare_tree() {  # a top-level test tree: the whole suite (or a whole half of it)
  case "$(repo_rel "$1")" in
    .|backend|tests|tests/unit|tests/integration|backend/tests|backend/tests/unit|backend/tests/integration) return 0 ;;
  esac
  return 1
}

if [ -n "${KIND}" ] && [ "${FULL}" -eq 0 ]; then
  if [ "${KIND}" = pytest ]; then VL="${PYTEST_VAL_LONG}"; VS="${PYTEST_VAL_SHORT}"; else VL="${VITEST_VAL_LONG}"; VS="${VITEST_VAL_SHORT}"; fi
  NTARGETS=0
  BARE=""
  FIRSTPOS=1
  ENDOPTS=0
  while [ $i -lt "$N" ]; do
    a="${CMD[$i]}"
    i=$((i + 1))
    if [ "${ENDOPTS}" -eq 0 ]; then
      case "$a" in
        --) ENDOPTS=1; continue ;;
        --*=*) continue ;;
        --*) case "${VL}" in *" $a "*) i=$((i + 1)) ;; esac; continue ;;
        -?*)
          k=1
          while [ $k -lt ${#a} ]; do
            c="${a:$k:1}"
            case "${VS}" in
              *"$c"*) [ $((k + 1)) -ge ${#a} ] && i=$((i + 1)); break ;;  # value attached or next
            esac
            k=$((k + 1))
          done
          continue ;;
      esac
    fi
    if [ "${KIND}" = vitest ] && [ "${FIRSTPOS}" -eq 1 ]; then
      FIRSTPOS=0
      case "$a" in run|watch|dev|related|bench) continue ;; esac
    fi
    FIRSTPOS=0
    NTARGETS=$((NTARGETS + 1))
    if is_bare_tree "${a%%::*}"; then BARE="${BARE:+${BARE} }$a"; fi
  done
  if [ "${NTARGETS}" -eq 0 ] || [ -n "${BARE}" ]; then  # any bare tree runs that whole tree
    if [ "${NTARGETS}" -eq 0 ]; then
      echo "${PROG}: REFUSED: whole-suite ${KIND} run (no test file or node id after the options); name the test files, or pass --full for a deliberate whole-suite run" >&2
    else
      echo "${PROG}: REFUSED: whole-suite ${KIND} run (${BARE} is a whole test tree); name narrower files or directories, or pass --full for a deliberate whole-suite run" >&2
    fi
    exit 2
  fi
fi

# ---- take the lock, naming the holder while waiting ------------------------------------------
mkdir -p "$(dirname "${LOCK}")" || exit 2
LOCK="$(cd "$(dirname "${LOCK}")" && pwd -P)/$(basename "${LOCK}")"  # one spelling for the marker
NOTE="${LOCK}.holder"
TMPD="$(mktemp -d "${TMPDIR:-/tmp}/testlock.XXXXXX")" || exit 2
trap 'rm -rf "${TMPD}"' EXIT
STARTED="${TMPD}/started"
SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"

same_lock() {  # same_lock <path as written> <cwd unknown>: does it name ${LOCK}?
  local p="$1" d
  case "$p" in /*) ;; *) return 1 ;; esac
  d="$(cd "$(dirname "$p")" 2>/dev/null && pwd -P)" || return 1
  [ "${d}/$(basename "$p")" = "${LOCK}" ]
}

ancestor_lockf_holds() {  # a raw `lockf [opts] <LOCK> ...` among our ancestors (macOS)
  # ps/pgrep are refused inside the Claude sandbox; sysctl KERN_PROCARGS2 / KERN_PROC_PID (via
  # perl's syscall, SYS___sysctl = 202 on Darwin) reads our own ancestors there too.
  [ "$(uname -s)" = Darwin ] || return 1
  local w
  while IFS= read -r w; do
    same_lock "$w" && return 0
  done < <(perl -e '
    sub sc { my ($mib, $sz) = @_; my $buf = "\0" x $sz; my $len = pack("Q", $sz);
      return undef if syscall(202, $mib, length($mib) / 4, $buf, $len, 0, 0) != 0;
      return substr($buf, 0, unpack("Q", $len)); }
    sub pargs { my $b = sc(pack("i3", 1, 49, $_[0]), 262144); return () unless defined $b && length $b > 4;
      my $argc = unpack("i", substr($b, 0, 4)); my @p = grep { length } split /\0/, substr($b, 4);
      return @p[1 .. $argc]; }
    sub ppid_of { my $b = sc(pack("i4", 1, 14, 1, $_[0]), 1024); return 0 unless defined $b && length $b >= 564;
      return unpack("i", substr($b, 560, 4)); }  # kinfo_proc.kp_eproc.e_ppid
    my $pid = getppid();  # this perl is a child of testlock: start at testlock, walk up
    for (1 .. 30) {
      last if $pid <= 1;
      my @a = pargs($pid);
      if (@a > 1 && $a[0] =~ m{(^|/)lockf$}) {
        my $k = 1;
        while ($k < @a) {
          if ($a[$k] eq "-t") { $k += 2; next; }
          if ($a[$k] =~ /^-/) { $k += 1; next; }
          print "$a[$k]\n"; last;
        }
      }
      $pid = ppid_of($pid);
    }
  ' 2>/dev/null)
  return 1
}

held_by_this_tree() {  # trust an inherited JULI_TESTLOCK_HELD only when it is provably ours
  # 1. The marker names this lock, and we are still in the process group of the command that a
  #    holding testlock runs (JULI_TESTLOCK_HELD_PG): a daemon or session that inherited the env
  #    but left the group (setsid, its own job) fails here and takes the lock normally.
  # 2. Every pid in JULI_TESTLOCK_HELD_PIDS (the lockf that holds the lock and the testlock inner
  #    parts on the way down) is alive. If one was killed, the lock is free or about to be.
  # 3. The lock is busy right now: `lockf -t 0 ... true` exits 75. If it gets the lock, the
  #    holder is gone and the marker is stale.
  # What is guaranteed (when testlock took the lock itself, so its lockf pid is in HELD_PIDS;
  # under a raw outer lockf, killing that lockf is not seen): while the holder lives, it releases the lock only after its command's
  # group is empty (reap_group), so a run that passes 1-3 runs under that holder's lock. If the
  # holder is killed (the inner part KILLed, or its lockf TERMed or KILLed, e.g. a TaskStop),
  # check 2 fails, so no nested run starts under a lost lock; and the watchdog (its own group)
  # sees the loss within 0.05 s and ends the command's group: TERM, then KILL after the grace.
  # What is NOT guaranteed: the lock comes free when lockf exits, so a command that is still
  # dying (up to 0.05 s, or up to the grace if it ignores TERM) can overlap the next holder; and
  # a command that leaves its group (setsid) or a KILLed watchdog is outside all of this.
  # The busy probe alone would not do (another session's lock is busy too), and the group check
  # alone would trust a group whose holder was killed.
  [ -n "${JULI_TESTLOCK_HELD:-}" ] && same_lock "${JULI_TESTLOCK_HELD}" || return 1
  case "${JULI_TESTLOCK_HELD_PG:-}" in ''|*[!0-9]*) return 1 ;; esac
  [ "$(perl -e 'print getpgrp()')" = "${JULI_TESTLOCK_HELD_PG}" ] || return 1
  # shellcheck disable=SC2086  # a space-separated pid list
  perl -e '@ARGV or exit 1; for (@ARGV) { exit 1 unless /^[1-9][0-9]*$/ && (kill(0, $_) || $!{EPERM}) } exit 0' \
    -- ${JULI_TESTLOCK_HELD_PIDS:-} || return 1
  lockf -k -s -t 0 "${LOCK}" true
  [ $? -eq 75 ]
}

# ---- already held by this process tree: run with the caps, without lockf ---------------------
if held_by_this_tree; then
  "${SELF}" --__inner "${STARTED}" - "${MAX_S}" "${IDLE_S}" "${LOCK}" "${CMD[@]}"
  exit $?
fi
if ancestor_lockf_holds; then
  echo "${PROG}: ${LOCK} is held by an outer lockf in this process tree; running under it" >&2
  JULI_TESTLOCK_HELD_PIDS="" "${SELF}" --__inner "${STARTED}" - "${MAX_S}" "${IDLE_S}" "${LOCK}" "${CMD[@]}"
  exit $?
fi
# ---- the waiting queue (GAP-pytest-lock-no-timeout) ------------------------------------------
# Each waiter leaves a ticket in <lock>.queue/<start epoch>.<pid> (pid, class, holder, command)
# and touches it every tick. Only the head of the queue calls lockf; the others sleep. The head
# blocks in lockf for the rest of its wait (the kernel serves lockf waiters in arrival order, so
# a polling head would lose to every raw lockf blocked before its last poll); a prepush head
# still within its yield polls with 1 s instead, so it gives way to targeted runs. A ticket
# whose pid is dead is deleted; one not touched for 120 s (a stopped process) is ignored.
# Order: targeted runs before waiting prepush steps, then by start time; a prepush ticket that
# has waited JULI_TESTLOCK_MAX_YIELD_S (default 900) ranks with the targeted runs by its start
# time, so it is never starved. The inner part deletes the ticket when it holds the
# lock; the EXIT trap deletes it otherwise (INT/TERM/HUP exit through it, within a tick).
# shellcheck disable=SC2016  # perl source, expanded by perl
QUEUE_PL='
  use strict; use warnings;
  my ($dir, $me, $yield) = @ARGV; my $now = time; my @t;
  opendir(my $d, $dir) or do { print "1 1\n"; exit 0 };
  for my $f (readdir $d) {
    next unless $f =~ /^([0-9]+)\.([0-9]+)$/; my ($st, $pid) = ($1, $2); my $p = "$dir/$f";
    if ($f ne $me) {
      if (!(kill(0, $pid) || $!{EPERM})) { unlink $p; next; }
      my @s = stat $p; next unless @s && $now - $s[9] <= 120;
    }
    open(my $h, "<", $p) or next; my $l = <$h> // ""; close $h;
    my $cls = $l =~ /\bclass=prepush\b/ ? 1 : 0;
    $cls = 0 if $cls && $now - $st >= $yield;
    push @t, [$cls, $st, $pid, $f];
  }
  @t = sort { $a->[0] <=> $b->[0] || $a->[1] <=> $b->[1] || $a->[2] <=> $b->[2] } @t;
  my $pos = 0; for my $i (0 .. $#t) { $pos = $i + 1 if $t[$i][3] eq $me; }
  printf "%d %d\n", $pos || scalar(@t) + 1, scalar(@t) + ($pos ? 0 : 1);
'
# Raw lockf processes on this lock, from the process table (sysctl: ps is refused in the Claude
# sandbox). argv is read with KERN_PROCARGS2 where the OS allows it; inside the sandbox another
# session's argv is not readable, so such a lockf is listed as unverified (pid, elapsed, what it
# runs). A lockf with a child holds a lock; one without is waiting. testlock's own lockf calls
# (argv has --__inner, a parent that is a queued waiter, or the parent of the noted holder) are
# left out. Output lines: holder|waiter <tab> pid <tab> elapsed s <tab> 1|0 (lock verified) <tab> text.
# shellcheck disable=SC2016  # perl source, expanded by perl
RAW_PL='
  use strict; use warnings; use Cwd qw(abs_path); use File::Basename qw(dirname basename);
  my ($lock, @ours) = @ARGV; my %ours = map { $_ => 1 } @ours;
  sub sc { my ($mib, $sz) = @_; my $buf = "\0" x $sz; my $len = pack("Q", $sz);
    return undef if syscall(202, $mib, length($mib) / 4, $buf, $len, 0, 0) != 0;
    return substr($buf, 0, unpack("Q", $len)); }
  my $all = sc(pack("i3", 1, 14, 0), 648 * 16384); exit 0 unless defined $all;
  my (%pp, %comm, %start, %kids);
  for (my $o = 0; $o + 648 <= length $all; $o += 648) {
    my $r = substr($all, $o, 648); my $pid = unpack("i", substr($r, 40, 4));
    $pp{$pid} = unpack("i", substr($r, 560, 4)); $comm{$pid} = unpack("Z*", substr($r, 243, 17));
    $start{$pid} = unpack("q", substr($r, 0, 8)); push @{ $kids{ $pp{$pid} } }, $pid;
  }
  my %skip; $skip{ $pp{$_} } = 1 for grep { exists $pp{$_} } keys %ours;  # holder note pid: its lockf
  for my $pid (sort { $start{$a} <=> $start{$b} } grep { $comm{$_} eq "lockf" } keys %comm) {
    next if $skip{$pid} || $ours{ $pp{$pid} };
    my $role = $kids{$pid} ? "holder" : "waiter"; my $age = time - $start{$pid};
    my $b = sc(pack("i3", 1, 49, $pid), 262144); my @a;
    if (defined $b && length $b > 4) {
      my $argc = unpack("i", substr($b, 0, 4)); my @p = grep { length } split /\0/, substr($b, 4);
      @a = @p[1 .. $argc];
    }
    if (@a > 1) {
      next if grep { $_ eq "--__inner" } @a;
      my ($k, $path) = (1, "");
      while ($k < @a) { if ($a[$k] eq "-t") { $k += 2; next; } if ($a[$k] =~ /^-/) { $k++; next; } $path = $a[$k]; last; }
      next unless $path =~ m{^/};
      my $dp = abs_path(dirname($path)); next unless defined $dp && "$dp/" . basename($path) eq $lock;
      my $cmd = join(" ", @a); $cmd = substr($cmd, 0, 160) . "..." if length $cmd > 160;
      print "$role\t$pid\t$age\t1\t$cmd\n";
    } else {
      my @c = map { $comm{$_} } @{ $kids{$pid} || [] };
      my $runs = @c ? "runs " . join(",", @c) : "no child yet";
      print "$role\t$pid\t$age\t0\t$runs; argv not readable here, so its lock path is unverified\n";
    }
  }
'
HOLDER="${HOLDER:-wt:$(basename "${ROOT}")}"
POLL_S="${JULI_TESTLOCK_POLL_S:-30}"
TICK_S="${JULI_TESTLOCK_TICK_S:-1}"
YIELD_S="${JULI_TESTLOCK_MAX_YIELD_S:-900}"
QDIR="${LOCK}.queue"
TICKET=""
T0_EPOCH="$(date +%s)"
if mkdir -p "${QDIR}" 2>/dev/null \
  && printf 'pid=%s class=%s holder=%s started=%s cwd=%s cmd=%s\n' "$$" "${CLASS}" "${HOLDER}" \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${PWD}" "${CMD[*]}" >"${QDIR}/${T0_EPOCH}.$$" 2>/dev/null; then
  TICKET="${QDIR}/${T0_EPOCH}.$$"
fi
# shellcheck disable=SC2329  # invoked by trap
leave() { rm -rf "${TMPD}"; if [ -n "${TICKET}" ]; then rm -f "${TICKET}"; fi; }
trap leave EXIT
LPID=""  # a lockf waiting in the background (the head blocks in the kernel for the whole wait)
# shellcheck disable=SC2329  # invoked by trap
on_sig() {  # on_sig <rc>: leave the queue; a background lockf is stopped, its run ended first
  local inner t=0 g="${JULI_TESTLOCK_GRACE_S:-10}"
  if [ -n "${LPID}" ] && [ -e "${STARTED}" ]; then
    # We hold the lock in the background lockf, which (started async) ignores INT and QUIT, as
    # does the inner part. End the run as the base version did (round 2, F1): TERM the inner
    # part, which forwards TERM to the command's group, reaps it and exits; lockf then releases.
    inner="$(head -n 1 "${STARTED}" 2>/dev/null)"
    case "${inner}" in ''|*[!0-9]*) ;; *) kill -TERM "${inner}" 2>/dev/null ;; esac
    while [ "${t}" -lt $(((g + 5) * 5)) ] && kill -0 "${LPID}" 2>/dev/null; do sleep 0.2; t=$((t + 1)); done
    # Still there (a command that ignores TERM): TERM lockf; the watchdog sees the holder gone
    # and ends the command's group (TERM, grace, KILL).
    if kill -0 "${LPID}" 2>/dev/null; then kill -TERM "${LPID}" 2>/dev/null; fi
    wait "${LPID}" 2>/dev/null
  elif [ -n "${LPID}" ]; then
    kill "${LPID}" 2>/dev/null
  fi
  exit "$1"
}
trap 'on_sig 130' INT
trap 'on_sig 143' TERM
trap 'on_sig 129' HUP
trap 'on_sig 131' QUIT

queue_pos() {  # prints "position total" (1 1 when there is no queue)
  if [ -z "${TICKET}" ]; then echo "1 1"; return; fi
  perl -e "${QUEUE_PL}" -- "${QDIR}" "${TICKET##*/}" "${YIELD_S}" 2>/dev/null || echo "1 1"
}

who_holds() {  # one line: the holder note, or the raw lockf holder(s), plus raw lockf waiters
  local raw ours="" held="" heldu="" waiters="" nw=0 nu=0 role pid age ver txt f npid note=""
  # The holder note counts only while its pid is alive (round 2, F5): an inner part killed with
  # KILL leaves its note behind, and that note must not hide the raw lockf that holds the lock.
  if [ -s "${NOTE}" ]; then
    npid="$(sed -n 's/^pid=\([0-9]*\).*/\1/p' "${NOTE}" | head -n 1)"
    if [ -n "${npid}" ] && perl -e 'exit((kill(0, $ARGV[0]) || $!{EPERM}) ? 0 : 1)' -- "${npid}"; then
      note="$(head -n 1 "${NOTE}" | cut -c1-400)"
    fi
  fi
  if [ "$(uname -s)" = Darwin ]; then
    for f in "${QDIR}"/*.*; do [ -e "${f}" ] && ours="${ours} ${f##*.}"; done
    if [ -n "${note}" ]; then ours="${ours} ${npid}"; fi
    # shellcheck disable=SC2086  # a space-separated pid list
    raw="$(perl -e "${RAW_PL}" -- "${LOCK}" ${ours} 2>/dev/null)"
  fi
  while IFS="$(printf '\t')" read -r role pid age ver txt; do
    [ -n "${role}" ] || continue
    if [ "${role}" = holder ]; then
      if [ "${ver}" = 1 ]; then
        held="${held:+${held}; }raw lockf pid ${pid} (elapsed ${age}s, no holder note): ${txt}"
      else
        heldu="${heldu:+${heldu}; }a lockf pid ${pid} (elapsed ${age}s, ${txt})"
      fi
    elif [ "${ver}" = 1 ]; then
      nw=$((nw + 1)); [ "${nw}" -le 5 ] && waiters="${waiters:+${waiters}, }pid ${pid} ${age}s"
    else
      nu=$((nu + 1))
    fi
  done <<<"${raw}"
  if [ -n "${note}" ]; then
    printf '%s' "${note}"
  elif [ -n "${held}" ]; then
    printf '%s' "${held}"
  elif lockf -k -s -t 0 "${LOCK}" true; then
    printf '%s' "nobody right now (the lock is free; the head of the queue takes it next)"
  elif [ -n "${heldu}" ]; then  # a raw lockf in another session's sandbox: the best guess there is
    printf '%s' "${heldu}"
  else
    printf '%s' "an unknown process (no holder note and no raw lockf seen: a raw lockf run; if it is your own outer lockf, drop it: testlock takes the lock)"
  fi
  [ "${nw}" -gt 0 ] && printf '; raw lockf waiters on this lock: %s (%s)' "${nw}" "${waiters}"
  [ "${nu}" -gt 0 ] && printf '; %s other lockf waiter(s), lock unverified' "${nu}"
  return 0
}

S0=${SECONDS}
WAITED=0
TRIED=0
NEXT_SAY=0
POS=1
TOTAL=1
run_lockf() {  # run_lockf <timeout s>: one foreground lockf call that runs the inner part once it holds
  JULI_TESTLOCK_WAITER="$$" JULI_TESTLOCK_TICKET="${TICKET}" JULI_TESTLOCK_NOTE_HOLDER="${HOLDER}" JULI_TESTLOCK_NOTE_CLASS="${CLASS}" \
    lockf -k -s -t "$1" "${LOCK}" "${SELF}" --__inner "${STARTED}" "${NOTE}" "${MAX_S}" "${IDLE_S}" "${LOCK}" "${CMD[@]}"
}
after_lockf() {  # after_lockf <rc>: exit if the command ran or lockf failed; else it timed out
  [ -e "${STARTED}" ] && exit "$1"
  if [ "$1" -ne 75 ]; then
    echo "${PROG}: lockf failed on ${LOCK} (exit $1)" >&2
    exit "$1"
  fi
  TRIED=1
}
while :; do
  if [ -n "${LPID}" ] && [ -e "${STARTED}" ]; then  # we hold the lock: wait for the command
    while :; do
      wait "${LPID}"
      RC=$?
      kill -0 "${LPID}" 2>/dev/null || exit "${RC}"
    done
  fi
  if [ -n "${LPID}" ] && ! kill -0 "${LPID}" 2>/dev/null; then
    wait "${LPID}"
    RC=$?
    LPID=""
    after_lockf "${RC}"
  fi
  if [ -z "${LPID}" ]; then
    if [ -n "${TICKET}" ]; then touch -c "${TICKET}" 2>/dev/null; fi
    Q="$(queue_pos)"
    POS="${Q% *}" TOTAL="${Q#* }"
    WAITED=$((SECONDS - S0))
    if { [ "${TRIED}" -eq 1 ] || [ "${POS}" -ne 1 ]; } && [ "${WAITED}" -ge "${WAIT_S}" ]; then
      echo "${PROG}: GAVE UP waiting ${WAITED}s for ${LOCK} (queue position ${POS} of ${TOTAL}, holder $(who_holds))" >&2
      exit 75
    fi
    if [ "${POS}" -eq 1 ] && [ "${TRIED}" -eq 0 ]; then
      run_lockf 0  # a free lock is taken at once
      after_lockf $?
    elif [ "${POS}" -eq 1 ] && [ "${CLASS}" = prepush ] && [ "${WAITED}" -lt "${YIELD_S}" ]; then
      # A yielding prepush step polls (1 s in the kernel queue, then the back of it again), so
      # a targeted run that arrives meanwhile takes its place; after the max yield it blocks.
      STEP="${TICK_S}"
      [ $((WAITED + STEP)) -gt "${WAIT_S}" ] && STEP=$((WAIT_S - WAITED))
      run_lockf "${STEP}"
      after_lockf $?
    elif [ "${POS}" -eq 1 ]; then
      # The head blocks in the kernel for the rest of the wait: a 1 s poll re-enters the kernel's
      # wait at the back each time and loses every release to lockf calls blocked longer (seen
      # 2027-01-02: position 1 of 1 for 3600 s). In the background, so a signal is seen in a tick.
      # A simple command, not the function: $! must be lockf itself, so a signal can stop it.
      JULI_TESTLOCK_WAITER="$$" JULI_TESTLOCK_TICKET="${TICKET}" JULI_TESTLOCK_NOTE_HOLDER="${HOLDER}" JULI_TESTLOCK_NOTE_CLASS="${CLASS}" \
        lockf -k -s -t $((WAIT_S - WAITED)) "${LOCK}" "${SELF}" --__inner "${STARTED}" "${NOTE}" "${MAX_S}" "${IDLE_S}" "${LOCK}" "${CMD[@]}" &
      LPID=$!
    else
      sleep "${TICK_S}"
    fi
  else  # blocked in the kernel wait: keep the ticket fresh and the count current for the lines
    sleep "${TICK_S}"
    if [ ! -e "${STARTED}" ]; then
      if [ -n "${TICKET}" ]; then touch -c "${TICKET}" 2>/dev/null; fi
      Q="$(queue_pos)"
      POS="${Q% *}" TOTAL="${Q#* }"
    fi
  fi
  [ -n "${LPID}" ] && [ -e "${STARTED}" ] && continue
  WAITED=$((SECONDS - S0))
  if [ "${WAITED}" -ge "${NEXT_SAY}" ]; then
    echo "${PROG}: waiting for ${LOCK} (${WAITED}s, queue position ${POS} of ${TOTAL}, class ${CLASS}), held by: $(who_holds)" >&2
    NEXT_SAY=$((WAITED + POLL_S))
  fi
done
