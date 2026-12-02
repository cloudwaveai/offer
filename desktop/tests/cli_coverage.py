"""Measure CLI statement coverage with the standard library; no new dependency.

Run: py -3.13 -m desktop.tests.cli_coverage
Console launch adapters are exercised by subprocess tests, not measured here.
"""
from pathlib import Path
import sys
import threading
import trace
import unittest


def run_tests():
    suite = unittest.defaultTestLoader.loadTestsFromNames([
        'desktop.tests.test_cli', 'desktop.tests.test_cli_integration', 'desktop.tests.test_cli_access'])
    return unittest.TextTestRunner(verbosity=0).run(suite)


def main():
    root = Path(__file__).resolve().parents[1] / 'cli'
    tracer = trace.Trace(count=True, trace=False)
    # trace's default ignore cache uses basenames; third-party client.py/parser.py
    # would otherwise hide our same-named modules. Filter by actual directory.
    source_files = {str(path) for path in root.glob('*.py')}
    tracer.ignore.names = lambda filename, _name: filename not in source_files
    threading.settrace(tracer.globaltrace)
    try:
        result = tracer.runfunc(run_tests)
    finally:
        threading.settrace(None)
    counts = tracer.results().counts
    passed = result.wasSuccessful()
    for path in sorted(root.glob('*.py')):
        if path.name == '__main__.py':
            continue
        # Python 3.13 may include a None line marker for generated code.
        executable = {line for line in trace._find_executable_linenos(str(path)) if isinstance(line, int) and line > 0}
        hit = {line for (filename, line), count in counts.items() if count and Path(filename).resolve() == path.resolve()}
        covered = len(executable & hit)
        ratio = covered / len(executable)
        print(f'{path.name}: {covered}/{len(executable)} = {ratio:.1%}')
        if ratio < .8:
            print(f'Missing: {sorted(executable - hit)}')
            passed = False
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
