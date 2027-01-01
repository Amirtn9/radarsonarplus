"""Root/sudo enrollment, pinned runtime provisioning and a real remote WSS check."""
import asyncio
import ipaddress
import json
import os
from pathlib import Path
import shlex
import threading
import time
import secrets
import logging
import re

from access_policy import valid_agent_port
from ssh_support import normalize_host, ssh_port

log = logging.getLogger(__name__)
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def privileged_script(command):
    script = 'set -Eeuo pipefail\nexport DEBIAN_FRONTEND=noninteractive\n' + command
    args = '/bin/bash -Eeuo pipefail -c ' + shlex.quote(script)
    return (f'if [ "$(id -u)" = 0 ]; then exec {args}; '
            f'elif command -v sudo >/dev/null && sudo -n true 2>/dev/null; then exec sudo -n -- {args}; '
            'else echo "ADMIN_REQUIRED: SSH works; use root or passwordless sudo for agent installation" >&2; exit 77; fi')




def agent_tls_setup(host):
    """Create/repair a pinned self-signed Agent identity without weakening TLS.

    A fresh install has no key/cert. Under the privileged runner's set -e and
    pipefail, a failing openssl probe must be a conditional, not an assignment
    that aborts the script before the certificate can be generated.
    """
    try:
        ipaddress.ip_address(host)
        san, check = f'IP:{host}', '-verify_ip'
    except ValueError:
        san, check = f'DNS:{host}', '-verify_hostname'
    return f'''umask 077
if [ -L /etc/sonar-agent ]; then echo REFUSING_SYMLINKED_TLS_DIRECTORY >&2; exit 1; fi
install -d -m 0750 -o root -g sonar-agent /etc/sonar-agent
if [ -L /etc/sonar-agent/tls.key ] || [ -L /etc/sonar-agent/tls.crt ]; then
  echo REFUSING_SYMLINKED_TLS_IDENTITY >&2; exit 1
fi
if [ -s /etc/sonar-agent/tls.key ] && [ -s /etc/sonar-agent/tls.crt ] &&
   cert_pub=$(openssl x509 -in /etc/sonar-agent/tls.crt -pubkey -noout 2>/dev/null | openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{{print $1}}') &&
   key_pub=$(openssl pkey -in /etc/sonar-agent/tls.key -passin pass: -pubout -outform DER 2>/dev/null | sha256sum | awk '{{print $1}}') &&
   [ -n "$cert_pub" ] && [ "$cert_pub" = "$key_pub" ] &&
   openssl x509 -in /etc/sonar-agent/tls.crt -noout -checkend 604800 >/dev/null 2>&1 &&
   openssl verify -CAfile /etc/sonar-agent/tls.crt {check} {shlex.quote(host)} /etc/sonar-agent/tls.crt >/dev/null 2>&1; then
  echo SONAR_TLS_REUSED
else
  stage=$(mktemp -d /etc/sonar-agent/.identity.XXXXXXXX)
  trap 'rm -rf -- "$stage"' EXIT
  openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 3650 -subj '/CN=sonar-agent' -addext {shlex.quote('subjectAltName='+san)} -keyout "$stage/tls.key" -out "$stage/tls.crt" >/dev/null 2>&1
  openssl verify -CAfile "$stage/tls.crt" {check} {shlex.quote(host)} "$stage/tls.crt" >/dev/null
  chown root:sonar-agent "$stage/tls.key" "$stage/tls.crt"
  chmod 0640 "$stage/tls.key" "$stage/tls.crt"
  mv -f -- "$stage/tls.key" /etc/sonar-agent/tls.key
  mv -f -- "$stage/tls.crt" /etc/sonar-agent/tls.crt
  echo SONAR_TLS_CREATED
fi
chown root:sonar-agent /etc/sonar-agent/tls.key /etc/sonar-agent/tls.crt
chmod 0640 /etc/sonar-agent/tls.key /etc/sonar-agent/tls.crt
'''


