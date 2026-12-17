#!/usr/bin/env python3
"""Mac Ready order and fail-closed regressions. No daemon, credentials or live connections."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().with_name("agpc-ready-mac.sh")
TEXT = SOURCE.read_text()
BOUNDARY = 'work=$(/usr/bin/mktemp -d "$' + '{TMPDIR:-/tmp}/agpc-mac.XXXXXXXX")'

# Replace only in a private test copy. Do not add any override to the shipped CLI.
STUBS = r'''
record() { printf '%s\n' "$1" >> "$FIX/trace"; }
mock_id() {
    case "$1" in -u) echo 501 ;; -un) echo fixture ;; *) return 1 ;; esac
}
mock_launchctl() {
    [[ "$1" == print ]] || exit 99
    case "$2" in
        system/com.openssh.sshd)
            record remote-login
            [[ "$SCENARIO" != disabled ]] || return 1
            if [[ "$SCENARIO" == wrong-job ]]; then
                echo 'path = /Library/LaunchDaemons/ssh.plist'
            else
                echo '    path = /System/Library/LaunchDaemons/ssh.plist'
            fi
            echo 'state = not running' ;;
        gui/501)
            record gui
            [[ "$SCENARIO" != no-gui ]] ;;
        gui/501/com.ypcloud.agpc.uchatd)
            record uchat-job
            case "$SCENARIO" in
                uchat-failed) return 113 ;;
                stopped) echo 'state = not running'; return ;;
                wrong-program) echo 'program = /usr/bin/false' ;;
                *) echo 'program = /usr/bin/true' ;;
            esac
            echo 'state = running'
            if [[ "$SCENARIO" != no-pid ]]; then echo 'pid = 321'; fi ;;
        system/com.agpc.mote-proxy)
            record proxy
            [[ "$SCENARIO" != no-proxy ]] || return 1
            echo 'state = running' ;;
        *) exit 99 ;;
    esac
}
mock_ssh() {
    record login
    [[ "$1" == -nT && "$*" == *" -l fixture "*" 127.0.0.1 /usr/bin/id -u && /usr/bin/id -un" ]] || return 98
    # Exercise the actual OpenSSH parser offline. This invocation cannot authenticate.
    /usr/bin/ssh -G -F "$FIX/client.conf" "$@" > "$FIX/ssh-effective" || return 1
    case "$SCENARIO" in
        denied) printf '501\nfixture\n'; return 255 ;;
        wrong-user) printf '502\nfixture\n' ;;
        wrong-name) printf '501\nsomebody-else\n' ;;
        uid-only) echo 501 ;;
        no-output) return 0 ;;
        *) printf '501\nfixture\n' ;;
    esac
}
mock_stat() {
    case "$3" in
        *.pub) echo 0:644 ;;
        *) echo 0:755 ;;
    esac
}
'''
MOTE = r'''#!/bin/bash
if [[ "$*" == '--known-hosts local.mote 22' ]]; then
    echo resolve >> "$FIX/trace"
    case "$SCENARIO" in
        unregistered) exit 1 ;;
        wrong-key) echo 'local.mote ssh-ed25519 BAD'; exit 0 ;;
        changed-key) if [[ -e "$FIX/looked" ]]; then echo 'local.mote ssh-ed25519 NEW'; exit 0; fi ;;
    esac
    : > "$FIX/looked"
    echo 'local.mote ssh-ed25519 EXAMPLE'
    exit 0
fi
[[ "$*" == '-l fixture local.mote -- /usr/bin/id -u && /usr/bin/id -un' ]] || exit 90
echo mote-login >> "$FIX/trace"
case "$SCENARIO" in
    mote-denied) exit 255 ;;
    bad-mote-uid) printf '502\nfixture\n' ;;
    bad-mote-name) printf '501\nother\n' ;;
    *) printf '501\nfixture\n' ;;
esac
'''
FINISH = 'for ((i=0; i<90; i++)); do'
LAYERS = r'''
# Stand in for the GUI payload and installer only. Keep the production final
# proxy gate, SSH re-check, owner config parser, job check and failure receipts.
record payload-boundary
[[ "$SCENARIO" != payload-failed ]] || exit 41
support="$FIX"
managed_guest=
mock_guest() {
    record guest-ssh
    [[ "$*" == *" true" ]] || return 255
}
if [[ "$SCENARIO" == guest-failed ]]; then
    guest_ssh_dir="$FIX"
    touch "$FIX/guest-known-hosts"
fi
work="$FIX/stage"
mkdir "$work" || exit 97
touch "$work/install-sphere-guest.sh"
install_stage=
utm_mount=
utm_stage=
trap cleanup EXIT
install_ultra_ssh() { record ultra; [[ "$SCENARIO" != ultra-failed ]] || exit 42; }
mock_codesign() {
    record owner-signature
    [[ "$SCENARIO" != bad-signature && "$*" == "--verify --strict /usr/bin/true" ]] || return 1
    /usr/bin/codesign "$@"
}
'''
FIRST = ['remote-login','login','gui','payload-boundary']
PROVISIONED = FIRST + ['proxy','ultra']
OWNER = PROVISIONED + ['owner-signature','uchat-job']



def fixture():
    assert TEXT.count(BOUNDARY) == 1
    assert TEXT.count(FINISH) == 1 and TEXT.index(BOUNDARY) < TEXT.index(FINISH)
    tail = TEXT[TEXT.index(FINISH):]
    assert 'check_uchat_owner\n' in tail and '/usr/bin/sudo' not in tail
    tail = tail.replace('i<90', 'i<1').replace('/bin/sleep 2', ':')
    start = TEXT.index('# Keep guest trust checks')
    assert TEXT[start:].startswith('# Keep guest') and 'set +e\n(\nset -e\n' in TEXT[start:]
    setup = TEXT[start:TEXT.rindex('printf ',start,TEXT.index('Installing the native B-channel proxy',start))]
    setup = setup.replace('ssh_guest=(/usr/bin/ssh ', 'ssh_guest=(mock_guest ')
    assert '/usr/bin/ssh ' not in setup and '/usr/bin/sudo ' not in setup
    s = TEXT.split(BOUNDARY)[0] + LAYERS + setup + tail
    s = s.replace('/usr/bin/codesign --verify --strict "$program"', 'mock_codesign --verify --strict "$program"')
    assert 'if ( require_native_ssh ); then' in s
    # Feed the production SSH banner parser deterministic bytes without binding TCP.
    first = s.index('my $s = IO::Socket::INET->new(')
    end = s.index('my $line = "";', first)
    s = s[:first] + 'open my $s, "<", "$ENV{FIX}/banner" or exit 1;\n        ' + s[end:]
    s = s.replace('/bin/launchctl ', 'mock_launchctl ')
    s = s.replace('/usr/bin/ssh -nT ', 'mock_ssh -nT ')
    s = s.replace('$(/usr/bin/id ', '$(mock_id ')
    s = s.replace('$(/usr/bin/stat ', '$(mock_stat ')
    s = s.replace('proxy_prefix=/Library/AGPC/mote-proxy', 'proxy_prefix="$FIX"')
    s = s.replace('proxy_runtime=/private/var/db/agpc-mote-proxy', 'proxy_runtime="$FIX"')
    s = s.replace('pub=/etc/ssh/ssh_host_ed25519_key.pub', 'pub="$FIX/host.pub"')
    # The fixture contains no real signed binary. Exercise the digest check against its fixture hash.
    import hashlib
    for tool in ('mote-ssh', 'ssh-proxy'):
        h = hashlib.sha256((MOTE if tool == 'mote-ssh' else '#!/bin/sh\nexit 99\n').encode()).hexdigest()
        line = next(line for line in s.splitlines() if line.strip().startswith(tool + ") printf '%s'"))
        s = s.replace(line, line.replace(line.split()[-2],h))
    assert 'IO::Socket::INET->new(' not in s and '/usr/bin/ssh -nT' not in s
    assert 'mock_ssh -nT' in s and 'proxy_prefix="$FIX"' in s and 'proxy_runtime="$FIX"' in s
    return STUBS + s


class Checks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = base = Path(tmp.name)
        for d in ('bin','run','home'):
            (base / d).mkdir()
        self.s = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.s.close)
        # Darwin limits sockaddr_un paths. Bind a relative fixture name only.
        cwd = Path.cwd()
        try:
            os.chdir(base)
            self.s.bind('run/ssh.sock')  # no listen()
        finally:
            os.chdir(cwd)
        for n,content in [('mote-ssh',MOTE),('ssh-proxy','#!/bin/sh\nexit 99\n')]:
            f = base / 'bin' / n
            f.write_text(content)
            f.chmod(0o755)
        (base/'host.pub').write_text('ssh-ed25519 EXAMPLE fixture\n')
        (base/'client.conf').write_text('Host *\n  ControlMaster auto\n  ControlPath /unused\n  ProxyJump other.invalid\n'
            '  UpdateHostKeys yes\n  ForwardAgent yes\n  StrictHostKeyChecking ask\n')
        (base/'banner').write_bytes(b'SSH-2.0-OpenSSH_10.2 test\r\n')
        self.script = base/'instrumented.sh'
        self.script.write_text(fixture())

    def owner(self, services=None, schema='agpc.mac/v1'):
        if services is None:
            # Real signed ARM Mach-O sample, never executed. launchd is simulated.
            services = [{'id':'uchatd','program':'/usr/bin/true'}]
        cfg = self.base/'home/Library/Application Support/AGPC/agpc.json'
        cfg.parent.mkdir(parents=True,exist_ok=True)
        cfg.write_text(json.dumps(dict(schema=schema,services=services)))
        cfg.chmod(0o600)
        return cfg

    def invoke(self, scenario='ok', *args, expected=0):
        trace = self.base/'trace'
        trace.write_text('')
        env = dict(HOME=str(self.base/'home'), FIX=str(self.base), TMPDIR=str(self.base),
                   SCENARIO=scenario, PATH='/bin:/usr/bin:/usr/sbin:/sbin')
        r = subprocess.run(['/bin/bash',str(self.script),*(args or ['--install'])],
                           stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                           env=env,text=True,timeout=10)
        self.out = r.stdout
        self.assertFalse((self.base/'stage').exists(), 'temporary installer payload was not cleaned up')
        if not args and scenario in ['disabled','denied','wrong-name','uchat-failed','ok']:
            lines = [s for s in self.out.splitlines() if s.startswith(('stage=', 'receipt '))]
            print(f'\nFIXTURE {scenario} exit={r.returncode}', '|'.join(trace.read_text().splitlines()),
                  *lines, sep='\n', flush=True)
        self.assertEqual(r.returncode,expected,self.out)
        return trace.read_text().splitlines()

    def test_clean_order_and_retry(self):
        self.assertEqual(self.invoke('disabled','--check-native-ssh',expected=77),['remote-login'])
        self.assertEqual(list((self.base/'home').iterdir()),[])
        self.assertEqual(self.invoke(expected=75),PROVISIONED)
        self.assertIn('reason=config_unavailable',self.out)
        self.owner()
        self.assertEqual(self.invoke(),OWNER)
        self.assertEqual(self.invoke(),OWNER)
        self.assertIn('result=owner_preflight_passed protocol=not_run',self.out)
        self.assertNotIn('mote_login=verified',self.out)

    def test_wait_admin_on_fresh_mac(self):
        self.assertEqual(self.invoke('disabled','--check-native-ssh',expected=77),['remote-login'])
        self.assertIn('WAIT_ADMIN',self.out)
        self.assertIn('native_login=not_run',self.out)

    def test_reject_non_apple_job(self):
        self.assertEqual(self.invoke('wrong-job','--check-native-ssh',expected=77),['remote-login'])
        self.assertIn('WAIT_ADMIN',self.out)
        self.assertNotIn('native_listener=verified',self.out)

    def test_not_ssh_or_malformed(self):
        for banner in (b'',b'SSH-1.5-legacy\r\n',b'HTTP/1.1 200 OK\r\n',b'SSH-2.0-x',b'SSH-2.0-'+b'x'*260+b'\n'):
            (self.base/'banner').write_bytes(banner)
            self.assertEqual(self.invoke('ok','--check-native-ssh',expected=69),['remote-login'])
            self.assertIn('native_listener=failed',self.out)

    def test_listener_only(self):
        self.assertEqual(self.invoke('ok','--check-ssh-listener'),['remote-login'])
        self.assertIn('native_login=not_run',self.out)

    def test_nonzero_login_wrong_uid_or_empty_output_stops(self):
        for scenario in ['denied','wrong-user','wrong-name','uid-only','no-output']:
            self.assertEqual(self.invoke(scenario,'--check-native-ssh',expected=77),['remote-login','login'])
            self.assertIn('native_listener=verified',self.out)
            self.assertIn('native_login=unconfirmed',self.out)

    def test_ssh_config_and_desktop_independence(self):
        self.assertEqual(self.invoke('no-gui','--check-native-ssh'),['remote-login','login'])
        self.assertIn('native_login=verified',self.out)
        self.assertIn('mote_login=not_run',self.out)
        options = (self.base/'ssh-effective').read_text().splitlines()
        for opt in ['port 22','hostname 127.0.0.1','user fixture','batchmode yes',
                    'stricthostkeychecking true','updatehostkeys false','forwardagent no',
                    'controlmaster false','clearallforwardings yes','addkeystoagent false']:
            self.assertIn(opt,options)
        self.assertFalse(any(l.startswith(('proxycommand ','proxyjump ','controlpath ')) for l in options))
        self.assertEqual(self.invoke('no-gui',expected=1),['remote-login','login','gui'])

    def test_downstream_uchat_failure_leaves_maintenance(self):
        home = self.base/'home'/'.ssh'
        home.mkdir()
        for n in ('config','known_hosts','authorized_keys'):
            (home/n).write_text('unchanged\n')
        before = {f.name:(f.read_bytes(),f.stat().st_mode,f.stat().st_mtime_ns) for f in home.iterdir()}
        self.owner()
        self.assertEqual(self.invoke('uchat-failed',expected=75),OWNER)
        self.assertIn('reason=job_unavailable',self.out)
        self.assertIn('native_login=verified ssh_rollback=none',self.out)
        self.assertEqual(self.invoke('ok','--check-native-ssh'),['remote-login','login'])
        self.assertEqual(before,{f.name:(f.read_bytes(),f.stat().st_mode,f.stat().st_mtime_ns) for f in home.iterdir()})

    def test_native_failure_continues_to_uchat(self):
        self.owner()
        for scenario in ('disabled','wrong-job','denied','wrong-user','wrong-name','uid-only','no-output'):
            events = self.invoke(scenario)
            self.assertEqual(events,OWNER[:1]+OWNER[2:] if scenario in ('disabled','wrong-job') else OWNER)
            self.assertIn('action=continue',self.out)
            self.assertIn('stage=install native_login=unconfirmed',self.out)
            self.assertNotIn('native_login=verified',self.out)

    def test_bad_banner_and_missing_uchat(self):
        (self.base/'banner').write_text('HTTP/1.1 200 OK\n')
        self.assertEqual(self.invoke(expected=75),PROVISIONED[:1]+PROVISIONED[2:])
        self.assertIn('exit=69 action=continue',self.out)
        self.assertIn('reason=config_unavailable exit=75 native_login=unconfirmed',self.out)

    def test_independent_routes_and_required_payload(self):
        self.owner()
        self.assertEqual(self.invoke('payload-failed',expected=41),FIRST)
        self.assertNotIn('stage=uchat',self.out)
        for scenario,code,events in [('no-proxy',1,FIRST+['proxy']),('ultra-failed',42,PROVISIONED)]:
            self.assertEqual(self.invoke(scenario,expected=code),events+['owner-signature','uchat-job'])
            self.assertIn('routes_exit=%d' % code,self.out)

    def test_guest_ssh_failure_continues_independent_uchat(self):
        self.owner()
        self.assertEqual(self.invoke('guest-failed',expected=255),
                         FIRST+['guest-ssh','guest-ssh','owner-signature','uchat-job'])
        self.assertIn('routes_exit=255',self.out)

    def test_owner_config_is_private_unique_and_native(self):
        cfg = self.owner([])
        self.assertEqual(self.invoke(expected=75),PROVISIONED)
        self.assertIn('reason=owner_missing',self.out)
        svc = dict(id="uchatd",program="/usr/bin/true")
        for services in ([svc,svc], [dict(id="uchatd",program="relative")]):
            self.owner(services)
            self.assertEqual(self.invoke(expected=75),PROVISIONED)
            self.assertIn('reason=config_invalid',self.out)
        self.owner([dict(id="uchatd",program=str(self.base/"bin/mote-ssh"))])
        self.assertEqual(self.invoke(expected=75),PROVISIONED)
        self.assertIn('reason=owner_architecture',self.out)
        self.owner()
        cfg.chmod(0o644)
        self.assertEqual(self.invoke(expected=75),PROVISIONED)
        self.assertIn('reason=config_invalid',self.out)
        cfg.rename(cfg.with_suffix('.real'))
        cfg.symlink_to(cfg.with_suffix('.real'))
        self.assertEqual(self.invoke(expected=75),PROVISIONED)
        self.assertIn('reason=config_unavailable',self.out)

    def test_failed_owner_job_does_not_trigger_rollback(self):
        cfg = self.owner()
        before = (cfg.read_bytes(),cfg.stat().st_mtime_ns)
        for scenario,reason in [('bad-signature','owner_signature'),('stopped','job_inactive'),
                                ('no-pid','job_inactive'),('wrong-program','job_mismatch')]:
            self.assertEqual(self.invoke(scenario,expected=75),
                             OWNER[:-1] if scenario=='bad-signature' else OWNER)
            self.assertIn('reason='+reason,self.out)
            self.assertIn('ssh_rollback=none',self.out)
            self.assertNotIn('result=owner_preflight_passed',self.out)
            self.assertEqual(self.invoke('ok','--check-native-ssh'),['remote-login','login'])
        self.assertEqual((cfg.read_bytes(),cfg.stat().st_mtime_ns),before)
        self.assertEqual(self.invoke(),OWNER)

    def test_maintenance_recovery_then_approved_retry(self):
        self.owner()
        for scenario,code,events in [('denied',0,OWNER),
                                    ('disabled',0,OWNER[:1]+OWNER[2:]),
                                    ('uchat-failed',75,OWNER)]:
            self.assertEqual(self.invoke(scenario,expected=code),events)
            self.assertEqual(self.invoke('ok','--check-native-ssh'),['remote-login','login'])
            self.assertIn('phase=diagnostic native_login=verified',self.out)
            self.assertNotIn('stage=uchat',self.out)
        self.assertEqual(self.invoke(),OWNER)
        self.assertIn('protocol=not_run',self.out)

    def test_receipts_order_and_no_diagnostic_side_effects(self):
        self.owner()
        self.assertEqual(self.invoke(),OWNER)
        expected = ['phase=initial native_login=verified','stage=desktop-session',
                    'proxy=running mote_login=not_run',
                    'stage=uchat action=owner-preflight','result=owner_preflight_passed']
        indices = [self.out.index(k) for k in expected]
        self.assertEqual(indices,sorted(indices))
        self.assertIn('target_uid=501 account_match=yes',self.out)
        for flag in ('--plan','--help','--check-ssh-listener','--check-native-ssh','--check-mote-ssh'):
            self.assertNotIn('uchat-job',self.invoke('ok',flag))
            self.assertNotIn('stage=uchat',self.out)

    def test_invalid_arguments_stop_before_contact(self):
        self.assertEqual(self.invoke('ok','--install','--upstreams','bad list',expected=1),[])
        self.assertEqual(self.invoke('ok','--install','--vm-id','not-a-uuid',expected=1),[])
        self.assertEqual(self.invoke('ok','--check-mote-ssh','peer.mote',expected=2),[])

    def test_no_contact_on_info(self):
        for flag in ['--plan','--help']:
            self.assertEqual(self.invoke('ok',flag),[])
            self.assertIn('--check-mote-ssh',self.out)

    def test_proxy_is_not_a_login(self):
        args = ['--check-mote-ssh']
        self.assertEqual(self.invoke('no-proxy',*args,expected=1),['proxy'])
        self.s.close()
        (self.base/'run/ssh.sock').unlink()
        self.assertEqual(self.invoke('ok',*args,expected=1),[])

    def test_mote_denied_or_wrong_key(self):
        for scenario in ['unregistered','wrong-key']:
            self.assertEqual(self.invoke(scenario,'--check-mote-ssh',expected=1),['proxy','resolve'])
            self.assertNotIn('mote_login=verified',self.out)

    def test_mote_ssh_failure_or_wrong_uid(self):
        for scenario in ['mote-denied','bad-mote-uid','bad-mote-name']:
            self.assertEqual(self.invoke(scenario,'--check-mote-ssh',expected=1),['proxy','resolve','mote-login'])
            self.assertNotIn('mote_login=verified',self.out)

    def test_mote_fresh_and_stable_registration(self):
        events = ['proxy','resolve','mote-login','resolve']
        self.assertEqual(self.invoke('ok','--check-mote-ssh'),events)
        self.assertIn('mote_login=verified',self.out)
        (self.base/'looked').unlink()
        self.assertEqual(self.invoke('changed-key','--check-mote-ssh',expected=1),events)
        self.assertNotIn('mote_login=verified',self.out)

    def test_mote_tamper_stops_before_lookup(self):
        (self.base/'bin/mote-ssh').write_text('#!/bin/sh\nexit 1\n')
        self.assertEqual(self.invoke('ok','--check-mote-ssh',expected=1),['proxy'])
        self.assertIn('SHA-256 mismatch',self.out)

    def test_refuse_untrusted_client_and_host_key_metadata(self):
        for where in ['*.pub) echo 0:644','*) echo 0:755']:
            self.script.write_text(fixture().replace(where,where.replace('0:', '501:')))
            self.assertEqual(self.invoke('ok','--check-mote-ssh',expected=1),['proxy'])
            self.assertIn('mote_login=not_run',self.out)
        self.script.write_text(fixture())
        pub = self.base/'host.pub'
        pub.rename(self.base/'other.pub')
        pub.symlink_to('other.pub')
        self.assertEqual(self.invoke('ok','--check-mote-ssh',expected=1),['proxy'])

    def test_no_restart_or_enrollment(self):
        for forbidden in ['launchctl bootout','launchctl kickstart -k','-setremotelogin',
                          'systemsetup ', 'socketfilterfw', 'sshd_config','/.ssh/authorized_keys']:
            self.assertNotIn(forbidden,TEXT)
        self.assertIn('Live proxy job left running',TEXT)
        self.assertLess(TEXT.index('if ( require_native_ssh ); then'),TEXT.index('domain="gui/'))
        self.assertLess(TEXT.index('domain="gui/'),TEXT.index(BOUNDARY))
        self.assertLess(TEXT.index('Verified B-channel proxy bundle'),TEXT.index('verify_utm()'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
