import os, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, '/opt/dafeiyu-base')
from docker import fence
from platforms import linux
os.umask(0o022)
def run(args, deadline, folder):
    if 'ffmpeg' in args[0]:
        for i in reversed([i for i, a in enumerate(args) if a == '-i']):
            args[i:i] = ['-max_pixels', '32000000', '-protocol_whitelist', 'file']
    t = time.time()
    r = subprocess.run(args, capture_output=True, timeout=linux._remaining(deadline), env=linux._env(folder), cwd=str(folder), stdin=subprocess.DEVNULL)
    if r.returncode or time.time()-t > 3:
        print('RC', r.returncode, round(time.time()-t, 1), args[0], r.stderr[-1500:].decode('utf8', 'replace'), flush=True)
    r.check_returncode()
    return r
linux._run = run
bad = 0
for i in range(60):
    d = Path(tempfile.mkdtemp()); f = d/'a.webp'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc=s=64x48:r=4', '-t', '1', str(f)], check=True)
    data = f.read_bytes()
    pid = os.fork()
    if not pid:
        fence.preexec_for('media', with_limits=False, media_limits=True)()
        g = linux._grid('ffmpeg', Path(tempfile.mkdtemp()), data, time.monotonic()+15)
        if not g: print('EMPTY', i, len(data), data.count(b'ANMF'), data[12:21], flush=True)
        os._exit(0 if g else 1)
    bad += os.waitpid(pid, 0)[1] != 0
print('bad', bad, 'of 60')
