r"""Create a CDP Chrome launcher or install a separate Chrome for Testing.

The `connect` and extension transports drive your everyday browser. When you want a separate browser that holds only the logins you choose for automation, run `fastcdp-setup` to create a dedicated "CDP Chrome" launcher targeting `--remote-debugging-port` and its own profile directory for `CDP.remote()`.

On macOS, `fastcdp-setup` builds a native Mach-O app bundle in `/Applications` (falling back to `~/Applications` if `/Applications` is not writable) with a full-resolution icon, ad-hoc signature, and LaunchServices and Spotlight registration. On launch, the wrapper maintains a versioned APFS clone of Chrome in `~/.cache/fastcdp/mac-apps` with the custom icon applied so Chrome's code signature and passkey entitlements stay intact across updates. On Linux it writes a `.desktop` entry and `hicolor` icon under `~/.local/share`. On Windows it creates a Start Menu `.lnk` shortcut with an `.ico` icon next to the profile.

Disposable `CDP.testing()` sessions use a separately downloaded Chrome for Testing managed by `fastcdp-setup --install stable`. Installing a version updates `~/.cache/fastcdp/chrome-for-testing` (or `FASTCDP_TESTING_DIR` when set) without changing any desktop launcher or browser profile.
"""
# - order: 2
# - title: Browser setup

import json, plistlib, platform, shutil, subprocess, httpx
from importlib.resources import files
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fastcore.script import call_parse
from fastcore.utils import *

__all__ = ['chrome_path', 'testing_chrome', 'install_chrome', 'main']

"""## Platform launchers

Find Chrome and build an OS-native launcher with a dedicated profile and remote debugging port.
"""


