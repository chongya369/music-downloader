"""一键打包脚本：将 source/ 内源代码打包为单个可执行文件（onefile 模式，跨平台）

所有依赖（Python 运行时 + 第三方库 + templates/static 资源）全部打包进
单个可执行文件内，用户双击（Windows）或 ./ 运行（Linux）即可启动。

用法：
    Windows: 双击 build_win.bat（或 python build.py）
    Linux:   执行 ./build_linux.sh（或 python3 build.py）

产物：
    Windows: ./dist/deen-music-downloader/deen-music-downloader.exe
    Linux:   ./dist/deen-music-downloader/deen-music-downloader

注意：PyInstaller 不支持交叉编译，Linux 产物必须在 Linux 上构建，
Windows 产物必须在 Windows 上构建。

打包后会自动把源码 api/ 目录中当前平台的 API 二进制
（ncm-api-win-x64.exe / ncm-api-linux-x64、qqmusic-api-win-x64.exe /
qqmusic-api-linux-x64、kugou_api_win.exe / kugou_api_linux、
amdl.exe / amdl）及 QQ音乐API 服务配置文件 config.toml 复制到
dist/deen-music-downloader/api/ 目录，用户无需手动放置。
设置环境变量 DEEN_BUILD_WITHOUT_AMDL=1 可跳过 AMDL（AGPL-3.0）二进制。
缺失的二进制打包时会告警并生成占位提示文件。
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

# 脚本所在目录 = 项目根目录（CI 上 checkout 根即 source，本地 source/ 即工作目录）
SOURCE_DIR = Path(__file__).resolve().parent
ROOT = SOURCE_DIR

ENTRY = SOURCE_DIR / "webapp" / "app.py"
ICON = SOURCE_DIR / "icon.ico"
VERSION_FILE = SOURCE_DIR / "version.txt"

APP_NAME = "deen-music-downloader"
# dist / build 放在项目根，避免污染 source
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
SPEC_FILE = SOURCE_DIR / f"{APP_NAME}.spec"
# onefile 下可执行文件输出到 dist/<APP_NAME>/，用户数据也放这里
DIST_APP_DIR = DIST_DIR / APP_NAME

# Windows 下 --add-data 的源;目的分隔符是 ;（Linux 是 :，已跨平台）
SEP = ";" if sys.platform == "win32" else ":"


# ---------------- 平台工具 ----------------

def is_win() -> bool:
    return sys.platform == "win32"


def exe_suffix() -> str:
    """可执行文件后缀：Windows 为 .exe，Linux 无后缀。
    仅用于产物检查与提示文案；PyInstaller --name 不得拼此后缀。"""
    return ".exe" if is_win() else ""


def api_binary_names() -> list[str]:
    """内置 API 二进制文件名列表（网易云 + QQ音乐 + 酷狗音乐 + Apple Music/AMDL），须与各 bridge 模块的 _BINARIES 保持一致"""
    if is_win():
        return ["ncm-api-win-x64.exe", "qqmusic-api-win-x64.exe", "kugou_api_win.exe",
                "amdl.exe"]
    return ["ncm-api-linux-x64", "qqmusic-api-linux-x64", "kugou_api_linux",
            "amdl"]


def venv_python() -> Path:
    """项目虚拟环境解释器路径（两平台布局不同）"""
    if is_win():
        return SOURCE_DIR / ".venv" / "Scripts" / "python.exe"
    return SOURCE_DIR / ".venv" / "bin" / "python"


def resolve_python() -> str:
    """返回用于打包的 Python 解释器：优先项目 .venv，找不到回退当前解释器"""
    venv_py = venv_python()
    if venv_py.exists():
        print(f"[INFO] 使用项目虚拟环境: {venv_py}")
        return str(venv_py)
    print(f"[WARN] 未找到 {venv_py}，回退使用当前解释器: {sys.executable}")
    return sys.executable


def ensure_pyinstaller(py: str) -> None:
    """确保打包用 Python 环境已安装 PyInstaller，缺失则安装"""
    check_cmd = [py, "-c", "import PyInstaller"]
    if subprocess.call(check_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
        print("[INFO] PyInstaller 已安装")
        return
    print("[INFO] 未检测到 PyInstaller，开始安装...")
    rc = subprocess.call([py, "-m", "pip", "install", "pyinstaller"])
    if rc != 0:
        print("[ERROR] PyInstaller 安装失败，请手动执行: pip install pyinstaller")
        sys.exit(1)
    print("[INFO] PyInstaller 安装完成")


# dist 产物目录内的用户数据（onefile 场景数据库/下载目录/密钥与 exe 同级），
# 清理时必须保留：宁多留不多删。SQLite 附属文件（-shm/-wal/-journal）必须
# 与 .db 同生共死——删 .db 不删 WAL 会导致下次启动 recover 异常。
_PRESERVE_NAMES = {
    "downloads", "logs",
    "downloads.db", "downloads.db-shm", "downloads.db-wal", "downloads.db-journal",
    "secret_key",
}


def _remove_path(p: Path) -> None:
    """删除单个文件/目录，失败静默（清理是尽力而为）"""
    try:
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)
    except OSError:
        pass


def clean_old_build() -> None:
    """清理上次的构建产物（dist / build / .spec），跳过产物目录内的用户数据

    build/ 与 .spec 为纯临时产物整删；dist/ 逐项清理——onefile 场景用户
    可能直接在 dist/<APP_NAME>/ 内运行过程序，downloads.db / downloads/ /
    secret_key / logs/ 是用户数据，重打包不得连带删除。
    """
    for p in (BUILD_DIR, SPEC_FILE):
        if p.exists():
            _remove_path(p)
    if DIST_DIR.exists():
        for child in DIST_DIR.iterdir():
            if child.name in _PRESERVE_NAMES:
                continue
            if child.is_dir() and child.name == APP_NAME:
                # 产物应用目录：内部同样逐项清理（用户数据可能混在其内）
                for inner in child.iterdir():
                    if inner.name in _PRESERVE_NAMES:
                        continue
                    _remove_path(inner)
            else:
                _remove_path(child)
    print("[INFO] 已清理旧的 build / dist / .spec（保留产物目录内用户数据）")


def runtime_hook_path() -> Path:
    """动态生成 PyInstaller runtime hook，返回其路径。

    hook 在解压结束后、主脚本运行前执行，先打印启动提示，
    避免用户看到黑屏误以为卡住。hook 文件在打包时自动写入
    build/ 临时目录，无需单独维护，也不随源码分发。
    """
    hook = BUILD_DIR / "runtime_hook.py"
    hook.parent.mkdir(parents=True, exist_ok=True)
    text = (
        'import sys\n'
        '\n'
        'print("============================================")\n'
        'print("  deen-music-downloader 正在启动，请等待...")\n'
        'print("============================================")\n'
        'sys.stdout.flush()\n'
    )
    compile(text, "runtime_hook.py", "exec")   # 语法自检，坏 hook 构建期即报错
    hook.write_text(text, encoding="utf-8")
    return hook


def run_pyinstaller(py: str) -> None:
    """调用 PyInstaller 执行 onefile 打包（所有依赖打进单个可执行文件）

    py: 用于打包的 Python 解释器（应为项目 .venv，确保依赖完整收集）
    """
    # --add-data: src;dest（onefile 运行时 dest 相对解压根 _MEIPASS）
    # 入口为 webapp/app.py，但 PyInstaller 以顶层模块名 "app" 运行，
    # 其 __file__ 是 _MEIPASS/app.py，故 Flask 的 root_path = _MEIPASS，
    # 模板/静态必须放到 _MEIPASS 下的 templates/ 与 static/。
    add_data = [
        f"{SOURCE_DIR / 'webapp' / 'templates'}{SEP}templates",
        f"{SOURCE_DIR / 'webapp' / 'static'}{SEP}static",
        # version.txt 打进可执行文件内（dest 用 . 放到解压根 _MEIPASS/）
        f"{VERSION_FILE}{SEP}.",
    ]

    # PyInstaller 静态分析难以发现的动态导入
    # ------------------------------------------------------------------
    # 除 APScheduler 动态触发器外，顺带显式声明 webapp/ 下的顶层模块。
    # 说明：这些模块本来就能经 --paths 解析（Windows/Linux 实测均有效），
    # 此处声明属冗余保险，不是修复手段。飞牛"No module named 'models'"
    # 的真实根因是 models.py 含 Python 3.12+ 语法，在 CI 的 Debian 12
    # python3.11 下编译失败，被 PyInstaller 标为 InvalidSourceModule 静默
    # 剔除出 PYZ——hidden-import 对此无效，构建期拦截见 post_pack() 的
    # PYZ 自检与 CI 的 compileall 步骤。
    hidden_imports = [
        "apscheduler.triggers.cron",
        "apscheduler.schedulers.background",
        "apscheduler.executors.pool",
        "apscheduler.jobstores.memory",
        # webapp/ 下的顶层模块（与 app.py 同目录，按顶层名互相导入）
        "models",
        "task_manager",
        "failure_reasons",
        "auth",
        "version",
        "db_migrate",
        "announcement",
        "output_dir_sync",
        "routes",
        "routes.api",
        "routes.views",
        "core",
        "apple_manager",
        "core.apple.bridge",
        "core.apple.client",
        "core.apple.mover",
        "core.apple.playlist_adapter",
    ]

    # 排除无关大库，减小产物体积
    excludes = [
        "tkinter",
        "pytest",
        "pydoc",
        "doctest",
        "unittest",
        "xmlrpc",
    ]

    # 注意：--name 两平台都保持 APP_NAME，PyInstaller 在 Windows 会自动补 .exe，
    # 此处绝不能拼 exe_suffix()，否则产物会变成 xxx.exe.exe
    #
    # --paths 单次传入、os.pathsep 分隔（PyInstaller __main__.run_makespec 会按
    # os.pathsep 拆分；Windows ';' / POSIX ':' 自动适配）。
    path_sep = os.pathsep
    cmd = [
        py, "-m", "PyInstaller",
        "--onefile",
        "--name", APP_NAME,
        "--noconfirm",
        "--clean",
        f"--distpath={DIST_APP_DIR}",
        f"--workpath={BUILD_DIR}",
        f"--specpath={SOURCE_DIR}",
        "--paths", path_sep.join([str(SOURCE_DIR), str(SOURCE_DIR / "webapp")]),
    ]

    # 图标：仅 Windows 有效（.ico 对 Linux ELF 无作用，避免告警）
    if is_win() and ICON.exists():
        cmd.append(f"--icon={ICON}")

    # runtime hook：解压结束后、主脚本运行前打印启动提示，避免黑屏误以为卡住
    hook = runtime_hook_path()
    cmd.append("--runtime-hook")
    cmd.append(str(hook))

    for d in add_data:
        cmd.append(f"--add-data={d}")

    for h in hidden_imports:
        cmd.append(f"--hidden-import={h}")

    for e in excludes:
        cmd.append(f"--exclude-module={e}")

    # 不使用 --collect-submodules=webapp：全仓无任何 `import webapp.*`，所有
    # 模块一律按顶层名导入，依靠上面的 --paths webapp 解析；再加 collect 会把
    # 同一批文件按 webapp.xxx 多收一份，徒增体积。入口脚本自身会被静态分析
    # 递归收集，无需 collect-submodules。

    # 入口脚本
    cmd.append(str(ENTRY))

    print("[INFO] 执行 PyInstaller 命令:")
    print(" ".join(cmd))
    print("-" * 60)
    # PYTHONPATH 冗余保险：子进程模块搜索路径同样包含 code/ 与 code/webapp/
    # （--paths 已足够，见上）。追加而非覆盖，保留原值。
    env = dict(os.environ)
    extra_paths = [str(SOURCE_DIR), str(SOURCE_DIR / "webapp")]
    old_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        ([old_pp] if old_pp else []) + extra_paths
    )
    print(f"[INFO] PYTHONPATH={env['PYTHONPATH']}")
    rc = subprocess.call(cmd, cwd=str(SOURCE_DIR), env=env)
    if rc != 0:
        print("[ERROR] PyInstaller 打包失败")
        sys.exit(1)
    print("-" * 60)
    print("[INFO] PyInstaller 打包完成")


def builtin_api_dir() -> Path:
    """内置 API 二进制源目录：源码仓库根目录下的 api/（随 Git 分发）"""
    return SOURCE_DIR / "api"


# webapp/ 下按顶层名互相导入的模块，产物 PYZ 中必须齐全
REQUIRED_PYZ_MODULES = (
    "models", "task_manager", "failure_reasons", "auth", "version", "db_migrate",
    "routes", "routes.api", "routes.views", "core", "announcement",
    "output_dir_sync",
    "apple_manager", "core.apple", "core.apple.client", "core.apple.bridge",
    "core.apple.mover", "core.apple.playlist_adapter",
)


def verify_pyz_modules(bin_path: Path) -> None:
    """回读产物内嵌 PYZ 的模块表，必备模块缺失则构建失败。

    PyInstaller 对编译失败的源文件只标记 InvalidSourceModule 并静默剔除出
    PYZ，构建仍显示成功，到运行期才报 ModuleNotFoundError（飞牛实测：
    models.py 含 Python 3.12+ 的 f-string 语法，在 CI 的 Debian 12 python3.11
    下编译失败 → 启动报 No module named 'models'）。此检查把该类问题前移到构建期。
    """
    from PyInstaller.archive.readers import CArchiveReader  # 构建环境已装 PyInstaller

    arc = CArchiveReader(str(bin_path))
    pyz_names = [n for n in arc.toc if n.endswith(".pyz")]
    if not pyz_names:
        print("[ERROR] 产物内未找到内嵌 PYZ，无法校验模块表")
        sys.exit(1)
    toc = arc.open_embedded_archive(pyz_names[0]).toc
    missing = [m for m in REQUIRED_PYZ_MODULES if m not in toc]
    if missing:
        print(f"[ERROR] 产物 PYZ 缺少必备模块: {', '.join(missing)}")
        print("       常见原因：该模块源码在当前构建 Python 下编译失败"
              "（如使用了高于构建版本的语法），被 PyInstaller 静默剔除。"
              "请用构建所用的解释器执行 compileall 排查。")
        sys.exit(1)
    print(f"[INFO] 产物 PYZ 自检通过：{len(REQUIRED_PYZ_MODULES)} 个 webapp 顶层模块齐全"
          f"（PYZ 共 {len(toc)} 模块）")


def post_pack() -> None:
    """打包后处理：检查产物、内置 API 二进制、创建 downloads/ 占位目录

    onefile 模式下可执行文件是单个文件，用户数据（api 二进制、数据库、
    下载目录）放在可执行文件同级目录。version.txt 已打入文件内，无需复制。
    当前平台的 API 二进制由源码 api/ 目录自动复制到产物 api/，
    缺失时降级为占位提示文件（不中断打包）。
    """
    if not DIST_APP_DIR.exists():
        DIST_APP_DIR.mkdir(parents=True, exist_ok=True)

    # 产物检查须带平台后缀（Linux 产物无 .exe）
    bin_path = DIST_APP_DIR / (APP_NAME + exe_suffix())
    if not bin_path.exists():
        print(f"[ERROR] 未找到产物: {bin_path}")
        sys.exit(1)

    # 回读产物 PYZ，确认 webapp/ 顶层模块齐全（构建期拦截静默丢模块）
    verify_pyz_modules(bin_path)

    # 自动内置 API 二进制：从源码 api/ 复制当前平台文件到产物 api/
    # 文件名按平台参数化，与各 bridge 模块的 _BINARIES 对齐
    src_api_dir = builtin_api_dir()
    api_dir = DIST_APP_DIR / "api"
    api_dir.mkdir(exist_ok=True)
    missing = []
    # 合规构建开关：DEEN_BUILD_WITHOUT_AMDL=1 时不内置 AGPL-3.0 的 AMDL 二进制
    omit_amdl = os.environ.get("DEEN_BUILD_WITHOUT_AMDL", "").strip().lower() in ("1", "true", "yes")
    for api_bin in api_binary_names():
        if omit_amdl and api_bin in ("amdl", "amdl.exe"):
            print(f"[INFO] 已按 DEEN_BUILD_WITHOUT_AMDL 跳过 AMDL 二进制: {api_bin}")
            continue
        src = src_api_dir / api_bin
        if src.exists():
            shutil.copy2(src, api_dir / api_bin)
            print(f"[INFO] 已内置 API 二进制: {api_bin}")
        else:
            missing.append(api_bin)
            (api_dir / f"Please put {api_bin} here.txt").write_text(
                f"Please download {api_bin} from official release and place it here.\n",
                encoding="utf-8",
            )
    if missing:
        print(f"[WARN] 源码 api/ 目录缺失: {', '.join(missing)}，已生成占位提示文件")
    else:
        print("[INFO] 已自动内置全部 API 二进制到 api/")

    # QQ音乐 API 服务配置文件（FastAPI 版服务端必需，与二进制同目录加载）
    # 仅复制 config.toml 本身，不复制 api/web/data/ 等运行时产物
    qq_config = src_api_dir / "config.toml"
    if qq_config.exists():
        shutil.copy2(qq_config, api_dir / "config.toml")
        print("[INFO] 已内置 QQ音乐API配置: config.toml")
    else:
        print("[WARN] 源码 api/ 目录缺失 config.toml，QQ音乐API将使用默认配置（监听 127.0.0.1:8080）")

    # 创建空 downloads/ 占位目录
    (DIST_APP_DIR / "downloads").mkdir(exist_ok=True)
    print("[INFO] 已创建空 downloads/ 占位目录")

    # Linux 下给可执行文件加执行权限（Windows 无此概念）
    if not is_win():
        bin_path.chmod(0o755)
        print(f"[INFO] 已设置可执行权限: {bin_path}")


def main() -> None:
    # Windows(cp1252) / Debian 容器(C locale) 默认输出编码非 UTF-8，
    # 强制切换避免中文 print 抛 UnicodeEncodeError
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("=" * 60)
    print("[STEP] 一键打包开始 (onefile 模式, 跨平台)")
    print("=" * 60)

    py = resolve_python()
    ensure_pyinstaller(py)
    clean_old_build()
    run_pyinstaller(py)
    post_pack()

    bin_name = APP_NAME + exe_suffix()
    print("=" * 60)
    print("[DONE] 打包完成!")
    print(f"[INFO] 产物目录: {DIST_APP_DIR}")
    print(f"[INFO] 启动程序: {DIST_APP_DIR / bin_name}")
    print("[INFO] 下一步:")
    step = 1
    missing = [b for b in api_binary_names() if not (builtin_api_dir() / b).exists()]
    if missing:
        print(f"[WARN] 源码 api/ 目录缺失以下二进制，请手动放入 {DIST_APP_DIR / 'api'}:")
        for api_bin in missing:
            print(f"  {step}. {api_bin}")
            step += 1
    else:
        print(f"  {step}. API 二进制已自动内置到 {DIST_APP_DIR / 'api'}")
        step += 1
    if is_win():
        print(f"  {step}. 双击 {bin_name}")
    else:
        print(f"  {step}. 运行 ./{bin_name}")
    step += 1
    print(f"  {step}. 访问 http://localhost:45600")
    print("=" * 60)


if __name__ == "__main__":
    main()
