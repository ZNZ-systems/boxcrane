#!/usr/bin/env python3
"""The import, run and diff of `bx`, on AWS Lambda MicroVMs. An example, not part of `bx`.

  mvm.py setup [arm64|x86_64] [MIB]    role, bucket and image (once)
  mvm.py up NAME [arm64|x86_64] [MIB]
  mvm.py import NAME DIR               committed HEAD of DIR into ~/project
  mvm.py run NAME -- COMMAND ARG...    in ~/project
  mvm.py exec NAME -- COMMAND ARG...   in the home folder
  mvm.py root NAME -- COMMAND ARG...   as root: sudo does not work, Lambda sets no_new_privs
  mvm.py diff NAME                     a patch against the import
  mvm.py suspend|resume|rm NAME
  mvm.py teardown                      removes all that this program made, and nothing else
"""
import contextlib, fcntl, functools, http.client, io, json, os, pathlib, secrets, socket, ssl, struct, subprocess, sys, time, zipfile
import boto3
from botocore.config import Config

REGION, PREFIX = os.environ.get('MVM_REGION', 'eu-central-1'), 'boxcrane-microvm-example'
HERE = pathlib.Path(__file__).resolve().parent
TAGS = {'project': PREFIX}
CONNECTOR = f'arn:aws:lambda:{REGION}:aws:network-connector:aws-network-connector:'
session = boto3.Session(region_name=REGION)
api = session.client('lambda-microvms', config=Config(retries={'mode': 'standard', 'max_attempts': 5}, max_pool_connections=64))
TLS = ssl.create_default_context()


@functools.cache
def account(): return session.client('sts').get_caller_identity()['Account']


def record():
    """The file that says what this program made in this account and region."""
    return pathlib.Path.home() / f'.local/state/{PREFIX}/{account()}-{REGION}.json'


def load(): return json.loads(record().read_text()) if record().exists() else {'images': {}, 'vms': {}, 'made': []}