def chrome_path():
    "Find the installed Chrome (or Chromium) executable."
    sys = platform.system()
    if sys == 'Darwin': return Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    if sys == 'Windows':
        cands = [Path(os.environ.get(v, ''))/'Google/Chrome/Application/chrome.exe'
            for v in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA')]
        if (p := first(cands, Path.is_file)): return p
        raise FileNotFoundError('chrome.exe not found')
    for n in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'):
        if (p := shutil.which(n)): return Path(p)
    raise FileNotFoundError('chrome not found on PATH')


_LSREGISTER = Path('/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister')

_MAC_LAUNCHER_M = r'''
#import <AppKit/AppKit.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int has_arg(int argc, char **argv, const char *p) {
    size_t n = strlen(p);
    int pfx = n > 0 && p[n - 1] == '=';
    for (int i = 1; i < argc; i++)
        if (pfx ? strncmp(argv[i], p, n) == 0 : strcmp(argv[i], p) == 0) return 1;
    return 0;
}

static void apply_icon(NSString *appPath, NSString *ic) {
    NSImage *img = ic ? [[NSImage alloc] initWithContentsOfFile:ic] : nil;
    if (img) [[NSWorkspace sharedWorkspace] setIcon:img forFile:appPath options:0];
}

static int needs_icon(NSString *appPath, NSString *ic) {
    struct stat dst, src;
    NSString *dstPath = [appPath stringByAppendingPathComponent:@"Icon\r"];
    if (stat(dstPath.fileSystemRepresentation, &dst) != 0) return 1;
    return ic && stat(ic.fileSystemRepresentation, &src) == 0 && src.st_mtime > dst.st_mtime;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        NSFileManager *fm = [NSFileManager defaultManager];
        NSString *srcApp = @(SRC_APP);
        NSString *appName = srcApp.lastPathComponent;
        NSString *ic = [[NSBundle mainBundle] pathForResource:@"icon" ofType:@"icns"];
        NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:[srcApp stringByAppendingPathComponent:@"Contents/Info.plist"]];
        NSString *ver = [info[@"CFBundleShortVersionString"] description] ?: [info[@"CFBundleVersion"] description] ?: @"current";
        ver = [ver stringByReplacingOccurrencesOfString:@"/" withString:@"-"];
        NSString *cacheRoot = @(CACHE_ROOT);
        NSString *verDir = [cacheRoot stringByAppendingPathComponent:ver];
        NSString *cloneApp = [verDir stringByAppendingPathComponent:appName];
        NSString *exePath = [[cloneApp stringByAppendingPathComponent:@"Contents/MacOS"] stringByAppendingPathComponent:@(TARGET_EXE)];

        if (![fm isExecutableFileAtPath:exePath]) {
            [fm createDirectoryAtPath:cacheRoot withIntermediateDirectories:YES attributes:nil error:nil];
            NSString *noindex = [cacheRoot stringByAppendingPathComponent:@".metadata_never_index"];
            if (![fm fileExistsAtPath:noindex]) [fm createFileAtPath:noindex contents:nil attributes:nil];
            NSString *tmpDir = [cacheRoot stringByAppendingPathComponent:[NSString stringWithFormat:@".tmp-%d", getpid()]];
            NSString *tmpApp = [tmpDir stringByAppendingPathComponent:appName];
            [fm removeItemAtPath:tmpDir error:nil];
            [fm createDirectoryAtPath:tmpDir withIntermediateDirectories:YES attributes:nil error:nil];
            if (![fm copyItemAtPath:srcApp toPath:tmpApp error:nil]) {
                [fm removeItemAtPath:tmpDir error:nil];
                return 1;
            }
            apply_icon(tmpApp, ic);
            if (![fm moveItemAtPath:tmpDir toPath:verDir error:nil]) {
                if (![fm isExecutableFileAtPath:exePath]) {
                    [fm removeItemAtPath:verDir error:nil];
                    [fm moveItemAtPath:tmpDir toPath:verDir error:nil];
                }
                [fm removeItemAtPath:tmpDir error:nil];
            }

            NSMutableSet *active = [NSMutableSet set];
            for (NSRunningApplication *a in [[NSWorkspace sharedWorkspace] runningApplications])
                if (a.bundleURL) [active addObject:a.bundleURL.URLByResolvingSymlinksInPath.path];
            for (NSString *entry in [fm contentsOfDirectoryAtPath:cacheRoot error:nil]) {
                if ([entry hasPrefix:@"."] || [entry isEqualToString:ver]) continue;
                NSString *oldDir = [cacheRoot stringByAppendingPathComponent:entry];
                NSString *oldApp = [NSURL fileURLWithPath:[oldDir stringByAppendingPathComponent:appName]].URLByResolvingSymlinksInPath.path;
                if (![active containsObject:oldApp]) [fm removeItemAtPath:oldDir error:nil];
            }
        } else if (needs_icon(cloneApp, ic)) {
            apply_icon(cloneApp, ic);
        }

        const char *target = strdup(exePath.fileSystemRepresentation);
        char **nargv = calloc((size_t)argc + 8, sizeof(char *));
        if (!target || !nargv) return 1;
        int k = 0;
        nargv[k++] = (char *)target;
        if (!has_arg(argc, argv, "--remote-debugging-port=")) nargv[k++] = (char *)PORT_FLAG;
        if (!has_arg(argc, argv, "--user-data-dir=")) nargv[k++] = (char *)PROFILE_FLAG;
        if (!has_arg(argc, argv, "--no-first-run")) nargv[k++] = "--no-first-run";
        if (!has_arg(argc, argv, "--no-default-browser-check")) nargv[k++] = "--no-default-browser-check";
        for (int i = 1; i < argc; i++) nargv[k++] = argv[i];
        execv(target, nargv);
        return 1;
    }
}
'''


def _ident(name): return re.sub(r'\W+', '-', name.lower()).strip('-')
def _cstr(s): return json.dumps(str(s), ensure_ascii=False)
def _mac_dest(): return Path('/Applications') if os.access('/Applications', os.W_OK) else Path.home()/'Applications'


def _mac_app(chrome, name, port, profile, dest, register=True):
    """Build a native macOS `.app` launcher that auto-syncs an APFS clone of `chrome`'s `.app` with our icon.

    ```{python}
    if platform.system() == 'Darwin' and chrome_path().is_file():
        with TemporaryDirectory(prefix='fastcdp-test-') as td:
            app = _mac_app(chrome_path(), 'CDP Chrome', 9223, Path(td)/'prof', Path(td), register=False)
            info = plistlib.loads((app/'Contents/Info.plist').read_bytes())
            assert info['CFBundleIdentifier'] == 'ai.answer.fastcdp.cdp-chrome'
            assert info['CFBundleShortVersionString']
            assert (app/'Contents/Resources/icon.icns').is_file()
            assert (app/'Contents/MacOS'/info['CFBundleExecutable']).is_file()
            subprocess.run(['codesign', '--verify', '--strict', app], check=True, capture_output=True)
    ```
    """
    chrome = Path(chrome).resolve()
    src_app = chrome.parents[2]
    if src_app.suffix != '.app' or not src_app.is_dir(): raise ValueError(f'Expected an executable inside a .app bundle, got {chrome}')
    if subprocess.run(['xcode-select', '-p'], capture_output=True).returncode != 0:
        raise RuntimeError('Xcode Command Line Tools are required on macOS (run: xcode-select --install)')
    profile = Path(profile).expanduser().resolve()
    dest = Path(dest).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    ident = _ident(name) or 'cdp-chrome'
    cache = (Path.home()/'.cache/fastcdp/mac-apps'/ident).resolve()
    src_plist = src_app/'Contents/Info.plist'
    src_info = plistlib.loads(src_plist.read_bytes()) if src_plist.is_file() else {}
    app = dest/f'{name}.app'
    with TemporaryDirectory(prefix='.fastcdp-', dir=dest) as tmp:
        tmp = Path(tmp)
        tmp_app = tmp/f'{name}.app'
        (tmp_app/'Contents/MacOS').mkdir(parents=True)
        (tmp_app/'Contents/Resources').mkdir(parents=True)
        src_m = tmp/'launch.m'
        defs = rf'''static const char *SRC_APP = {_cstr(src_app)};
static const char *TARGET_EXE = {_cstr(chrome.name)};
static const char *CACHE_ROOT = {_cstr(cache)};
static const char *PORT_FLAG = {_cstr(f'--remote-debugging-port={port}')};
static const char *PROFILE_FLAG = {_cstr(f'--user-data-dir={profile}')};
'''
        src_m.write_text(defs + _MAC_LAUNCHER_M)
        subprocess.run(['/usr/bin/clang', '-O2', '-Wall', '-Wextra', '-fobjc-arc', '-framework', 'AppKit',
            src_m, '-o', tmp_app/'Contents/MacOS'/ident], check=True)
        shutil.copy(files('fastcdp')/'icons/cdp-chrome.icns', tmp_app/'Contents/Resources/icon.icns')
        plist = dict(CFBundleIdentifier=f'ai.answer.fastcdp.{ident}', CFBundleName=name, CFBundleDisplayName=name,
            CFBundleExecutable=ident, CFBundleIconFile='icon.icns', CFBundlePackageType='APPL', CFBundleSignature='????',
            CFBundleInfoDictionaryVersion='6.0', CFBundleShortVersionString=src_info.get('CFBundleShortVersionString', '1.0'),
            CFBundleVersion=src_info.get('CFBundleVersion', '1.0'),
            LSMinimumSystemVersion=src_info.get('LSMinimumSystemVersion', '12.0'), NSHighResolutionCapable=True)
        (tmp_app/'Contents/Info.plist').write_bytes(plistlib.dumps(plist))
        (tmp_app/'Contents/PkgInfo').write_bytes(b'APPL????')
        subprocess.run(['codesign', '--force', '--sign', '-', tmp_app], check=True, capture_output=True)
        if app.exists(): shutil.rmtree(app)
        tmp_app.rename(app)
    os.utime(app, None)
    if register:
        if _LSREGISTER.is_file(): subprocess.run([_LSREGISTER, '-f', app], check=False, capture_output=True)
        if shutil.which('mdimport'): subprocess.run(['mdimport', app], check=False, capture_output=True)
    return app


def _linux_app(chrome, name, port, profile, dest):
    ic = dest/'icons/hicolor/256x256/apps/cdp-chrome.png'
    ic.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(files('fastcdp')/'icons/cdp-chrome.png', ic)
    desk = dest/'applications'/f'{_ident(name)}.desktop'
    desk.parent.mkdir(parents=True, exist_ok=True)
    desk.write_text(rf'''[Desktop Entry]
Type=Application
Name={name}
Exec="{chrome}" --remote-debugging-port={port} --user-data-dir="{profile}" --no-first-run --no-default-browser-check
Icon=cdp-chrome
Terminal=false
Categories=Development;
''')
    return desk


def _win_app(chrome, name, port, profile, dest):
    ic = Path(profile)/'cdp-chrome.ico'
    ic.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(files('fastcdp')/'icons/cdp-chrome.ico', ic)
    dest.mkdir(parents=True, exist_ok=True)
    lnk = dest/f'{name}.lnk'
    ps = rf'''$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}')
$s.TargetPath = '{chrome}'
$s.Arguments = '--remote-debugging-port={port} --user-data-dir="{profile}" --no-first-run --no-default-browser-check'
$s.IconLocation = '{ic}'
$s.Save()'''
    subprocess.run(['powershell', '-NoProfile', '-Command', ps], check=True)
    return lnk


"""## Chrome for Testing

Download and locate versioned Chrome for Testing builds under `~/.cache/fastcdp/chrome-for-testing` (or `FASTCDP_TESTING_DIR` when set). Google's [download manifests](https://github.com/GoogleChromeLabs/chrome-for-testing#json-api-endpoints) publish native archives by release channel and exact version. Runtime lookup through `testing_chrome` is offline and does not consult `FASTCDP_CHROME`.
"""

_CFT = 'https://googlechromelabs.github.io/chrome-for-testing'


def _testing_platform():
    sys,arch = platform.system(),platform.machine().lower()
    plats = dict(Darwin=dict(arm64='mac-arm64', x86_64='mac-x64'), Linux=dict(aarch64='linux-arm64', arm64='linux-arm64', x86_64='linux64'),
        Windows=dict(amd64='win64', x86='win32'))
    if (p := plats.get(sys, {}).get(arch)): return p
    raise RuntimeError(f'Unsupported Chrome for Testing platform: {sys} {arch}')


def _testing_root():
    """Base platform directory for Chrome for Testing (`$FASTCDP_TESTING_DIR` overrides).

    ```{python}
    from fastcore.test import test_eq
    with modified_env(FASTCDP_TESTING_DIR='/opt/fastcdp/chrome-for-testing'):
        test_eq(_testing_root(), Path('/opt/fastcdp/chrome-for-testing')/_testing_platform())
    ```
    """
    base = Path(d).expanduser() if (d := os.environ.get('FASTCDP_TESTING_DIR')) else Path.home()/'.cache/fastcdp/chrome-for-testing'
    return base/_testing_platform()


def _testing_exe():
    plat = _testing_platform()
    exe = 'Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing' if plat.startswith('mac-') else (
        'chrome.exe' if plat.startswith('win') else 'chrome')
    return Path(f'chrome-{plat}')/exe


def _chrome_version(version):
    """Validate an exact four-part Chrome version string.

    ```{python}
    from fastcore.test import test_eq, expect_fail
    test_eq(_chrome_version('139.0.7258.66'), '139.0.7258.66')
    with expect_fail(ValueError, contains='exact Chrome version'): _chrome_version('stable')
    ```
    """
    if not re.fullmatch(r'\d+\.\d+\.\d+\.\d+', version): raise ValueError(f'Expected an exact Chrome version, got {version!r}')
    return version


def testing_chrome(
    version:str=None, # Exact four-part version; uses the last installed version when None
):
    "Return the executable path for an installed Chrome for Testing without downloading or falling back to regular Chrome."
    root = _testing_root()
    if version is None and (root/'current').is_file(): version = (root/'current').read_text().strip()
    if version is not None:
        chrome = root/_chrome_version(version)/_testing_exe()
        if chrome.is_file(): return chrome
    raise FileNotFoundError(f'Chrome for Testing is not installed; run fastcdp-setup --install {version or "stable"}')


def _extract_chrome(archive, dest):
    # ditto preserves macOS framework symlinks and executable permissions.
    if platform.system() == 'Darwin': return subprocess.run(['ditto', '-x', '-k', archive, dest], check=True)
    with ZipFile(archive) as z:
        z.extractall(dest)
        if platform.system() != 'Windows':
            for info in z.infolist():
                if (mode := info.external_attr >> 16 & 0o777): (dest/info.filename).chmod(mode)


def _chrome_deps(chrome):
    if platform.system() != 'Linux': return
    deps = (chrome.parent/'deb.deps').read_text().splitlines()
    cmd = ([] if os.geteuid() == 0 else ['sudo']) + ['apt-get']
    subprocess.run(cmd + ['update'], check=True)
    subprocess.run(cmd + ['satisfy', '-y', '--no-install-recommends'] + [d for d in deps if d.strip()], check=True)


def install_chrome(
    version:str='stable', # Release channel or exact four-part version
    with_deps:bool=False, # Also install Linux system dependencies using apt-get (and sudo if needed)
):
    """Download and select Chrome for Testing without changing desktop launchers or profiles.

    On macOS, `ditto` preserves framework symlinks and executable permissions without sudo. On Debian or Ubuntu, pass `with_deps=True` to install system packages listed in the archive's `deb.deps`.

    ```{python}
    #| hide
    if (_testing_root()/'current').is_file():
        ver = (_testing_root()/'current').read_text().strip()
        test_eq(install_chrome(ver), testing_chrome())
    ```
    """
    channel = version.title() if version.lower() in ('stable', 'beta', 'dev', 'canary') else None
    if not channel: _chrome_version(version)
    root = _testing_root()
    root.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=60, follow_redirects=True) as client, TemporaryDirectory(prefix='.install-', dir=root) as tmp:
        if channel or not (root/version/_testing_exe()).is_file():
            manifest = 'last-known-good-versions-with-downloads' if channel else version
            response = client.get(f'{_CFT}/{manifest}.json')
            response.raise_for_status()
            release = response.json()
            if channel: release = release['channels'][channel]
            version = _chrome_version(release['version'])
            asset = first(a for a in release['downloads']['chrome'] if a['platform'] == _testing_platform())
            if not asset: raise RuntimeError(f'Chrome {version} has no {_testing_platform()} build')
            dest = root/version
            if not (dest/_testing_exe()).is_file():
                archive,unpacked = Path(tmp)/'chrome.zip',Path(tmp)/'unpacked'
                with client.stream('GET', asset['url']) as response, archive.open('wb') as f:
                    response.raise_for_status()
                    for chunk in response.iter_bytes(): f.write(chunk)
                _extract_chrome(archive, unpacked)
                if not (unpacked/_testing_exe()).is_file(): raise RuntimeError('Chrome archive has no browser executable')
                unpacked.rename(dest)
        chrome = root/version/_testing_exe()
        if with_deps: _chrome_deps(chrome)
        selected = Path(tmp)/'current'
        selected.write_text(version)
        selected.replace(root/'current')
    return chrome


