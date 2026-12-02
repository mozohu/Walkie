#!/bin/sh
# 等所有 agent 都沒在工作、也沒在等使用者回答，才重啟 agent-web（重啟會砍掉正在跑的子程序）。
# 直接 systemctl restart 會砍掉 agent 正在做的工作（例如做到一半的語音任務），所以更新一律用這支。
#   deploy/restart-when-idle.sh [最多等幾秒，預設 1800] [-- 換檔指令…]
#
# ★換檔指令（12-02）：等到閒置那一刻才換檔、換完馬上重啟，前端和後端同時上新版。
#   以前是「先換檔、再等閒置」：index.html 每次請求都讀磁碟，等待期間打開的頁面是新前端配舊後端，
#   新路由一律 404（標頭 logo 破圖就是這樣發生的）。換檔指令失敗就不重啟。
#   git 主機：  deploy/restart-when-idle.sh 1800 -- git pull --ff-only
#   靜態部署：  先 rsync 到 ~/agent-web-stage/，再 deploy/restart-when-idle.sh 1800 -- rsync -a ~/agent-web-stage/ ~/agent-web/
# 換檔可能換掉這支腳本本身，所以先複製一份到暫存檔再跑。
if [ -z "$RWI_COPY" ]; then
  tmp=$(mktemp "${TMPDIR:-/tmp}/restart-when-idle.XXXXXX") && cp "$0" "$tmp" || exit 1
  cd "$(dirname "$0")/.." || exit 1
  RWI_COPY="$tmp" exec sh "$tmp" "$@"
fi
trap 'rm -f "$RWI_COPY"' EXIT
MAX=1800
case "$1" in ''|--) ;; *) MAX=$1; shift ;; esac
[ "$1" = "--" ] && shift
# 埠：環境變數 PORT ＞ 程式目錄 secrets.env 的 PORT ＞ 3960（現在的目錄就是程式目錄，見上面的 cd）
[ -n "${PORT:-}" ] || PORT=$(sed -n 's/^PORT=\([0-9][0-9]*\)[[:space:]]*$/\1/p' secrets.env 2>/dev/null | tail -1)
PORT=${PORT:-3960}; waited=0
while :; do
  busy=$(curl -s -m 5 http://127.0.0.1:$PORT/healthz | python3 -I -c 'import json,sys
try: d=json.load(sys.stdin)
except Exception: print("down"); raise SystemExit
print(",".join(a["id"]+":"+a["status"] for a in d["agents"] if a["status"] in ("working","waiting","starting")))')
  [ -z "$busy" ] || [ "$busy" = "down" ] && break
  [ $waited -ge $MAX ] && { echo "等了 ${MAX} 秒還在忙（$busy），不換檔、不重啟"; exit 1; }
  [ $waited -eq 0 ] && echo "agent 正在忙（$busy），等它做完…"
  sleep 10; waited=$((waited + 10))
done
if [ $# -gt 0 ]; then
  echo "閒置了，換檔：$*"
  "$@" || { echo "換檔失敗，不重啟"; exit 1; }
fi
systemctl --user restart agent-web && sleep 1.5 && systemctl --user is-active agent-web
