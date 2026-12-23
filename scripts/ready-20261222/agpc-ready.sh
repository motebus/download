#!/usr/bin/env bash
# AGPC Ready backend. Generated with the reviewed MoteBus archive bootstrap.
set -euo pipefail
export LC_ALL=C
core='0.1.0~core.20261222.1'
mesh='3.0.0-7'
usage() {
    echo 'Usage: agpc-ready.sh [--yes | --simulate | --help]'
    echo "Ubuntu 24.04 or 26.04 amd64 backend only: agpc-core=$core agpc-mesh=$mesh"
    echo 'Simulation refreshes signed APT metadata but does not install packages.'
}
fail() { echo "Ready: $*" >&2; exit 1; }
(( $# <= 1 )) || { usage >&2; exit 2; }
case ${1-} in
    -h|--help) usage; exit 0 ;;
    ''|--yes|--simulate) ;;
    *) usage >&2; exit 2 ;;
esac

# BEGIN SIGNED BOOTSTRAP
# Source after the installer's argument parsing. No action occurs on source.
# Run platform_check before mutations; run apt_bootstrap only AFTER migration guards.
agentsphere_platform_check() {
    [ "${EUID:-$(id -u)}" -eq 0 ] || { printf '%s\n' 'AgentSphere installation requires root.' >&2; return 1; }
    local tool
    for tool in apt-get curl sha256sum dpkg dpkg-deb dpkg-query mktemp chmod realpath stat python3 gpg rm; do
        command -v "$tool" >/dev/null 2>&1 || { printf 'Required command is missing: %s\n' "$tool" >&2; return 1; }
    done
    python3 - <<'PY'
import os,shlex,stat,subprocess,sys
try:
    path='/etc/os-release'
    if os.path.islink(path):
        assert os.path.realpath(path)=='/usr/lib/os-release'
        path='/usr/lib/os-release'
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as f:
        m=os.fstat(f.fileno()); assert stat.S_ISREG(m.st_mode) and m.st_uid==0 and not m.st_mode&0o022 and m.st_size<=16384
        raw=f.read(16385); assert len(raw)<=16384
    values={}
    for line in raw.decode().splitlines():
        if not line.strip() or line.lstrip().startswith('#'): continue
        key,sep,value=line.partition('='); assert sep and key not in values
        words=shlex.split(value); assert len(words)==1
        values[key]=words[0]
    assert values.get('ID')=='ubuntu' and values.get('VERSION_ID') in ('24.04','26.04')
    assert subprocess.check_output(['dpkg','--print-architecture'],text=True).strip()=='amd64'
except (AssertionError,OSError,UnicodeError,ValueError,subprocess.SubprocessError):
    sys.exit('Supported platform required: Ubuntu 24.04 or 26.04 amd64, with a readable regular /etc/os-release.')
PY
}

