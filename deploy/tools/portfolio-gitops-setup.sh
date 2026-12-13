#!/bin/bash -eu

## [Init] git cloneを手動ですること

if [ "$(id -u)" -ne 0 ]; then
  echo "root権限で実行してください" >&2
  exit 1
fi

set -a
source ../portfolio-gitops
set +a

mkdir -p /usr/local/sbin
mkdir -p /etc/portfolio-gitops
chmod 700 /etc/portfolio-gitops

cp -a ../portfolio-gitops-deploy.sh /usr/local/sbin/portfolio-gitops-deploy.sh
cp -a ../portfolio-gitops /etc/default/portfolio-gitops
cp -a ../portfolio-gitops.service /etc/systemd/system/portfolio-gitops.service
cp -a ../portfolio-gitops.timer /etc/systemd/system/portfolio-gitops.timer

chmod 600 /etc/default/portfolio-gitops
chown root:root /usr/local/sbin/portfolio-gitops-deploy.sh
chmod 700 /usr/local/sbin/portfolio-gitops-deploy.sh
chmod 644 /etc/systemd/system/portfolio-gitops.service /etc/systemd/system/portfolio-gitops.timer

systemctl daemon-reload

systemctl start portfolio-gitops.service
echo "サービス起動までの待つ" && sleep 30
systemctl enable --now portfolio-gitops.timer

exit 0
