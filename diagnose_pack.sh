#!/bin/sh
# 飞牛/Linux 打包诊断脚本 v2 —— 定位 ModuleNotFoundError: No module named 'models'
#
# 用法（在 Linux 构建机、项目 code/ 目录下执行）：
#     sh diagnose_pack.sh 2>&1 | tee /tmp/diagnose.log
#
# 只读源码、只在 /tmp 建临时文件，不改动仓库。

set -u
cd "$(dirname "$0")" || exit 1

echo "============================================================"
echo " 飞牛打包诊断 v2"
echo "============================================================"

# ---------- 0. 环境 ----------
echo
echo "[0] 环境"
echo "  pwd         : $(pwd)"
echo "  python3     : $(python3 -V 2>&1)"
echo "  .venv       : $(test -x .venv/bin/python && .venv/bin/python -V 2>&1 || echo '缺失')"
echo "  PyInstaller : $(test -x .venv/bin/python && .venv/bin/python -m PyInstaller --version 2>&1 || echo '缺失')"
echo "  version.txt : $(cat version.txt 2>/dev/null | tr -d '\r\n')"
echo "  git HEAD    : $(git rev-parse --short HEAD 2>/dev/null || echo 'n/a')"
echo "  OS          : $(uname -a)"
echo "  TMPDIR      : ${TMPDIR:-<未设置>}"
echo "  df /tmp     : $(df -h /tmp 2>/dev/null | tail -1)"

# ---------- 1. 源码核对 ----------
echo
echo "[1] 源码核对"
for f in webapp/app.py webapp/models.py webapp/task_manager.py webapp/auth.py webapp/version.py webapp/db_migrate.py; do
    if [ -f "$f" ]; then
        echo "  OK   $f ($(wc -c < "$f") 字节)"
    else
        echo "  MISS $f  <<< 缺失"
    fi
done

echo
echo "[1b] models.py 版本判定"
if grep -q "^import sqlite3" webapp/models.py 2>/dev/null; then
    echo "  新版（含 import sqlite3）"
else
    echo "  !!! 不是新版 models.py —— 构建用的是旧代码 !!!"
fi
if grep -q "flask_sqlalchemy" webapp/models.py 2>/dev/null; then
    echo "  !!! 仍引用 flask_sqlalchemy（旧版）!!!"
else
    echo "  无 flask_sqlalchemy 引用（正确）"
fi

echo
echo "[1c] app.py 第 55-65 行（确认 line 61 内容）"
sed -n '55,65p' webapp/app.py | nl -ba -v55

# ---------- 2. 干净重建 ----------
echo
echo "[2] 执行 build.py"
rm -rf build dist
.venv/bin/python build.py > /tmp/diag_build.log 2>&1
BRC=$?
echo "  退出码: $BRC"
echo "  --- 日志尾部 ---"
tail -18 /tmp/diag_build.log
echo "  --- 日志中的告警/错误 ---"
grep -inE "error|warn|missing|fail" /tmp/diag_build.log | head -10

# ---------- 3. 产物 PYZ 内容（核心） ----------
echo
echo "[3] 检查产物内部模块表"
BIN="dist/deen-music-downloader/deen-music-downloader"
if [ -f "$BIN" ]; then
    echo "  产物: $BIN ($(stat -c %s "$BIN") 字节)"
    echo "  权限: $(stat -c %A "$BIN")"
    # PyInstaller 自带 archive_viewer，可列出 PYZ 内容
    echo "  --- 用 pyi-archive_viewer 列出归档（仅取含 models 的行）---"
    .venv/bin/python -m PyInstaller.utils.cliutils.archive_viewer -l "$BIN" 2>/dev/null \
        | grep -iE "models|task_manager|auth|version|db_migrate" | head -20
    echo "  --- 若上面为空，用 pyi-archive_viewer 交互式列表（前 40 行）---"
    .venv/bin/python -m PyInstaller.utils.cliutils.archive_viewer -l "$BIN" 2>/dev/null | head -40
else
    echo "  MISS $BIN  <<< 产物未生成"
fi

echo
echo "[3b] PyInstaller 中间产物（build 目录）"
for toc in build/deen-music-downloader/PYZ-00.toc build/deen-music-downloader/Analysis-00.toc; do
    if [ -f "$toc" ]; then
        echo "  --- $toc ---"
        for m in models task_manager auth version db_migrate; do
            echo "    '$m' 命中: $(grep -c "'$m'," "$toc" 2>/dev/null || echo 0)"
        done
        echo "    'webapp.models' 命中: $(grep -c "'webapp.models'" "$toc" 2>/dev/null || echo 0)"
        grep -A2 "'models'," "$toc" 2>/dev/null | head -4
    else
        echo "  MISS $toc"
    fi
done

# ---------- 4. 实际运行 ----------
echo
echo "[4] 运行产物（20 秒超时）"
if [ -f "$BIN" ]; then
    RUNDIR=$(mktemp -d)
    cd "$RUNDIR" || exit 1
    APP_DATA_DIR="$RUNDIR" timeout 20 "$OLDPWD/$BIN" > /tmp/diag_run.log 2>&1
    RC=$?
    echo "  退出码: $RC（124=超时=正常常驻）"
    echo "  --- 输出前 25 行 ---"
    head -25 /tmp/diag_run.log
    if grep -q "ModuleNotFoundError\|No module named" /tmp/diag_run.log; then
        echo
        echo "  !!! 复现：模块缺失 !!!"
        grep -B2 -A12 "Traceback" /tmp/diag_run.log | head -25
    elif grep -q "Running on http" /tmp/diag_run.log; then
        echo "  >>> 产物启动正常（Web 已监听）"
    fi
    cd "$OLDPWD" || exit 1
    rm -rf "$RUNDIR"
else
    echo "  跳过"
fi

# ---------- 5. 模拟飞牛运行环境（关键！） ----------
echo
echo "[5] 模拟飞牛启动环境（TMPDIR + 网关变量）"
if [ -f "$BIN" ]; then
    SIM=$(mktemp -d)
    mkdir -p "$SIM/tmpdir" "$SIM/data"
    cd "$SIM" || exit 1
    TMPDIR="$SIM/tmpdir" \
    APP_DATA_DIR="$SIM/data" \
    FNNAS_GATEWAY_SOCKET="$SIM/app.sock" \
    FNNAS_GATEWAY_PREFIX="/app/deen-music-downloader" \
    timeout 20 "$OLDPWD/$BIN" > /tmp/diag_run2.log 2>&1
    RC2=$?
    echo "  退出码: $RC2"
    head -20 /tmp/diag_run2.log
    if grep -q "ModuleNotFoundError" /tmp/diag_run2.log; then
        echo "  !!! 模拟飞牛环境下复现 !!!"
        grep -A12 "Traceback" /tmp/diag_run2.log | head -20
    fi
    cd "$OLDPWD" || exit 1
    rm -rf "$SIM"
else
    echo "  跳过"
fi

echo
echo "============================================================"
echo " 诊断结束。请回传：本输出 + /tmp/diag_build.log + /tmp/diag_run.log + /tmp/diag_run2.log"
echo "============================================================"
