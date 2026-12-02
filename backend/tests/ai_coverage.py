"""Statement coverage for the AI transport/PDF summary modules; no reports or data written.

Run from backend: py -3.13 -m tests.ai_coverage
Existing CRUD/routes are verified by the complete backend and desktop integration suites.
"""
from pathlib import Path
import threading
import trace
import unittest


def run_tests():
    suite = unittest.defaultTestLoader.loadTestsFromNames([
        'tests.test_ai_client', 'tests.test_pdf_summary', 'tests.test_summary_queue', 'tests.test_ai_prompts'])
    return unittest.TextTestRunner(verbosity=0).run(suite)


def main():
    root = Path(__file__).resolve().parents[1] / 'app'
    paths = {str(root / name) for name in ('ai_client.py', 'ai_providers.py', 'ai_prompts.py', 'pdf_input.py', 'summarize.py', 'summary_queue.py')}
    tracer = trace.Trace(count=True, trace=False)
    tracer.ignore.names = lambda filename, _name: filename not in paths
    threading.settrace(tracer.globaltrace)
    try:
        result = tracer.runfunc(run_tests)
    finally:
        threading.settrace(None)
    counts = tracer.results().counts
    passed = result.wasSuccessful()
    for filename in sorted(paths):
        executable = {line for line in trace._find_executable_linenos(filename) if isinstance(line, int) and line > 0}
        hit = {line for (path, line), count in counts.items() if path == filename and count}
        ratio = len(executable & hit) / len(executable)
        print(f'{Path(filename).name}: {len(executable & hit)}/{len(executable)} = {ratio:.1%}')
        if ratio < .8:
            print(f'Missing: {sorted(executable - hit)}')
            passed = False
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
