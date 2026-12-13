#!/bin/bash
# 自動デプロイ(systemdタイマー)を1回で設定するスクリプト。
# 使い方: bash ~/estimate_code_system_v1.4/setup_autodeploy.sh
# 以降、GitHub main に push されると5分以内に自動で pull(+依存更新時は pip install) + restart される(SSH作業不要)。
# このスクリプトを実行した時点でも requirements.txt を即時インストール+再起動する
# (例: opencv-python-headless を入れて受変電HVの記号検出=画素正確な◯ を有効化)。
set -e
HOME_DIR=/home/ec2-user
APP_DIR="$HOME_DIR/estimate_code_system_v1.4"

# サービス(estimate)が使う venv の python を特定する(systemd ExecStart から導出→無ければ既定パス)。
# ExecStart には環境変数(APIキー等)は含まれないので安全。
detect_py() {
  local py
  py=$(systemctl show estimate -p ExecStart --value 2>/dev/null | grep -oE '/[^ ;{}]+/bin/(gunicorn|python[0-9.]*)' | head -1 || true)
  [ -n "$py" ] && py=$(echo "$py" | sed -E 's#/bin/(gunicorn|python[0-9.]*)$#/bin/python#')
  [ -x "$py" ] || py="$APP_DIR/venv/bin/python"
  [ -x "$py" ] || py="$(command -v python3 || true)"
  echo "$py"
}
VENV_PY="$(detect_py)"
echo "使用するPython: $VENV_PY"

# 1) 差分がある時だけ pull(+requirements変更時は pip install) + 再起動するスクリプト
#    ※抽出が進行中(直近25分に更新された running ジョブがある)なら再起動を次回に延期し、
#      ユーザーの抽出を中断しない(重い多ページ図面は数分かかるため)。
cat > "$HOME_DIR/autodeploy.sh" <<'EOS'
#!/bin/bash
APP_DIR=/home/ec2-user/estimate_code_system_v1.4
cd "$APP_DIR" || exit 0
git fetch origin main -q || exit 0
PENDING="$HOME/.deploy_pending"
detect_py() {
  local py
  py=$(systemctl show estimate -p ExecStart --value 2>/dev/null | grep -oE '/[^ ;{}]+/bin/(gunicorn|python[0-9.]*)' | head -1 || true)
  [ -n "$py" ] && py=$(echo "$py" | sed -E 's#/bin/(gunicorn|python[0-9.]*)$#/bin/python#')
  [ -x "$py" ] || py="$APP_DIR/venv/bin/python"
  [ -x "$py" ] || py="$(command -v python3 || true)"
  echo "$py"
}
# 新しいコミットがあればコードを取り込み「再起動保留」フラグを立てる(この時点では再起動しない)。
# requirements.txt が変わっていれば依存も更新する(opencv等の新規依存を自動導入)。
OLD=$(git rev-parse HEAD)
if [ "$OLD" != "$(git rev-parse origin/main)" ]; then
  git reset --hard origin/main -q
  if git diff --name-only "$OLD" HEAD 2>/dev/null | grep -q '^requirements.txt$'; then
    PY="$(detect_py)"
    echo "$(date) requirements changed -> pip install ($PY)" >> "$HOME/autodeploy.log"
    "$PY" -m pip install -q -r "$APP_DIR/requirements.txt" >> "$HOME/autodeploy.log" 2>&1 || echo "$(date) pip install failed" >> "$HOME/autodeploy.log"
  fi
  touch "$PENDING"
  echo "$(date) pulled new code -> pending restart" >> "$HOME/autodeploy.log"
fi
# 保留中の再起動を処理。ただし抽出が進行中なら今回は見送り、次回(5分後)に再挑戦する。
# これにより「抽出中の再起動でジョブが消える」事態を防ぐ(保留は新コミットが無くても解消される)。
if [ -f "$PENDING" ]; then
  JOBDIR="$HOME/.estimate_jobs"
  if [ -d "$JOBDIR" ] && find "$JOBDIR" -name '*.json' -mmin -25 2>/dev/null -exec grep -l '"status": *"running"' {} \; 2>/dev/null | grep -q .; then
    echo "$(date) extraction in progress -> defer restart (will retry)" >> "$HOME/autodeploy.log"
    exit 0
  fi
  sudo systemctl restart estimate && rm -f "$PENDING"
  echo "$(date) restarted estimate" >> "$HOME/autodeploy.log"
fi
EOS
chmod +x "$HOME_DIR/autodeploy.sh"

# 2) systemd サービス(oneshot・ec2-userで実行)
sudo tee /etc/systemd/system/estimate-autodeploy.service >/dev/null <<'EOS'
[Unit]
Description=estimate auto-deploy from GitHub main
After=network-online.target
[Service]
Type=oneshot
User=ec2-user
ExecStart=/home/ec2-user/autodeploy.sh
EOS

# 3) systemd タイマー(5分ごと)
sudo tee /etc/systemd/system/estimate-autodeploy.timer >/dev/null <<'EOS'
[Unit]
Description=run estimate auto-deploy every 5 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOS

sudo systemctl daemon-reload
sudo systemctl enable --now estimate-autodeploy.timer

# 4) いま時点の依存を即時インストール(opencv等)してから再起動=この1回で記号検出が有効になる。
echo "依存をインストール中(初回はopencvのダウンロードで数分かかることがあります)…"
cd "$APP_DIR"
git fetch origin main -q || true
git reset --hard origin/main -q || true
"$VENV_PY" -m pip install -q -r "$APP_DIR/requirements.txt" || { echo "pip install に失敗しました。Pythonパス($VENV_PY)をご確認ください。"; exit 1; }
sudo systemctl restart estimate
echo "OK: 自動デプロイ設定＋依存インストール＋再起動 完了。記号検出(OpenCV)が有効になりました。"
echo "    今後は push だけで自動反映、requirements変更時は依存も自動更新されます。"
sudo systemctl list-timers estimate-autodeploy.timer --no-pager || true
