"""run_tests.py [-j N] [TEST ...]: test_player in N worker processes (default: three per CPU: the tests mostly wait
on the player's real-time `wait` steps, ~2 CPUs busy at 30 workers on 10).
Each worker sets the class up once (its own temp dir) and takes tests one at a time, longest first, using the times
the last run saved in out/test-times.tsv. Prints failures in full, then the slowest tests. Exit 1 on any failure."""
import os, sys, time, unittest, tempfile, shutil, multiprocessing as mp, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
TIMES = os.path.join(HERE, 'out', 'test-times.tsv')
sys.path.insert(0, HERE)


def _init(tmp):
    os.chdir(HERE)
    import test_player
    test_player.T.setUpClass()                             # /tmp/tmpXXXXXXXX as before: tests tap card paths by name,
    open(os.path.join(tmp, str(os.getpid())), 'w').write(test_player.T.t)   # a longer one is cut short on screen


def _run(name):
    import test_player
    r = unittest.TestResult()
    t0 = time.time()
    try:
        test_player.T(name).run(r)
    except Exception:
        r.errors.append((name, traceback.format_exc()))
    bad = [tb if isinstance(tb, str) else str(tb) for _, tb in r.failures + r.errors]
    return name, time.time() - t0, bad, [why for _, why in r.skipped]


def main():
    args = sys.argv[1:]
    j = 3 * (os.cpu_count() or 4)
    if args[:1] == ['-j']:
        j, args = int(args[1]), args[2:]
    sys.path.insert(0, HERE)
    import test_player
    every = {n for n in dir(test_player.T) if n.startswith('test_')}
    names = args or sorted(every)
    known = {}
    if os.path.exists(TIMES):
        for line in open(TIMES):
            n, s = line.split('\t')
            if n in every: known[n] = float(s)              # a removed test's time goes
    names.sort(key=lambda n: -known.get(n, 60))             # unknown: assume slow, start early
    tmp = tempfile.mkdtemp()
    t0, fails, skips = time.time(), [], 0
    try:
        with mp.get_context('fork').Pool(min(j, len(names)), _init, (tmp,)) as pool:
            for n, secs, bad, sk in pool.imap_unordered(_run, names):
                known[n] = secs
                skips += bool(sk)
                print(f'{"FAIL" if bad else "ok  "} {secs:6.1f}s {n}', flush=True)
                fails += [(n, b) for b in bad]
    finally:
        for w in os.listdir(tmp):                          # each worker's class dir, then the list
            shutil.rmtree(open(os.path.join(tmp, w)).read(), ignore_errors=True)
        shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(os.path.dirname(TIMES), exist_ok=True)
    with open(TIMES, 'w') as f:
        f.writelines(f'{n}\t{s:.1f}\n' for n, s in sorted(known.items()))
    for n, b in fails:
        print(f'\n=== FAIL {n}\n{b}')
    print(f'\nRan {len(names)} tests in {time.time() - t0:.0f} s on {j} workers: '
          f'{len(fails)} failed, {skips} skipped. Slowest: ' +
          ', '.join(f'{n[5:]} {known[n]:.0f}s' for n in sorted(names, key=lambda n: -known[n])[:5]))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
