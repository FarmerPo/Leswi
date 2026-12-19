"""How the yard tests start headless Edge: on the graphics card when there is one, else on the CPU.

Measured 2026-11-08 (user: "md主要我还是a卡"; members' rounds spent up to two thirds of their time waiting on these
tests): every browser test drew the whole yard on the CPU (--disable-gpu, or SwiftShader), 327 s for the six files run
one at a time. ANGLE over Direct3D 11 uses any card (AMD, NVIDIA, Intel); without one, Chrome falls back to its software
renderer by itself, which --enable-unsafe-swiftshader keeps allowed, so the same flags work on every computer.

Also 2026-11-08: browser tests run straight with python -m unittest (as members do while working) left their copies in
the system temp folder whenever Edge still held a file at cleanup -- 2155 folders, 4.9 GB. Every test file that starts
Edge imports this, so from here on its process keeps all temp files (its own and the browsers') in one folder of its
own, removed when the process ends, again a moment later if a browser was still letting go.

2026-11-13 (user: yard runs kept stalling): three headless Edges at once on a bare data: page could all take the full
30 s, and each stalled one had started the first-run chores of a fresh profile -- a silent sign-in to the Windows
Microsoft account (identity_helper.exe, hundreds of oneauth log lines), ProfileImport, CollectionsDataManager. A test
profile is always fresh, so it did them every time. QUIET turns them off (the same feature names the app's own window
uses, memorynet/web.py EDGE_FLAGS, plus the background services a test page never needs); measured, Edge then starts
none of those processes and logs no sign-in.
"""
import atexit
import os
import shutil
import tempfile
import time

QUIET = ['--no-default-browser-check', '--disable-sync',
         '--disable-features=msImplicitSignin,msEdgeSyncConsent,msSigninPromo,msEdgeWelcomePage',  # only one may be given
         '--disable-component-update', '--disable-default-apps', '--disable-domain-reliability', '--metrics-recording-only',
         '--no-service-autorun', '--password-store=basic', '--disable-breakpad', '--disable-client-side-phishing-detection',
         '--disable-component-extensions-with-background-pages', '--edge-skip-compat-layer-relaunch']
if os.name == 'nt':
    HEADLESS = ['--headless=new', '--use-angle=d3d11', '--ignore-gpu-blocklist', '--enable-unsafe-swiftshader', *QUIET]
else:
    HEADLESS = ['--headless=new', '--enable-unsafe-swiftshader', *QUIET]

_ROOT = tempfile.mkdtemp(prefix='leswi-tests-')
os.environ['TEMP'] = os.environ['TMP'] = os.environ['TMPDIR'] = _ROOT
tempfile.tempdir = _ROOT


@atexit.register
def _clean():
    for _ in range(10):
        shutil.rmtree(_ROOT, ignore_errors=True)
        if not os.path.exists(_ROOT):
            return
        time.sleep(0.5)