def agent_port_preflight(run, ws_port):
    """Fail closed on occupied ports not owned by the managed sonar-agent unit.

    Does not terminate, change ports, or interfere with other services.
    """
    check = r'''import os,re,subprocess,sys,pathlib
port=int(sys.argv[1])
listener=subprocess.run(['ss','-H','-ltnp'],capture_output=True,text=True,timeout=8)
if listener.returncode: raise SystemExit('AGENT_PORT_CHECK_FAILED: ss command failed')
rows=[]
for line in listener.stdout.splitlines():
 fields=line.split()
 if len(fields)<5:continue
 local=fields[3]
 if local.rsplit(':',1)[-1]!=str(port):continue
 rows.append(line)
if not rows:
 print('SONAR_PORT_AVAILABLE')
 raise SystemExit(0)
main=subprocess.run(['systemctl','show','sonar-agent.service','--property=MainPID','--value'],capture_output=True,text=True,timeout=8)
cgroup=subprocess.run(['systemctl','show','sonar-agent.service','--property=ControlGroup','--value'],capture_output=True,text=True,timeout=8)
main_pid=main.stdout.strip() if main.returncode==0 else ''
control_group=cgroup.stdout.strip() if cgroup.returncode==0 else ''
if (not main_pid.isdigit() or int(main_pid)<=0) and not control_group:
 raise SystemExit('AGENT_PORT_CONFLICT: port is occupied; no active managed Agent owns it')
def managed_pid(pid):
 if pid==main_pid:return True
 if not control_group:return False
 try:
  rows=pathlib.Path('/proc',pid,'cgroup').read_text().splitlines()
 except (OSError,ValueError):return False
 for row in rows:
  group=row.rsplit(':',1)[-1].strip()
  if group==control_group or group.startswith(control_group.rstrip('/')+'/'):
   return True
 return False
for line in rows:
 pids=set(re.findall(r'pid=(\d+)',line))
 if not pids or not all(managed_pid(pid) for pid in pids):
  raise SystemExit('AGENT_PORT_CONFLICT: another process is listening on the Agent port; no process was stopped')
print('SONAR_PORT_MANAGED_AGENT')
'''
    command = "python3 - " + str(int(ws_port)) + " <<'SONAR_PORT_PREFLIGHT'\n" + check + "\nSONAR_PORT_PREFLIGHT\n"
    ok, result = run(command, 25)
    if not ok:
        # Do not disclose raw process arguments from remote ss output.
        diagnostic = str(result)
        if 'SUDO_REQUIRED' in diagnostic:
            return False, 'SUDO_REQUIRED: حساب SSH برای بررسی پورت و نصب Agent به sudo غیرتعاملی نیاز دارد.'
        for code in ('AGENT_PORT_CONFLICT', 'AGENT_PORT_CHECK_FAILED'):
            if code in diagnostic:
                return False, diagnostic[diagnostic.index(code):].splitlines()[0][:240]
        return False, 'AGENT_PORT_CHECK_FAILED: unable to verify listener ownership safely'
    if 'SONAR_PORT_AVAILABLE' in result or 'SONAR_PORT_MANAGED_AGENT' in result:
        return True, result.strip()
    return False, 'AGENT_PORT_CHECK_FAILED: unexpected preflight result'

