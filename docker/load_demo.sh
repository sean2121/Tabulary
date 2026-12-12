#!/bin/sh
# Loads two demos into their own databases on first start. Neither is bundled: both are downloaded from their
# official repositories (the university data has no license file; the Fabric IQ sample is MIT).
[ "${LOAD_DEMO:-1}" = "1" ] || exit 0
export PGHOST="${DEMO_DB_HOST:-postgres}" PGPORT="${DEMO_DB_PORT:-5432}" PGUSER="${DEMO_DB_USER:-buo}" PGPASSWORD="${DEMO_DB_PASSWORD:-buo}"
main="${DEMO_DB_NAME:-buo}"
for i in $(seq 1 30); do psql -d "$main" -tAc "select 1" >/dev/null 2>&1 && break; sleep 1; done
present() { psql -d "$main" -tAc "select 1 from pg_database where datname='$1'" | grep -q 1; }

# University demo (Ontop tutorial)
if present uni; then
  echo "demo: university database already present"
else
  echo "demo: loading the university demo from ontop/ontop-tutorial"
  tmp=$(mktemp)
  if curl -fsSL -o "$tmp" https://raw.githubusercontent.com/ontop/ontop-tutorial/master/basic/dataset-no-ssn.sql; then
    psql -d "$main" -qc "create database uni" && psql -d uni -q -f "$tmp"
  else
    echo "demo: download failed (offline?); the university demo is skipped"
  fi
  rm -f "$tmp"
fi

# Fabric IQ sample (the data of Microsoft's ontology tutorial, MIT): one CSV file per table
fabric="${FABRIC_DB_NAME:-fabric_iq}"
if present "$fabric"; then
  echo "demo: Fabric IQ sample already present"
else
  echo "demo: loading the Fabric IQ sample from microsoft/fabric-samples"
  src=https://raw.githubusercontent.com/microsoft/fabric-samples/main/docs-samples/iq/ontology/new-experience
  dir=$(mktemp -d); ok=1
  for t in dim_refrigeration_units dimlocations dimproducts dimsuppliers fact_inventory_positions factshipments refrigeration_telemetry; do
    curl -fsSL -o "$dir/$t.csv" "$src/$t.csv" || ok=0
  done
  cp "$(dirname "$0")/fabric_iq_factsales.csv" "$dir/factsales.csv"  # upstream ships sales only inside SalesReport.pbix; this is that table as CSV
  if [ "$ok" = 1 ]; then
    psql -d "$main" -qc "create database $fabric" && psql -d "$fabric" -q -v ON_ERROR_STOP=1 -f "$(dirname "$0")/fabric_iq.sql" &&
    for f in "$dir"/*.csv; do
      t=$(basename "$f" .csv)
      psql -d "$fabric" -q -v ON_ERROR_STOP=1 -c "\\copy $t from '$f' with (format csv, header true)" || { psql -d "$main" -qc "drop database $fabric"; break; }
    done
  else
    echo "demo: download failed (offline?); the Fabric IQ sample is skipped"
  fi
  rm -rf "$dir"
fi
exit 0
