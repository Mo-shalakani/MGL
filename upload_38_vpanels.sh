#!/usr/bin/env bash

API_URL="http://localhost:8787"   # <-- set this
API_KEY="dev-api-key"       # <-- set this


input_file="7.resources/vpanels.csv"

while IFS= read -r line; do
  # skip empty lines
  [ -z "$line" ] && continue

  # extract name (first field, between first pair of quotes)
  name=${line%%","*}
  name=${name#\"}
  name=${name%\"}

  # extract genes string (second field, everything after first "," and strip quotes)
  genes_str=${line#*\",\"}
  genes_str=${genes_str%\"}

  # split genes on commas into an array
  IFS=',' read -ra genes <<< "$genes_str"

  # build JSON array: ["GENE1","GENE2",...]
  json_genes=$(printf '"%s",' "${genes[@]}")
  json_genes="[${json_genes%,}]"
  echo $name
  # build and send the POST
  curl -X POST "$API_URL/api/vpanels" \
    -H "X-API-Key: $API_KEY" \
    -H "Content-Type: application/json" \
    -d "$(printf '{"code":"%s","name":"%s","vaf":0.03,"active":true,"genes":%s,"allowed_panels":["RMH200Solidv3.0"]}' \
          "$name" "$name" "$json_genes")"

  echo    # just for readability between calls

  curl -X POST "$API_URL/api/vpanels" \
    -H "X-API-Key: $API_KEY" \
    -H "Content-Type: application/json" \
    -d "$(printf '{"code":"%s","name":"%s","vaf":0.01,"active":true,"genes":%s,"allowed_panels":["Haemoncv3.1"]}' \
          "$name" "$name" "$json_genes")"

  echo


done < "$input_file"


# TO UPDATE MPN etc - 
#docker compose -f docker-compose.local.yml exec app python scripts/vpanel_cli.py list
#docker compose -f docker-compose.local.yml exec app python scripts/vpanel_cli.py set-vaf 42 0.03

