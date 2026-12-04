import os, subprocess, sys
command = [sys.executable, '-B', '-u', '-m', 'pytest', 'tests', '--headed', '-s', '-vv', '--tb=long', '--durations=10', '--maxfail=0', '-p', 'no:cacheprovider']
with open('regression-test.log', 'wb') as log:
    def emit(message):
        chunk = (message + chr(10)).encode('utf-8')
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
        log.write(chunk)
        log.flush()
    def run(marker):
        child = subprocess.Popen(command + ['-m', marker], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            while True:
                chunk = os.read(child.stdout.fileno(), 4096)
                if not chunk:
                    break
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                log.write(chunk)
                log.flush()
            return child.wait()
        except KeyboardInterrupt:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait()
            return 2
        finally:
            child.stdout.close()
    emit('Phase 1 - Standard regression')
    first = run('not explicit_playwright')
    emit('Phase 1 exit code: ' + str(first))
    if first == 2:
        sys.exit(first)
    emit('Phase 2 - Explicit Playwright regression')
    emit('Verify development credits. If needed, run run-app-add-2-credits.bat in another CMD window.')
    try:
        input('Press Enter to continue: ')
    except (KeyboardInterrupt, EOFError):
        sys.exit(2)
    second = run('explicit_playwright')
    emit('Phase 2 exit code: ' + str(second))
    sys.exit(second or first)
