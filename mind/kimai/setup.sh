#!/bin/sh
# Start Kimai from nothing in Docker (MariaDB and Kimai on the network kinet) and seed
# it: boss (super admin, user 1) and worker (user 2) with API tokens, customer Acme,
# project Site and the global activity Build. The database is dumped to /seed.sql in
# kdb, which reset.sh loads. Prints the tokens as NAME=value lines.
set -e
B=http://localhost:8001/api
docker rm -f kimai kdb >/dev/null 2>&1 || true
docker network create kinet >/dev/null 2>&1 || true
docker run -d --name kdb --network kinet -e MARIADB_DATABASE=kimai -e MARIADB_USER=kimai \
  -e MARIADB_PASSWORD=kimai-local -e MARIADB_ROOT_PASSWORD=root-local mariadb:11 >/dev/null
for i in $(seq 1 120); do docker exec kdb mariadb -ukimai -pkimai-local kimai -e 'select 1' >/dev/null 2>&1 && break; sleep 1; done
docker run -d --name kimai --network kinet -p 8001:8001 \
  -e DATABASE_URL="mysql://kimai:kimai-local@kdb/kimai?charset=utf8mb4&serverVersion=11.4.0-MariaDB" \
  -e APP_SECRET=flint-mind-local-only -e TRUSTED_HOSTS='.*' kimai/kimai2:apache >/dev/null
for i in $(seq 1 180); do curl -s -o /dev/null -w "%{http_code}" $B/ping | grep -qE "200|401" && break; sleep 2; done
docker exec kimai /opt/kimai/bin/console kimai:user:create boss boss@example.com ROLE_SUPER_ADMIN flint-boss-local-1 >/dev/null
docker exec kimai /opt/kimai/bin/console kimai:user:create worker worker@example.com ROLE_USER flint-worker-local-1 >/dev/null
# Kimai keeps only the SHA-256 of a token since 2.78.0
TB=$(python3 -c "import secrets;print(secrets.token_hex(20))"); TW=$(python3 -c "import secrets;print(secrets.token_hex(20))")
docker exec kdb mariadb -ukimai -pkimai-local kimai -e "insert into kimai2_access_token(user_id,token,name) select id,sha2('$TB',256),'flint' from kimai2_users where username='boss'; insert into kimai2_access_token(user_id,token,name) select id,sha2('$TW',256),'flint' from kimai2_users where username='worker';"
A="Authorization: Bearer $TB"; J='Content-Type: application/json'
curl -sf -o /dev/null -X POST -H "$A" -H "$J" $B/customers -d '{"name":"Acme","country":"DE","currency":"EUR","timezone":"UTC"}'
curl -sf -o /dev/null -X POST -H "$A" -H "$J" $B/projects -d '{"name":"Site","customer":1}'
curl -sf -o /dev/null -X POST -H "$A" -H "$J" $B/activities -d '{"name":"Build"}'
V=$(curl -sf -H "$A" $B/version | python3 -c 'import sys,json;print(json.load(sys.stdin)["version"])')
docker exec kdb sh -c 'mariadb-dump -uroot -proot-local --skip-lock-tables kimai > /seed.sql'
echo "KIMAI_BOSS=$TB"
echo "KIMAI_WORKER=$TW"
echo "FLINT_SOURCE=Kimai $V"
