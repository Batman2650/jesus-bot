param(
    [Parameter(Mandatory=$true)][string]$ServerIP,
    [string]$RepoUrl = 'https://github.com/Batman2650/jesus-bot.git',
    [string]$AppDir = '/opt/jesus-self'
)
$ErrorActionPreference = 'Stop'
Set-Location 'C:\Self project'

$sshOpts = @('-o','StrictHostKeyChecking=accept-new','-o','UserKnownHostsFile=' + (Join-Path $env:USERPROFILE '.ssh\known_hosts'))

Write-Host '=== 1) Prepare server (install git/curl, clone repo) ==='
$remote = @"
set -e
apt-get update -y
apt-get install -y git curl ca-certificates
if [ ! -d '$AppDir/.git' ]; then
  mkdir -p '$AppDir'
  git clone '$RepoUrl' '$AppDir'
else
  cd '$AppDir' && git pull --ff-only || true
fi
"@
& ssh @sshOpts root@$ServerIP $remote
if ($LASTEXITCODE -ne 0) { throw "SSH prepare failed (exit $LASTEXITCODE)" }

Write-Host '=== 2) Upload .env ==='
& scp @sshOpts '.env' "root@${ServerIP}:$AppDir/.env"
if ($LASTEXITCODE -ne 0) { throw "SCP .env failed (exit $LASTEXITCODE)" }

Write-Host '=== 3) Upload deploy_raw.sh ==='
& scp @sshOpts 'deploy_raw.sh' "root@${ServerIP}:$AppDir/deploy_raw.sh"
if ($LASTEXITCODE -ne 0) { throw "SCP deploy_raw.sh failed (exit $LASTEXITCODE)" }

Write-Host '=== 4) Build and run Docker ==='
$run = @"
set -e
cd '$AppDir'
chmod +x deploy_raw.sh
bash deploy_raw.sh '$RepoUrl'
"@
& ssh @sshOpts root@$ServerIP $run
if ($LASTEXITCODE -ne 0) { throw "Remote deploy failed (exit $LASTEXITCODE)" }

Write-Host '=== 5) Health check ==='
& ssh @sshOpts root@$ServerIP "curl -fsS http://127.0.0.1:8080/ || true; echo; docker logs --tail 30 jesus-self 2>&1 || true"
Write-Host 'DONE.'