@contextlib.contextmanager
def change():
    """The record, for one program at a time. Whatever a failed block has noted so far is kept."""
    record().parent.mkdir(parents=True, exist_ok=True)
    with open(f'{record()}.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load()
        try: yield state
        finally: record().write_text(json.dumps(state, indent=1))


class VM:
    def __init__(self, id, endpoint):
        self.id, self.endpoint, self.token, self.until, self.line = id, endpoint, None, 0, None

    @classmethod
    def start(cls, image, seconds=3600, **more):
        r = api.run_microvm(imageIdentifier=image, maximumDurationInSeconds=seconds,
                            ingressNetworkConnectors=[CONNECTOR + 'HTTP_INGRESS'],
                            egressNetworkConnectors=[CONNECTOR + 'INTERNET_EGRESS'], **more)
        return cls(r['microvmId'], r['endpoint'])

    def auth(self):
        if time.time() > self.until:
            r = api.create_microvm_auth_token(microvmIdentifier=self.id, expirationInMinutes=60, allowedPorts=[{'port': 8080}])
            self.token, self.until = r['authToken']['X-aws-proxy-auth'], time.time() + 3300
        return self.token

    def connect(self):
        if not self.line:
            self.line = http.client.HTTPSConnection(self.endpoint, timeout=60, context=TLS)
            self.line.connect()
            self.line.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return self.line

    def drop(self):
        if self.line: self.line.close()
        self.line = None

    def exec(self, argv, stdin=b'', cwd=None, out=None, err=None, user='agent'):
        """The exit code, standard output and standard error. With `out` and `err`, writes them as they come."""
        head = json.dumps({'argv': argv, 'cwd': cwd, 'user': user}).encode()
        line = self.connect()
        line.request('POST', '/exec', struct.pack('>I', len(head)) + head + stdin, {'X-aws-proxy-auth': self.auth()})
        r = line.getresponse()
        if r.status != 200:
            text = r.read()
            raise ConnectionError(f'{r.status} {text[:200]!r}')
        got = {1: bytearray(), 2: bytearray()}
        while True:
            kind, size = struct.unpack('>BI', r.read(5))
            data = r.read(size)
            if kind == 3:
                r.read()
                return int(data), bytes(got[1]), bytes(got[2])
            if kind:
                to = {1: out, 2: err}[kind]
                if to: to.write(data); to.flush()
                else: got[kind] += data

    def ready(self, limit=120):
        """Waits until Linux runs a command. Returns what the endpoint answered before that."""
        before, end = [], time.monotonic() + limit
        while True:
            try:
                if self.exec(['true'])[0] == 0: return before
            except (OSError, http.client.HTTPException, struct.error) as e:
                before.append(str(e)[:120])
                self.drop()
                if time.monotonic() > end: raise
                time.sleep(.02)

    def state(self): return api.get_microvm(microvmIdentifier=self.id)['state']

    def wait(self, state, limit=120):
        end = time.monotonic() + limit
        while (now := self.state()) != state:
            if time.monotonic() > end: raise TimeoutError(f'{self.id} is {now}, not {state}')
            time.sleep(.1)

    def suspend(self): api.suspend_microvm(microvmIdentifier=self.id)
    def resume(self): api.resume_microvm(microvmIdentifier=self.id)

    def rm(self):
        self.drop()
        terminate(self.id)

    def push(self, folder):
        tar = subprocess.run(['git', '-C', folder, 'archive', 'HEAD'], check=True, stdout=subprocess.PIPE).stdout
        # As `bx import` does it: the project appears only once it is complete. A stream that was cut
        # between two files satisfies tar, so a last line marks the end.
        code, _, err = self.exec(['bash', '-c', '''set -eu
            if [[ -e project || -L project ]]; then echo "~/project exists" >&2; exit 1; fi
            stage=$(mktemp -d .import.XXXXXXXX); trap 'rm -rf -- "$stage"' EXIT
            tar -xf - --no-same-owner -C "$stage"
            [[ "$(cat)" == complete ]] || { echo "The copy is incomplete. Nothing was imported." >&2; exit 1; }
            (cd "$stage"; git init -q -b main; git add -Af
             git -c user.name=boxcrane -c user.email=boxcrane@localhost commit --allow-empty -qm import; git tag boxcrane-import)
            mv -Tn -- "$stage" project; [[ ! -d "$stage" ]]'''], tar + b'complete\n')
        if code: raise RuntimeError(err.decode())
        return len(tar)

    def diff(self):
        # In an index of its own, so that looking at a patch never stages the agent's files.
        code, out, err = self.exec(['bash', '-c', '''set -e; stage=$(mktemp -d); trap 'rm -rf -- "$stage"' EXIT; export GIT_INDEX_FILE=$stage/index
            git read-tree HEAD; git add --all; git diff --cached --binary --no-ext-diff --no-textconv boxcrane-import'''], cwd='/home/agent/project')
        if code: raise RuntimeError(err.decode())
        return out


def setup(arch='arm64', mib=2048):
    s3, iam = session.client('s3'), session.client('iam')
    with change() as state:
        if 'bucket' not in state:
            name = f'{PREFIX}-{secrets.token_hex(6)}'
            # S3 wants no location for its first region, and one for every other.
            s3.create_bucket(Bucket=name, **({} if REGION == 'us-east-1' else {'CreateBucketConfiguration': {'LocationConstraint': REGION}}))
            state['bucket'] = name
        trust = {'Version': '2012-10-17', 'Statement': [{'Effect': 'Allow', 'Principal': {'Service': 'lambda.amazonaws.com'}, 'Action': 'sts:AssumeRole',
                                                          'Condition': {'StringEquals': {'aws:SourceAccount': account()}}}]}
        may = {'Version': '2012-10-17', 'Statement': [
            {'Effect': 'Allow', 'Action': 's3:GetObject', 'Resource': f'arn:aws:s3:::{state["bucket"]}/*'},
            {'Effect': 'Allow', 'Action': ['logs:CreateLogGroup', 'logs:CreateLogStream', 'logs:PutLogEvents'],
             'Resource': f'arn:aws:logs:{REGION}:{account()}:log-group:/aws/lambda-microvms/{PREFIX}*'}]}
        new = 'role' not in state
        if new:
            name = f'{PREFIX}-build-{secrets.token_hex(3)}'
            iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps(trust), Tags=[{'Key': k, 'Value': v} for k, v in TAGS.items()])
            state['role'] = name
        iam.put_role_policy(RoleName=state['role'], PolicyName='build', PolicyDocument=json.dumps(may))
        if new: time.sleep(12)  # until Lambda may use it
    z = io.BytesIO()
    with zipfile.ZipFile(z, 'w', zipfile.ZIP_DEFLATED) as f:
        for p in sorted((HERE / 'image').iterdir()): f.write(p, p.name)
    key = f'{secrets.token_hex(4)}.zip'
    s3.put_object(Bucket=state['bucket'], Key=key, Body=z.getvalue())
    name = f'{PREFIX}-{arch}-{mib}-{secrets.token_hex(3)}'
    began = time.monotonic()
    r = api.create_microvm_image(
        name=name, baseImageArn=f'arn:aws:lambda:{REGION}:aws:microvm-image:al2023-1', buildRoleArn=f'arn:aws:iam::{account()}:role/{state["role"]}',
        codeArtifact={'uri': f's3://{state["bucket"]}/{key}'}, cpuConfigurations=[{'architecture': {'arm64': 'ARM_64', 'x86_64': 'X86_64'}[arch]}],
        resources=[{'minimumMemoryInMiB': mib}], additionalOsCapabilities=['ALL'], tags=TAGS,
        hooks={'port': 8080, 'microvmImageHooks': {'ready': 'ENABLED', 'readyTimeoutInSeconds': 120, 'validate': 'ENABLED', 'validateTimeoutInSeconds': 60}})
    arn = r['imageArn']
    with change() as state: state['made'].append(arn)
    while (now := api.get_microvm_image(imageIdentifier=arn))['state'] in ('CREATING', 'PENDING'): time.sleep(2)
    print(f'{arch} {mib} MiB: {now["state"]} after {time.monotonic() - began:.0f} s')
    if now['state'] != 'CREATED': sys.exit(json.dumps(now, default=str))
    with change() as state: state['images'][f'{arch}-{mib}'] = arn


