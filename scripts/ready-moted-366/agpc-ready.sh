#!/usr/bin/env bash
# AGPC Ready backend. Generated with the reviewed MoteBus archive bootstrap.
set -euo pipefail
export LC_ALL=C
core='0.1.0~core.20261223.1'
mesh='3.0.0-7'
moted='3.6.6-1'
usage() {
    echo 'Usage: agpc-ready.sh [--yes | --simulate | --help]'
    echo "Ubuntu 24.04 or 26.04 amd64 backend only: agpc-core=$core agpc-mesh=$mesh moted=$moted"
    echo 'Includes standalone Codex CLI 0.180.0. Authentication and node registration remain separate.'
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
# Install the standalone OpenAI CLI without depending on a desktop package.
codex_version=0.180.0
codex_bin=/usr/local/lib/agpc-ready/codex-$codex_version
codex_digest=046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b
install_codex() (
    set -euo pipefail
    local parent=${codex_bin%/*} temp name=codex-x86_64-unknown-linux-musl
    if [[ ! -e $parent ]]; then install -d -m 0755 "$parent"; fi
    [[ ! -L $parent && $(stat -c '%u:%a' "$parent") == 0:755 ]] || fail 'Untrusted Ready installation directory.'
    if [[ ! -e $codex_bin && ! -L $codex_bin ]]; then
        temp=$(mktemp -d "$parent/.stage.XXXXXXXX")
        trap 'rm -rf -- "$temp"' EXIT
        curl -fsSL --proto '=https' --retry 3 --max-time 300 --max-filesize 150000000 \
            "https://github.com/openai/codex/releases/download/rust-v$codex_version/$name.tar.gz" -o "$temp/cli.tar.gz"
        echo "5e71d014a798f154f0bf569f7b3b580b6506ddc3981fadbe8c7947c9bb8ea008  $temp/cli.tar.gz" | sha256sum -c -
        tar -xOzf "$temp/cli.tar.gz" "$name" > "$temp/codex"
        echo "$codex_digest  $temp/codex" | sha256sum -c -
        chmod 0755 "$temp/codex"
        ln -T "$temp/codex" "$codex_bin"
    fi
    [[ ! -L $codex_bin && -f $codex_bin && $(stat -c '%u:%a' "$codex_bin") == 0:755 ]] || fail 'Unsafe Codex path.'
    echo "$codex_digest  $codex_bin" | sha256sum -c -
    if ! command -v codex >/dev/null && [[ ! -L /usr/local/bin/codex && ! -e /usr/local/bin/codex ]]; then
        ln -sT "$codex_bin" /usr/local/bin/codex
    fi
)

configure_mesh() {
    local config=/etc/agpc-mesh/agpc-mesh.toml
    # Only replace the missing desktop default. Preserve a working or custom backend.
    python3 - "$config" "$codex_bin" <<'PY'
import os, stat, sys, tempfile, tomllib
from pathlib import Path

path = Path(sys.argv[1])
for entry, kind in [(path.parent, stat.S_ISDIR), (path, stat.S_ISREG)]:
    info = entry.lstat()
    if not kind(info.st_mode) or info.st_uid or info.st_mode & 0o022:
        sys.exit("Untrusted Mesh configuration")
before = path.read_bytes()
settings = tomllib.loads(before.decode())
backend = settings["codex"]
default = "/usr/lib/chatgpt/resources/codex"
if backend.get("mode") != "managed" or backend.get("command") != default or os.path.lexists(default):
    sys.exit(0)
needle = f'command = "{default}"'.encode()
if before.count(needle) != 1:
    sys.exit("Cannot identify the stock Mesh command")
backend["command"] = sys.argv[2]
after = before.replace(needle, f'command = "{sys.argv[2]}"'.encode())
if tomllib.loads(after.decode()) != settings:
    sys.exit("Unexpected Mesh configuration change")
fd, name = tempfile.mkstemp(dir=path.parent)
try:
    with os.fdopen(fd, 'wb') as stream:
        stream.write(after)
        stream.flush()
        os.fchown(fd, info.st_uid, info.st_gid)
        os.fchmod(fd, stat.S_IMODE(info.st_mode))
        os.fsync(fd)
    if path.read_bytes() != before:
        sys.exit("Mesh configuration changed during installation")
    backup = path.with_suffix(".toml.before-ready")
    if not backup.exists():
        os.link(path, backup)
    elif backup.is_symlink() or backup.read_bytes() != before:
        sys.exit("Preserve existing Mesh backup")
    os.replace(name, path)
finally:
    Path(name).unlink(missing_ok=True)
PY
    runuser -u agpc-mesh -- /usr/bin/cx-exec app-server --config "$config" --check
    if [[ $(systemctl is-enabled agpc-mesh.service || :) != enabled ]]; then
        echo "Preserving disabled Mesh service" >&2
        return
    fi
    systemctl start agpc-mesh.service
    python3 - "$config" "$codex_bin" <<'PY'
import json, subprocess, sys, time, tomllib
from pathlib import Path

backend = tomllib.loads(Path(sys.argv[1]).read_text())["codex"]
if backend.get("mode") != "managed" or backend.get("command") != sys.argv[2]:
    sys.exit(0)
health = Path("/run/agpc-mesh/moted-capability-health.json")
for attempt in range(60):
    try:
        row = json.loads(health.read_bytes())
        pid = int(subprocess.check_output(["systemctl", "show", "-p", "MainPID", "--value", "agpc-mesh"]))
        if (pid > 0 and row["pid"] == pid and row["ready"] is True
                and row["provider"] == "agpc-mesh" and row["role"] == "cx_node"
                and abs(time.time()*1000 - row["updated_at_unix_ms"]) < 15000):
            print("Mesh heartbeat verified")
            break
    except (FileNotFoundError, KeyError, ValueError):
        pass
    time.sleep(1)
else:
    sys.exit("Mesh heartbeat unavailable. Check journalctl -u agpc-mesh")
PY
}

configure_relay() (
    set -euo pipefail
    local unit=moted-ssh-relay.service dir=/etc/systemd/system/moted-ssh-relay.service.d
    local file=$dir/50-agpc-ready.conf temp
    if [[ $(systemctl is-enabled "$unit" || :) != enabled ]]; then
        echo "Preserving disabled relay" >&2
        exit 0
    fi
    # Five rapid failures exhaust the vendor start limit before identity is available.
    # Keep the limit and all identity checks. Never override a local unit or retry policy.
    case $(systemctl show "$unit" -p FragmentPath --value) in
        /usr/lib/systemd/system/"$unit"|/lib/systemd/system/"$unit") ;;
        *) echo "Preserving local relay unit" >&2; exit 0 ;;
    esac
    case $(systemctl show "$unit" -p DropInPaths --value) in
        ""|"$file") ;;
        *) echo "Preserving local relay policy" >&2; exit 0 ;;
    esac
    [[ ! -L $dir ]] || fail "Unexpected relay directory"
    if [[ ! -d $dir ]]; then install -d -m 0755 "$dir"; fi
    temp=$(mktemp "$dir/.ready.XXXXXXXX")
    trap 'rm -f -- "$temp"' EXIT
    cat > "$temp" <<'UNIT'
[Unit]
After=network-online.target sphered-motebus.service

[Service]
RestartSec=20s
RestartSteps=4
RestartMaxDelaySec=2min
UNIT
    chmod 0644 "$temp"
    if [[ -e $file || -L $file ]]; then
        [[ -f $file && ! -L $file ]] && cmp -s "$temp" "$file" || fail "Existing relay policy differs"
    else
        ln -T "$temp" "$file"
    fi
    systemctl daemon-reload
    if systemctl is-failed --quiet "$unit"; then systemctl reset-failed "$unit"; fi
    if [[ $(systemctl show "$unit" -p ActiveState --value) == inactive ]]; then
        systemctl start "$unit"
    fi
    echo "Relay startup configured. Remote registration has not been verified."
)


[[ -d /run/systemd/system ]] || fail 'A running systemd system is required.'
agentsphere_platform_check
for name in agpc-core agpc-mesh moted; do
    version=$core
    if [[ $name == agpc-mesh ]]; then version=$mesh; fi
    if [[ $name == moted ]]; then version=$moted; fi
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
check_index "agpc-core=$core" aa08cd4ce7ee75732161e6b65c9d870a5d08f16e1cd0f46c4b54cd2d94b33958
check_index "moted=$moted" 2b905f90b4a970ab50bea34448fe2ce23d8002c4eae67590d960e760ce39b22b
check_index "agpc-mesh=$mesh" 6c5aba54e1d54fa4ca97afa66a63a466d33e3f5d74849c3b0e83d1e26eff0954
args=(--no-install-recommends --no-remove install "agpc-core=$core" "agpc-mesh=$mesh" "moted=$moted")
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
for name in agpc-core agpc-mesh moted; do
    version=$core
    if [[ $name == agpc-mesh ]]; then version=$mesh; fi
    if [[ $name == moted ]]; then version=$moted; fi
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
install_codex
configure_mesh
configure_relay
for unit in agpc-mesh moted-ssh-relay uchatd; do
    systemctl is-active --quiet "$unit.service" || echo "$unit.service is not active. Check journalctl -u $unit.service." >&2
done
echo "Installed backend Core $core, Mesh $mesh and MoteD $moted. Service enrollment is separate."