def select_available_agent_port(run, requested_port, *, reserved=None):
    """Keep a requested port when safe; otherwise choose a verified free port.

    No unrelated listener is stopped. A fallback port is committed to the shared
    database only after the new Agent passes its TLS/WSS health check.
    """
    requested_port = valid_agent_port(requested_port)
    ok, status = agent_port_preflight(run, requested_port)
    if ok:
        try:
            if reserved is None or not reserved(requested_port):
                return requested_port, status
            status = f'AGENT_PORT_CONFLICT: port {requested_port} is already assigned to another SSH endpoint in the database'
        except Exception:
            status = f'AGENT_PORT_CONFLICT: cannot verify database port uniqueness for {requested_port}'
    elif 'AGENT_PORT_CONFLICT' not in str(status):
        return None, status

    candidates = (5542, 8080, 8443, 9443, 10080, 18080, 28080, 38080, 48080, 55080)
    last_status = status
    for candidate in candidates:
        if candidate == requested_port:
            continue
        if reserved is not None:
            try:
                if reserved(candidate):
                    continue
            except Exception:
                # Do not reuse a port if the DB uniqueness check cannot be trusted.
                continue
        free, candidate_status = agent_port_preflight(run, candidate)
        if free:
            return candidate, f'AGENT_PORT_AUTO_SELECTED: requested={requested_port}; selected={candidate}'
        last_status = candidate_status
    return None, f'AGENT_PORT_CONFLICT: requested port and all safe fallback ports are occupied; last_check={str(last_status)[:160]}'


def deploy_agent(monitor, db, ip, port, user, password, ws_port, progress=None, agent_script=None, rotate_token=False):
    ip, port, ws_port = normalize_host(ip), ssh_port(port), valid_agent_port(ws_port)
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault((ip, port), threading.Lock())
    if not lock.acquire(blocking=False):
        return False, 'AGENT_INSTALL_BUSY: نصب دیگری روی همین سرور در حال اجراست.'
    try:
        if rotate_token:return _deploy(monitor,db,ip,port,user,password,ws_port,progress,agent_script,rotate_token=True)
        return (_deploy(monitor, db, ip, port, user, password, ws_port, progress) if agent_script is None else _deploy(monitor, db, ip, port, user, password, ws_port, progress, agent_script))
    except Exception as exc:
        # Commands and secrets must not appear in installer exceptions.
        return False, f'AGENT_INSTALL_FAILED: {type(exc).__name__}'
    finally:
        lock.release()


