#!/bin/bash
# ec2.sh up      starts an arm64 server on EC2 and adds it to `bx remote` as "ec2"
# ec2.sh down    deletes the server with everything on it, and its firewall rule and key
# Needs the AWS CLI, ssh and bx. AWS_PROFILE and AWS_REGION choose the account and the region.
set -euo pipefail
export AWS_PAGER=''
type=${TYPE:-t4g.medium} disk=${DISK_GB:-30} key=$HOME/.ssh/bx-remote-ec2
here=$(cd "$(dirname "$0")" && pwd)
# The name, account, region and address of the server that `up` made. `down` touches nothing without that name.
# The second line is RUN_ID, with which a script can tell its own server from another one.
record=$HOME/.local/state/bx-remote-ec2
fail() { echo "$*" >&2; exit 1; }
ec2() { aws ec2 "$@" --output text; }
account() { aws sts get-caller-identity --query Account --output text; }
server() { ec2 describe-instances --filters "Name=tag:Name,Values=$name" Name=instance-state-name,Values=pending,running,stopping,stopped --query "Reservations[].Instances[].$1"; }

up() {
  ! bx remote list | grep -q '^ec2 ' || fail "bx remote has an \"ec2\" already. If it is from this script, delete it with: $0 down"
  region=${AWS_REGION:-$(aws configure get region || true)}
  [[ -n $region ]] || fail "Choose a region with AWS_REGION"
  export AWS_REGION=$region AWS_DEFAULT_REGION=$region
  name=bx-remote-ec2-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')
  made="$name $(account) $region"
  mkdir -p "$(dirname "$record")"
  (set -o noclobber; printf '%s\n' "$made" "${RUN_ID:-}" >"$record") 2>/dev/null || fail "This script has made a server already. Delete it with: $0 down"

  [[ -e $key ]] || ssh-keygen -q -t ed25519 -N '' -C bx-remote-ec2 -f "$key"
  ec2 import-key-pair --key-name "$name" --public-key-material "fileb://$key.pub" --query KeyName >/dev/null
  vpc=$(ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId')
  group=$(ec2 create-security-group --group-name "$name" --description "SSH for bx remote" --vpc-id "$vpc" --query GroupId)
  ec2 authorize-security-group-ingress --group-id "$group" --protocol tcp --port 22 --cidr "$(curl -fsS https://checkip.amazonaws.com)/32" --query Return >/dev/null
  start=$(cat <<EOF
#!/bin/bash
set -e
export DEBIAN_FRONTEND=noninteractive
echo '$(base64 <"$here/bx" | tr -d '\n')' | base64 -d >/usr/local/bin/bx
chmod 755 /usr/local/bin/bx
apt-get -qq update
apt-get install -y -qq --no-install-recommends git tmux build-essential docker.io docker-compose-v2 docker-buildx
curl -fsSL --retry 3 https://nodejs.org/dist/v24.24.0/node-v24.24.0-linux-arm64.tar.xz -o /tmp/node.tar.xz
echo '1d72b6c0f94bed300f455af7a57c373b1b899cf6768c51176b336a200db5de31  /tmp/node.tar.xz' | sha256sum -c -
tar -C /usr/local --strip-components=1 -xJf /tmp/node.tar.xz
touch /var/lib/bx-ready
EOF
  )
  id=$(ec2 run-instances --image-id resolve:ssm:/aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id \
    --instance-type "$type" --key-name "$name" --security-group-ids "$group" --user-data "$start" --metadata-options HttpTokens=required \
    --block-device-mappings "DeviceName=/dev/sda1,Ebs={VolumeSize=$disk,VolumeType=gp3,Encrypted=true}" \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$name}]" --query 'Instances[0].InstanceId')
  aws ec2 wait instance-running --instance-ids "$id"
  ip=$(server PublicIpAddress)
  printf '%s\n' "$made $ip" "${RUN_ID:-}" >"$record"
  echo "Waiting for $ip to install its tools"
  for _ in {1..100}; do
    ssh -i "$key" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 "ubuntu@$ip" test -e /var/lib/bx-ready 2>/dev/null && ready=1 && break
    sleep 2
  done
  [[ -n ${ready:-} ]] || fail "It is not ready. See /var/log/cloud-init-output.log on ubuntu@$ip, or delete it with: $0 down"
  bx remote add ec2 "ubuntu@$ip" --identity "$key"
  echo "Try: bx --host ec2 start dev"
}

down() {
  [[ -s $record ]] || fail "This script has made no server here, so there is nothing to delete"
  read -r name owner region ip <"$record"
  export AWS_REGION=$region AWS_DEFAULT_REGION=$region
  [[ $(account) == "$owner" ]] || fail "The server is in the AWS account $owner. Choose that with AWS_PROFILE"
  id=$(server InstanceId)
  if [[ -n $id ]]; then
    ec2 terminate-instances --instance-ids "$id" --query 'TerminatingInstances[].InstanceId'
    aws ec2 wait instance-terminated --instance-ids "$id"
  fi
  group=$(ec2 describe-security-groups --filters "Name=group-name,Values=$name" --query 'SecurityGroups[].GroupId')
  [[ -z $group ]] || ec2 delete-security-group --group-id "$group" --query Return >/dev/null
  ec2 delete-key-pair --key-name "$name" --query Return >/dev/null
  if [[ -n $ip ]]; then
    # AWS gives the address to somebody else, who has another host key.
    ssh-keygen -R "$ip" >/dev/null 2>&1 || true
    ! bx remote list | grep -q "^ec2  ubuntu@$ip\b" || bx remote rm ec2
  fi
  rm -f -- "$record"
}

case ${1:-} in up | down) "$1" ;; *) sed -n '2,4s/^# //p' "$0"; exit 2 ;; esac
