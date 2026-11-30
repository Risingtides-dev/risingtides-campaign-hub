#!/usr/bin/env bash
# Rising Tides Campaign API: list every campaign, then pull every post.
# Usage: RT_BASE_URL=https://api.risingtidesviral.com RT_API_KEY=... ./quickstart.sh
# Needs curl and jq.
set -euo pipefail

: "${RT_BASE_URL:?Set RT_BASE_URL to the base URL we sent you}"
: "${RT_API_KEY:?Set RT_API_KEY to your key}"
auth=(-H "Authorization: Bearer ${RT_API_KEY}")

echo "== health =="
curl -fsS "${RT_BASE_URL}/health"
echo

echo "== campaigns =="
campaigns=$(curl -fsS "${RT_BASE_URL}/api/v1/campaigns" "${auth[@]}")
echo "${campaigns}" | jq -r '.campaigns[] | [.id, .status, .artist, .song, (.tracking.post_count // 0), (.tracking.total_views // 0)] | @tsv'

echo "== posts per campaign =="
for id in $(echo "${campaigns}" | jq -r '.campaigns[] | select(.tracking != null) | .id'); do
  curl -fsS "${RT_BASE_URL}/api/v1/campaigns/${id}" "${auth[@]}" \
    | jq -r --arg id "${id}" '.tracking.posts[] | [$id, .platform, .url, .views, .likes, .upload_date] | @tsv'
done
