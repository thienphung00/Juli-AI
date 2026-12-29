#!/usr/bin/env bash
# fasttrack/bin/testlock.sh [--full] [--max-s N] [--idle-s N] [--lock PATH] [--wait-s N] -- <command...>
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
# - Otherwise the command's exit code passes through. stdin is /dev/null (the command is not in
#   the terminal's foreground group). bash 3.2 compatible: no mapfile, no associative arrays.
set -u

PROG="testlock"
usage() {
  echo "usage: fasttrack/bin/testlock.sh [--full] [--max-s N] [--idle-s N] [--lock PATH] [--wait-s N] -- <command...>" >&2
  exit 2
}

# ---- inner mode: runs under lockf, holds the lock while the command runs ---------------------
if [ "${1:-}" = "--__inner" ]; then
  shift
  STARTED="$1" NOTE="$2" MAX_S="$3" IDLE_S="$4" HELD="$5"
  shift 5
  : >"${STARTED}"
  export JULI_TESTLOCK_HELD="${HELD}"  # a nested testlock on this lock must not wait for us
  # The pids the lock depends on. Under lockf: lockf (our parent; it holds the lock) and us.
  # Nested (HELD or ancestor mode): the outer chain we inherited, then us. A nested run trusts
  # HELD only while every one is alive, and the watchdog ends the group when one is gone.
  if [ "${NOTE}" = "-" ]; then HOLDERS="${JULI_TESTLOCK_HELD_PIDS:-} $$"; else HOLDERS="${PPID} $$"; fi
  HOLDERS="${HOLDERS# }"
  export JULI_TESTLOCK_HELD_PIDS="${HOLDERS}"
  GRACE_S="${JULI_TESTLOCK_GRACE_S:-10}"
  FLAG="${STARTED}.timeout"
  [ "${NOTE}" = "-" ] || printf 'pid=%s started=%s cwd=%s cmd=%s\n' "$$" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${PWD}" "$*" >"${NOTE}"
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
    perl -e 'setpgrp(0, 0); $ENV{JULI_TESTLOCK_HELD_PG} = $$; exec { $ARGV[0] } @ARGV or die "testlock: cannot run $ARGV[0]: $!\n"' \
      -- "$@" </dev/null >"${OUTF}" 2>"${ERRF}" &
    CHILD=$!
    echo "${CHILD}" >"${PGF}"
  else
    # The command leads its own process group (perl setpgrp), so the cap can kill all of it.
    perl -e 'setpgrp(0, 0); $ENV{JULI_TESTLOCK_HELD_PG} = $$; exec { $ARGV[0] } @ARGV or die "testlock: cannot run $ARGV[0]: $!\n"' \
      -- "$@" </dev/null &
    CHILD=$!
  fi
  # Watchdog in its own process group: it outlives a kill of this session's group (a TaskStop,
  # a KILL). Besides the wall cap it watches the lock holders: if this inner part dies (our pid
  # is no longer its parent) or another pid in HOLDERS is gone (lockf TERMed or KILLed), the lock
  # is free or about to be, so it ends the command's group at once: TERM, grace, KILL.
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
while [ $# -gt 0 ]; do
  case "$1" in
    --full) FULL=1; shift ;;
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
case "${MAX_S}" in ''|*[!0-9]*) echo "${PROG}: --max-s needs whole seconds" >&2; exit 2 ;; esac
case "${IDLE_S}" in ''|*[!0-9]*) echo "${PROG}: --idle-s needs whole seconds" >&2; exit 2 ;; esac
case "${WAIT_S}" in ''|*[!0-9]*) echo "${PROG}: --wait-s needs whole seconds" >&2; exit 2 ;; esac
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
POLL_S="${JULI_TESTLOCK_POLL_S:-30}"
WAITED=0
STEP=0
while :; do
  lockf -k -s -t "${STEP}" "${LOCK}" "${SELF}" --__inner "${STARTED}" "${NOTE}" "${MAX_S}" "${IDLE_S}" "${LOCK}" "${CMD[@]}"
  RC=$?
  [ -e "${STARTED}" ] && exit "${RC}"
  if [ "${RC}" -ne 75 ]; then
    echo "${PROG}: lockf failed on ${LOCK} (exit ${RC})" >&2
    exit "${RC}"
  fi
  WAITED=$((WAITED + STEP))
  if [ "${WAITED}" -ge "${WAIT_S}" ]; then
    echo "${PROG}: gave up after ${WAITED}s waiting for ${LOCK}" >&2
    exit 75
  fi
  if [ -s "${NOTE}" ]; then
    echo "${PROG}: waiting for ${LOCK} (${WAITED}s), held by: $(head -c 400 "${NOTE}")" >&2
  else
    echo "${PROG}: waiting for ${LOCK} (${WAITED}s), held by an unknown process (no holder note: a raw lockf run; if it is your own outer lockf, drop it: testlock takes the lock)" >&2
  fi
  STEP="${POLL_S}"
  [ $((WAITED + STEP)) -gt "${WAIT_S}" ] && STEP=$((WAIT_S - WAITED))
done