def image_state(arn):
    try: return api.get_microvm_image(imageIdentifier=arn)['state']
    except api.exceptions.ResourceNotFoundException: return 'DELETED'


def terminate(id):
    try: api.terminate_microvm(microvmIdentifier=id)
    except api.exceptions.ResourceNotFoundException: pass


def teardown(limit=900):
    """Forgets a thing only once it is gone, so that whatever fails can be tried again."""
    state, logs, end = load(), session.client('logs'), time.monotonic() + limit
    for arn in state['made']:
        while image_state(arn) not in ('DELETING', 'DELETED'):
            for vm in (v for page in api.get_paginator('list_microvms').paginate(imageIdentifier=arn) for v in page['items']):
                if vm['state'] not in ('TERMINATED', 'TERMINATING'): terminate(vm['microvmId'])
            try: api.delete_microvm_image(imageIdentifier=arn); break
            except api.exceptions.ValidationException as e:  # Lambda keeps the image until its last MicroVM is gone
                if 'running microvms' not in str(e) or time.monotonic() > end: raise
                time.sleep(2)
    if state['made']: print('Waiting until AWS has deleted the images. This can take some minutes.')
    for arn in state['made']:
        while (now := image_state(arn)) != 'DELETED':
            if now != 'DELETING' or time.monotonic() > end: sys.exit(f'{arn} is {now}. Run teardown again later.')
            time.sleep(5)
        try: logs.delete_log_group(logGroupName=f'/aws/lambda-microvms/{arn.split(":")[-1]}')
        except logs.exceptions.ResourceNotFoundException: pass
        with change() as s: s['made'].remove(arn); s['images'] = {k: v for k, v in s['images'].items() if v != arn}
    with change() as s: s['vms'] = {}
    if 'bucket' in state:
        b = session.resource('s3').Bucket(state['bucket']); b.objects.all().delete(); b.delete()
        with change() as s: del s['bucket']
    if 'role' in state:
        iam = session.client('iam')
        iam.delete_role_policy(RoleName=state['role'], PolicyName='build'); iam.delete_role(RoleName=state['role'])
        with change() as s: del s['role']


def main(a):
    if not a: sys.exit(__doc__)
    verb, state = a[0], load()
    if verb == 'setup': return setup(*(a[1:2] or ['arm64']), *map(int, a[2:3]))
    if verb == 'teardown': return teardown()
    if verb == 'up':
        kind = '-'.join(a[2:4] + ['arm64', '2048'][len(a[2:4]):])
        with change() as state:  # until the MicroVM is noted, so that two calls cannot both take the name
            if a[1] in state['vms']: sys.exit(f'{a[1]} exists')
            if kind not in state['images']: sys.exit(f'no image {kind}. Make it with: mvm.py setup {kind.replace("-", " ")}')
            vm = VM.start(state['images'][kind])
            state['vms'][a[1]] = {'id': vm.id, 'endpoint': vm.endpoint}
        vm.ready()
        return
    if a[1] not in state['vms']: sys.exit(f'no MicroVM {a[1]}. Start it with: mvm.py up {a[1]}')
    vm = VM(**state['vms'][a[1]])
    if verb != 'rm':
        now = vm.state()
        if now in ('TERMINATING', 'TERMINATED'): sys.exit(f'{a[1]} has ended. Forget it with: mvm.py rm {a[1]}')
        # A command would wake it too, but the first time that took 8 s, and this 0.25 s.
        if now == 'SUSPENDED' and verb != 'suspend':
            vm.resume()
            vm.ready()  # The endpoint can answer 502 at first, and the command itself must run only once.
    if verb == 'import': vm.push(a[2])
    elif verb in ('run', 'exec', 'root'):
        stdin = b'' if sys.stdin.isatty() else sys.stdin.buffer.read()
        sys.exit(vm.exec(a[a.index('--') + 1:], stdin, '/home/agent/project' if verb == 'run' else None, sys.stdout.buffer, sys.stderr.buffer,
                         'root' if verb == 'root' else 'agent')[0])
    elif verb == 'diff': sys.stdout.buffer.write(vm.diff())
    elif verb == 'suspend': vm.suspend(); vm.wait('SUSPENDED')
    elif verb == 'resume': pass  # done above
    elif verb == 'rm':
        vm.rm()
        with change() as state: del state['vms'][a[1]]
    else: sys.exit(__doc__)


if __name__ == '__main__': main(sys.argv[1:])