def _deploy(monitor, db, ip, port, user, password, ws_port, progress=None, agent_script=None, rotate_token=False):
    root = Path(__file__).resolve().parent
    script = agent_script if agent_script is not None else (root / 'monitor_agent.py').read_text()
    meter_script = (root / 'agent_metering.py').read_text()
    relay_script = (root / 'ssh_relay.py').read_text()
    diagnostic_helper = (root / 'scripts' / 'sonar-diagnostic-read.sh').read_text()
    runtime_lock = json.loads((root / 'agent_runtime.lock.json').read_text())
    if user != 'root' and not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', str(user)):
        return False, 'DIAGNOSTIC_SUDOERS_USERNAME_INVALID: use a standard Unix SSH account name'
    from agent_bootstrap import install_agent_dependencies, rollback_venv, commit_venv, _emit
    from agent_xray_bridge import install_xray_via_main
    requested_ws_port = ws_port

    def run(command, timeout=120):
        return monitor._run_ssh_command(ip, port, user, password, privileged_script(command), timeout)

    notify=progress
    def progress(stage,details):
        log.info('agent_install stage=%s',stage)
        if notify:notify(stage,details)

    previous_venv = None
    backup_path = None
    def fail(message):
        from logging_config import redact
        message=redact(str(message))[:600]
        if backup_path:
            # Restore all original identity/service files if installation failed.
            try:
                rollback_files = ("python3 - " + shlex.quote(backup_path) + " <<'SONAR_ROLLBACK'\n" +
                    "import pathlib,shutil,sys,subprocess\n" +
                    "folder=pathlib.Path(sys.argv[1])\n" +
                    "paths=['/opt/sonar-agent/monitor_agent.py','/opt/sonar-agent/agent_metering.py','/opt/sonar-agent/service_probes.py','/opt/sonar-agent/ssh_relay.py','/opt/sonar-agent/agent_runtime.lock.json','/etc/sonar-agent.env','/etc/sonar-agent/tls.key','/etc/sonar-agent/tls.crt','/etc/systemd/system/sonar-agent.service','/usr/local/sbin/sonar-diagnostic-read','/etc/sudoers.d/sonar-agent-diagnostics','/etc/systemd/journald@sonar.conf.d/retention.conf','/opt/sonar-agent/pro_scoring.py','/opt/sonar-agent/agent_inventory.py']\n" +
                    "for ix,path in enumerate(paths):\n" +
                    " source=folder/str(ix); target=pathlib.Path(path)\n" +
                    " if source.is_file():\n  target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target)\n" +
                    " elif target.is_file():target.unlink()\n" +
                    "subprocess.run(['systemctl','daemon-reload'],check=False)\n" +
                    "subprocess.run(['systemctl','try-restart','sonar-agent'] if any(pathlib.Path(path).exists() for path in paths if path.endswith('/systemd/system/sonar-agent.service')) else ['systemctl','stop','sonar-agent'],check=False)\n" +
                    "SONAR_ROLLBACK\n")
                run(rollback_files, 80)
            except Exception:log.error('Installer file rollback failed')
        if previous_venv:
            rollback_venv(run, previous_venv, progress)
        log.warning('Agent installation failed: %s',message.split(':',1)[0])
        if message.startswith(('PREFLIGHT_INVALID:', 'UNSUPPORTED_TARGET:', 'DISK_SPACE_LOW:')):
            log.warning('Agent target preflight: %s', message[:190])
        _emit(progress, 'failed', message[:180])
        return False, message

    _emit(progress, 'port_preflight', f'بررسی مالک پورت {ws_port} پیش از تغییر سرویس')
    def port_reserved(candidate):
        # Agent transport lookup is keyed by (public IP, WSS port). Reusing a
        # port already assigned to another SSH endpoint would make TLS enrollment
        # ambiguous, so skip such candidates even when the OS port is free.
        row = db.execute('SELECT 1 AS used FROM agent_nodes WHERE ip=%s AND ws_port=%s AND ssh_port<>%s LIMIT 1',
                         (str(ip), int(candidate), int(port)), fetch='one')
        return bool(row)
    actual_port, port_status = select_available_agent_port(run, ws_port, reserved=port_reserved)
    if actual_port is None:
        return False, (port_status + '; هیچ فرایند نامرتبطی متوقف نشد؛ پورت آزاد و مجاز تعیین کنید.')
    ws_port = int(actual_port)
    if ws_port != requested_ws_port:
        _emit(progress, 'port_auto_selected',
              f'پورت {requested_ws_port} اشغال بود؛ پورت آزاد {ws_port} انتخاب شد. ثبت دیتابیس پس از تأیید TLS انجام می‌شود.')
    token = db.get_or_create_agent_token(ip, port, ws_port)
    if rotate_token:token=secrets.token_urlsafe(48)
    ok, out = run('id -u', 25)
    if not ok:
        return False, out
    backup_path='/var/lib/.sonar-install-backup-'+secrets.token_hex(7)
    backup=("python3 - " + shlex.quote(backup_path) + " <<'SONAR_BACKUP'\n" +
            "import pathlib,shutil,sys,os\n" +
            "folder=pathlib.Path(sys.argv[1]);folder.mkdir(mode=0o700)\n" +
            "os.chmod(folder,0o700)\n" +
            "paths=['/opt/sonar-agent/monitor_agent.py','/opt/sonar-agent/agent_metering.py','/opt/sonar-agent/service_probes.py','/opt/sonar-agent/ssh_relay.py','/opt/sonar-agent/agent_runtime.lock.json','/etc/sonar-agent.env','/etc/sonar-agent/tls.key','/etc/sonar-agent/tls.crt','/etc/systemd/system/sonar-agent.service','/usr/local/sbin/sonar-diagnostic-read','/etc/sudoers.d/sonar-agent-diagnostics','/etc/systemd/journald@sonar.conf.d/retention.conf','/opt/sonar-agent/pro_scoring.py','/opt/sonar-agent/agent_inventory.py']\n" +
            "for i,path in enumerate(paths):\n" +
            " source=pathlib.Path(path)\n" +
            " if source.is_symlink():raise SystemExit('REFUSING_SYMLINKED_IDENTITY')\n" +
            " if source.is_file():shutil.copy2(source,folder/str(i))\n" +
            "SONAR_BACKUP\n")
    ok,out=run(backup,35)
    if not ok:return False,'AGENT_BACKUP_FAILED: '+str(out)[-130:]
    try:
        if hasattr(monitor, 'get_ssh_client'):
            previous_venv = install_agent_dependencies(
                run, ip, port, user, password, progress,
                connector=monitor.get_ssh_client)
        else:
            previous_venv = install_agent_dependencies(run, ip, port, user, password, progress)
    except Exception as exc:
        # Target probe failures occur before dependency staging or identity
        # changes. Do not restart a working Agent/relay to roll back nothing.
        detail = str(exc)[:350]
        if detail.startswith(('PREFLIGHT_INVALID:', 'PREFLIGHT_FAILED:', 'UNSUPPORTED_TARGET:', 'DISK_SPACE_LOW:')):
            try:
                run('rm -rf -- '+shlex.quote(backup_path),35)
            except Exception:
                pass
            backup_path = None
        return fail(detail)
    _emit(progress, 'upload_agent', 'انتقال فایل‌های Agent روی SSH')
    # Upload as small SFTP chunks using an independently verified SSH host key.
    # Never embed the entire agent source in a single bash -c argument.
    from ssh_support import connect_ssh
    ssh=None
    sftp=None
    remote_dir=None
    try:
        ssh=(monitor.get_ssh_client(ip,port,user,password) if hasattr(monitor,"get_ssh_client")
             else connect_ssh(ip,port,user,password))
        sftp=ssh.open_sftp()
        remote_dir=sftp.normalize('.')+'/.'+'sonar-upload-'+secrets.token_hex(8)
        sftp.mkdir(remote_dir,mode=0o700)
        for name,payload in (
            ('monitor_agent.py',script.encode('utf-8')),
            ('agent_metering.py',meter_script.encode('utf-8')),
            ('service_probes.py',(root/'service_probes.py').read_bytes()),
            ('pro_scoring.py',(root/'pro_scoring.py').read_bytes()),
            ('agent_inventory.py',(root/'agent_inventory.py').read_bytes()),
            ('ssh_relay.py',relay_script.encode('utf-8')),
            ('agent_runtime.lock.json',json.dumps(runtime_lock).encode('utf-8')),
            ('sonar-diagnostic-read.sh',diagnostic_helper.encode('utf-8'))):
            with sftp.open(remote_dir+'/'+name,'wb') as target:
                target.write(payload)
                target.flush()
        destination=shlex.quote(remote_dir)
        upload=(f'install -d -m 0755 /opt/sonar-agent\n'
                f'install -m 0644 {destination}/monitor_agent.py /opt/sonar-agent/monitor_agent.py\n'
                f'install -m 0644 {destination}/service_probes.py /opt/sonar-agent/service_probes.py\n'
                f'install -m 0644 {destination}/pro_scoring.py /opt/sonar-agent/pro_scoring.py\n'
                f'install -m 0644 {destination}/agent_inventory.py /opt/sonar-agent/agent_inventory.py\n'
                f'install -m 0644 {destination}/agent_metering.py /opt/sonar-agent/agent_metering.py\n'
                f'install -m 0644 {destination}/ssh_relay.py /opt/sonar-agent/ssh_relay.py\n'
                f'install -m 0644 {destination}/agent_runtime.lock.json /opt/sonar-agent/agent_runtime.lock.json\n'
                f'install -d -m 0755 /usr/local/sbin\n'
                f'install -m 0755 {destination}/sonar-diagnostic-read.sh /usr/local/sbin/sonar-diagnostic-read\n'
                'chown root:root /usr/local/sbin/sonar-diagnostic-read\n'
                + ('' if user == 'root' else
                   "printf '%s\\n' " + shlex.quote(str(user) + ' ALL=(root) NOPASSWD: /usr/local/sbin/sonar-diagnostic-read *') +
                   ' > /etc/sudoers.d/sonar-agent-diagnostics\nchmod 0440 /etc/sudoers.d/sonar-agent-diagnostics\nvisudo -cf /etc/sudoers.d/sonar-agent-diagnostics\n')
                + 'chown -R root:root /opt/sonar-agent\n')
        ok,out=run(upload,timeout=90)
        if not ok:return fail('AGENT_UPLOAD_INSTALL_FAILED: '+str(out)[-400:])
    except Exception as exc:
        return fail('AGENT_SFTP_FAILED: '+type(exc).__name__)
    finally:
        if ssh:
            try:
                if remote_dir:
                    for name in ('monitor_agent.py','agent_metering.py','service_probes.py','pro_scoring.py','agent_inventory.py','ssh_relay.py','agent_runtime.lock.json','sonar-diagnostic-read.sh'):
                        try:sftp.remove(remote_dir+'/'+name)
                        except OSError:pass
                    sftp.rmdir(remote_dir)
                if sftp is not None:
                    sftp.close()
            except (OSError, AttributeError):pass
            ssh.close()
    ok, out = run('id -u sonar-agent >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/sonar-agent --shell /usr/sbin/nologin sonar-agent; install -d -m 0750 -o sonar-agent -g sonar-agent /var/lib/sonar-agent; chmod -R a+rX /opt/sonar-agent-venv',75)
    if not ok:return fail('AGENT_ACCOUNT_FAILED: '+str(out)[-250:])
    cert_setup = agent_tls_setup(ip)
    _emit(progress, 'tls', 'بررسی گواهی TLS اختصاصی Agent')
    ok, out = run(cert_setup, 90)
    if not ok:
        return fail('AGENT_TLS_FAILED: ' + out[-700:])
    bind = '::' if ':' in ip else '0.0.0.0'
    managed = {'SONAR_AGENT_TOKEN': token, 'SONAR_AGENT_BIND': bind,
               'SONAR_AGENT_RELAY_PORTS': os.getenv('SONAR_AGENT_RELAY_PORTS','22,443,2022,2222,10022,22022'),
               'SONAR_AGENT_TLS_CERT': '/etc/sonar-agent/tls.crt',
               'SONAR_AGENT_TLS_KEY': '/etc/sonar-agent/tls.key',
               'SONAR_AGENT_WORK_DIR': '/var/lib/sonar-agent/xray_workspace'}
    if 'SONAR_AGENT_EXPECTED_STATUS' in os.environ:
        expected=os.environ['SONAR_AGENT_EXPECTED_STATUS'].strip()
        if expected and not re.fullmatch(r'2[0-9]{2}',expected):
            return fail('INVALID_EXPECTED_STATUS: expected a 2xx status')
        managed['SONAR_AGENT_EXPECTED_STATUS']=expected
    for name in ('SONAR_XRAY_URL', 'SONAR_XRAY_SHA256'):
        if os.getenv(name):
            value = os.environ[name]
            if any(c in value for c in '\r\n\0'):
                return fail('Invalid Xray deployment setting')
            managed[name] = value
    # Merge managed values; keep manually configured pinned Xray/environment values.
    env_script = '''import json,os,pathlib,tempfile
p=pathlib.Path('/etc/sonar-agent.env')
if p.is_symlink(): raise SystemExit('Refusing environment symlink')
updates=json.loads(REPLACED_VALUES)
lines=p.read_text().splitlines() if p.exists() else []
lines=[line for line in lines if line.partition('=')[0] not in updates]
lines += [k+'='+v for k,v in updates.items()]
fd,tmp=tempfile.mkstemp(prefix='.sonar-agent-env-',dir='/etc')
with os.fdopen(fd,'w') as f: f.write('\\n'.join(lines)+'\\n')
os.chmod(tmp,0o600);os.replace(tmp,p)
'''.replace('REPLACED_VALUES', repr(json.dumps(managed)))
    ok, out = run("python3 - <<'SONAR_ENV_PY'\n" + env_script + '\nSONAR_ENV_PY')
    if not ok:
        return fail('AGENT_ENV_FAILED: ' + out[-700:])
    runtime_script = '''import os,pathlib,subprocess
env=os.environ.copy()
for line in pathlib.Path('/etc/sonar-agent.env').read_text().splitlines():
 k,sep,v=line.partition('=')
 if sep and (k.startswith('SONAR_XRAY_') or k=='SONAR_AGENT_WORK_DIR'): env[k]=v
subprocess.run(['runuser','-u','sonar-agent','--','/opt/sonar-agent-venv/bin/python','/opt/sonar-agent/monitor_agent.py','--install-runtime'],env=env,check=True,timeout=480)
'''
    _emit(progress, 'xray_direct', 'آماده‌سازی Xray با نسخه و هش پین‌شده')
    ok, out = run("python3 - <<'SONAR_RUNTIME_PY'\n" + runtime_script + '\nSONAR_RUNTIME_PY', 540)
    if not ok:
        try:
            local_path, checksum = install_xray_via_main(run, ip, port, user, password, runtime_lock, progress)
        except Exception as exc:
            return fail('XRAY_PROVISION_FAILED: '+str(exc)[:240])
        # Keep archive location out of persistent agent env. TLS enrollment stays per-Agent.
        offline_runtime = runtime_script.replace(
            "subprocess.run(['runuser'", "env['SONAR_XRAY_LOCAL_ARCHIVE']='"+local_path+"'\nenv['SONAR_XRAY_COMPAT_LOCAL_ARCHIVE']='/var/lib/sonar-agent/.sonar-compat-runtime.zip'\nsubprocess.run(['runuser'")
        ok, out = run("python3 - <<'SONAR_RUNTIME_PY'\n" + offline_runtime + '\nSONAR_RUNTIME_PY', 540)
        run('rm -f /var/lib/sonar-agent/.sonar-runtime.zip /var/lib/sonar-agent/.sonar-compat-runtime.zip', 20)
        if not ok:return fail('XRAY_OFFLINE_PROVISION_FAILED: '+str(out)[-320:])
    quota = os.getenv('SONAR_AGENT_CPU_QUOTA', '60%')
    if not __import__('re').fullmatch(r'[1-9][0-9]{0,3}%', quota):
        return fail('Invalid agent CPU quota')
    unit = f'''[Unit]
Description=Sonar Monitor Agent
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=120
StartLimitBurst=8
[Service]
Type=simple
User=sonar-agent
Group=sonar-agent
WorkingDirectory=/var/lib/sonar-agent
EnvironmentFile=/etc/sonar-agent.env
ExecStart=/opt/sonar-agent-venv/bin/python -u /opt/sonar-agent/monitor_agent.py {ws_port}
LogNamespace=sonar
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/var/lib/sonar-agent
LimitNOFILE=4096
Nice=15
IOSchedulingClass=idle
CPUWeight=20
CPUQuota={quota}
Environment=SONAR_AGENT_MAX_TESTS=3
Restart=on-failure
RestartSec=3
[Install]
WantedBy=multi-user.target
'''
    command = ("install -d -m 0755 /etc/systemd/journald@sonar.conf.d\n"
               "printf '[Journal]\\nSystemMaxUse=128M\\nRuntimeMaxUse=64M\\nMaxRetentionSec=30day\\n' > /etc/systemd/journald@sonar.conf.d/retention.conf\n"
               "chmod 0644 /etc/systemd/journald@sonar.conf.d/retention.conf\n"
               "cat > /etc/systemd/system/sonar-agent.service <<'SONAR_UNIT'\n" + unit + 'SONAR_UNIT\n'
               'chmod 0644 /etc/systemd/system/sonar-agent.service\n'
               'systemd-analyze verify /etc/systemd/system/sonar-agent.service\n'
               'systemctl daemon-reload\nsystemctl enable sonar-agent\nsystemctl restart sonar-agent\n'
               f"for n in $(seq 1 20); do if systemctl is-active --quiet sonar-agent && ss -H -lntp 'sport = :{ws_port}' | grep -Fq \"pid=$(systemctl show sonar-agent.service -p MainPID --value),\"; then exit 0; fi; sleep 0.5; done\n"
               'echo AGENT_LISTENER_FAILED >&2\nexit 6\n')
    _emit(progress, 'service', 'فعال‌سازی و تست سرویس systemd')
    ok, out = run(command, 45)
    if not ok:
        return fail('AGENT_SERVICE_FAILED: ' + out[-700:])
    ok, cert = run('cat /etc/sonar-agent/tls.crt', 20)
    if not ok:
        return fail('AGENT_CERTIFICATE_READ_FAILED')
    bot_ip = monitor.get_bot_public_ip()
    firewall = 'Bot public IP unavailable; check the agent firewall manually.'
    if bot_ip:
        allowed, firewall = monitor.whitelist_bot_ip(ip, port, user, password, bot_ip, ws_port)
        if not allowed:
            return fail('AGENT_FIREWALL_FAILED: ' + firewall[-500:])
    _emit(progress, 'wss', 'تست اتصال واقعی WSS و TLS با پنل')
    from ws_client import WebSocketPool
    async def probe():
        pool = WebSocketPool(max_per_key=1, open_timeout=6, acquire_timeout=8)
        try:
            for attempt in range(3):
                result = await pool.request(ip, ws_port, token, {'action': 'get_stats'},
                                            timeout=10, retries=0, tls_certificate=cert.strip())
                if result.get('status') == 'Online' and result.get('capabilities', {}).get('xray_ready'):
                    return True
                if attempt < 2:
                    await asyncio.sleep(1)
            return False
        finally:
            await pool.close_all()
    if not asyncio.run(probe()):
        return fail(f'WSS_HEALTH_FAILED: از میزبان ربات اتصال TLS/توکن/Xray روی {ws_port} تأیید نشد؛ فایروال و سرویس را بررسی کنید.')
    try:
        if rotate_token:db.store_agent_certificate(ip,port,cert.strip(),ws_port,token=token)
        else:db.store_agent_certificate(ip,port,cert.strip(),ws_port)
    except Exception:
        return fail('AGENT_TRANSPORT_COMMIT_FAILED: ثبت ارتباط امن ناموفق بود؛ نسخه قبلی بازیابی می‌شود.')
    _emit(progress, 'success', 'WSS، TLS و قابلیت Xray تأیید شدند')
    # Only garbage collect prior venv generations AFTER successful WSS readiness.
    # Retain exactly one verified previous environment for future manual rollback.
    commit_venv(run,previous_venv,progress)
    if backup_path:run('rm -rf -- '+shlex.quote(backup_path), 35)
    port_note = (f'پورت درخواستی {requested_ws_port} اشغال بود؛ پورت امن {ws_port} انتخاب و پس از تأیید TLS در دیتابیس ثبت شد.\n'
                 if ws_port != requested_ws_port else '')
    return True, f'{port_note}ایجنت و Xray نصب شدند؛ اتصال WSS:{ws_port} با TLS و توکن آزموده شد.\n{firewall}'