"""## CLI entry point

`fastcdp-setup` defaults to port 9223 to match `CDP.remote()` and avoid colliding with everyday Chrome debugging on port 9222.
"""


@call_parse
def main(
    port:int=9223, # Debug port (`CDP.remote`'s default; 9222 would clash with the everyday browser's built-in debugging)
    profile:str=None, # Chrome profile dir (default: `~/.cache/fastcdp/cdp-chrome`)
    name:str='CDP Chrome', # Launcher name
    install:str=None, # Install Chrome for Testing instead of a launcher: stable, beta, dev, canary, or exact version
    with_deps:bool=False, # Also install Linux dependencies (requires --install; may invoke sudo)
    dest:str=None, # Destination directory (default: `/Applications` or `~/Applications` on macOS, `~/.local/share` on Linux, Start Menu on Windows)
):
    "Create the CDP Chrome launcher, or use `--install` to provision a separate Chrome for Testing."
    if install:
        res = install_chrome(install, with_deps=with_deps)
        print(res)
        return
    if with_deps: raise ValueError('--with-deps requires --install')
    profile = (Path(profile).expanduser() if profile else Path.home()/'.cache/fastcdp/cdp-chrome').resolve()
    dest = Path(dest).expanduser() if dest else None
    sys = platform.system()
    if sys == 'Darwin': res = _mac_app(chrome_path(), name, port, profile, dest or _mac_dest())
    elif sys == 'Linux': res = _linux_app(chrome_path(), name, port, profile, dest or Path.home()/'.local/share')
    elif sys == 'Windows':
        res = _win_app(chrome_path(), name, port, profile, dest or Path(os.environ['APPDATA'])/'Microsoft/Windows/Start Menu/Programs')
    else: raise RuntimeError(f'Unsupported OS: {sys}')
    print(f'Created {res}\nConnect with: cdp = await CDP.remote({port})')