_agentsphere_apt_state() {
    python3 - "$@" <<'PY'
import hashlib,os,pathlib,stat,subprocess,sys,tempfile
P=pathlib.Path
KEY=P('/etc/apt/keyrings/medge-archive-keyring.gpg')
SOURCE=P('/etc/apt/sources.list.d/medge.sources')
SHA='756fc2632c307509b8e5ece665ced7f4d1a58636ac935aefc1e017f7dcfcbfbd'
FPR='AECAA1DCDAF19C7B7FEAF0C082A0E180EDAEA7A0'
TEXT=b'Types: deb\nURIs: https://motebus.github.io/download\nSuites: stable\nComponents: main\nArchitectures: amd64\nSigned-By: /etc/apt/keyrings/medge-archive-keyring.gpg\n'
def directory(path,missing=False):
    try:m=path.lstat()
    except FileNotFoundError:
        if missing:return False
        raise ValueError('required APT directory is missing')
    if not stat.S_ISDIR(m.st_mode) or m.st_uid!=0 or m.st_mode&0o022:raise ValueError('APT directory is not trusted')
    return True
def read(path):
    try:fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    except FileNotFoundError:
        if path.is_symlink():raise ValueError('APT destination is a symlink')
        return None
    with os.fdopen(fd,'rb') as f:
        m=os.fstat(f.fileno())
        if not stat.S_ISREG(m.st_mode) or m.st_uid!=0 or m.st_mode&0o022 or m.st_size>1048576:raise ValueError('APT file is not a bounded trusted regular file')
        b=f.read(1048577)
        if len(b)>1048576:raise ValueError('APT file exceeds bound')
        return b

def inspect():
    directory(P('/etc'));directory(P('/etc/apt'))
    directory(KEY.parent,True);directory(SOURCE.parent,True)
    key=read(KEY);source=read(SOURCE)
    if key is not None and hashlib.sha256(key).hexdigest()!=SHA:raise ValueError('existing MoteBus archive key differs; preserved without replacement')
    if source is not None and source!=TEXT:raise ValueError('existing MoteBus APT source differs; preserved without replacement')
    candidates=[P('/etc/apt/sources.list')]
    if SOURCE.parent.exists():candidates+=list(SOURCE.parent.glob('*.list'))+list(SOURCE.parent.glob('*.sources'))
    for path in candidates:
        if path==SOURCE:continue
        b=read(path)
        if b is not None and any(b'motebus.github.io/download' in line.lower() for line in b.splitlines() if not line.lstrip().startswith(b'#')):
            raise ValueError('another MoteBus APT source is present; ambiguous setup preserved')
    return key,source

def publish(path,data):
    if not directory(path.parent,True):path.parent.mkdir(mode=0o755)
    directory(path.parent)
    fd,name=tempfile.mkstemp(prefix='.agentsphere-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),0o644);f.write(data);f.flush();os.fsync(f.fileno())
        os.link(name,path) # atomic create-only; never overwrite a concurrent file
        d=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(d)
        finally:os.close(d)
    finally:os.unlink(name)
try:
    key,source=inspect()
    if sys.argv[1]=='check':
        print('complete' if key is not None and source is not None else 'source-only' if key is not None else 'key-needed')
    elif sys.argv[1]=='install':
        candidate=P(sys.argv[2]).read_bytes()
        if len(candidate)>131072 or hashlib.sha256(candidate).hexdigest()!=SHA:raise ValueError('downloaded archive key digest mismatch')
        gnupg=P(sys.argv[3])/'gnupg';gnupg.mkdir(mode=0o700)
        result=subprocess.run(['gpg','--batch','--no-options','--no-default-keyring','--homedir',str(gnupg),'--with-colons','--show-keys',sys.argv[2]],capture_output=True,text=True,timeout=15)
        if result.returncode:raise ValueError('archive key fingerprint inspection failed')
        fingerprints=[];pending=False
        for line in result.stdout.splitlines():
            fields=line.split(':')
            if fields[0]=='pub':pending=True
            elif fields[0]=='fpr' and pending:fingerprints.append(fields[9]);pending=False
        if fingerprints!=[FPR]:raise ValueError('archive key fingerprint mismatch')
        key,source=inspect() # detect concurrent changes before any publication
        if key is None:publish(KEY,candidate)
        if source is None:publish(SOURCE,TEXT)
        print('Signed MoteBus APT source configured; existing configuration preserved.')
    else:raise ValueError('invalid internal bootstrap action')
except (OSError,ValueError,subprocess.SubprocessError) as e:
    sys.exit('AgentSphere APT bootstrap refused: '+str(e))
PY
}

agentsphere_apt_bootstrap() (
    agentsphere_platform_check || exit
    local state temp key
    state=$(_agentsphere_apt_state check) || exit
    [ "$state" != complete ] || return 0
    temp=$(mktemp -d /var/tmp/agentsphere-bootstrap.XXXXXXXX) || exit
    chmod 0700 "$temp" || exit
    trap 'rm -rf -- "$temp"' EXIT
    if [ "$state" = source-only ]; then
        key=/etc/apt/keyrings/medge-archive-keyring.gpg
    else
        key=$temp/key.gpg
        curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --max-time 60 --max-filesize 131072 --output "$key" https://motebus.github.io/download/medge-archive-keyring.gpg || exit
    fi
    _agentsphere_apt_state install "$key" "$temp"
)

# END SIGNED BOOTSTRAP

[[ -d /run/systemd/system ]] || fail 'A running systemd system is required.'
agentsphere_platform_check
for name in agpc-core agpc-mesh; do
    version=$core
    if [[ $name == agpc-mesh ]]; then version=$mesh; fi
    current=$(dpkg-query -W -f='${Version}' "$name" 2>/dev/null || true)
    if [[ -n $current ]] && dpkg --compare-versions "$current" gt "$version"; then
        fail "Refusing to downgrade $name from $current."
    fi
done
fresh_chat=no
if ! dpkg-query -W uchatd >/dev/null 2>&1 && [[ ! -e /var/lib/uchatd && ! -e /etc/uchatd ]]; then
    fresh_chat=yes
fi
agentsphere_apt_bootstrap
apt-get -o APT::Update::Error-Mode=any update
check_index() {
    local hashes
    hashes=$(apt-cache show "$1" | awk '/^SHA256: / {print $2}' | sort -u)
    [[ $hashes == "$2" ]] || fail "Unexpected or missing signed APT metadata for $1"
}
check_index "agpc-core=$core" ae1c1cfbd7ac1a8208366a2c2d5835236a7c898481b47a8a477a9f9fd84b976e
check_index "agpc-mesh=$mesh" 6c5aba54e1d54fa4ca97afa66a63a466d33e3f5d74849c3b0e83d1e26eff0954
args=(--no-install-recommends --no-remove install "agpc-core=$core" "agpc-mesh=$mesh")
plan=$(apt-get --simulate "${args[@]}")
printf '%s\n' "$plan"
if grep -Eq '^(Remv |Inst (agpc-(manager|desktop|view|console|apps)|agware[^ :]*)(:| ))' <<<"$plan"; then
    fail 'Unexpected removal or desktop dependency.'
fi
[[ ${1-} != --simulate ]] || exit 0
if [[ ${1-} == --yes ]]; then
    DEBIAN_FRONTEND=noninteractive apt-get --yes "${args[@]}"
else
    apt-get "${args[@]}" </dev/tty
fi
for name in agpc-core agpc-mesh; do
    version=$core
    if [[ $name == agpc-mesh ]]; then version=$mesh; fi
    [[ $(dpkg-query -W -f='${db:Status-Status} ${Version} ${Architecture}' "$name") == "installed $version amd64" ]] || fail "$name verification failed"
done
# Initialize only a fresh store. Never reset an existing identity on upgrades.
if [[ $fresh_chat == yes && ! -e /var/lib/uchatd/store.identity.json ]]; then
    systemctl stop uchatd.service
    systemctl start uchatd-redis.service
    install -d -m 0700 -o uchatd -g uchat /var/lib/uchatd
    install -d -m 0755 -o uchatd -g uchat /run/uchatd
    for action in init-store check-store; do
        runuser -u uchatd -- /usr/sbin/uchatd "$action" --config /etc/uchatd/uchatd.json
    done
    systemctl start uchatd.service
    systemctl is-active --quiet uchatd.service || fail 'Check uchatd.service'
fi
for unit in agpc-mesh moted-ssh-relay uchatd; do
    systemctl is-active --quiet "$unit.service" || echo "$unit.service is not active. Check journalctl -u $unit.service." >&2
done
echo "Installed backend Core $core and Mesh $mesh. Service enrollment is separate."
