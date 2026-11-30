#!/usr/bin/env bash
set -euo pipefail
app=$1
docker network create --internal passive-lab >/dev/null
run_app() { docker run -d --network passive-lab --name site "$@" >/dev/null; }
fetch_src() {
  mkdir source
  curl --retry 3 -fsSL "https://codeload.github.com/$1/tar.gz/$2" | tar -xz -C source --strip-components=1
}
case "$app" in
juice)
  run_app bkimminich/juice-shop:v20.3.0
  ;;
oops)
  if docker pull leogra/oss-oopssec-store:2.22.0; then
    run_app leogra/oss-oopssec-store:2.22.0
  else
    fetch_src kOaDT/oss-oopssec-store ed7ae9b8b17dc17fd8617e9c79bd7222ca842374
    docker build -q -t local-oops source
    run_app local-oops
  fi
  ;;
vulnbank)
  fetch_src Commando-X/vuln-bank 4bb7cd5f46921959f034455e5615782481966177
  docker build -q -t local-bank source
  pgpass=$(openssl rand -hex 20)
  docker run -d --network passive-lab --name db -e POSTGRES_DB=vulnerable_bank -e POSTGRES_PASSWORD="$pgpass" postgres:13 >/dev/null
  run_app -e DB_HOST=db -e DB_NAME=vulnerable_bank -e DB_USER=postgres -e DB_PASSWORD="$pgpass" -e DEEPSEEK_API_KEY=offline-placeholder local-bank
  ;;
dvbank)
  fetch_src mamgad/DVBLab cdcd3174a5712d58aaa99b059b76ef2504a75aee
  echo "RUN pip install --no-cache-dir requests lxml" >> source/backend/Dockerfile.passive-tmp
  { cat source/backend/Dockerfile; echo; cat source/backend/Dockerfile.passive-tmp; } > source/backend/Dockerfile.passive
  docker build -t local-dv-api -f source/backend/Dockerfile.passive source/backend
  docker run -d --network passive-lab --name backend local-dv-api >/dev/null
  cat > source/frontend/Dockerfile.passive <<'EOF'
FROM node:20-bookworm AS build
WORKDIR /app
COPY . .
RUN npm install --no-audit --no-fund ajv@8 esbuild@0.25.12
ENV CI=false
ENV REACT_APP_API_URL=/api
RUN npm run build || (mkdir -p build/static && cp -r public/. build/ && npx esbuild src/index.js --bundle --minify --loader:.js=jsx --define:process.env.NODE_ENV=\'"production"\' --outfile=build/static/dvbank.js && npx tailwindcss -i src/index.css -o build/static/dvbank.css --minify && sed -i 's|%PUBLIC_URL%||g; s|</body>|<link rel="stylesheet" href="/static/dvbank.css"><script defer src="/static/dvbank.js"></script></body>|' build/index.html)
FROM nginx:alpine
COPY --from=build /app/build /usr/share/nginx/html
COPY passive-nginx.conf /etc/nginx/conf.d/default.conf
EOF
  cat > source/frontend/passive-nginx.conf <<'EOF'
server {
  listen 80;
  location /api/ { proxy_pass http://backend:5000; }
  location / { root /usr/share/nginx/html; try_files $uri $uri/ /index.html; }
}
EOF
  docker build -t local-dv-ui -f source/frontend/Dockerfile.passive source/frontend
  run_app local-dv-ui
  docker exec backend python -c "import socket; socket.create_connection(('127.0.0.1', 5000),5).close()"
  ;;
benchmark)
  fetch_src OWASP-Benchmark/BenchmarkJava bc5ffeb09fb18ab039806d84ca1f718c2e332c54
  (cd source && JAVA_HOME="$JAVA_HOME_17_X64" PATH="$JAVA_HOME_17_X64/bin:$PATH" mvn -B -ntp -DskipTests -Dspotless.skip=true package > "$RUNNER_TEMP/benchmark-build.log" 2>&1) || { tail -65 "$RUNNER_TEMP/benchmark-build.log"; exit 1; }
  mkdir -p bench/db
  cp -r source/target/benchmark bench/app
  curl -fsSL https://raw.githubusercontent.com/ohjun1998/burp-workbench-kr/1f3534e55d4dd99536b8e5e9a80b4e88e3863ab9/audit/simple-retest/java-sites/benchmark-entrypoint.sh -o bench/start.sh
  python - <<'XML'
import xml.etree.ElementTree as E
tree=E.parse("source/src/config/local/server.xml")
tree.getroot().set("port","-1")
node=tree.getroot().find("./Service/Connector")
node.attrib.clear()
node.attrib.update(address="0.0.0.0",port="8080",protocol="HTTP/1.1",connectionTimeout="20000")
tree.write("bench/server.xml",encoding="utf-8",xml_declaration=True)
XML
  hsql=$(ls "$PWD"/bench/app/WEB-INF/lib/hsqldb-*.jar | head -1)
  run_app -w /runtime -v "$PWD/bench:/runtime" -v "$PWD/bench/app:/app" -v "$PWD/bench/app:/usr/local/tomcat/webapps/benchmark" -v "$PWD/bench/server.xml:/usr/local/tomcat/conf/server.xml:ro" -v "$hsql:/usr/local/tomcat/lib/$(basename "$hsql"):ro" tomcat@sha256:baafc39d5598aac501d7b5e0d25ea0db46c1736fe598b2232e76c3de4ddbacac /bin/bash /runtime/start.sh
  ;;
vulnerableapp)
  if docker pull sasanlabs/owasp-vulnerableapp:2.1.0; then
    run_app sasanlabs/owasp-vulnerableapp:2.1.0
  else
    fetch_src SasanLabs/VulnerableApp 668ab14704b63d286bc73f5ec302885a5f192c2e
    (cd source && JAVA_HOME="$JAVA_HOME_17_X64" PATH="$JAVA_HOME_17_X64/bin:$PATH" bash gradlew --no-daemon bootJar -x test)
    cp source/build/libs/VulnerableApp-1.0.0.jar source/site.jar
    run_app -v "$PWD/source:/runtime:ro" -w /runtime eclipse-temurin:17-jre java -jar site.jar --server.port=9090
  fi
  ;;
loop)
  curl --retry 3 -fsSL "https://raw.githubusercontent.com/ohjun1998/burp-workbench-kr/1f3534e55d4dd99536b8e5e9a80b4e88e3863ab9/project/burp-development-workspace/community-security-lab/dist/ROOT.war" -o ROOT.war
  echo "6b325934133adac02ef28c1745b1cfb48a598985171ed3393f6f6df0af491301  ROOT.war" | sha256sum -c -
  run_app -v "$PWD/ROOT.war:/usr/local/tomcat/webapps/ROOT.war:ro" -e 'DB_URL=jdbc:h2:mem:passive;MODE=Oracle;DB_CLOSE_DELAY=-1' -e DB_USER=sa -e DB_PASSWORD=labonly tomcat:10.1-jdk17-temurin
  ;;
esac
docker inspect -f '{{.NetworkSettings.Networks}} {{.Image}}' site > image-info.txt
