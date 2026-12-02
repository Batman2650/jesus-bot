#!/usr/bin/env bash
# ============================================================
# oci-arm-host-capacity.sh
# Retry loop that keeps trying to launch an Oracle Arm A1 instance
# until capacity is available in your chosen AD/region.
#
# PREREQUISITES (on your LAPTOP, not the server):
#   1) Install OCI CLI:
#        bash -c "$(curl -L https://raw.githubusercontent.com/oracle/oci-cli/master/scripts/install/install.sh)"
#   2) Configure it:  oci setup config
#      (paste your tenancy/user OCID, region, API key)
#   3) Find OCIDs:
#        oci iam availability-domain list
#        oci compute image list --compartment-id <compartment-ocid> \
#            --operating-system "Canonical Ubuntu" --operating-system-version "22.04" \
#            --shape "VM.Standard.A1.Flex" --query "data[0].id" --raw-output
#        oci network subnet list --compartment-id <compartment-ocid>
#
# USAGE:
#   export COMPARTMENT_ID="ocid1.compartment.oc1..xxx"
#   export AVAILABILITY_DOMAIN="xxxx:eu-frankfurt-1:AD-1"
#   export SUBNET_ID="ocid1.subnet.oc1..xxx"
#   export IMAGE_ID="ocid1.image.oc1..xxx"
#   export SSH_PUBKEY="$(cat ~/.ssh/id_ed25519.pub)"
#   bash oci-arm-host-capacity.sh
#
# Defaults below: 2 OCPU, 12 GB RAM (Oracle Always Free maximum since Jun 2026).
# ============================================================
set -uo pipefail

: "${COMPARTMENT_ID:?set COMPARTMENT_ID}"
: "${AVAILABILITY_DOMAIN:?set AVAILABILITY_DOMAIN}"
: "${SUBNET_ID:?set SUBNET_ID}"
: "${IMAGE_ID:?set IMAGE_ID}"
: "${SSH_PUBKEY:?set SSH_PUBKEY}"

OCPUS="${OCPUS:-2}"
MEM_GB="${MEM_GB:-12}"
DISPLAY_NAME="${DISPLAY_NAME:-jesus-self}"
SHAPE="VM.Standard.A1.Flex"
RETRY_SECS="${RETRY_SECS:-60}"

RESULT_FILE="arm-launch-result.json"
rm -f "$RESULT_FILE"

attempt=0
while true; do
  attempt=$((attempt+1))
  ts=$(date '+%Y-%m-%d %H:%M:%S')
  echo "[$ts] attempt #$attempt — trying to launch $SHAPE ($OCPUS OCPU / ${MEM_GB}GB) in $AVAILABILITY_DOMAIN ..."

  out=$(oci compute instance launch \
      --compartment-id "$COMPARTMENT_ID" \
      --availability-domain "$AVAILABILITY_DOMAIN" \
      --shape "$SHAPE" \
      --shape-config "{\"ocpus\":$OCPUS,\"memoryInGBs\":$MEM_GB}" \
      --image-id "$IMAGE_ID" \
      --subnet-id "$SUBNET_ID" \
      --assign-public-ip true \
      --display-name "$DISPLAY_NAME" \
      --metadata "{\"ssh_authorized_keys\":\"$SSH_PUBKEY\"}" \
      --wait-for-state RUNNING \
      --wait-interval-seconds 15 \
      --max-wait-seconds 180 2>&1)
  rc=$?

  if [ $rc -eq 0 ]; then
    echo "$out" > "$RESULT_FILE"
    echo ""
    echo "========================================================"
    echo " SUCCESS! Instance is RUNNING. Result saved to $RESULT_FILE"
    echo " Fetch public IP with:"
    echo "   oci compute instance list-vnics --instance-id \$(jq -r '.data.id' $RESULT_FILE)"
    echo "========================================================"
    exit 0
  fi

  if echo "$out" | grep -qiE 'Out of host capacity|capacity'; then
    echo "   -> Out of host capacity. Retrying in ${RETRY_SECS}s..."
  elif echo "$out" | grep -qiE 'LimitExceeded|QuotaExceeded'; then
    echo "   -> Quota exceeded (you may already have an A1 instance). Stopping."
    echo "$out"
    exit 1
  else
    echo "   -> Unexpected error:"
    echo "$out" | head -20
    echo "   Retrying in ${RETRY_SECS}s..."
  fi

  sleep "$RETRY_SECS"
done
